# -*- coding: utf-8 -*-
"""D5 数据审计：把“语料够不够用”变成可重复的门槛。

输出：
- dev/reports/corpus_audit_YYYYMMDD.md / .json：主题×覆盖矩阵、文档类型分布、空正文页面、
  公示名单噪声占比、政策文档规模；
- data/structured/college_stats.json：从各学院简介抽取在校生/本科生/研究生规模（缺的列出 missing）。

用法::

    python scripts/audit_corpus.py
    python scripts/audit_corpus.py --json   # 只输出 JSON 摘要（供 /health 或 CI 使用）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import config  # noqa: E402

DOCS_PATH = os.path.join(config.PROCESSED_DIR, "docs.jsonl")
MANIFEST_PATH = os.path.join(config.RAW_DIR, "manifest.jsonl")

# 主题覆盖矩阵：(主题, 命中正则, 期望来源说明)
TOPICS = [
    ("转专业", r"转专业", "《本科生转专业管理办法（2025修订）》+ 学籍管理办法"),
    ("学籍/考试/选课", r"(学籍管理|考试管理|选课|缓考|重修)", "教务处规章制度栏目"),
    ("奖学金（本科）", r"(国家奖学金|励志奖学金|优秀学生评选|奖学金.*评选)", "学生手册/学生处奖助制度"),
    ("助学金/困难认定", r"(助学金|困难认定|困难补助|勤工助学|绿色通道|助学贷款)", "学生处资助制度"),
    ("综合素质测评", r"(综合素质测评|德育考评|智育测评)", "学生处奖助管理栏目"),
    ("学生手册", r"学生手册", "《南京邮电大学学生手册（2026版）》"),
    ("研究生奖助", r"(研究生国家奖学金|研究生国家助学金|学业奖学金|研究生.*资助)", "研究生院规章制度"),
    ("各学院人数", r"(学院简介|在校生.*人)", "各学院简介/质量报告"),
    ("就业质量", r"(就业质量|毕业生就业|毕业去向)", "就业质量年度报告"),
    ("招生录取", r"(录取分数|招生章程|招生计划)", "招生网/省考试院"),
    ("学费住宿费", r"(学费|住宿费|收费标准)", "招生章程"),
    ("推免/保研", r"(推免|推荐免试|免试攻读|保研)", "教务处推免办法 + 研究生院接收办法/拟录取统计"),
]


def _load_jsonl(path):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    return rows


def _empty_pages(manifest):
    empty, total = 0, 0
    for m in manifest:
        if str(m.get("type", "html")).lower() != "html":
            continue
        total += 1
        p = os.path.join(config.RAW_DIR, (m.get("file") or "").replace("\\", "/"))
        if not os.path.exists(p):
            empty += 1
            continue
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                t = f.read()
            if len(t.strip()) < 80:
                empty += 1
        except OSError:
            empty += 1
    return total, empty


def extract_college_stats(docs):
    """从学院简介/学院主页抽取在校生规模（正文去换行后按句匹配，数字必须带“人”）。

    归属规则：标题本身就是学院名（以“学院”结尾）→ 直接归属；标题为“学院简介/学院概况”
    的页面 → 按同域主页（标题以学院结尾）归属到对应学院。
    """
    from urllib.parse import urlparse
    host_college = {}
    for d in docs:
        title = (d.get("title") or "").strip()
        if re.match(r"^[\u4e00-\u9fff·]{2,20}学院$", title) and not re.search(
                r"招生|简介|概况|介绍|关于|新闻|公告|通知|会议|活动|培训|工作|继续教育|独立学院", title):
            host = (urlparse(d.get("url") or "").hostname or "").lower()
            if host and host not in host_college:
                host_college[host] = title
    colleges = {}

    def _target(d):
        title = (d.get("title") or "").strip()
        if re.match(r"^[\u4e00-\u9fff·]{2,20}学院$", title) and not re.search(
                r"招生|简介|概况|介绍|关于|新闻|公告|通知|会议|活动|培训|工作", title):
            return title
        if re.search(r"(学院简介|学院概况|学院介绍|学院首页)", title):
            host = (urlparse(d.get("url") or "").hostname or "").lower()
            return host_college.get(host)
        return None

    for d in docs:
        name = _target(d)
        if not name:
            continue
        text = re.sub(r"\s+", "", d.get("text") or "")
        if len(text) < 200:
            continue
        rec = colleges.setdefault(name, {"college": name, "undergraduates": None,
                                         "graduates": None, "total_students": None,
                                         "source_url": d.get("url") or "",
                                         "snippet": ""})
        if not rec.get("source_url"):
            rec["source_url"] = d.get("url") or ""
        m = re.search(r"(?:目前)?(?:有)?在校(?:学)?生(?:总数)?[约达]?(\d[\d,]*)\s*(?:余)?人", text)
        if m and not rec["total_students"]:
            rec["total_students"] = int(m.group(1).replace(",", ""))
            rec["snippet"] = text[max(0, m.start() - 30):m.start() + 80]
        m = re.search(r"本科生[约达]?(\d[\d,]*)\s*(?:余)?人", text)
        if m and not rec["undergraduates"]:
            rec["undergraduates"] = int(m.group(1).replace(",", ""))
        m = re.search(r"(?:硕士|博士)?研究生[约达]?(\d[\d,]*)\s*(?:余)?人", text)
        if m and not rec["graduates"]:
            rec["graduates"] = int(m.group(1).replace(",", ""))
    filled = [c for c in colleges.values() if c["total_students"] or c["undergraduates"]]
    missing = [c["college"] for c in colleges.values()
               if not (c["total_students"] or c["undergraduates"])]
    out = {"updated_at": time.strftime("%Y-%m-%d"), "colleges": sorted(
        filled, key=lambda x: x["college"]), "missing": sorted(missing),
        "covered": len(filled), "total_pages": len(colleges)}
    return out


def audit(write_college=True):
    docs = _load_jsonl(DOCS_PATH)
    manifest = _load_jsonl(MANIFEST_PATH)
    types = Counter(d.get("doc_type") or "unknown" for d in docs)
    policy_docs = {}
    for d in docs:
        if d.get("doc_type") == "policy":
            policy_docs.setdefault(d.get("title") or d.get("url"), []).append(d)
    policy_lens = [len(d.get("text") or "") for d in docs if d.get("doc_type") == "policy"]
    total_pages, empty_pages = _empty_pages(manifest)
    file_types = Counter(str(m.get("type", "")).lower() for m in manifest
                         if str(m.get("type", "html")).lower() != "html")

    # 主题覆盖
    matrix = []
    for name, pat, expect in TOPICS:
        rx = re.compile(pat)
        hits = [d for d in docs if rx.search(d.get("text") or "") or rx.search(d.get("title") or "")]
        policy_hits = [d for d in hits if d.get("doc_type") == "policy"]
        if len(hits) >= 5 and (policy_hits or name in ("招生录取", "学费住宿费", "各学院人数")):
            status = "OK"
        elif hits:
            status = "PARTIAL"
        else:
            status = "MISSING"
        matrix.append({"topic": name, "status": status, "chunks": len(hits),
                       "policy_chunks": len(policy_hits), "expected": expect})

    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "chunks": len(docs),
        "doc_types": dict(types),
        "policy_documents": len(policy_docs),
        "policy_chunks": types.get("policy", 0),
        "policy_avg_chars": round(sum(policy_lens) / max(1, len(policy_lens)), 1),
        "notice_list_chunks": types.get("notice_list", 0),
        "notice_list_ratio": round(types.get("notice_list", 0) / max(1, len(docs)), 3),
        "list_page_chunks": types.get("list_page", 0),
        "pages": total_pages,
        "empty_pages": empty_pages,
        "empty_page_ratio": round(empty_pages / max(1, total_pages), 3),
        "attachments": dict(file_types),
        "coverage_matrix": matrix,
        "policy_titles": sorted(policy_docs.keys()),
    }

    if write_college:
        cs = extract_college_stats(docs)
        path = os.path.join(config.STRUCTURED_DIR, "college_stats.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cs, f, ensure_ascii=False, indent=2)
        report["college_stats"] = {"covered": cs["covered"], "total_pages": cs["total_pages"],
                                   "missing": len(cs["missing"])}

    os.makedirs(config.REPORT_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d")
    with open(os.path.join(config.REPORT_DIR, f"corpus_audit_{stamp}.json"), "w",
              encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    md = [f"# 语料审计报告（{report['generated_at']}）", "",
          f"- chunk 总数：**{report['chunks']}**；政策正文 chunk：**{report['policy_chunks']}**"
          f"（{report['policy_documents']} 份制度，平均 {report['policy_avg_chars']} 字）",
          f"- 公示名单噪声：{report['notice_list_chunks']} 块（{report['notice_list_ratio']:.1%}）；"
          f"栏目列表页：{report['list_page_chunks']} 块",
          f"- 页面：{report['pages']}（空正文 {report['empty_pages']}，{report['empty_page_ratio']:.1%}）",
          f"- 附件：{report['attachments']}",
          f"- 学院人数抽取：覆盖 {report.get('college_stats', {}).get('covered', '-')}"
          f"/{report.get('college_stats', {}).get('total_pages', '-')} 个学院", "",
          "## 主题覆盖矩阵", "", "| 主题 | 状态 | chunk | 政策块 | 应有来源 |", "| --- | --- | --- | --- | --- |"]
    for r in matrix:
        md.append(f"| {r['topic']} | {r['status']} | {r['chunks']} | {r['policy_chunks']} | {r['expected']} |")
    md += ["", "## 已入库制度文档（policy）", ""]
    for t in report["policy_titles"][:60]:
        md.append(f"- {t}")
    with open(os.path.join(config.REPORT_DIR, f"corpus_audit_{stamp}.md"), "w",
              encoding="utf-8") as f:
        f.write("\n".join(md))
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    r = audit()
    if args.json:
        print(json.dumps({k: r[k] for k in ("chunks", "doc_types", "policy_documents",
                                            "policy_chunks", "empty_pages", "empty_page_ratio",
                                            "notice_list_ratio")}, ensure_ascii=False))
        return
    print(f"[audit] chunks={r['chunks']} policy={r['policy_chunks']} "
          f"empty_pages={r['empty_pages']}/{r['pages']} notice_ratio={r['notice_list_ratio']}")
    for row in r["coverage_matrix"]:
        print(f"  {row['status']:7s} {row['topic']}  chunks={row['chunks']} policy={row['policy_chunks']}")
    print(f"[audit] 报告 -> {config.REPORT_DIR}/corpus_audit_{time.strftime('%Y%m%d')}.md")


if __name__ == "__main__":
    main()
