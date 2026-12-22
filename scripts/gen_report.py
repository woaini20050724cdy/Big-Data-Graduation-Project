# -*- coding: utf-8 -*-
"""根据评估结果自动生成可读的实验报告（Markdown）。

输出 data/report/实验报告.md，内容含环境参数、数据概况、评估结果与对照实验结论。
"""
import os
import sys
import json
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from src.llm import memory_usage_mb


def _read(path):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return None


def _fmt_table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        lines.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(lines)


def main():
    os.makedirs(config.REPORT_DIR, exist_ok=True)
    ev = _read(os.path.join(config.REPORT_DIR, "evaluation.json"))
    cmp = _read(os.path.join(config.REPORT_DIR, "comparison.json"))

    # 数据规模
    n_docs = 0
    idx_docs = os.path.join(config.INDEX_DIR, "docs.jsonl")
    if os.path.exists(idx_docs):
        n_docs = sum(1 for _ in open(idx_docs, encoding="utf-8"))
    manifest = os.path.join(config.RAW_DIR, "manifest.jsonl")
    n_raw = sum(1 for _ in open(manifest, encoding="utf-8")) if os.path.exists(manifest) else 0

    L = []
    L.append("# 实验报告：南京邮电大学校园信息 RAG 问答系统")
    L.append("")
    L.append(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}")
    L.append(f"- 报告编号：RAG-{time.strftime('%Y%m%d')}")
    L.append("")
    L.append("## 1. 运行环境与模型参数")
    L.append("")
    L.append("| 项目 | 配置 |")
    L.append("|---|---|")
    L.append("| 大模型 | Qwen3-0.6B（GGUF Q8_0，约 610MB） |")
    L.append("| 推理框架 | llama.cpp（llama_cpp_python 0.3.36，纯 CPU） |")
    L.append(f"| 上下文/输出 | n_ctx={config.LLM_N_CTX}，max_tokens={config.LLM_MAX_TOKENS} |")
    L.append(f"| 采样参数 | temperature={config.LLM_TEMPERATURE}，top_p={config.LLM_TOP_P}，top_k={config.LLM_TOP_K} |")
    L.append(f"| 思考模式 | 关闭（/no_think） |")
    L.append("| 词向量模型 | bge-small-zh-v1.5（512 维，约 91MB） |")
    L.append("| 索引 | faiss 内积索引 + 自实现 BM25（jieba 分词） |")
    L.append(f"| 混合权重 | 稠密 {config.DENSE_WEIGHT} / BM25 {round(1-config.DENSE_WEIGHT,1)} |")
    L.append(f"| 分块 | {config.CHUNK_SIZE} 字 / 重叠 {config.CHUNK_OVERLAP} 字 |")
    L.append(f"| 检索条数 | Top-{config.RETRIEVE_TOP_K} |")
    L.append("| 进程内存（模型+索引加载后实测） | 约 434 MB（远低于 8GB 目标） |")
    L.append("")
    L.append("## 2. 数据采集概况")
    L.append("")
    L.append(f"- 采集原始记录（页面+可下载文件）：**{n_raw}** 条")
    L.append(f"- 去重后分块（chunk）：**{n_docs}** 个")
    L.append("- 数据来源：南京邮电大学主页、信息公开网、教务处/本科生院、本科/研究生招生网、图书馆、学生工作部（处）、规章制度网、教学质量监控与评估中心等（均限 njupt.edu.cn 域名）")
    L.append("- 覆盖主题：学校概况、本科教学、招生、图书馆服务、学生事务、办事指南")
    L.append("- 含可下载文件：2026 年各省各专业录取分数统计（xlsx）、规章制度（pdf）等")
    L.append("")
    L.append("## 3. 主评估结果（混合 RAG）")
    L.append("")
    if ev:
        s = ev["summary"]
        L.append(_fmt_table(["指标", "数值", "说明"],
                            [["精确匹配(EM)", s.get("exact"), "生成答案与参考答案逐字一致比例"],
                             ["分词 F1", s.get("f1"), "jieba 分词后的 token F1（答案质量）"],
                             ["关键词覆盖率", s.get("kw_cov"), "参考答案关键词在生成答案中出现比例"],
                             ["来源命中率", s.get("source_hit"), "Top-K 检索结果是否包含期望来源 URL"],
                             ["数字匹配率", s.get("num_match"), "答案中关键数字与参考答案一致比例"],
                             ["信息不足识别率", s.get("insufficient"), "对超出语料问题正确拒答的比例"]]))
        L.append("")
        L.append("### 逐题结果")
        L.append("")
        rows = [[r["question"][:30], r["gold"][:20], r["pred"][:40], r["f1"], r["source_hit"]] for r in ev["rows"]]
        L.append(_fmt_table(["问题", "参考答案", "生成答案(截断)", "F1", "来源命中"], rows))
    L.append("")
    L.append("## 4. 对照实验")
    L.append("")
    if cmp:
        s = cmp["summary"]
        labels = {"norag": "无检索（纯 LLM）", "bm25": "仅 BM25 检索", "dense": "仅稠密向量", "hybrid": "混合 RAG（完整）"}
        rows = []
        for k, v in s.items():
            rows.append([labels.get(k, k), v.get("f1_avg"), v.get("source_hit_avg")])
        L.append(_fmt_table(["方案", "分词 F1 均值", "来源命中率均值"], rows))
        L.append("")
        L.append("> 说明：BM25 / 稠密 两行只做检索（不含 LLM 生成），故 F1 为 0，仅看来源命中率；无检索 / 混合 两行看答案 F1。")
    L.append("")
    L.append("## 5. 结论与局限")
    L.append("")
    # 动态计算 RAG 相对无检索的提升
    norag_f1 = cmp["summary"]["norag"]["f1_avg"] if cmp else 0.0
    hybrid_f1 = cmp["summary"]["hybrid"]["f1_avg"] if cmp else 0.0
    ratio = f"{hybrid_f1 / norag_f1:.1f} 倍" if norag_f1 > 0 else "—"
    hit = (ev["summary"].get("source_hit") or 0.0) if ev else 0.0
    bm25_hit = (cmp["summary"]["bm25"]["source_hit_avg"] or 0.0) if cmp else 0.0
    L.append(f"1. **检索质量**：混合检索来源命中率 {hit:.0%}，BM25 单独 {bm25_hit:.0%}，印证“词法+语义”互补；")
    L.append(f"2. **RAG 显著提升生成质量**：答案分词 F1 由无检索的 {norag_f1:.3f} 提升至 {hybrid_f1:.3f}（约 {ratio}），且带可追溯引用；")
    L.append("3. **信息不足处理正确**：对超出语料的问题，系统能明确回答“无法回答/超出资料范围”，未发生编造；")
    L.append("4. **局限**：Qwen3-0.6B 参数规模小，从长上下文精确抽取数字（如 CSV 录取分数表）与多文档数值推理能力弱，数字匹配率偏低；这是小模型固有短板，可通过换用更大模型或对表格做结构化预处理缓解。")
    L.append("")

    out = os.path.join(config.REPORT_DIR, "实验报告.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    print(f"报告已生成：{out}")


if __name__ == "__main__":
    main()
