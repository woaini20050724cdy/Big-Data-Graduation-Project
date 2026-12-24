# -*- coding: utf-8 -*-
"""南京邮电大学公开网站爬虫。

功能：
- 广度优先(BFS)、限深、限域、限页的礼貌爬取；
- 保存原始 HTML 与抽取正文；
- 识别并下载可公开下载文件(PDF/Word/Excel 等)，并抽取其文本；
- 产出 data/raw/manifest.jsonl 元数据清单（保留数据来源 URL 与抓取时间）。

设计原则：数据范围有边界(仅 njupt.edu.cn 域名)、速度可控(延时)、来源可追溯(URL+时间戳)。
"""
import os
import re
import time
import json
import hashlib
import threading
from urllib.parse import urljoin, urlparse, urldefrag

import requests
from bs4 import BeautifulSoup

import config

# 忽略的链接特征（静态资源 / 反爬无关）
_SKIP_EXT = (".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg",
             ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mp3", ".zip", ".rar",
             ".7z", ".exe", ".apk", ".pdf", ".doc", ".docx", ".xls", ".xlsx",
             ".ppt", ".pptx")
_SKIP_PATHS = ("javascript:", "mailto:", "#", "tel:")


_UUIDISH_RE = re.compile(r"^[0-9a-fA-F-]{16,}(\.[A-Za-z0-9]+)?$|^[0-9a-f]{12,}_")


def _readable_attachment_title(text: str) -> str:
    """从附件正文首行推断可读中文标题（替代哈希/UUID 文件名）。"""
    for line in (text or "").splitlines()[:12]:
        t = (line or "").strip().strip("#*　 ")
        if 4 <= len(t) <= 60 and re.search(r"[\u4e00-\u9fff]", t) and not _UUIDISH_RE.match(t):
            return t
    return ""


def _manifest_key(url: str) -> str:
    """manifest 去重键：http/https 与末尾斜杠视为同一资源。"""
    return (url or "").strip().replace("https://", "http://").rstrip("/")


def decode_bytes(data: bytes) -> str:
    """按常见中文编码顺序解码，避免乱码。"""
    for enc in ("utf-8", "gb18030", "gbk", "big5", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="ignore")


def clean_text(html: str) -> str:
    """从 HTML 抽取正文文本。"""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe", "form", "header", "footer"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    lines = [re.sub(r"[ \t\u3000]+", " ", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    return "\n".join(lines)


def normalize_url(base: str, href: str, allowed=None):
    """规范化链接，返回 (绝对URL, 无碎片URL) 或 None。allowed 缺省用 config.ALLOWED_DOMAINS。"""
    href = (href or "").strip()
    if not href or href.lower().startswith(_SKIP_PATHS):
        return None
    url = urljoin(base, href)
    url = urldefrag(url)[0]
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return None
    domains = allowed if allowed is not None else config.ALLOWED_DOMAINS
    if not any(parsed.netloc.endswith(d) or parsed.netloc == d for d in domains):
        return None
    if url.lower().endswith(_SKIP_EXT):
        return None
    return url


