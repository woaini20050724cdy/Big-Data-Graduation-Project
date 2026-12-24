# -*- coding: utf-8 -*-
"""清理 data/raw 中的空壳文件与无引用残留（可 dry-run，可回滚）。

清理对象：
1. 空壳网页：去模板/页脚/导航后实质正文 ≤20 字（校内 IP 限制页、加载中提示页、
   只有栏目导航的列表页等）；
2. 空壳附件：文本为空、解析占位符（[无法解析旧版 .doc …] / [文件解析失败…]）或二进制误当文本；
3. 无引用残留（orphan）：raw/pages、raw/files 中不被 manifest 引用的成对文件。

安全措施：
- 文件不删除，移入 dev/quarantine/<时间戳>/{pages,files}/，原始相对路径保留；
- manifest.jsonl 与 processed/docs.jsonl 先备份到 dev/backups/clean_shell_<时间戳>/；
- 被清理的 manifest 条目转存 data/raw/manifest_quarantine.jsonl（含原因与时间）；
- docs.jsonl 同步剔除对应块；索引需再跑 scripts/rebuild_index_incremental.py 重建。

用法：
    python scripts/clean_shell_data.py            # 预演（默认，不动文件）
    python scripts/clean_shell_data.py --apply    # 执行清理
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config  # noqa: E402
from src.preprocess import is_shell_text  # noqa: E402

RAW_DIR = config.RAW_DIR
PAGES_DIR = os.path.join(RAW_DIR, "pages")
FILES_DIR = os.path.join(RAW_DIR, "files")
MANIFEST = os.path.join(RAW_DIR, "manifest.jsonl")
MANIFEST_Q = os.path.join(RAW_DIR, "manifest_quarantine.jsonl")
PROCESSED = os.path.join(config.PROCESSED_DIR, "docs.jsonl")

_PH_RE = re.compile(r"^\[(文件解析失败|无法解析旧版|PDF 过大已跳过解析)")
_BIN = ("%PDF", "endobj", "\x00", "PK\x03\x04")


def _read_manifest() -> list[dict]:
    items = []
    with open(MANIFEST, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def _rel_file(m: dict) -> str:
    return (m.get("file") or "").replace("\\", "/")


def _base_name(m: dict) -> str:
    b = os.path.basename(_rel_file(m))
    return b[:-4] if b.endswith(".txt") else b


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def _html_reason(text: str) -> str | None:
    if "提示信息" in text and "校内地址访问" in text:
        return "ip_restricted"
    if "正在加载,请耐心等待" in text:
        return "js_loading"
    if is_shell_text(text):
        return "boilerplate_only"
    return None


def _file_reason(text: str) -> str | None:
    s = (text or "").strip()
    if not s:
        return "empty_text"
    if _PH_RE.match(s):
        return "parse_placeholder"
    if any(b in s[:2000] for b in _BIN):
        return "binary_as_text"
    return None


def analyze() -> dict:
    man = _read_manifest()
    shell_html, shell_files = [], []
    expected_pages, expected_files = set(), set()
    for m in man:
        typ = str(m.get("type") or "html").lower()
        rel = _rel_file(m)
        base = _base_name(m)
        if typ == "html":
            expected_pages.update({base + ".txt", base + ".html"})
            text = _read_text(os.path.join(RAW_DIR, rel))
            reason = _html_reason(text)
            if reason:
                shell_html.append({"m": m, "reason": reason,
                                   "files": [f"pages/{base}.txt", f"pages/{base}.html"]})
        else:
            expected_files.update({base + ".txt", base})
            text = _read_text(os.path.join(RAW_DIR, rel))
            reason = _file_reason(text)
            if reason:
                shell_files.append({"m": m, "reason": reason,
                                    "files": [f"files/{base}.txt", f"files/{base}"]})

    orphans = []
    for d, expected, kind in ((PAGES_DIR, expected_pages, "pages"),
                              (FILES_DIR, expected_files, "files")):
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if name not in expected:
                orphans.append({"kind": kind, "reason": "orphan", "files": [f"{kind}/{name}"]})
    return {"manifest": man, "shell_html": shell_html, "shell_files": shell_files,
            "orphans": orphans}


def _size_of(rel_paths: list[str]) -> int:
    total = 0
    for rp in rel_paths:
        p = os.path.join(RAW_DIR, rp.replace("/", os.sep))
        if os.path.exists(p):
            total += os.path.getsize(p)
    return total


def apply(plan: dict) -> dict:
    ts = time.strftime("%Y%m%d_%H%M%S")
    report_ts = time.strftime("%Y%m%d")
    qroot = os.path.join(os.path.dirname(config.BACKUP_DIR), "quarantine", ts)
    bdir = os.path.join(config.BACKUP_DIR, f"clean_shell_{ts}")
    os.makedirs(bdir, exist_ok=True)

    # 1) 备份
    for src, name in ((MANIFEST, "manifest.jsonl.bak"), (PROCESSED, "docs.jsonl.bak")):
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(bdir, name))

    # 2) 移动文件到隔离区
    moved = collections.Counter()
    moved_bytes = 0
    def _move(rp: str, group: str):
        nonlocal moved_bytes
        src = os.path.join(RAW_DIR, rp.replace("/", os.sep))
        if not os.path.exists(src):
            return False
        dst = os.path.join(qroot, group, rp.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        moved_bytes += os.path.getsize(src)
        shutil.move(src, dst)
        moved[group] += 1
        return True

    for item in plan["shell_html"]:
        for rp in item["files"]:
            _move(rp, "shell_pages")
    for item in plan["shell_files"]:
        for rp in item["files"]:
            _move(rp, "shell_files")
    for item in plan["orphans"]:
        for rp in item["files"]:
            _move(rp, "orphan")

    # 3) manifest：剔除空壳条目并转存隔离清单
    drop_keys = set()
    qrecords = []
    for item in plan["shell_html"] + plan["shell_files"]:
        m = item["m"]
        drop_keys.add((m.get("id"), m.get("url")))
        rec = dict(m)
        rec["quarantine_reason"] = f"shell:{item['reason']}"
        rec["quarantined_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        qrecords.append(rec)
    keep = [m for m in plan["manifest"] if (m.get("id"), m.get("url")) not in drop_keys]
    os.makedirs(os.path.dirname(MANIFEST_Q), exist_ok=True)
    with open(MANIFEST_Q, "a", encoding="utf-8", newline="\n") as f:
        for rec in qrecords:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    tmp = MANIFEST + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for m in keep:
            f.write(json.dumps(m, ensure_ascii=False) + "\n")
    os.replace(tmp, MANIFEST)

    # 4) processed/docs.jsonl：剔除空壳页面/附件对应的块
    shell_urls = {item["m"].get("url") for item in plan["shell_html"] + plan["shell_files"]}
    n_before = n_after = 0
    if os.path.exists(PROCESSED):
        rows, kept = [], []
        with open(PROCESSED, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                rows.append(d)
                if d.get("url") in shell_urls:
                    continue
                kept.append(line)
        n_before, n_after = len(rows), len(kept)
        tmp = PROCESSED + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(kept) + ("\n" if kept else ""))
        os.replace(tmp, PROCESSED)

    # 5) 报告
    stats = {
        "ts": ts,
        "shell_html": len(plan["shell_html"]),
        "shell_files": len(plan["shell_files"]),
        "orphan_items": len(plan["orphans"]),
        "moved_files": dict(moved),
        "moved_mb": round(moved_bytes / 1024 / 1024, 2),
        "manifest_before": len(plan["manifest"]),
        "manifest_after": len(keep),
        "chunks_before": n_before,
        "chunks_after": n_after,
        "quarantine_dir": qroot.replace("\\", "/"),
        "backup_dir": bdir.replace("\\", "/"),
        "by_reason": dict(collections.Counter(
            [it["reason"] for it in plan["shell_html"]]
            + [it["reason"] for it in plan["shell_files"]])),
    }
    lines = [
        f"# 空壳数据清理报告（{ts}）",
        "",
        f"- 空壳网页：**{stats['shell_html']}**；空壳附件：**{stats['shell_files']}**；"
        f"无引用残留：**{stats['orphan_items']}** 项",
        f"- 移入隔离区文件数：{sum(moved.values())}（{stats['moved_mb']} MB）→ `{stats['quarantine_dir']}`",
        f"- manifest：{stats['manifest_before']} → {stats['manifest_after']}；"
        f"processed chunks：{n_before} → {n_after}",
        f"- 原因分布：{stats['by_reason']}",
        f"- 备份目录：`{stats['backup_dir']}`",
        "",
        "## 空壳网页（前 30 条）",
        "",
    ]
    for it in plan["shell_html"][:30]:
        m = it["m"]
        lines.append(f"- `{it['reason']}` {m.get('title', '')[:30]} — {m.get('url', '')}")
    lines += ["", "## 空壳附件（前 20 条）", ""]
    for it in plan["shell_files"][:20]:
        m = it["m"]
        lines.append(f"- `{it['reason']}` {m.get('title', '')[:40]} — {m.get('url', '')[:100]}")
    lines += ["", "## 无引用残留（前 20 条）", ""]
    for it in plan["orphans"][:20]:
        lines.append(f"- {it['files'][0]}")
    out = os.path.join(config.REPORT_DIR, f"clean_shell_{report_ts}.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    stats["report"] = out
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description="清理 data/raw 空壳文件与无引用残留")
    ap.add_argument("--apply", action="store_true", help="真正移动文件并更新 manifest/docs")
    args = ap.parse_args()
    plan = analyze()
    print(f"[plan] 空壳网页 {len(plan['shell_html'])} 个；空壳附件 {len(plan['shell_files'])} 个；"
          f"无引用残留 {len(plan['orphans'])} 项")
    for it in plan["shell_html"][:10]:
        print("  HTML", it["reason"], "|", it["m"].get("title", "")[:26], "|", it["m"].get("url", "")[:70])
    for it in plan["shell_files"][:5]:
        print("  FILE", it["reason"], "|", it["m"].get("title", "")[:30], "|", it["m"].get("url", "")[:70])
    total_mb = sum(_size_of(it["files"]) for it in
                   plan["shell_html"] + plan["shell_files"] + plan["orphans"]) / 1024 / 1024
    print(f"[plan] 涉及文件合计约 {total_mb:.2f} MB")
    if not args.apply:
        print("[dry-run] 未改动任何文件；加 --apply 执行")
        return 0
    stats = apply(plan)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
