# -*- coding: utf-8 -*-
"""随机构造 10 个问题并跑 RAG 管线（只读，不改 src/）。"""
import sys, os, io, json

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from src.rag import get_pipeline  # noqa: E402

QUESTIONS = [
    "南邮的校歌叫什么名字？",
    "图书馆藏书有多少万册？",
    "学校有几个国家级实验教学示范中心？",
    "南邮的校徽有什么含义？",
    "大一新生什么时候报到？",
    "奖学金一般什么时候评审？",
    "南邮有游泳馆吗？",
    "学校快递点在哪？",
    "研究生宿舍是几人间？",
    "南邮的招生代码是多少？",
]


def main():
    pipe = get_pipeline()
    rows = []
    for i, q in enumerate(QUESTIONS, 1):
        try:
            res = pipe.answer(q)
        except Exception as e:
            rows.append({"id": i, "q": q, "answer": f"[ERROR] {e}", "sources": [], "intent": None})
            continue
        rows.append({
            "id": i, "q": q,
            "answer": res.get("answer") or "",
            "sources": [s.get("title", "") for s in (res.get("sources") or [])],
            "intent": res.get("intent"),
            "insufficient": bool(res.get("insufficient")),
        })
        print(f"[{i}/10] {q} -> {rows[-1]['answer'][:60]}")
    out = os.path.join(BASE, "data", "report", "rand10.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print("written:", out)


if __name__ == "__main__":
    main()