class Crawler:
    """限域限深 BFS 爬虫，可回调进度。"""

    def __init__(self, raw_dir=None, delay=None, timeout=None, allowed_domains=None):
        self.raw_dir = raw_dir or config.RAW_DIR
        self.pages_dir = os.path.join(self.raw_dir, "pages")
        self.files_dir = os.path.join(self.raw_dir, "files")
        self.manifest_path = os.path.join(self.raw_dir, "manifest.jsonl")
        os.makedirs(self.pages_dir, exist_ok=True)
        os.makedirs(self.files_dir, exist_ok=True)

        # 限域：默认仅校内；多源采集（crawl_sources.py）按站点显式传入
        self.allowed_domains = tuple(allowed_domains) if allowed_domains \
            else tuple(config.ALLOWED_DOMAINS)
        self.delay = delay if delay is not None else config.CRAWL_DELAY
        self.timeout = timeout if timeout is not None else config.CRAWL_TIMEOUT
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/120.0 Safari/537.36 RAG-Course-Project"),
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        self.session.verify = False  # 校内站点证书链兼容性
        self.visited = set()
        self.manifest = []
        self._lock = threading.Lock()
        self._stop = False
        # 采集质量门禁与任务元数据（关键词补采等调用方通过 extra_meta 注入 run_id/keyword）
        self.extra_meta: dict = {}
        self.rejected: list[dict] = []
        self.stats = {"pages_ok": 0, "pages_rejected": 0, "files_ok": 0, "files_rejected": 0}
        self.link_filter = None   # 可选：(url, label) -> bool，用于关键词补采只入队相关链接
        self.quarantine_dir = os.path.join(
            os.path.dirname(config.BACKUP_DIR), "quarantine",
            "crawl_" + time.strftime("%Y%m%d"))
        # 附件下载预算（防止附件多的页面卡死）
        self.max_files_per_page = config.CRAWL_MAX_FILES_PER_PAGE
        self.max_files = config.CRAWL_MAX_FILES
        self._page_files = 0
        self.files_downloaded = 0
        self.max_pdf_bytes = config.CRAWL_MAX_PDF_MB * 1024 * 1024
        self.max_pages_per_site = config.CRAWL_MAX_PAGES_PER_SITE
        self.download_files = config.CRAWL_DOWNLOAD_FILES

    def stop(self):
        self._stop = True

    def crawl(self, seeds, max_pages=None, max_depth=None, progress=None,
              max_pages_per_site=None, download_files=None):
        """BFS 爬取。seeds: [(url, category), ...]。

        progress: callable(done, total, message) 用于 GUI 进度回调。
        max_pages_per_site / download_files 为用户可调参数，None 表示用配置默认。
        """
        from collections import defaultdict
        max_pages = max_pages or config.CRAWL_MAX_PAGES
        max_depth = max_depth if max_depth is not None else config.CRAWL_MAX_DEPTH
        if max_pages_per_site:
            self.max_pages_per_site = max_pages_per_site
        if download_files is not None:
            self.download_files = download_files
        queue = [(url, cat, 0) for url, cat in seeds]
        seen_queue = set()
        done = 0
        site_pages = defaultdict(int)
        for url, cat, _ in queue:
            seen_queue.add(url)

        while queue and done < max_pages and not self._stop:
            url, cat, depth = queue.pop(0)
            if url in self.visited:
                continue
            domain = urlparse(url).netloc
            # 每站点页数配额：避免只深挖一两个站点，保障多站点覆盖
            if self.max_pages_per_site and site_pages[domain] >= self.max_pages_per_site:
                continue
            self.visited.add(url)
            site_pages[domain] += 1

            ok, links = self._fetch_page(url, cat, depth)
            done += 1
            if progress:
                progress(done, max_pages, url)

            if not ok or depth >= max_depth:
                continue
            for nxt in links:
                if nxt not in self.visited and nxt not in seen_queue:
                    seen_queue.add(nxt)
                    queue.append((nxt, cat, depth + 1))

        self._save_manifest()
        return done

    def _fetch_page(self, url, category, depth):
        """抓取单个页面，返回 (是否成功, 链接列表)。"""
        if self._stop:
            return False, []
        time.sleep(self.delay)
        try:
            r = self.session.get(url, timeout=self.timeout)
            if r.status_code != 200:
                return False, []
            content = r.content
        except Exception as e:
            print(f"[crawler][warn] {url}: {type(e).__name__} {e}")
            return False, []

        # 二进制文档（PDF/Office）不能当网页解码，交给附件下载流程处理
        if content[:5] == b"%PDF" or content[:4] in (b"PK\x03\x04", b"\xd0\xcf\x11\xe0"):
            return False, []

        html = decode_bytes(content)
        title = ""
        try:
            title = BeautifulSoup(html, "html.parser").title.get_text(strip=True) if "<title" in html.lower() else ""
        except Exception:
            pass

        txt = clean_text(html)
        # 采集前门禁：空壳/模板页直接拒收（不落盘、不入 manifest），避免事后清理
        try:
            from src.preprocess import is_shell_text
            if is_shell_text(txt):
                self.rejected.append({"url": url, "reason": "shell_page"})
                self.stats["pages_rejected"] += 1
                return False, []
        except Exception:  # noqa: BLE001
            pass

        # 保存
        h = hashlib.md5(url.encode("utf-8")).hexdigest()[:16]
        html_path = os.path.join(self.pages_dir, f"{h}.html")
        txt_path = os.path.join(self.pages_dir, f"{h}.txt")
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(html)
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write(txt)
            entry = {
                "id": h, "url": url, "title": title, "category": category,
                "type": "html", "depth": depth,
                "file": os.path.relpath(txt_path, self.raw_dir),
                "crawled_at": now_str,
                "source_domain": (urlparse(url).hostname or "").lower(),
                "source_level": config.source_level_of(url),
                "status": "ok", "quality": "ok", "fetched_at": now_str,
                "content_hash": hashlib.md5(txt.encode("utf-8")).hexdigest()[:16],
            }
            entry.update(self.extra_meta or {})
            self.manifest.append(entry)
            self.stats["pages_ok"] += 1

        # 抽取链接（同域）+ 下载可公开下载文件
        self._page_files = 0  # 重置单页附件计数
        links = []
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            if self._stop:
                break
            href = a.get("href") or ""
            u = normalize_url(url, href, allowed=self.allowed_domains)
            if u and u not in links:
                if self.link_filter is not None:
                    label = " ".join((a.get_text(" ", strip=True) or "").split())
                    try:
                        if not self.link_filter(u, label):
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                links.append(u)
            # 文件下载链接（受单页/全局预算限制）
            self._handle_file_link(url, href)

        return True, links

    def _handle_file_link(self, base, href):
        """识别单个下载链接并下载（受预算与停止标志约束）。"""
        if not self.download_files:
            return
        if self._stop:
            return
        if self._page_files >= self.max_files_per_page:
            return
        if self.files_downloaded >= self.max_files:
            return
        href = (href or "").strip()
        full = urljoin(base, href)
        parsed = urlparse(full)
        if parsed.scheme not in ("http", "https"):
            return
        if not any(parsed.netloc.endswith(d) or parsed.netloc == d
                   for d in self.allowed_domains):
            return
        ext = os.path.splitext(parsed.path)[1].lower()
        if ext in config.DOWNLOAD_EXTS:
            self._download_file(full, ext)

    def _download_file(self, url, ext):
        """下载文件并抽取文本，写入 manifest（流式、限额、可中断）。"""
        if self._stop:
            return
        name = os.path.basename(urlparse(url).path) or f"file{ext}"
        h = hashlib.md5(url.encode("utf-8")).hexdigest()[:16]
        dest = os.path.join(self.files_dir, f"{h}_{name}")
        if os.path.exists(dest):
            return
        try:
            r = self.session.get(url, timeout=self.timeout, stream=True)
            if r.status_code != 200:
                return
            content = b""
            for chunk in r.iter_content(1 << 16):
                if self._stop:
                    r.close()
                    return
                content += chunk
                if len(content) > self.max_pdf_bytes:  # 过大文件跳过，避免卡死
                    r.close()
                    print(f"[crawler][warn] 文件过大跳过: {url}")
                    return
            with open(dest, "wb") as f:
                f.write(content)
            text = extract_file_text(dest)
            ts = (text or "").strip()
            reason = None
            if not ts:
                reason = "empty_text"
            else:
                try:
                    from src.preprocess import _PLACEHOLDER_RE
                    if _PLACEHOLDER_RE.match(ts):
                        reason = "parse_placeholder"
                except Exception:  # noqa: BLE001
                    pass
                if any(m in ts[:2000] for m in ("%PDF", "endobj", "PK\x03\x04")):
                    reason = "binary_as_text"
            if reason:
                self._reject_file(dest, url, reason)
                return
            txt_path = dest + ".txt"
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write(text)
            self.files_downloaded += 1
            self._page_files += 1
            self.stats["files_ok"] += 1
            readable = _readable_attachment_title(text) or name
            now_str = time.strftime("%Y-%m-%d %H:%M:%S")
            with self._lock:
                entry = {
                    "id": h, "url": url, "title": readable,
                    "source_title": readable, "file_name": name,
                    "category": "文件",
                    "type": ext.lstrip("."), "depth": 0,
                    "file": os.path.relpath(txt_path, self.raw_dir),
                    "crawled_at": now_str,
                    "source_domain": (urlparse(url).hostname or "").lower(),
                    "source_level": config.source_level_of(url),
                    "status": "ok", "quality": "ok", "fetched_at": now_str,
                    "content_hash": hashlib.md5(text.encode("utf-8")).hexdigest()[:16],
                }
                entry.update(self.extra_meta or {})
                self.manifest.append(entry)
        except Exception as e:
            print(f"[crawler][warn] 下载失败 {url}: {type(e).__name__} {e}")

    def _reject_file(self, dest: str, url: str, reason: str) -> None:
        """拒收空壳/占位附件：移入隔离区并计数（不写 manifest、不写 txt）。"""
        import shutil
        try:
            qdir = os.path.join(self.quarantine_dir, "files")
            os.makedirs(qdir, exist_ok=True)
            shutil.move(dest, os.path.join(qdir, os.path.basename(dest)))
        except OSError:
            pass
        self.rejected.append({"url": url, "reason": reason,
                              "file": os.path.basename(dest)})
        self.stats["files_rejected"] += 1

    def _save_manifest(self):
        """写 manifest：与已有文件合并去重，避免覆盖历史条目。

        历史问题：早期实现直接以 "w" 模式覆盖，导致此前抓取的数百条记录全部丢失
        （data/raw/pages 有 600+ 页面时 manifest 只剩 4 行）。现在按 URL 归一化
        （https→http、去尾斜杠）与磁盘上的旧 manifest 合并，本次抓取条目优先。
        """
        with self._lock:
            merged = {}
            if os.path.exists(self.manifest_path):
                try:
                    with open(self.manifest_path, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                old = json.loads(line)
                            except Exception:
                                continue
                            k = _manifest_key(old.get("url", ""))
                            if k:
                                merged[k] = old
                except OSError:
                    pass
            added = 0
            for m in self.manifest:
                k = _manifest_key(m.get("url", ""))
                if not k:
                    continue
                if k not in merged:
                    added += 1
                merged[k] = m  # 本次抓取的条目优先
            tmp = self.manifest_path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                for m in merged.values():
                    f.write(json.dumps(m, ensure_ascii=False) + "\n")
            os.replace(tmp, self.manifest_path)
            print(f"[crawler] manifest 合并写入：本次 {len(self.manifest)} 条，"
                  f"其中新增 {added} 条，合并后共 {len(merged)} 条")


def extract_file_text(path: str) -> str:
    """抽取 PDF / Word / Excel / 纯文本内容。"""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".pdf":
            if os.path.getsize(path) > getattr(config, "CRAWL_MAX_PDF_MB", 20) * 1024 * 1024:
                return f"[PDF 过大已跳过解析：{os.path.basename(path)}]"
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
            doc = fitz.open(path)
            parts = [page.get_text() for page in doc]
            doc.close()
            return "\n".join(parts)
        if ext in (".docx",):
            from docx import Document
            d = Document(path)
            parts = [p.text for p in d.paragraphs]
            for tbl in d.tables:
                for row in tbl.rows:
                    parts.append("\t".join(c.text for c in row.cells))
            return "\n".join(x for x in parts if x.strip())
        if ext in (".doc",):
            # 老式 .doc 尝试 pypandoc/textract 常缺依赖，这里仅记录无法解析
            return f"[无法解析旧版 .doc 文本：{os.path.basename(path)}]"
        if ext in (".xlsx", ".xls"):
            import pandas as pd
            dfs = pd.read_excel(path, sheet_name=None)
            parts = []
            for sh, df in dfs.items():
                parts.append(f"== 工作表 {sh} ==")
                parts.append(df.to_csv(index=False))
            return "\n".join(parts)
        if ext in (".txt",):
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
    except Exception as e:
        return f"[文件解析失败 {os.path.basename(path)}: {e}]"
    return ""


if __name__ == "__main__":
    c = Crawler()
    n = c.crawl(config.SEED_URLS, progress=lambda d, t, u: print(f"[{d}/{t}] {u}"))
    print(f"完成，共抓取 {n} 页")
