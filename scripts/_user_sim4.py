# -*- coding: utf-8 -*-
"""第四轮：速度 + 质量测试（10 条随机口语化问题，默认参数，真实计时）。

只读 src/，不改任何代码。
"""
import sys, os, io, json, time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from src.rag import get_pipeline  # noqa: E402

QUESTIONS = [
    "南邮有几个食堂？",
    "学校有哪些奖学金？",
    "宿舍是几人间？",
    "2026年江苏物理类录取最低分是多少？",
    "南邮的校训是什么？",
    "校歌叫啥？",
    "图书馆开放时间？",
    "学校有健身房吗？",
    "研究生复试线多少分？",
    "招生办电话多少？",
]


def main():
    pipe = get_pipeline()
    rows = []
    for i, q in enumerate(QUESTIONS, 1):
        t0 = time.time()
        err = ""
        try:
            res = pipe.answer(q)
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            res = {}
        elapsed = round(time.time() - t0, 2)
        answer = res.get("answer") or ""
        sources = res.get("sources") or []
        rows.append({
            "id": i, "q": q,
            "answer": answer,
            "answer_len": len(answer),
            "sources": [{"title": s.get("title", ""), "url": s.get("url", "")} for s in sources],
            "source_count": len(sources),
            "intent": res.get("intent"),
            "insufficient": bool(res.get("insufficient")),
            "elapsed": elapsed,
            "error": err,
        })
        print(f"[{i}/10] {elapsed:6.2f}s len={len(answer):3d} {q} -> {answer[:40]}")
    out = os.path.join(BASE, "dev", "reports", "user_sim4.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print("written:", out)


if __name__ == "__main__":
    main()
