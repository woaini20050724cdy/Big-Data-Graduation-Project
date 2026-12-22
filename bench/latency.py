# -*- coding: utf-8 -*-
"""延迟门禁：压 ``/api/chat`` 与 ``/api/chat/stream``，校验方案 §13 的性能门槛。

门禁标准：
- 单问（并发 1）P50 ≤ 3s、P95 ≤ 6s
- SSE 首 token ≤ 1.5s
- 10 并发 P95 ≤ 10s，且错误率为 0

用法：
    python bench/latency.py                          # 默认 1/4/10 并发，各 12 题
    python bench/latency.py --concurrency 1,5 --total 20
    python bench/latency.py --url http://127.0.0.1:8000 --json dev/reports/bench.json

若服务端配置了 ``NJUPT_API_TOKEN``，用 ``--token`` 或环境变量 ``NJUPT_API_TOKEN`` 传入。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

QUESTIONS = [
    "南京邮电大学的校训是什么？",
    "南邮精神是什么？",
    "南京邮电大学有几个校区？",
    "南邮的图书馆开放时间？",
    "南京邮电大学研究生奖学金政策？",
    "南邮的转专业条件是什么？",
    "南京邮电大学有哪些国家级一流本科专业？",
    "南邮的招生咨询电话是多少？",
    "南京邮电大学的学费标准？",
    "南邮有哪些学院？",
    "南京邮电大学的历史沿革？",
    "南邮的地址在哪里？",
]


def percentile(values: list[float], q: float) -> float:
    """线性插值分位数（q 取 0~1）。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * q
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


async def _ask(client: httpx.AsyncClient, question: str, token: str) -> float:
    started = time.perf_counter()
    resp = await client.post("/api/chat", json={"question": question}, headers=_headers(token))
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:120]}")
    payload = resp.json()
    if not payload.get("answer"):
        raise RuntimeError("空答案")
    return time.perf_counter() - started


async def _ask_stream(client: httpx.AsyncClient, question: str, token: str) -> float:
    """返回首 token 时延（秒）。"""
    started = time.perf_counter()
    async with client.stream("POST", "/api/chat/stream",
                             json={"question": question}, headers=_headers(token)) as resp:
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")
        async for line in resp.aiter_lines():
            if line.startswith("event:") and line.split(":", 1)[1].strip() == "delta":
                return time.perf_counter() - started
    raise RuntimeError("未收到 delta 事件")


def _headers(token: str) -> dict[str, str]:
    return {"X-API-Token": token} if token else {}


async def _one_level(base: str, concurrency: int, total: int, token: str, timeout: float,
                     stream: bool, bust: bool = False, tag: str = "") -> dict:
    latencies: list[float] = []
    errors: list[str] = []
    tasks: list[asyncio.Task] = []
    sem = asyncio.Semaphore(concurrency)

    async with httpx.AsyncClient(base_url=base, timeout=timeout) as client:
        async def worker(idx: int) -> None:
            async with sem:
                question = QUESTIONS[idx % len(QUESTIONS)]
                if bust:
                    # 答案缓存按问题原文命中；压测要测“真实生成”，故给问题加一个独特后缀
                    question = f"{question}（压测 {idx}）"
                try:
                    cost = (await _ask_stream(client, question, token) if stream
                            else await _ask(client, question, token))
                    latencies.append(cost)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{type(exc).__name__}: {exc}"[:160])

        started = time.perf_counter()
        for i in range(total):
            tasks.append(asyncio.create_task(worker(i)))
        await asyncio.gather(*tasks)
        wall = time.perf_counter() - started

    mean = statistics.fmean(latencies) if latencies else 0.0
    return {
        "concurrency": concurrency,
        "tier": "stream_first_token" if stream else "chat_total",
        "total": total,
        "ok": len(latencies),
        "errors": len(errors),
        "mean_s": round(mean, 3),
        "p50_s": round(percentile(latencies, 0.5), 3),
        "p95_s": round(percentile(latencies, 0.95), 3),
        "max_s": round(max(latencies), 3) if latencies else 0.0,
        "wall_s": round(wall, 2),
        "qps": round(len(latencies) / wall, 2) if wall > 0 else 0.0,
        "error_samples": errors[:3],
    }


def _verdict(row: dict) -> tuple[bool, list[str]]:
    notes: list[str] = []
    ok = True
    if row["errors"]:
        ok = False
        notes.append(f"错误 {row['errors']} 个")
    if row["tier"] == "stream_first_token":
        if row["p95_s"] > 1.5:
            ok = False
            notes.append(f"首 token P95 {row['p95_s']}s > 1.5s")
    else:
        if row["concurrency"] == 1:
            if row["p50_s"] > 3.0:
                ok = False
                notes.append(f"P50 {row['p50_s']}s > 3s")
            if row["p95_s"] > 6.0:
                ok = False
                notes.append(f"P95 {row['p95_s']}s > 6s")
        elif row["concurrency"] >= 10 and row["p95_s"] > 10.0:
            ok = False
            notes.append(f"10 并发 P95 {row['p95_s']}s > 10s")
    return ok, notes


async def main() -> int:
    parser = argparse.ArgumentParser(description="RAG 服务延迟门禁")
    parser.add_argument("--url", default=os.environ.get("NJUPT_BENCH_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--concurrency", default="1,4,10", help="并发档位，逗号分隔")
    parser.add_argument("--total", type=int, default=12, help="每档请求总数")
    parser.add_argument("--token", default=os.environ.get("NJUPT_API_TOKEN", ""))
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--skip-stream", action="store_true", help="跳过首 token 档")
    parser.add_argument("--bust", action="store_true",
                        help="给问题加唯一后缀，绕开答案缓存，测真实生成延迟")
    parser.add_argument("--json", default="", help="结果写入 JSON 文件")
    args = parser.parse_args()

    base = args.url.rstrip("/")
    levels = [int(x) for x in args.concurrency.split(",") if x.strip()]
    stream_tier = not args.skip_stream
    rows: list[dict] = []
    all_ok = True

    print(f"[bench] {base}  档位={levels}  每档 {args.total} 题")
    if stream_tier:
        async with httpx.AsyncClient(base_url=base, timeout=args.timeout) as client:
            try:
                await client.get("/api/health")
            except Exception as exc:  # noqa: BLE001
                print(f"[bench] 服务不可达：{exc}")
                return 2
        rows.append(await _one_level(base, 1, min(args.total, 6), args.token,
                                     args.timeout, stream=True, bust=args.bust, tag="s"))
    for level in levels:
        rows.append(await _one_level(base, level, args.total, args.token,
                                     args.timeout, stream=False, bust=args.bust,
                                     tag=f"c{level}-"))

    header = f"{'档位':<10}{'并发':>4}{'成功':>6}{'错误':>6}{'均值':>8}{'P50':>8}{'P95':>8}{'最大':>8}"
    print(header)
    for row in rows:
        print(f"{row['tier']:<10}{row['concurrency']:>4}{row['ok']:>6}{row['errors']:>6}"
              f"{row['mean_s']:>8.2f}{row['p50_s']:>8.2f}{row['p95_s']:>8.2f}{row['max_s']:>8.2f}")
        ok, notes = _verdict(row)
        all_ok = all_ok and ok
        print(f"  -> {'PASS' if ok else 'FAIL'} {'; '.join(notes)}")

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"url": base, "rows": rows, "pass": all_ok},
                                  ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[bench] 结果已写入 {out}")
    print("[bench] 总判定：", "PASS" if all_ok else "FAIL")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
