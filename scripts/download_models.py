# -*- coding: utf-8 -*-
"""下载本地模型：Qwen3-0.6B GGUF 与 bge-small-zh-v1.5 词向量模型。

来源：ModelScope（huggingface.co 在部分网络环境下不可达，ModelScope 为国内镜像）。
支持断点续传（Range 请求）。全部依赖标准库 + requests。
"""
import os
import sys
import hashlib
import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_DIR = os.path.join(BASE_DIR, "models")

MS = "https://modelscope.cn"

# (目标相对 models/ 路径, 下载 URL)
GGUF_NAME = "Qwen3-0.6B-Q8_0.gguf"
GGUF_URL = f"{MS}/models/Qwen/Qwen3-0.6B-GGUF/resolve/master/{GGUF_NAME}"

EMB_REPO = "AI-ModelScope/bge-small-zh-v1.5"
EMB_FILES = [
    "config.json",
    "config_sentence_transformers.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.txt",
    "special_tokens_map.json",
    "modules.json",
    "sentence_bert_config.json",
    "1_Pooling/config.json",
]

HEADERS = {"User-Agent": "Mozilla/5.0 (RAG-Course-Project)"}


def download(url, dest, retries=3, chunk=1 << 20):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    headers = dict(HEADERS)
    resume = 0
    if os.path.exists(dest):
        resume = os.path.getsize(dest)
        headers["Range"] = f"bytes={resume}-"
    for attempt in range(retries):
        try:
            with requests.get(url, headers=headers, stream=True, timeout=60, verify=False) as r:
                if r.status_code == 200 and resume:
                    # 服务器不支持 Range，从头下载
                    r.close()
                    with requests.get(url, headers=HEADERS, stream=True, timeout=60, verify=False) as r2:
                        r2.raise_for_status()
                        _save(r2, dest, 0)
                    return
                r.raise_for_status()
                if r.status_code == 416:  # 已完整
                    print(f"[ok] 已存在 {dest}")
                    return
                _save(r, dest, resume)
            return
        except Exception as e:
            print(f"[warn] {url} 第{attempt+1}次失败: {type(e).__name__} {e}")
            if attempt == retries - 1:
                raise


def _save(r, dest, start):
    mode = "ab" if start else "wb"
    total = int(r.headers.get("Content-Length", 0)) + start
    done = start
    with open(dest, mode) as f:
        for chunk in r.iter_content(1 << 20):
            if not chunk:
                continue
            f.write(chunk)
            done += len(chunk)
            if total:
                pct = done * 100.0 / total
                print(f"\r  {os.path.basename(dest)}: {done/1e6:.1f}/{total/1e6:.1f} MB ({pct:.1f}%)", end="")
    print()


def main():
    os.makedirs(MODELS_DIR, exist_ok=True)
    which = sys.argv[1] if len(sys.argv) > 1 else "all"

    if which in ("all", "llm"):
        dest = os.path.join(MODELS_DIR, GGUF_NAME)
        print(f"[download] LLM -> {dest}")
        download(GGUF_URL, dest)

    if which in ("all", "embed"):
        for f in EMB_FILES:
            url = f"{MS}/models/{EMB_REPO}/resolve/master/{f}"
            dest = os.path.join(MODELS_DIR, "bge-small-zh-v1.5", f)
            print(f"[download] {f}")
            download(url, dest)

    print("[done] 模型下载完成")


if __name__ == "__main__":
    main()
