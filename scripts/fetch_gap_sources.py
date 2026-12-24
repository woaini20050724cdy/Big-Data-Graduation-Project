# -*- coding: utf-8 -*-
"""补采缺失结构化数据的 L1 官方源（幂等）：2026 综合评价招生简章、2023-2024 本科教学质量报告。

用法::

    python scripts/fetch_gap_sources.py
"""
from __future__ import annotations

import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from src.crawler import Crawler  # noqa: E402

PAGES = [
    ("https://zs.njupt.edu.cn/_t151/2026/0428/c2585a301108/page.htm", "招生"),
    ("https://jwc.njupt.edu.cn/2025/1229/c1770a295517/page.htm", "本科教学"),
]
FILES = [
    ("https://jwc.njupt.edu.cn/_upload/article/files/fd/e1/90d98cee4fc6a6b007f6a40eaa28/"
     "97aa85c1-0df8-444f-88fb-6286ea1bf7e1.pdf", ".pdf"),
]


def main() -> int:
    c = Crawler()
    c.download_files = False          # 只抓正文页，不扩散下载附件
    existing = set()
    if os.path.exists(c.manifest_path):
        import json
        with open(c.manifest_path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    existing.add((json.loads(line).get("url") or "").replace("https://", "http://").rstrip("/"))
                except Exception:
                    continue

    for url, category in PAGES:
        key = url.replace("https://", "http://").rstrip("/")
        if key in existing:
            print(f"[skip] 已入库 {url}")
            continue
        ok, _ = c._fetch_page(url, category, 0)
        print(f"[page] {'OK' if ok else 'FAIL'} {url}")

    for url, ext in FILES:
        key = url.replace("https://", "http://").rstrip("/")
        if key in existing:
            print(f"[skip] 已入库 {url}")
            continue
        before = c.files_downloaded
        c._download_file(url, ext)
        print(f"[file] {'OK' if c.files_downloaded > before else 'FAIL'} {url}")

    c._save_manifest()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
