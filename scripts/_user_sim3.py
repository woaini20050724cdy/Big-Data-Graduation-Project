# -*- coding: utf-8 -*-
"""第三轮用户模拟：20 条口语化问题 + 回归用例「有几个食堂」，重点检测答非所问。

只读 src/，不改任何代码。
"""
import sys, os, io, json, time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from src.rag import get_pipeline  # noqa: E402

REGRESSION = "有几个食堂"

RANDOM_20 = [
    "南邮有多少个学院？",
    "学校有几个校区？",
    "图书馆藏书有多少万册？",
    "学校有游泳馆吗？",
    "宿舍有空调吗？",
    "图书馆几点关门？",
    "奖学金一般有多少钱？",
    "助学金怎么申请？",
    "今年本科招多少人？",
    "招生代码是多少？",
    "校园卡丢了怎么补办？",
    "学校快递点在哪？",
    "食堂几点开门？",
    "南邮是哪年成立的？",
    "校训是什么？",
    "校歌叫什么名字？",
    "研究生复试线多少分？",
    "研究生宿舍几人间？",
    "就业率大概多少？",
    "学校地址在哪？",
]


def main():
    pipe = get_pipeline()
    items = [(REGRESSION, "回归用例")] + [(q, "随机") for q in RANDOM_20]
    rows = []
    for i, (q, tag) in enumerate(items, 1):
        t0 = time.time()
        try:
            res = pipe.answer(q, max_tokens=config.EVAL_MAX_TOKENS)
        except Exception as e:
            rows.append({"id": i, "q": q, "tag": tag, "answer": f"[ERROR] {e}",
                         "sources": [], "intent": None, "insufficient": True,
                         "elapsed": round(time.time() - t0, 2)})
            continue
        elapsed = round(time.time() - t0, 2)
        sources = res.get("sources") or []
        rows.append({
            "id": i, "q": q, "tag": tag,
            "answer": res.get("answer") or "",
            "sources": [{"title": s.get("title", ""), "url": s.get("url", "")} for s in sources],
            "intent": res.get("intent"),
            "insufficient": bool(res.get("insufficient")),
            "elapsed": elapsed,
        })
        print(f"[{i}/{len(items)}] {q} ({elapsed}s) -> {(rows[-1]['answer'] or '')[:50]}")
    out = os.path.join(BASE, "dev", "reports", "user_sim3.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print("written:", out)


if __name__ == "__main__":
    main()
