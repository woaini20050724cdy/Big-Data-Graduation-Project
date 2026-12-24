# -*- coding: utf-8 -*-
"""一致性测试：数据/条件变化后，答案与缓存必须跟着变（不允许旧答案长期驻留）。"""
import json
import os
import sys
import tempfile
import time
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.services.answer_cache import AnswerCache  # noqa: E402
from app.services.structured_service import structured_answer  # noqa: E402
import config  # noqa: E402
import src.structured as S  # noqa: E402


class YearConditionTest(unittest.TestCase):
    def test_teacher_ratio_rejects_uncovered_year(self):
        r = structured_answer("根据2025学年报告的专任、外聘及折合教师人数，"
                              "反推外聘折算系数，再复算师生比。")
        self.assertIsNotNone(r)
        self.assertTrue(r["insufficient"])
        self.assertIn("2023-2024", r["answer"])
        self.assertIn("2025", r["answer"])
        self.assertNotIn("16.38", r["answer"])

    def test_teacher_ratio_answers_covered_year(self):
        r = structured_answer("根据2023-2024学年报告的专任、外聘及折合教师人数，"
                              "反推外聘折算系数，再复算师生比。")
        self.assertIsNotNone(r)
        self.assertFalse(r["insufficient"])
        self.assertIn("16.38", r["answer"])

    def test_fee_rejects_other_year(self):
        r = structured_answer("2025年学费多少")
        self.assertIsNotNone(r)
        self.assertTrue(r["insufficient"])
        self.assertIn("2026", r["answer"])

    def test_fee_accepts_2026(self):
        r = structured_answer("按2026年章程，工科优势学科四年含住宿费")
        self.assertIsNotNone(r)
        self.assertFalse(r["insufficient"])
        self.assertIn("31520", r["answer"])

    def test_year_helper(self):
        self.assertEqual(S.query_years("2025学年报告"), {2025})
        self.assertEqual(S.query_years("2023—2024学年报告"), {2023, 2024})
        self.assertTrue(S.year_ok({2023, 2024}, "2023-2024"))
        self.assertFalse(S.year_ok({2025}, "2023-2024"))


class AnswerCacheTest(unittest.TestCase):
    def test_key_changes_with_knowledge_version(self):
        k1 = AnswerCache.make_key("生师比", "idx1", "api:x", "s:aaa")
        k2 = AnswerCache.make_key("生师比", "idx1", "api:x", "s:bbb")
        self.assertNotEqual(k1, k2)
        self.assertEqual(k1, AnswerCache.make_key(" 生师比 ", "idx1", "api:x", "s:aaa"))

    def test_ttl_expiry(self):
        c = AnswerCache(maxsize=8, ttl_s=0.05)
        k = c.make_key("q", "v", "b")
        c.put(k, {"answer": "a"})
        self.assertIsNotNone(c.get(k))
        time.sleep(0.08)
        self.assertIsNone(c.get(k))
        self.assertEqual(c.stats()["expired"], 1)


class StructuredVersionTest(unittest.TestCase):
    def test_data_version_tracks_file_change(self):
        tmp = tempfile.mkdtemp(prefix="njupt_sver_")
        orig_dir, orig_ttl = config.STRUCTURED_DIR, S._VER_TTL_S
        orig_seen = S._SEEN_VER
        try:
            config.STRUCTURED_DIR = tmp
            S._VER_TTL_S = 0.0
            with open(os.path.join(tmp, "a.json"), "w", encoding="utf-8") as f:
                json.dump({"x": 1}, f)
            v1 = S.data_version(force=True)
            S.ensure_fresh()  # 首次建立基线
            with open(os.path.join(tmp, "a.json"), "w", encoding="utf-8") as f:
                json.dump({"x": 2, "y": 3}, f)
            v2 = S.data_version(force=True)
            self.assertNotEqual(v1, v2)
            self.assertTrue(S.ensure_fresh())
            self.assertFalse(S.ensure_fresh())
        finally:
            config.STRUCTURED_DIR = orig_dir
            S._VER_TTL_S = orig_ttl
            S._SEEN_VER = orig_seen
            S.reset_caches()


if __name__ == "__main__":
    unittest.main()
