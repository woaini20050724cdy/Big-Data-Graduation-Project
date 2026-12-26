# -*- coding: utf-8 -*-
"""回归：补采报告在有失败请求时应统计原因（most_common 返回 (原因, 次数) 元组）。"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "crawl_keywords_mod", ROOT / "scripts" / "crawl_keywords.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_report_counts_failure_reasons(tmp_path):
    mod = _load_module()
    mod.RUNS_DIR = str(tmp_path / "runs")
    mod.REPORT_DIR = str(tmp_path / "reports")
    rep = {
        "run_id": "kw_test_failures",
        "started_at": "2026-12-25 16:00:00",
        "finished_at": "2026-12-25 16:00:10",
        "elapsed_s": 10,
        "plan": {
            "profiles": ["campus_life"],
            "keywords": [{"keyword": "宿舍"}],
            "hosts": ["*.njupt.edu.cn"],
            "stats": {"page_candidates": 5, "file_candidates": 0},
            "max_pages": 120,
            "max_depth": 2,
        },
        "fetch": {
            "pages_ok": 3,
            "pages_rejected": 0,
            "files_ok": 0,
            "files_rejected": 0,
            "failures": [
                {"url": "https://a", "reason": "HTTP 404"},
                {"url": "https://b", "reason": "HTTP 404"},
                {"url": "https://c", "reason": "HTTP 500"},
            ],
        },
        "index": {"ran": False},
        "audit": {"ran": False},
    }
    md_path = mod._write_report(rep)
    text = Path(md_path).read_text(encoding="utf-8")
    assert "失败请求 3" in text
    assert "HTTP 404 ×2" in text
    assert "HTTP 500" in text
    assert Path(rep["report_md"]).exists()
    assert Path(rep["run_json"]).exists()
