# -*- coding: utf-8 -*-
"""关键词覆盖度审计（110 关键词口径，政策页/新闻页分组）。

口径：
- 语料：data/processed/docs.jsonl（= data/index/docs.jsonl，均来自最新 manifest）；
- 关键词：用户给定 110 个，按 9 个主题固定分组（见 GROUPS）；
- 命中：chunk 正文子串匹配（英文关键词忽略大小写）；
- 来源分类：policy（政策/指南类站点）、news（新闻/动态文章页）、other；
- 示例：优先取政策页 chunk 中关键词上下文（±45 字），避免只有页脚/导航的片段；
- 评级：0 命中 ❌ 缺失；1-2 命中 ⚠️ 偏少；≥3 命中 ✅ 覆盖。

输出：data/report/coverage.md（人读）、data/report/coverage.json（机读，供 crawl_coverage.py 复用）。
"""
import os
import re
import sys
import json
import time
from collections import Counter, OrderedDict
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "vendor"))

DOCS = os.path.join(BASE, "data", "index", "docs.jsonl")
DOCS_ALT = os.path.join(BASE, "data", "processed", "docs.jsonl")
OUT_MD = os.path.join(BASE, "dev", "reports", "coverage.md")
OUT_JSON = os.path.join(BASE, "dev", "reports", "coverage.json")

# 用户给定的 110 个关键词（固定分组，勿随意增删）
GROUPS = OrderedDict([
    ("部门/服务", ["图书馆", "教务", "学工", "就业", "宿舍", "食堂", "校历", "校车", "校园卡",
                "网络", "体育", "社团", "党建", "校医院", "保卫处", "档案馆", "基金会",
                "国际交流", "交换生", "校友", "捐赠", "校史馆", "校友会"]),
    ("招生", ["招生", "招生简章", "专业介绍", "学院设置", "招生计划", "录取", "分数线",
            "推免", "保研", "考研", "调剂", "复试", "夏令营", "暑期学校", "港澳台", "留学生", "交换项目"]),
    ("学校概况", ["历史", "校训", "校区", "师资", "学科", "双一流", "学科评估", "排名",
              "校长", "书记", "领导", "联系方式", "邮箱", "地址", "邮编", "交通", "校园地图",
              "作息", "澡堂", "快递", "VPN"]),
    ("规章/指南", ["办事指南", "规章制度", "信息公开"]),
    ("奖助", ["奖学金", "助学金", "助学贷款", "勤工助学", "奖助", "绿色通道", "困难补助", "医保"]),
    ("学习", ["转专业", "辅修", "四六级", "考试", "成绩", "学籍", "毕业", "学位", "论文",
            "实习", "实验室", "科研", "论文查重", "导师", "答辩", "大创", "科研训练", "竞赛"]),
    ("生活/事务", ["心理咨询", "就业指导", "创新创业", "体检", "军训", "户口", "档案",
               "报到", "入学", "三方", "派遣", "落户", "毕业典礼", "校庆"]),
    ("图书馆", ["开放时间", "借阅规则", "数据库", "查新"]),
    ("学费", ["学费", "住宿费"]),
])
KEYWORDS = [kw for kws in GROUPS.values() for kw in kws]
KW_GROUP = {kw: g for g, kws in GROUPS.items() for kw in kws}

# 政策/指南类站点：办事指南、信息公开、教务、图书馆、学工、招生、财务、档案、保卫、后勤、国际交流等
POLICY_HOSTS = {
    "gzzd.njupt.edu.cn", "xxgk.njupt.edu.cn", "jwc.njupt.edu.cn", "lib.njupt.edu.cn",
    "xsc.njupt.edu.cn", "yzb.njupt.edu.cn", "zs.njupt.edu.cn", "cwc.njupt.edu.cn",
    "dag.njupt.edu.cn", "bwc.njupt.edu.cn", "hqc.njupt.edu.cn", "exchange.njupt.edu.cn",
    "yjs.njupt.edu.cn", "ygb.njupt.edu.cn", "overseas.njupt.edu.cn", "admission.njupt.edu.cn",
    "pg.njupt.edu.cn", "pgzx.njupt.edu.cn", "xkb.njupt.edu.cn", "jijin.njupt.edu.cn",
    "rsc.njupt.edu.cn", "serve.njupt.edu.cn", "cwc.njupt.edu.cn",
    "xxb.njupt.edu.cn", "typ.njupt.edu.cn",
}
NEWS_HOSTS = {"news.njupt.edu.cn", "xw.njupt.edu.cn"}
_ARTICLE_RE = re.compile(r"/20\d{2}/\d{4}/c\d+a\d+/page\.(?:htm|html|psp)$")


