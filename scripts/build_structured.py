# -*- coding: utf-8 -*-
"""生成 ``data/structured/*.json``：从**采集到的原始网页**确定性提取结构化数据。

为什么不用 ``docs.jsonl``：分块/解析可能截断条款——实测 2026 章程的收费段在语料里
被切到“理科类专业每生每年 5500”就断了，工科/艺术/上浮/住宿费全部丢失。因此本脚本
唯一可信来源是 ``data/raw/pages/*.html`` 原文。

用法::

    python scripts/build_structured.py            # 生成 + 打印状态
    python scripts/build_structured.py --check    # 只检查，不写文件
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import config  # noqa: E402

_PAGES = os.path.join(config.RAW_DIR, "pages")
_MANIFEST = os.path.join(config.RAW_DIR, "manifest.jsonl")
_TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", re.S | re.I)
_WS_RE = re.compile(r"\s+")

_FEE_MARKS = ("普通本科新生学费预收标准", "收费标准")


def _plain(html: str) -> str:
    """HTML → 纯文本（去脚本/样式/标签，压缩空白）。"""
    t = _TAG_RE.sub(" ", html or "")
    t = t.replace("&nbsp;", " ").replace("&amp;", "&")
    return _WS_RE.sub(" ", t)


def _num(text: str, pattern: str, group: int = 1) -> int:
    m = re.search(pattern, text)
    return int(m.group(group)) if m else 0


def _page_url(path: str) -> str:
    """由 manifest 反查原始 URL（失败则给招生网首页）。"""
    if not os.path.exists(_MANIFEST):
        return ""
    try:
        with open(_MANIFEST, "r", encoding="utf-8") as f:
            entries = [json.loads(x) for x in f if x.strip()]
    except Exception:
        return ""
    for e in entries:
        p = e.get("path") or e.get("file") or ""
        if p and os.path.basename(p) == os.path.basename(path):
            return e.get("url", "")
    return ""


def parse_fees(text: str) -> dict:
    """从一段章程正文中解析收费标准；字段缺失返回空 dict。"""
    tuition = {}
    for cat, pat in (
        ("文科", r"文科类专业每生每年\s*(\d+)\s*元"),
        ("理科", r"理科类专业每生每年\s*(\d+)\s*元"),
        ("工科", r"工科类专业每生每年\s*(\d+)\s*元"),
        ("艺术", r"艺术类专业每生每年\s*(\d+)\s*元"),
    ):
        v = _num(text, pat)
        if v:
            tuition[cat] = v
    if len(tuition) < 3:
        return {}

    uplift = _num(text, r"上浮\s*(\d+(?:\.\d+)?)\s*%")
    uplift_ratio = round(uplift / 100, 4) if uplift else 0.0

    acc = _num(text, r"住宿费暂按\s*(\d+)\s*元")
    if not acc:
        acc = _num(text, r"住宿费标准为每生每年\s*\d+\s*元至\s*(\d+)\s*元", 1)
    if not acc:
        acc = _num(text, r"住宿费\D{0,12}?(\d{3,4})\s*元")

    return {"学费": tuition, "优势学科上浮": uplift_ratio, "住宿费": acc}


def scan_pages() -> tuple[dict, str, int]:
    """扫描全部原始网页，返回 (最佳收费数据, 来源文件, 章程年度)。"""
    best: tuple[int, dict, str] = (0, {}, "")
    for path in sorted(glob.glob(os.path.join(_PAGES, "*.html"))):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read()
        except OSError:
            continue
        if not any(m in raw for m in _FEE_MARKS):
            continue
        text = _plain(raw)
        if "普通本科新生学费预收标准" not in text:
            continue
        m = re.search(r"(\d{4})\s*年普通本科招生章程", text)
        year = int(m.group(1)) if m else 0
        fees = parse_fees(text)
        # 年度最新、字段最全者胜出
        score = year * 10 + sum(1 for k in ("文科", "理科", "工科", "艺术")
                               if k in fees.get("学费", {})) + (1 if fees.get("住宿费") else 0)
        best_score = best[0] * 10 + sum(1 for k in ("文科", "理科", "工科", "艺术")
                                       if k in best[1].get("学费", {})) + (1 if best[1].get("住宿费") else 0)
        if score > best_score:
            best = (year, fees, path)
    year, fees, path = best
    return fees, path, year


def write_fees(fees: dict, path: str, year: int) -> dict:
    data = {
        "年度": year,
        "来源": f"南京邮电大学{year}年普通本科招生章程" if year else "南京邮电大学本科招生章程",
        "来源条款": "收费标准（学费预收标准 / 优势学科上浮 / 住宿费）",
        "来源URL": _page_url(path) or "https://zs.njupt.edu.cn/2562/list.htm",
        "学费": fees["学费"],
        "优势学科上浮": fees["优势学科上浮"],
        "住宿费": fees["住宿费"],
        "住宿费说明": "暂按标准预收，结合实际住宿条件核定，据实结算、多退少补",
        "备注": "学分制收费，按学年预收",
    }
    os.makedirs(config.STRUCTURED_DIR, exist_ok=True)
    out = os.path.join(config.STRUCTURED_DIR, "fees_2026.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return out


def _status() -> dict:
    from src.structured import structured_status
    return structured_status()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查，不写文件")
    args = ap.parse_args()

    fees, path, year = scan_pages()
    if not fees:
        print("[FAIL] 未在 data/raw/pages 找到含收费标准的招生章程原文")
        return 1

    print("[解析] 年度=%s 来源=%s" % (year, os.path.basename(path)))
    print("       学费=%s 上浮=%s 住宿费=%s"
          % (fees["学费"], fees["优势学科上浮"], fees["住宿费"]))
    if not fees.get("住宿费"):
        print("[WARN] 住宿费未解析到，fee_calc 会按 0 计算")

    if not args.check:
        out = write_fees(fees, path, year)
        print("[写入]", out)

    st = _status()
    print("[状态] fees=%s lab_centers=%s teacher_ratio=%s plan_2026=%s tables=%s"
          % (st["fees"], st["lab_centers"], st["teacher_ratio"],
             st["plan_2026"], st["tables"]))
    for name, ok, hint in (
        ("zhcp_2026.json", st["plan_2026"], "综合评价选科计划表（2026 招生简章 xlsx）"),
        ("lab_centers.json", st["lab_centers"], "本科教学质量报告 表3-2 实验教学中心面积"),
        ("teacher_ratio.json", st["teacher_ratio"], "本科教学质量报告 专任/外聘/折合教师"),
    ):
        if not ok:
            print("[缺失] %s ← 需 %s" % (name, hint))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
