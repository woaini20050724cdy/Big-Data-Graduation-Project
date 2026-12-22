# -*- coding: utf-8 -*-
"""数据采集 / 处理 / 索引流水线编排器（可选附加功能）。

把开发期用到的脚本串成可复现的阶段，避免逐个记命令；不参与问答主链路。

用法：
    python scripts/run_data_pipeline.py --list
    python scripts/run_data_pipeline.py all
    python scripts/run_data_pipeline.py index
    python scripts/run_data_pipeline.py audit --dry-run
"""
import argparse
import os
import shutil
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
SOFFICE_CANDS = [
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    r"D:\Program Files\LibreOffice\program\soffice.exe",
    r"D:\LibreOffice\program\soffice.exe",
]


def has_doc_engine():
    if shutil.which("soffice") or shutil.which("antiword"):
        return True
    return any(os.path.exists(p) for p in SOFFICE_CANDS)

# stage -> [(脚本, 参数), ...]
STAGES = {
    "repair": [("rebuild_manifest.py", [])],
    "crawl": [("crawl_njupt_full.py", [])],
    "targeted": [("crawl_targeted.py", ["--max-pages", "200"])],
    "admission": [("crawl_admission.py", [])],
    "recover": [
        ("parse_attachments.py", ["--types", "docx,pdf,xls,xlsx"]),
        ("reparse_pdf_html.py", []),
    ],
    "doc": [
        ("parse_attachments.py", ["--types", "doc", "--engine", "libreoffice"]),
    ],
    "doc_wps": [
        ("parse_doc_wps.ps1", []),
    ],
    "index": [
        ("build_index.py", []),
        ("clean_index.py", []),
    ],
    "audit": [
        ("data_audit.py", []),
        ("coverage_audit.py", []),
        ("crawl_coverage.py", []),
    ],
}

ORDER = ["repair", "crawl", "targeted", "admission", "recover", "index", "audit"]


def run_stage(name, dry=False, keep_going=False):
    steps = STAGES[name]
    if name == "doc" and not has_doc_engine():
        print("\n=== stage: doc ===")
        print("[skip] 未找到 LibreOffice/antiword；.doc 需先安装转换器", flush=True)
        return 0
    print(f"\n=== stage: {name} ({len(steps)} step) ===", flush=True)
    for script, args in steps:
        path = os.path.join(BASE, "scripts", script)
        if not os.path.exists(path):
            print(f"[skip] 缺少脚本 {path}", flush=True)
            if not keep_going:
                return 1
            continue
        if script.lower().endswith(".ps1"):
            cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                   "-File", path] + args
        else:
            cmd = [PY, path] + args
        print("$ " + " ".join(cmd), flush=True)
        if dry:
            continue
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        t0 = time.time()
        rc = subprocess.run(cmd, cwd=BASE, env=env).returncode
        print(f"[{name}] {script} 退出码 {rc}，耗时 {time.time()-t0:.1f}s", flush=True)
        if rc != 0 and not keep_going:
            return rc
    return 0


def main():
    ap = argparse.ArgumentParser(description="数据采集/处理/索引流水线（可选）")
    ap.add_argument("stage", nargs="?", choices=ORDER + ["doc", "doc_wps", "all"], help="要执行的阶段")
    ap.add_argument("--list", action="store_true", help="列出阶段与步骤")
    ap.add_argument("--dry-run", action="store_true", help="只打印命令，不执行")
    ap.add_argument("--keep-going", action="store_true", help="单步失败后继续")
    args = ap.parse_args()

    if args.list or not args.stage:
        print("可用阶段（按推荐顺序）：")
        for s in ORDER:
            print(f"  {s:10s} " + "；".join(f"{f} {' '.join(a)}".strip() for f, a in STAGES[s]))
        print("\n单独执行（需额外依赖）：")
        for s in STAGES:
            if s not in ORDER:
                print(f"  {s:10s} " + "；".join(f"{f} {' '.join(a)}".strip() for f, a in STAGES[s]))
        print("\n示例：python scripts/run_data_pipeline.py index")
        return 0

    stages = ORDER if args.stage == "all" else [args.stage]
    rc = 0
    for s in stages:
        rc = run_stage(s, dry=args.dry_run, keep_going=args.keep_going)
        if rc != 0 and not args.keep_going:
            print(f"[pipeline] 在阶段 {s} 失败，停止", flush=True)
            return rc
    print("\n[pipeline] 完成", flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