# 缺失/偏少关键词的语义近邻：用于说明“字面未命中但概念已被语料覆盖”
NEAR_MISS = {
    "校园地图": ["校区地图", "校园实景漫游", "校园景色", "地图"],
    "澡堂": ["浴室", "洗浴", "热水"],
    "论文查重": ["查重", "论文检测", "学术不端", "相似度"],
    "交换项目": ["交流项目", "海外交流", "合作项目", "交换生"],
    "校车": ["班车", "时刻表"],
    "校医院": ["门诊部", "医疗", "卫生所"],
    "学院设置": ["学院介绍", "院系设置", "学院纵览", "教学机构"],
    "夏令营": ["暑期夏令营", "优秀大学生"],
    "借阅规则": ["借阅", "借书"],
    "交换生": ["访学生", "交流生", "访学"],
}


def host_of(url):
    try:
        return (urlparse(url or "").netloc or "").lower()
    except Exception:
        return ""


def classify(doc):
    """chunk 来源分类：policy / news / other。"""
    url = doc.get("url") or ""
    host = host_of(url)
    if host in POLICY_HOSTS:
        return "policy"
    if host in NEWS_HOSTS:
        return "news"
    if any(seg in url for seg in ("/gzzd/", "/xxgk/")):
        return "policy"
    if _ARTICLE_RE.search(url):
        return "news"
    return "other"


def load_docs():
    """读取最新 chunk 集：build_index 先写 processed 再写 index，
    取两者中修改时间较新的，避免审计到旧索引文件。"""
    cand = [p for p in (DOCS, DOCS_ALT) if os.path.exists(p)]
    if not cand:
        raise FileNotFoundError(f"找不到 {DOCS} 或 {DOCS_ALT}")
    path = max(cand, key=os.path.getmtime)
    docs = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                docs.append(json.loads(line))
    return docs, path


def context(text, kw, width=45):
    """截取关键词所在正文行；行太短（疑似导航项）时退化为前后 45 字窗口。"""
    low = text.lower()
    i = low.find(kw.lower())
    if i < 0:
        return ""
    ls = text.rfind("\n", 0, i) + 1
    le = text.find("\n", i)
    if le < 0:
        le = len(text)
    line = re.sub(r"\s+", " ", text[ls:le]).strip()
    if len(line) >= 20:
        return line[:120]
    s = max(0, i - width)
    e = min(len(text), i + len(kw) + width)
    return re.sub(r"\s+", " ", text[s:e]).strip()


def analyze(docs):
    stats = {kw: {"total": 0, "policy": 0, "news": 0, "other": 0,
                  "docs": set(), "example": "", "policy_example": "",
                  "policy_url": "", "example_url": ""} for kw in KEYWORDS}
    kw_lower = {kw: kw.lower() for kw in KEYWORDS}
    for d in docs:
        text = d.get("text") or ""
        if not text:
            continue
        low = text.lower()
        src = classify(d)
        for kw in KEYWORDS:
            if kw_lower[kw] not in low:
                continue
            st = stats[kw]
            st["total"] += 1
            st[src] += 1
            st["docs"].add(d.get("url") or d.get("title") or "")
            frag = context(text, kw)
            if not st["example"] and frag:
                st["example"] = frag
                st["example_url"] = d.get("url") or ""
            if src == "policy" and not st["policy_example"] and frag:
                st["policy_example"] = frag
                st["policy_url"] = d.get("url") or ""
    rows = []
    for kw in KEYWORDS:
        st = stats[kw]
        level = "❌ 缺失" if st["total"] == 0 else ("⚠️ 偏少" if st["total"] < 3 else "✅ 覆盖")
        rows.append({
            "keyword": kw, "group": KW_GROUP[kw], "total": st["total"],
            "policy": st["policy"], "news": st["news"], "other": st["other"],
            "docs": len(st["docs"]), "level": level,
            "example": st["example"], "example_url": st["example_url"],
            "policy_example": st["policy_example"], "policy_url": st["policy_url"],
        })
    return rows


def summarize(rows):
    cnt = Counter(r["level"].split(" ")[0] for r in rows)
    policy_hit = sum(1 for r in rows if r["policy"] > 0)
    groups = OrderedDict()
    for g in GROUPS:
        grs = [r for r in rows if r["group"] == g]
        groups[g] = {
            "total": len(grs),
            "ok": sum(1 for r in grs if r["level"].startswith("✅")),
            "few": sum(1 for r in grs if r["level"].startswith("⚠️")),
            "missing": sum(1 for r in grs if r["level"].startswith("❌")),
            "policy_hit": sum(1 for r in grs if r["policy"] > 0),
        }
    return {"ok": cnt.get("✅", 0), "few": cnt.get("⚠️", 0), "missing": cnt.get("❌", 0),
            "total": len(rows), "policy_hit": policy_hit, "groups": groups}


