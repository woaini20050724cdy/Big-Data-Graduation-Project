# -*- coding: utf-8 -*-
"""LLM 后端抽象与降级链（v2：免费额度优先）。

链路顺序由 ``NJUPT_API_CHAIN`` 决定（默认 ``bailian,openrouter,local``）：

- **OpenAIBackend**：profile 驱动（base_url/model/key 全走 env），流式 + 并发信号量；
  每个 profile 附带 RPM/RPD 滑动窗口限流与免费额度账本守门；
- **LocalBackend**：把现有 llama.cpp 封装包成异步流（信号量=1，``llama_context`` 非线程安全）；
- **LLMService（链路）**：首个 token 前失败 → 切下一档；已吐字后失败 → 上抛；
  429 / 额度耗尽 / 鉴权失败 → 该档标记 exhausted（冷却 30 分钟）；
  全部不可用 → 抛 :class:`BackendUnavailable`，由 rag_service 回落“抽取式回答”。

生效后端通过 :data:`ACTIVE_BACKEND`（contextvar）暴露给上层写进 SSE ``done`` 事件。
"""
from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from collections import deque
from pathlib import Path
from typing import AsyncIterator, Protocol

from app.core.logging import get_logger
from app.core.settings import ApiProfile, Settings
from app.repositories.usage import UsageLedger

log = get_logger(__name__)

Msg = dict
ACTIVE_BACKEND: contextvars.ContextVar[str] = contextvars.ContextVar("active_backend", default="")

COOLDOWN_SECONDS = 30 * 60


class BackendUnavailable(RuntimeError):
    """链路内所有后端都不可用或均失败。"""


class LLMBackend(Protocol):
    name: str

    def stream(self, messages: list[Msg], *, max_tokens: int,
               temperature: float = 0.2, top_p: float = 0.9) -> AsyncIterator[str]: ...

    async def complete(self, messages: list[Msg], **kw) -> str: ...

    def health(self) -> dict: ...


def classify_error(exc: BaseException) -> str:
    """把 SDK 异常映射为前端可见的错误码。"""
    status = getattr(exc, "status_code", None)
    text = f"{getattr(exc, 'code', '') or ''} {exc}".lower()
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or any(
            k in text for k in ("timeout", "timed out")):
        return "TIMEOUT"
    if any(k in text for k in ("insufficient_quota", "arrearage", "insufficient_balance",
                               "欠费", "额度")):
        return "QUOTA"
    if status == 429 or "rate limit" in text or "429" in text:
        return "RATE_LIMIT"
    if status in (401, 403) or "invalid api key" in text or "authentication" in text:
        return "AUTH"
    return "BACKEND_DOWN"


def _estimate_tokens(text: str) -> int:
    """中文约 1.3 字/token，用于网关未回传 usage 时的账本估算。"""
    return int(len(text or "") / 1.3) + 1


def _apply_egress(messages: list[Msg], mode: str) -> list[Msg]:
    """``question_only`` 模式下不把检索原文发给外部 API（只发问题）。"""
    if mode != "question_only":
        return messages
    out = [dict(m) for m in messages]
    for m in reversed(out):
        if m.get("role") == "user":
            content = m.get("content", "")
            marker = "【问题】"
            if marker in content:
                m["content"] = content[content.rindex(marker):]
            break
    return out


