# -*- coding: utf-8 -*-
"""运行测试集评估与对照实验，输出 JSON 报告与可读摘要。

提速参数：
    python scripts/run_eval.py --fast          # 快速模式：跳过对照实验 + 短输出（约 1/3 时间）
    python scripts/run_eval.py --no-comparison # 只跑主评估
    python scripts/run_eval.py --limit 5       # 只跑前 5 题
"""
import sys
import os
import json
import time
import argparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from src.retriever import Retriever
from src.embedding import get_embedder
from src.llm import get_llm
from src.rag import RAGPipeline
from src.evaluate import load_testset, evaluate, run_comparison


def main():
    ap = argparse.ArgumentParser(description="测试集评估")
    ap.add_argument("--testset", default=os.path.join(config.BASE_DIR, "tests", "testset.json"))
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全部）")
    ap.add_argument("--no-comparison", action="store_true", help="只跑主评估，跳过对照实验")
    ap.add_argument("--fast", action="store_true", help="快速模式：跳过对照 + max_tokens=64")
    ap.add_argument("--excel", nargs="?", const=os.path.join(config.REPORT_DIR, "evaluation.xlsx"),
                    default=None, help="导出 Excel（可选路径）")
    args = ap.parse_args()

    testset = load_testset(args.testset)
    if args.limit and args.limit > 0:
        testset = testset[:args.limit]
    print(f"测试集共 {len(testset)} 题"
          f"{'（快速模式）' if args.fast else ''}")

    print("加载索引...")
    emb = get_embedder()
    ret = Retriever()
    if not ret.load(embedder=emb):
        print("未找到索引，请先运行 scripts/build_index.py")
        sys.exit(1)
    print(f"索引 chunk 数：{ret.size}")

    print("加载 Qwen3-0.6B...")
    llm = get_llm()
    llm.load()
    print("模型加载完成")

    pipe = RAGPipeline(ret, llm)
    mt = 64 if args.fast else config.EVAL_MAX_TOKENS

    # 1) 主评估（混合 RAG）
    print("\n=== 主评估（混合 RAG）===")
    t0 = time.time()
    ev = evaluate(pipe, testset, max_tokens=mt)
    print(f"耗时 {time.time()-t0:.1f}s")
    print(json.dumps(ev["summary"], ensure_ascii=False, indent=2))
    os.makedirs(config.REPORT_DIR, exist_ok=True)
    with open(os.path.join(config.REPORT_DIR, "evaluation.json"), "w", encoding="utf-8") as f:
        json.dump(ev, f, ensure_ascii=False, indent=2)

    # 2) 对照实验（可跳过）
    cmp = None
    if args.no_comparison or args.fast:
        print("\n[跳过] 对照实验（--fast / --no-comparison）")
    else:
        print("\n=== 对照实验（无检索 / BM25 / 稠密 / 混合）===")
        t0 = time.time()
        cmp = run_comparison(ret, llm, testset, max_tokens=mt)
        print(f"耗时 {time.time()-t0:.1f}s")
        print(json.dumps(cmp["summary"], ensure_ascii=False, indent=2))

    # 3) 可选：导出 Excel，便于报告表格引用
    if args.excel:
        from src.evaluate import export_excel
        xlsx = export_excel(
            ev, args.excel, comparison=cmp,
            meta={
                "生成时间": time.strftime("%Y-%m-%d %H:%M:%S"),
                "测试集": os.path.basename(args.testset) + f"（{len(testset)} 题）",
                "样本数": len(ev.get("rows", [])),
                "索引": f"{ret.size} chunk",
            },
        )
        print(f"Excel 已导出：{xlsx}")

    print(f"\n报告已写入 {config.REPORT_DIR}")


if __name__ == "__main__":
    main()