def render(rows, summary, docs, docs_path):
    src_cnt = Counter(classify(d) for d in docs)
    pages = len({d.get("url") for d in docs if d.get("url")})
    L = []
    A = L.append
    A("# 语料关键词覆盖度评估（110 关键词口径）")
    A("")
    A(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}")
    A(f"- 语料：**{len(docs)}** 个 chunk（`{os.path.relpath(docs_path, BASE)}`，与 `data/index/docs.jsonl` 一致）")
    A(f"- 覆盖文档：{pages} 个 URL")
    A(f"- 来源分类：政策/指南页 chunk {src_cnt.get('policy', 0)}，"
      f"新闻/动态页 chunk {src_cnt.get('news', 0)}，其他 {src_cnt.get('other', 0)}")
    A("")
    A("## 汇总")
    A("")
    A(f"- ✅ 覆盖（≥3 块）：**{summary['ok']}** 个")
    A(f"- ⚠️ 偏少（1-2 块）：**{summary['few']}** 个")
    A(f"- ❌ 缺失（0 块）：**{summary['missing']}** 个")
    A(f"- 政策/指南页有命中的关键词：**{summary['policy_hit']} / {summary['total']}**")
    A("")
    A("| 主题 | 关键词数 | ✅ | ⚠️ | ❌ | 政策页命中关键词 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: |")
    for g, s in summary["groups"].items():
        A(f"| {g} | {s['total']} | {s['ok']} | {s['few']} | {s['missing']} | {s['policy_hit']} |")
    A("")
    A("## 逐关键词明细")
    A("")
    A("命中块数=全部 chunk；政策页命中=来自政策/指南类站点的 chunk；"
      "示例优先取政策页正文中关键词前后 45 字上下文。")
    A("")
    A("| 主题 | 关键词 | 命中块数 | 政策页命中 | 新闻页命中 | 正文示例（优先政策页） | 评级 |")
    A("| --- | --- | ---: | ---: | ---: | --- | --- |")
    for r in rows:
        ex = (r["policy_example"] or r["example"] or "").replace("|", "／")
        if len(ex) > 90:
            ex = ex[:90] + "…"
        ex = ex.replace("\n", " ")
        A(f"| {r['group']} | {r['keyword']} | {r['total']} | {r['policy']} | {r['news']} | {ex} | {r['level']} |")
    A("")

    missing = [r for r in rows if r["total"] == 0]
    few = [r for r in rows if 0 < r["total"] < 3]
    A("## 缺失与偏少清单")
    A("")
    A("### ❌ 零命中")
    A("")
    A("、".join(f"`{r['keyword']}`" for r in missing) if missing else "无")
    A("")
    A("### ⚠️ 命中 1-2 块")
    A("")
    if few:
        for r in few:
            A(f"- `{r['keyword']}`：{r['total']} 块（政策页 {r['policy']}，新闻页 {r['news']}）"
              f"　示例：{(r['policy_example'] or r['example'])[:70]}")
    else:
        A("无")
    A("")
    A("### 近义命中（字面未命中，但概念已覆盖）")
    A("")
    texts = [(d.get("text") or "").lower() for d in docs]
    any_near = False
    for r in missing + few:
        parts = []
        for term in NEAR_MISS.get(r["keyword"], []):
            n = sum(1 for t in texts if term.lower() in t)
            if n:
                parts.append(f"`{term}` {n} 块")
        if parts:
            any_near = True
            A(f"- `{r['keyword']}`（字面 {r['total']}）：" + "、".join(parts))
    if not any_near:
        A("无")
    A("")
    A("## 说明")
    A("")
    A("- 本表以 110 个关键词为固定口径；`data/report/crawl_coverage.md` 的分组/评级与本表一致；")
    A("- 政策页命中优先于新闻页：新闻/动态文章页（`news.njupt.edu.cn` 及 `/YYYY/MMDD/cNNNaNNNN/page.*` 文章页）"
      "单独计数，避免用新闻“刷”覆盖率；")
    A("- 示例取自 chunk 正文关键词上下文，而非 chunk 开头，可避免页脚/导航片段。")
    with open(OUT_MD, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L) + "\n")
    return OUT_MD


def main():
    docs, path = load_docs()
    rows = analyze(docs)
    summary = summarize(rows)
    render(rows, summary, docs, path)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump({"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "docs_path": path, "chunks": len(docs),
                   "summary": summary,
                   "keywords": [{**r, "example_url": r["example_url"],
                                 "policy_url": r["policy_url"]} for r in rows]},
                  f, ensure_ascii=False, indent=1)
    print(f"[audit] chunk={len(docs)} ✅{summary['ok']} / ⚠️{summary['few']} / ❌{summary['missing']}，"
          f"政策页命中 {summary['policy_hit']}/{summary['total']}")
    miss = [r["keyword"] for r in rows if r["total"] == 0]
    few = [r["keyword"] for r in rows if 0 < r["total"] < 3]
    if miss:
        print("[audit] 缺失：" + "、".join(miss))
    if few:
        print("[audit] 偏少：" + "、".join(few))
    print(f"[audit] -> {OUT_MD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
