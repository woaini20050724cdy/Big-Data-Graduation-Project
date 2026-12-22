# -*- coding: utf-8 -*-
"""重解析“PDF 被当 HTML 保存”的条目：按 URL 重新下载 PDF，用 fitz 抽文本。"""
import json
import os
import sys

import requests

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402

requests.packages.urllib3.disable_warnings()


def load(path):
    rows = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def main():
    manifest = load(os.path.join(config.RAW_DIR, "manifest.jsonl"))
    targets = []
    for m in manifest:
        if (m.get("type") or "").lower() != "html":
            continue
        p = os.path.join(config.RAW_DIR, (m.get("file") or "").replace("/", os.sep))
        if not os.path.exists(p):
            continue
        with open(p, "rb") as f:
            head = f.read(8)
        if head.startswith(b"%PDF"):
            targets.append((m, p))
    print(f"[pdf-reparse] 待处理 {len(targets)} 个", flush=True)

    ok, chars, failed = 0, 0, 0
    for i, (m, txt) in enumerate(targets, 1):
        url = m.get("url") or ""
        try:
            r = requests.get(url, timeout=90, verify=False, stream=True)
            r.raise_for_status()
            data = b""
            for chunk in r.iter_content(1 << 16):
                data += chunk
                if len(data) > 120 * 1024 * 1024:
                    raise RuntimeError("PDF >120MB，跳过")
            import fitz
            doc = fitz.open(stream=data, filetype="pdf")
            text = "\n".join(page.get_text() for page in doc)
            doc.close()
            if len(text.strip()) >= 50:
                with open(txt, "w", encoding="utf-8") as f:
                    f.write(text)
                ok += 1
                chars += len(text)
                print(f"[{i}/{len(targets)}] OK {len(text)} chars {os.path.basename(txt)}", flush=True)
            else:
                failed += 1
                print(f"[{i}/{len(targets)}] EMPTY {os.path.basename(txt)}", flush=True)
        except Exception as e:
            failed += 1
            print(f"[{i}/{len(targets)}] FAIL {type(e).__name__}: {e} {url}", flush=True)

    out = os.path.join(config.REPORT_DIR, "pdf_reparse.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"targets": len(targets), "ok": ok, "chars": chars, "failed": failed},
                  f, ensure_ascii=False, indent=2)
    print(json.dumps({"targets": len(targets), "ok": ok, "chars": chars, "failed": failed},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
