# -*- coding: utf-8 -*-
"""恢复未解析附件：docx / doc（Word COM）/ xls / pdf（含被当 HTML 的 PDF）。

只重写 data/raw/files（或 pages）下的 .txt，不直接改索引；完成后统一 build_index。
"""
import argparse
import json
import os
import re
import sys
import time
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402
from src.crawler import extract_file_text  # noqa: E402

PH = re.compile(r"^\[(文件解析失败|无法解析旧版|PDF 过大已跳过解析)")


def load_jsonl(path):
    rows = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def is_bad_txt(path):
    if not os.path.exists(path):
        return True
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        t = f.read()
    return len(t.strip()) < 20 or bool(PH.match(t.strip()))


def docx_text(path):
    try:
        from docx import Document
        d = Document(path)
        parts = [p.text for p in d.paragraphs]
        for tbl in d.tables:
            for row in tbl.rows:
                parts.append("\t".join(c.text for c in row.cells))
        return "\n".join(x for x in parts if x.strip())
    except Exception:
        try:
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
            xml = re.sub(r"</w:p>", "\n", xml)
            return re.sub(r"<[^>]+>", "", xml)
        except Exception:
            return ""


def word_text_batch(items):
    """items: [(binary, txt)]；返回 {binary: text}。"""
    out = {}
    try:
        import pythoncom
        import win32com.client
    except Exception as e:
        print(f"[doc][skip] 缺少 win32com: {e}")
        return out
    pythoncom.CoInitialize()
    app = None
    try:
        app = win32com.client.DispatchEx("Word.Application")
        app.Visible = False
        app.DisplayAlerts = 0
        try:
            app.Options.ConfirmConversions = False
        except Exception:
            pass
        for i, (binary, txt) in enumerate(items, 1):
            doc = None
            try:
                doc = app.Documents.Open(binary, ConfirmConversions=False,
                                          ReadOnly=True, AddToRecentFiles=False)
                text = doc.Content.Text or ""
                text = text.replace("\r", "\n").replace("\x07", "\t").replace("\x0c", "\n")
                out[binary] = text.strip()
            except Exception as e:
                print(f"[doc][warn] {os.path.basename(binary)}: {type(e).__name__} {e}")
            finally:
                try:
                    if doc is not None:
                        doc.Close(SaveChanges=0)
                except Exception:
                    pass
            if i % 10 == 0:
                print(f"[doc] {i}/{len(items)}", flush=True)
    finally:
        try:
            if app is not None:
                app.Quit()
        except Exception:
            pass
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--types", default="docx,pdf,doc,xls")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    types = {x.strip() for x in args.types.split(",") if x.strip()}

    manifest = load_jsonl(os.path.join(config.RAW_DIR, "manifest.jsonl"))
    targets = []
    for m in manifest:
        typ = (m.get("type") or "").lower()
        if typ not in types:
            continue
        txt = os.path.join(config.RAW_DIR, (m.get("file") or "").replace("/", os.sep))
        if not txt.lower().endswith(".txt"):
            continue
        binary = txt[:-4]
        if not os.path.exists(binary):
            continue
        if not is_bad_txt(txt):
            continue
        targets.append((typ, m, binary, txt))
    if args.limit:
        targets = targets[:args.limit]
    print(f"[recover] 待处理 {len(targets)} 个附件", flush=True)

    stats = {"recovered": 0, "chars": 0, "failed": 0, "skipped": 0, "by_type": {}}
    doc_items = []
    for typ, m, binary, txt in targets:
        if typ == "doc":
            doc_items.append((binary, txt))
            continue
        try:
            if typ == "docx":
                text = docx_text(binary)
            else:
                text = extract_file_text(binary)
            if text and len(text.strip()) >= 20 and not PH.match(text.strip()):
                with open(txt, "w", encoding="utf-8") as f:
                    f.write(text)
                stats["recovered"] += 1
                stats["chars"] += len(text)
                stats["by_type"][typ] = stats["by_type"].get(typ, 0) + 1
            else:
                stats["skipped"] += 1
        except Exception as e:
            stats["failed"] += 1
            print(f"[recover][warn] {os.path.basename(binary)}: {type(e).__name__} {e}")

    if doc_items:
        print(f"[doc] Word COM 转换 {len(doc_items)} 个 .doc ...", flush=True)
        texts = word_text_batch(doc_items)
        for binary, txt in doc_items:
            text = texts.get(binary, "")
            if len(text.strip()) >= 20:
                with open(txt, "w", encoding="utf-8") as f:
                    f.write(text)
                stats["recovered"] += 1
                stats["chars"] += len(text)
                stats["by_type"]["doc"] = stats["by_type"].get("doc", 0) + 1
            else:
                stats["failed"] += 1

    out = os.path.join(config.REPORT_DIR, "attachment_recovery.json")
    os.makedirs(config.REPORT_DIR, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"[recover] -> {out}")


if __name__ == "__main__":
    main()