# ---------------------------------------------------------------- 限流与额度
class ProfileGuard:
    """单个 API 档位的额度守门：免费 token 账本 + RPM/RPD 滑动窗口 + 冷却。"""

    def __init__(self, profile: ApiProfile, ledger: UsageLedger, free_tier_stop: bool):
        self.profile = profile
        self.ledger = ledger
        self.free_tier_stop = free_tier_stop
        self._window: deque[float] = deque()
        self._lock = asyncio.Lock()
        self._exhausted_until = 0.0
        self.last_error = ""

    @property
    def ledger_key(self) -> str:
        """账本键：provider:model。切换模型后按新模型单独计量，不被旧模型耗尽记录挡住。"""
        return f"{self.profile.name}:{self.profile.model}"

    @property
    def exhausted(self) -> bool:
        return time.time() < self._exhausted_until

    def quota_left(self) -> int | None:
        if not self.profile.free_tokens:
            return None
        return max(0, self.profile.free_tokens - self.ledger.total_tokens(self.ledger_key))

    async def acquire(self) -> None:
        """限流等待 + 额度守门；不可用时抛 BackendUnavailable（由链路切下一档）。"""
        if self.exhausted:
            raise BackendUnavailable(f"{self.profile.label} 冷却中：{self.last_error}")
        left = self.quota_left()
        if self.free_tier_stop and left is not None and left <= 0:
            raise BackendUnavailable(f"{self.profile.label} 免费额度已用尽")
        if self.profile.rpd and self.ledger.daily(self.ledger_key)["calls"] >= self.profile.rpd:
            raise BackendUnavailable(f"{self.profile.label} 今日调用次数已达上限")
        if self.profile.rpm:
            while True:
                async with self._lock:
                    now = time.time()
                    while self._window and now - self._window[0] > 60:
                        self._window.popleft()
                    if len(self._window) < self.profile.rpm:
                        self._window.append(now)
                        return
                    wait = 60 - (now - self._window[0]) + 0.05
                await asyncio.sleep(max(wait, 0.05))

    def note_success(self, prompt_tokens: int = 0, completion_tokens: int = 0) -> None:
        self.ledger.record(self.ledger_key, prompt_tokens, completion_tokens)

    def note_failure(self, exc: BaseException) -> None:
        code = classify_error(exc)
        self.last_error = f"{code}: {exc}"[:300]
        if code in ("RATE_LIMIT", "QUOTA", "AUTH"):
            self._exhausted_until = time.time() + COOLDOWN_SECONDS

    def health(self) -> dict:
        left = self.quota_left()
        return {
            "name": self.profile.label,
            "kind": "api",
            "model": self.profile.model,
            "rpm": self.profile.rpm,
            "rpd": self.profile.rpd,
            "quota_left": left,
            "free_tokens": self.profile.free_tokens,
            "exhausted": self.exhausted,
            "available": (not self.exhausted) and (left is None or left > 0),
            "last_error": self.last_error,
        }


# ---------------------------------------------------------------- API 后端
class OpenAIBackend:
    """OpenAI 兼容后端（百炼 / OpenRouter / DeepSeek 共用一类实现）。"""

    def __init__(self, profile: ApiProfile, settings: Settings, guard: ProfileGuard):
        self.profile = profile
        self.settings = settings
        self.guard = guard
        self._client = None
        self._sem = asyncio.Semaphore(max(1, settings.api_concurrency))

    @property
    def name(self) -> str:
        return self.profile.label

    def _get_client(self):
        if self._client is None:
            from openai import AsyncOpenAI
            self._client = AsyncOpenAI(
                api_key=self.profile.api_key,
                base_url=self.profile.base_url,
                timeout=self.settings.api_timeout,
                max_retries=self.settings.api_max_retries,
            )
        return self._client

    async def _create(self, **kwargs):
        client = self._get_client()
        extra = None
        host = (self.profile.base_url or "").lower()
        if getattr(self.settings, "api_disable_thinking", True) and (
                "dashscope" in host or "aliyuncs" in host):
            extra = {"enable_thinking": False}
            kwargs.setdefault("extra_body", extra)
        for _ in range(4):
            try:
                return await client.chat.completions.create(**kwargs)
            except Exception as exc:
                low = str(exc).lower()
                changed = False
                # 部分网关不支持 stream_options，去掉后重试
                if "stream_options" in low and "stream_options" in kwargs:
                    kwargs.pop("stream_options", None)
                    changed = True
                # 部分模型（如 kimi-k3 系列）不支持自定义采样参数：去掉 temperature/top_p 重试
                elif (("temperature" in low or "top_p" in low)
                      and ("not support" in low or "unsupported" in low or "invalid" in low)):
                    for k in ("temperature", "top_p"):
                        if k in kwargs:
                            kwargs.pop(k, None)
                            changed = True
                # 不支持 enable_thinking 的模型/网关：去掉后重试
                elif extra is not None and "extra_body" in kwargs and (
                        "enable_thinking" in low or "extra_body" in low
                        or "parameter" in low or "invalid" in low):
                    kwargs.pop("extra_body", None)
                    extra = None
                    changed = True
                if not changed:
                    raise
        raise RuntimeError(f"模型 {self.profile.model} 参数重试次数耗尽")

    async def stream(self, messages: list[Msg], *, max_tokens: int,
                     temperature: float = 0.2, top_p: float = 0.9) -> AsyncIterator[str]:
        msgs = _apply_egress(messages, self.settings.api_egress)
        async with self._sem:
            stream = await self._create(
                model=self.profile.model, messages=msgs, stream=True,
                max_tokens=max_tokens, temperature=temperature, top_p=top_p,
                stream_options={"include_usage": True},
            )
            usage = None
            produced: list[str] = []
            try:
                async for chunk in stream:
                    u = getattr(chunk, "usage", None)
                    if u is not None:
                        usage = u
                    choices = getattr(chunk, "choices", None) or []
                    if not choices:
                        continue
                    delta = getattr(choices[0], "delta", None)
                    piece = getattr(delta, "content", None) if delta else None
                    if piece:
                        produced.append(piece)
                        yield piece
            finally:
                try:
                    await stream.close()
                except Exception:
                    pass
                prompt_tokens = getattr(usage, "prompt_tokens", None) if usage else None
                completion_tokens = getattr(usage, "completion_tokens", None) if usage else None
                if prompt_tokens is None:
                    prompt_tokens = sum(_estimate_tokens(m.get("content", "")) for m in msgs)
                if completion_tokens is None:
                    completion_tokens = _estimate_tokens("".join(produced))
                self.guard.note_success(int(prompt_tokens or 0), int(completion_tokens or 0))

    async def complete(self, messages: list[Msg], *, max_tokens: int = 200,
                       temperature: float = 0.2, top_p: float = 0.9,
                       json_mode: bool = False) -> str:
        msgs = _apply_egress(messages, self.settings.api_egress)
        kwargs: dict = dict(model=self.profile.model, messages=msgs, max_tokens=max_tokens,
                            temperature=temperature, top_p=top_p)
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        async with self._sem:
            resp = await self._create(**kwargs)
        usage = getattr(resp, "usage", None)
        prompt_tokens = getattr(usage, "prompt_tokens", 0) if usage else 0
        completion_tokens = getattr(usage, "completion_tokens", 0) if usage else 0
        self.guard.note_success(int(prompt_tokens or 0), int(completion_tokens or 0))
        return (resp.choices[0].message.content or "").strip()

    def health(self) -> dict:
        return self.guard.health()


