# -*- coding: utf-8 -*-
"""运行爬虫：采集 NJUPT 公开网页与文件。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from src.crawler import Crawler


def main():
    max_pages = int(sys.argv[1]) if len(sys.argv) > 1 else config.CRAWL_MAX_PAGES
    c = Crawler()
    n = c.crawl(
        config.SEED_URLS,
        max_pages=max_pages,
        progress=lambda d, t, u: print(f"[{d}/{t}] {u}"),
    )
    print(f"\n爬取完成，共 {n} 页；清单见 {c.manifest_path}")


if __name__ == "__main__":
    main()
