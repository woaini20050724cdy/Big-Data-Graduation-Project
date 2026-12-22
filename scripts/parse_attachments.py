# -*- coding: utf-8 -*-
"""附件正文解析（只解析，不编码、不写索引）。

支持：docx / xls / xlsx / pdf / pptx；doc 需 LibreOffice/antiword/Word COM，
Windows 上推荐用 scripts/parse_doc_wps.ps1（WPS COM，批量稳定）。
只改写 data/raw/**/*.txt，绝不 import embedding/retriever，不触碰 data/index。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from collections import Counter, defaultdict

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402  （会把 vendor/ 加入 sys.path，xlrd 可用）

PH = re.compile(r"^\[(文件解析失败|无法解析旧版|PDF 过大已跳过解析)")
CJK = re.compile(r"[\u4e00-\u9fff]")
SOFFICE_CANDS = [
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    r"D:\Program Files\LibreOffice\program\soffice.exe",
    r"D:\LibreOffice\program\soffice.exe",
]


def load_manifest():
    path = os.path.join(config.RAW_DIR, "manifest.jsonl")
    rows = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def binary_of(entry):
    rel = entry.get("file") or ""
    txt = os.path.join(config.RAW_DIR, rel.replace("/", os.sep))
    if not txt.lower().endswith(".txt"):
        return None, None
    binary = txt[:-4]
    if not os.path.exists(binary):
        return None, None
    return binary, txt


def is_placeholder(text):
    return bool(PH.match((text or "").strip()))


def bad_txt(path):
    if not os.path.exists(path):
        return True
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        t = f.read()
    return len(t.strip()) < 50 or is_placeholder(t)


def normalize(text):
    t = (text or "").replace("\r", "\n").replace("\x07", "\t").replace("\x0c", "\n")
    t = re.sub(r"[ \t\u3000]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def quality_ok(text):
    t = (text or "").strip()
    if len(t) < 50 or is_placeholder(t):
        return False
    printable = sum(1 for ch in t if ch.isprintable() or ch in "\n\t")
    return printable / max(1, len(t)) >= 0.8


# ---------------- docx ----------------
def parse_docx(path):
    try:
        from docx import Document
        d = Document(path)
        parts = [p.text for p in d.paragraphs]
        for tbl in d.tables:
            for row in tbl.rows:
                parts.append("\t".join(c.text for c in row.cells))
        return normalize("\n".join(x for x in parts if x.strip()))
    except Exception:
        try:
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
            xml = re.sub(r"</w:p>", "\n", xml)
            return normalize(re.sub(r"<[^>]+>", "", xml))
        except Exception as e:
            raise RuntimeError(f"docx 解析失败: {e}")


# ---------------- xls ----------------
def parse_xls(path):
    try:
        import xlrd
        book = xlrd.open_workbook(path, on_demand=True)
        parts = []
        for sh in book.sheets():
            parts.append(f"== 工作表 {sh.name} ==")
            for r in range(sh.nrows):
                vals = []
                for c in range(sh.ncols):
                    v = sh.cell_value(r, c)
                    if isinstance(v, float) and v.is_integer():
                        v = int(v)
                    vals.append(str(v).strip())
                line = "\t".join(vals).rstrip("\t")
                if line.strip():
                    parts.append(line)
        book.release_resources()
        return normalize("\n".join(parts))
    except Exception as e:
        raise RuntimeError(f"xls 解析失败（需 xlrd）: {e}")


def parse_xlsx(path):
    try:
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        parts = []
        for ws in wb.worksheets:
            parts.append(f"== 工作表 {ws.title} ==")
            for row in ws.iter_rows(values_only=True):
                vals = ["" if v is None else str(v) for v in row]
                line = "\t".join(vals).rstrip("\t")
                if line.strip():
                    parts.append(line)
        wb.close()
        return normalize("\n".join(parts))
    except Exception as e:
        raise RuntimeError(f"xlsx 解析失败: {e}")


# ---------------- pdf ----------------
def parse_pdf(path):
    try:
        import fitz
        doc = fitz.open(path)
        text = "\n".join(page.get_text() for page in doc)
        doc.close()
        return normalize(text)
    except Exception as e:
        raise RuntimeError(f"pdf 解析失败: {e}")


# ---------------- doc ----------------
def find_soffice():
    for p in SOFFICE_CANDS:
        if os.path.exists(p):
            return p
    return shutil.which("soffice")


def parse_doc_libreoffice(path, timeout=180):
    so = find_soffice()
    if not so:
        raise RuntimeError("未找到 LibreOffice（soffice）")
    outdir = os.path.join(config.RAW_DIR, "converted")
    os.makedirs(outdir, exist_ok=True)
    profile = os.path.join(outdir, "lo_profile")
    os.makedirs(profile, exist_ok=True)
    env = dict(os.environ)
    env["HOME"] = outdir
    cmd = [so, "--headless", "--nologo", "--nofirststartwizard",
           f"-env:UserInstallation={os.path.abspath(profile).replace(os.sep, '/')}",
           "--convert-to", "docx", "--outdir", outdir, path]
    subprocess.run(cmd, env=env, timeout=timeout,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stem = os.path.splitext(os.path.basename(path))[0]
    converted = os.path.join(outdir, stem + ".docx")
    if not os.path.exists(converted):
        raise RuntimeError("LibreOffice 转换后未找到 docx")
    return parse_docx(converted)


def parse_doc_antiword(path):
    exe = shutil.which("antiword")
    if not exe:
        raise RuntimeError("未找到 antiword")
    r = subprocess.run([exe, "-w", "0", path], timeout=60,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise RuntimeError(f"antiword 退出码 {r.returncode}")
    raw = r.stdout
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return normalize(raw.decode(enc))
        except UnicodeDecodeError:
            continue
    return normalize(raw.decode("utf-8", "ignore"))


def parse_doc_word(path):
    try:
        import pythoncom
        import win32com.client
    except Exception as e:
        raise RuntimeError(f"缺少 pywin32: {e}")
    pythoncom.CoInitialize()
    app = None
    try:
        app = win32com.client.DispatchEx("Word.Application")
        app.Visible = False
        app.DisplayAlerts = 0
        doc = app.Documents.Open(path, ConfirmConversions=False, ReadOnly=True,
                                 AddToRecentFiles=False)
        text = doc.Content.Text or ""
        doc.Close(SaveChanges=0)
        return normalize(text)
    finally:
        try:
            if app is not None:
                app.Quit()
        except Exception:
            pass
        pythoncom.CoUninitialize()


def parse_doc_wps(path):
    """用 WPS 文字 COM（KWPS.Application）读取 .doc；本机 WPS 12 可用。"""
    try:
        import pythoncom
        import win32com.client
    except Exception as e:
        raise RuntimeError(f"缺少 pywin32: {e}")
    pythoncom.CoInitialize()
    app = None
    try:
        app = win32com.client.DispatchEx("KWPS.Application")
        app.Visible = False
        app.DisplayAlerts = 0
        doc = app.Documents.Open(path, False, True)
        text = doc.Content.Text or ""
        doc.Close(0)
        return normalize(text)
    finally:
        try:
            if app is not None:
                app.Quit()
        except Exception:
            pass
        pythoncom.CoUninitialize()


def parse_doc(path, engine="auto"):
    errors = []
    order = ["libreoffice", "antiword", "word"] if engine == "auto" else [engine]
    for eng in order:
        try:
            if eng == "libreoffice":
                return parse_doc_libreoffice(path), "libreoffice"
            if eng == "antiword":
                return parse_doc_antiword(path), "antiword"
            if eng == "word":
                return parse_doc_word(path), "word"
        except Exception as e:
            errors.append(f"{eng}: {e}")
    raise RuntimeError("；".join(errors) or "无可用 .doc 引擎")


# ---------------- pptx ----------------
def parse_pptx(path):
    try:
        from pptx import Presentation
        prs = Presentation(path)
        parts = []
        for i, slide in enumerate(prs.slides, 1):
            parts.append(f"== 幻灯片 {i} ==")
            for shape in slide.shapes:
                if hasattr(shape, "text") and shape.text.strip():
                    parts.append(shape.text)
        return normalize("\n".join(parts))
    except Exception as e:
        raise RuntimeError(f"pptx 解析失败: {e}")


PARSERS = {
    "docx": parse_docx,
    "xlsx": parse_xlsx,
    "xls": parse_xls,
    "pdf": parse_pdf,
    "pptx": parse_pptx,
}


def summarize(manifest, types):
    """从 manifest + 现有 .txt 汇总最终状态（不解析、不写索引）。"""
    stats = defaultdict(Counter)
    chars = defaultdict(int)
    for m in manifest:
        typ = (m.get("type") or "").lower()
        if typ not in types:
            continue
        binary, txt = binary_of(m)
        if not binary:
            stats[typ]["missing_binary"] += 1
            continue
        if not os.path.exists(txt):
            stats[typ]["missing_txt"] += 1
            continue
        with open(txt, "r", encoding="utf-8", errors="ignore") as f:
            t = f.read()
        if is_placeholder(t):
            stats[typ]["placeholder"] += 1
        elif len(t.strip()) < 50:
            stats[typ]["short"] += 1
        else:
            stats[typ]["good"] += 1
            chars[typ] += len(t)
    print(f"[summary] soffice={find_soffice()} antiword={shutil.which('antiword')}")
    print(f"{'类型':8s} {'good':>6s} {'placeholder':>12s} {'short':>6s} "
          f"{'missing':>8s} {'chars':>10s}")
    for typ in sorted(stats):
        s = stats[typ]
        print(f"{typ:8s} {s['good']:6d} {s['placeholder']:12d} {s['short']:6d} "
              f"{s['missing_binary']+s['missing_txt']:8d} {chars[typ]:10d}")
    payload = {"by_type": {k: dict(v) for k, v in stats.items()},
               "chars": dict(chars),
               "soffice": find_soffice(),
               "antiword": shutil.which("antiword")}
    os.makedirs(config.REPORT_DIR, exist_ok=True)
    with open(os.path.join(config.REPORT_DIR, "attachment_status.json"), "w",
              encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    lines = ["# 附件解析状态", "", "| 类型 | good | placeholder | short | missing | chars |",
             "|---|---:|---:|---:|---:|---:|"]
    for typ in sorted(stats):
        s = stats[typ]
        lines.append(f"| {typ} | {s['good']} | {s['placeholder']} | {s['short']} | "
                     f"{s['missing_binary']+s['missing_txt']} | {chars[typ]} |")
    lines += ["", f"- soffice: `{find_soffice()}`", f"- antiword: `{shutil.which('antiword')}`",
              "- 本汇总不写 data/index；确认后再运行 build_index.py。"]
    with open(os.path.join(config.REPORT_DIR, "attachment_status.md"), "w",
              encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"[summary] -> {os.path.join(config.REPORT_DIR, 'attachment_status.md')}")


def main():
    ap = argparse.ArgumentParser(description="附件正文解析（不编码、不写索引）")
    ap.add_argument("--types", default="doc,docx,xls,xlsx,pdf,ppt,pptx")
    ap.add_argument("--engine", default="auto", choices=["auto", "libreoffice", "antiword", "word"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--summary", action="store_true", help="只汇总最终状态")
    ap.add_argument("--report", default=os.path.join(config.REPORT_DIR, "attachment_parse.json"))
    args = ap.parse_args()

    types = {x.strip().lower() for x in args.types.split(",") if x.strip()}
    manifest = load_manifest()
    if args.summary:
        summarize(manifest, types)
        return
    targets = []
    for m in manifest:
        typ = (m.get("type") or "").lower()
        if typ not in types:
            continue
        binary, txt = binary_of(m)
        if not binary:
            continue
        if not args.force and not bad_txt(txt):
            continue
        targets.append((typ, m, binary, txt))
    if args.limit:
        targets = targets[:args.limit]

    print(f"[parse] 待处理 {len(targets)} 个附件；类型={sorted(types)}；"
          f"引擎={args.engine}；dry_run={args.dry_run}", flush=True)
    print(f"[parse] soffice={find_soffice()} antiword={shutil.which('antiword')}", flush=True)

    stats = {"total": len(targets), "ok": 0, "failed": 0, "skipped": 0,
             "chars": 0, "by_type": defaultdict(Counter),
             "failures": [], "engines": Counter()}
    for i, (typ, m, binary, txt) in enumerate(targets, 1):
        if args.dry_run:
            engine = ""
            if typ == "doc":
                engine = "libreoffice" if find_soffice() else ("antiword" if shutil.which("antiword") else "none")
            print(f"[{i}/{len(targets)}] {typ} {os.path.basename(binary)} engine={engine or '-'}", flush=True)
            continue
        try:
            if typ == "doc":
                text, eng = parse_doc(binary, args.engine)
                stats["engines"][eng] += 1
            elif typ == "pptx":
                text, eng = parse_pptx(binary), "pptx"
            elif typ == "ppt":
                raise RuntimeError("旧版 .ppt 需先转 .pptx（当前无文件）")
            else:
                parser = PARSERS.get(typ)
                if parser is None:
                    raise RuntimeError(f"不支持的扩展名 {typ}")
                text, eng = parser(binary), typ
            if not quality_ok(text):
                stats["failed"] += 1
                stats["by_type"][typ]["failed"] += 1
                stats["failures"].append({"file": os.path.basename(binary), "type": typ,
                                          "error": "quality_gate/empty"})
                print(f"[{i}/{len(targets)}] FAIL {typ} {os.path.basename(binary)} (empty/quality)", flush=True)
                continue
            if os.path.exists(txt):
                shutil.copy2(txt, txt + ".bak")
            with open(txt, "w", encoding="utf-8") as f:
                f.write(text)
            stats["ok"] += 1
            stats["chars"] += len(text)
            stats["by_type"][typ]["ok"] += 1
            print(f"[{i}/{len(targets)}] OK {typ} {len(text)} chars {os.path.basename(binary)}", flush=True)
        except Exception as e:
            stats["failed"] += 1
            stats["by_type"][typ]["failed"] += 1
            stats["failures"].append({"file": os.path.basename(binary), "type": typ,
                                      "error": str(e)[:300]})
            print(f"[{i}/{len(targets)}] FAIL {typ} {type(e).__name__}: {e}", flush=True)

    if not args.dry_run:
        os.makedirs(os.path.dirname(args.report), exist_ok=True)
        payload = dict(stats)
        payload["by_type"] = {k: dict(v) for k, v in stats["by_type"].items()}
        payload["engines"] = dict(stats["engines"])
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"[parse] 成功 {stats['ok']} / 失败 {stats['failed']} / 字符 {stats['chars']}")
        print(f"[parse] 报告：{args.report}")
        print("[parse] 注意：本脚本未写 data/index；确认后再运行 build_index.py")


if __name__ == "__main__":
    main()
