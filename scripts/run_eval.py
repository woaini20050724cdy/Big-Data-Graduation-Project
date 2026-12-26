# -*- coding: utf-8 -*-
"""运行测试集评估，输出 JSON 报告与可读摘要（与 Web 评估页同一套指标口径）。

P2-4：不再自建 Retriever / 本地 LLM；统一通过 ``app.services.rag_service.RAGService``
（``RAGPipeline`` 门面委托的同一服务）作答，保证 CLI 自测与 Web 同题结果一致。

指标：OK 率（OK/GAP/WRONG 三分判定）、要点完整率、数字匹配、来源命中、数值幻觉率；
护栏：Context Recall / Context Precision、引用编号一致性、TTFT P50/P95。

用法：
    python scripts/run_eval.py                 # 全量评估（tests/testset.json，50 题）
    python scripts/run_eval.py --limit 5       # 只跑前 5 题
    python scripts/run_eval.py --excel out.xlsx  # 另存 Excel
"""
import argparse
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from app.api.deps import get_rag_service
from src.evaluate import evaluate, load_testset
from src.rag import RAGPipeline


def main():
    ap = argparse.ArgumentParser(description="测试集评估")
    ap.add_argument("--testset", default=os.path.join(config.BASE_DIR, "tests", "testset.json"))
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全部）")
    ap.add_argument("--excel", nargs="?", const=os.path.join(config.REPORT_DIR, "evaluation.xlsx"),
                    default=None, help="导出 Excel（可选路径）")
    args = ap.parse_args()

    testset = load_testset(args.testset)
    if args.limit and args.limit > 0:
        testset = testset[:args.limit]
    print(f"测试集共 {len(testset)} 题")

    svc = get_rag_service()
    print("加载索引...")
    try:
        asyncio.run(svc.retrieval.ensure_loaded())
    except Exception as exc:  # noqa: BLE001
        print(f"未找到可用索引（请先运行 scripts/build_index.py）：{exc}")
        sys.exit(1)
    print(f"索引 chunk 数：{svc.retrieval.index_size}；生成后端：{svc.backend.primary_name}")

    pipe = RAGPipeline()   # 门面：answer() 直接委托 RAGService（与 Web 一致）

    print("\n=== 主评估（统一 RAG pipeline）===")
    t0 = time.time()
    ev = evaluate(pipe, testset)
    print(f"耗时 {time.time() - t0:.1f}s")
    print(json.dumps(ev["summary"], ensure_ascii=False, indent=2))
    os.makedirs(config.REPORT_DIR, exist_ok=True)
    with open(os.path.join(config.REPORT_DIR, "evaluation.json"), "w", encoding="utf-8") as f:
        json.dump(ev, f, ensure_ascii=False, indent=2)

    if args.excel:
        from src.evaluate import export_excel
        xlsx = export_excel(
            ev, args.excel,
            meta={
                "生成时间": time.strftime("%Y-%m-%d %H:%M:%S"),
                "测试集": os.path.basename(args.testset) + f"（{len(testset)} 题）",
                "样本数": len(ev.get("rows", [])),
                "索引": f"{svc.retrieval.index_size} chunk",
                "模型": svc.backend.primary_name,
            },
        )
        print(f"Excel 已导出：{xlsx}")

    print(f"\n报告已写入 {config.REPORT_DIR}")


if __name__ == "__main__":
    main()