# ---------------------------------------------------------------- 本地后端
class LocalBackend:
    """llama.cpp 本地推理（最终兜底）。

    ``llama_context`` 非线程安全，信号量固定为 1；同步生成器通过线程泵
    转成异步流，消费端取消时置位停止位并关闭生成器，立即释放上下文。
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self._llm = None
        self._load_lock = threading.Lock()
        self._sem = asyncio.Semaphore(1)

    @property
    def name(self) -> str:
        stem = Path(self.settings.local_model_path).stem
        return "local:" + "-".join(stem.split("-")[:2]).lower()

    @property
    def available(self) -> bool:
        """模型文件存在且已安装 llama-cpp-python 才可用（云端镜像可不装本地推理）。"""
        if not Path(self.settings.local_model_path).exists():
            return False
        try:
            import importlib.util

            return importlib.util.find_spec("llama_cpp") is not None
        except Exception:  # noqa: BLE001
            return False

    def _get(self):
        with self._load_lock:
            if self._llm is None:
                from src.llm import get_llm
                llm = get_llm()
                llm.load()
                self._llm = llm
        return self._llm

    async def load(self):
        return await asyncio.to_thread(self._get)

    async def stream(self, messages: list[Msg], *, max_tokens: int,
                     temperature: float = 0.2, top_p: float = 0.9) -> AsyncIterator[str]:
        async with self._sem:
            llm = await asyncio.to_thread(self._get)
            gen = llm.generate_messages(messages, stream=True, max_tokens=max_tokens)
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue()
            stop = threading.Event()

            def pump():
                try:
                    for piece in gen:
                        if stop.is_set():
                            break
                        loop.call_soon_threadsafe(queue.put_nowait, ("delta", piece))
                    loop.call_soon_threadsafe(queue.put_nowait, ("end", None))
                except BaseException as exc:  # noqa: BLE001 - 原样抛回消费端
                    loop.call_soon_threadsafe(queue.put_nowait, ("error", exc))
                finally:
                    try:
                        gen.close()
                    except Exception:
                        pass

            threading.Thread(target=pump, name="local-llm", daemon=True).start()
            try:
                while True:
                    kind, payload = await queue.get()
                    if kind == "delta":
                        yield payload
                    elif kind == "end":
                        break
                    else:
                        raise payload
            finally:
                stop.set()

    async def complete(self, messages: list[Msg], *, max_tokens: int = 200, **kw) -> str:
        async with self._sem:
            llm = await asyncio.to_thread(self._get)
            return await asyncio.to_thread(
                llm.generate_messages, messages, False, max_tokens)

    def health(self) -> dict:
        return {
            "name": self.name,
            "kind": "local",
            "model": Path(self.settings.local_model_path).name,
            "available": self.available,
            "loaded": self._llm is not None,
            "last_error": "",
        }


# ---------------------------------------------------------------- 降级链
class LLMService:
    """按 ``api_chain`` 顺序尝试；本地为最终兜底。"""

    def __init__(self, settings: Settings, ledger: UsageLedger | None = None):
        self.settings = settings
        self.ledger = ledger or UsageLedger(settings.db_path)
        self.guards: dict[str, ProfileGuard] = {}
        self.local = LocalBackend(settings)
        self._entries: list[tuple[str, object]] = []
        self._build()

    def _build(self) -> None:
        names = self.settings.chain_names()
        profiles = {p.name: p for p in self.settings.api_profiles()}
        entries: list[tuple[str, object]] = []
        if self.settings.llm_backend != "local":
            for name in names:
                if name == "local" or name not in profiles:
                    continue
                profile = profiles[name]
                guard = ProfileGuard(profile, self.ledger, self.settings.free_tier_stop)
                self.guards[name] = guard
                entries.append(("api", OpenAIBackend(profile, self.settings, guard)))
        # 本地始终作为最终兜底（即使 api_chain 未写 local）
        entries.append(("local", self.local))
        self._entries = entries
        if not profiles and self.settings.llm_backend != "local":
            log.info("未配置任何 API key，生成后端直接使用本地兜底：%s", self.local.name)

    @property
    def primary_name(self) -> str:
        for kind, backend in self._entries:
            if kind == "api" and backend.guard.health()["available"]:
                return backend.name
        return self.local.name

    @property
    def name(self) -> str:
        return self.primary_name

    async def stream(self, messages: list[Msg], *, max_tokens: int,
                     temperature: float = 0.2, top_p: float = 0.9) -> AsyncIterator[str]:
        errors: list[str] = []
        for kind, backend in self._entries:
            if kind == "local" and not backend.available:
                errors.append(f"{backend.name}: 模型文件不存在")
                continue
            if kind == "api":
                try:
                    await backend.guard.acquire()
                except BackendUnavailable as exc:
                    errors.append(str(exc))
                    continue
            ACTIVE_BACKEND.set(backend.name)
            produced = False
            try:
                async for piece in backend.stream(messages, max_tokens=max_tokens,
                                                  temperature=temperature, top_p=top_p):
                    produced = True
                    yield piece
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                code = classify_error(exc)
                log.warning("后端 %s 失败（%s）：%s", backend.name, code, exc)
                if kind == "api":
                    backend.guard.note_failure(exc)
                if produced:
                    raise  # 已经吐字，不能静默切换后端
                errors.append(f"{backend.name}: {code}")
        raise BackendUnavailable("; ".join(errors) or "没有可用的生成后端")

    async def complete(self, messages: list[Msg], *, max_tokens: int = 200) -> str:
        parts = [p async for p in self.stream(messages, max_tokens=max_tokens)]
        return "".join(parts)

    async def warmup(self) -> None:
        """启动预热：本地后端付掉首次推理的冷启动（4 token 即可）。"""
        if not self.local.available:
            return
        try:
            await self.local.load()
            await self.local.complete(
                [{"role": "user", "content": "/no_think\n你好"}], max_tokens=4)
            log.info("本地模型预热完成：%s", self.local.name)
        except Exception as exc:  # noqa: BLE001
            log.warning("本地模型预热失败：%s", exc)

    def health(self) -> dict:
        entries = []
        for kind, backend in self._entries:
            entries.append(backend.health())
        active = next((e["name"] for e in entries if e.get("available")), "")
        return {
            "mode": self.settings.llm_backend,
            "chain": entries,
            "backend": active,
        }
