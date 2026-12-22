# -*- coding: utf-8 -*-
"""长任务（采集 / 建索引 / 评估）执行器：任务表 + 进度事件总线。

设计取舍（方案 §10）：
- 采集与建索引是**外部脚本**，用子进程跑，日志逐行进事件总线，避免拖住事件循环；
- 评估是**异步流水线**，直接在事件循环里跑（并发＝1），逐题落库并推送进度；
- 建索引期间旧索引继续服务，成功后由调用方触发 ``RetrievalService.reload`` 原子替换。
"""
from __future__ import annotations

import asyncio
import re
from typing import Awaitable, Callable

from app.core.logging import get_logger
from app.core.settings import BASE_DIR
from app.repositories import ops

log = get_logger(__name__)

_LOG_TAIL_LINES = 120
_PROGRESS_RE = re.compile(r"\[(\d+)\s*/\s*(\d+)\]")


class JobRunner:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    # ---------------- 事件总线 ----------------
    def subscribe(self, job_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subs.setdefault(job_id, set()).add(q)
        return q

    def unsubscribe(self, job_id: str, q: asyncio.Queue) -> None:
        subs = self._subs.get(job_id)
        if not subs:
            return
        subs.discard(q)
        if not subs:
            self._subs.pop(job_id, None)

    def publish(self, job_id: str, event: dict) -> None:
        for q in list(self._subs.get(job_id, ())):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def _snapshot(self, job_id: str) -> dict:
        job = ops.get_job(job_id) or {}
        return {"type": "update", "job": job}

    def _push_update(self, job_id: str) -> None:
        self.publish(job_id, self._snapshot(job_id))

    # ---------------- 启动 ----------------
    def start_process(self, kind: str, cmd: list[str], params: dict | None = None,
                      on_success: Callable[[], Awaitable[None]] | None = None) -> str:
        job_id = ops.create_job(kind, params)
        self._tasks[job_id] = asyncio.create_task(self._run_process(job_id, cmd, on_success))
        return job_id

    def start_task(self, kind: str,
                   factory: Callable[[str], Awaitable[dict | None]],
                   params: dict | None = None) -> str:
        job_id = ops.create_job(kind, params)
        self._tasks[job_id] = asyncio.create_task(self._run_task(job_id, factory))
        return job_id

    async def stop(self, job_id: str) -> bool:
        proc = self._procs.get(job_id)
        if proc is not None and proc.returncode is None:
            proc.terminate()
            return True
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            return True
        return False

    # ---------------- 子进程任务 ----------------
    async def _run_process(self, job_id: str, cmd: list[str],
                           on_success: Callable[[], Awaitable[None]] | None = None) -> None:
        ops.update_job(job_id, status="running", progress=0)
        self._push_update(job_id)
        tail: list[str] = []
        progress = 0.0
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=str(BASE_DIR),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            self._procs[job_id] = proc
            assert proc.stdout is not None
            async for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                if not line:
                    continue
                tail = (tail + [line])[-_LOG_TAIL_LINES:]
                progress = self._parse_progress(line) or progress
                ops.update_job(job_id, log_tail="\n".join(tail), progress=progress)
                self.publish(job_id, {"type": "log", "line": line, "progress": progress})
            rc = await proc.wait()
            if rc == 0:
                if on_success is not None:
                    try:
                        await on_success()
                    except Exception as exc:  # noqa: BLE001
                        log.warning("任务 %s 收尾失败：%s", job_id, exc)
                ops.update_job(job_id, status="succeeded", progress=100, finished=True)
                self.publish(job_id, {"type": "done", "job": ops.get_job(job_id), "code": 0})
            else:
                ops.update_job(job_id, status="failed", finished=True,
                               error=f"进程退出码 {rc}")
                self.publish(job_id, {"type": "done", "job": ops.get_job(job_id), "code": rc})
        except asyncio.CancelledError:
            proc = self._procs.get(job_id)
            if proc is not None and proc.returncode is None:
                proc.terminate()
            ops.update_job(job_id, status="cancelled", finished=True, error="已停止")
            self.publish(job_id, {"type": "done", "job": ops.get_job(job_id), "code": -1})
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("任务 %s 执行失败", job_id)
            ops.update_job(job_id, status="failed", finished=True, error=str(exc)[:400])
            self.publish(job_id, {"type": "done", "job": ops.get_job(job_id), "code": -1})
        finally:
            self._procs.pop(job_id, None)
            self._tasks.pop(job_id, None)

    @staticmethod
    def _parse_progress(line: str) -> float | None:
        m = _PROGRESS_RE.search(line)
        if not m:
            return None
        done, total = int(m.group(1)), int(m.group(2))
        if total <= 0:
            return None
        return round(min(100.0, done * 100.0 / total), 1)

    # ---------------- 协程任务（评估） ----------------
    async def _run_task(self, job_id: str,
                        factory: Callable[[str], Awaitable[dict | None]]) -> None:
        ops.update_job(job_id, status="running", progress=0)
        self._push_update(job_id)
        try:
            result = await factory(job_id)
            ops.update_job(job_id, status="succeeded", progress=100,
                           result=result, finished=True)
            self.publish(job_id, {"type": "done", "job": ops.get_job(job_id), "code": 0})
        except asyncio.CancelledError:
            ops.update_job(job_id, status="cancelled", finished=True, error="已停止")
            self.publish(job_id, {"type": "done", "job": ops.get_job(job_id), "code": -1})
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("任务 %s 执行失败", job_id)
            ops.update_job(job_id, status="failed", finished=True, error=str(exc)[:400])
            self.publish(job_id, {"type": "done", "job": ops.get_job(job_id), "code": -1})
        finally:
            self._tasks.pop(job_id, None)


runner = JobRunner()
