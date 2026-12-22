# -*- coding: utf-8 -*-
"""将纯 Python 依赖(jieba / rank_bm25)直接下载并内置到 vendor/，绕过 pip 的临时目录问题。"""
import io
import os
import sys
import tarfile
import zipfile
import requests

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR = os.path.join(BASE, "vendor")
MIRROR = "https://mirrors.aliyun.com/pypi"

PKGS = {
    "jieba": "c6/cb/18eeb235f833b726522d7ebed54f2278ce28ba9438e3135ab0278d9792a2/jieba-0.42.1.tar.gz",
    "rank_bm25": "3b/1b/bee50a35898a159e16a39dd66893059d95f6264c4f81d2124367caab23/rank_bm25-0.2.2-py3-none-any.whl",
}


def ensure_dirs():
    os.makedirs(VENDOR, exist_ok=True)


def install_jieba(url):
    r = requests.get(url, timeout=60, verify=False)
    r.raise_for_status()
    tf = tarfile.open(fileobj=io.BytesIO(r.content), mode="r:gz")
    for m in tf.getmembers():
        # 提取 jieba/... 与 jieba 包目录(含 dict.txt)
        if m.name.split("/", 1)[0].startswith("jieba-"):
            rel = m.name.split("/", 1)[1] if "/" in m.name else ""
            if rel.startswith("jieba"):
                target = os.path.join(VENDOR, rel)
                if m.isdir():
                    os.makedirs(target, exist_ok=True)
                else:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with open(target, "wb") as f:
                        f.write(tf.extractfile(m).read())
    print("[ok] jieba vendored")


def install_rank_bm25(url):
    r = requests.get(url, timeout=60, verify=False)
    r.raise_for_status()
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    for name in zf.namelist():
        if name.startswith("rank_bm25"):
            target = os.path.join(VENDOR, name)
            if name.endswith("/"):
                os.makedirs(target, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as f:
                    f.write(zf.read(name))
    print("[ok] rank_bm25 vendored")


def main():
    ensure_dirs()
    for name, frag in PKGS.items():
        dest = os.path.join(VENDOR, name)
        marker = os.path.join(dest, "__init__.py") if name == "jieba" else dest
        if os.path.exists(marker):
            print(f"[skip] {name} 已存在")
            continue
        url = f"{MIRROR}/packages/{frag}"
        print(f"[fetch] {name} <- {url}")
        if name == "jieba":
            install_jieba(url)
        else:
            install_rank_bm25(url)
    print("[done] vendor 就绪")


if __name__ == "__main__":
    main()
