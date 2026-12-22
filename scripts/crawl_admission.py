# -*- coding: utf-8 -*-
"""定向补采招生章程/录取规则（仅 zs 招生站点，限页限深）。"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402
from src.crawler import Crawler  # noqa: E402

SEEDS = [
    ("https://zs.njupt.edu.cn/2562/list.htm", "招生章程"),
    ("https://zs.njupt.edu.cn/", "招生"),
    ("https://zs.njupt.edu.cn/2572/list.htm", "招生章程"),
]


def main():
    c = Crawler()
    print("[admission] 开始定向补采", flush=True)
    n = c.crawl(
        SEEDS, max_pages=60, max_depth=2, max_pages_per_site=60,
        download_files=True,
        progress=lambda d, t, u: print(f"[{d}/{t}] {u}", flush=True))
    print(f"[admission] 完成 {n} 页，manifest 已合并写入", flush=True)


if __name__ == "__main__":
    main()
