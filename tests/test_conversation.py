# -*- coding: utf-8 -*-
"""对话存储层测试：建会话 → 追加 2 轮 → load_turns → export_markdown。"""
import os
import sys
import tempfile
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import config  # noqa: E402
import src.conversation as C  # noqa: E402


class ConversationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.join(BASE, "data", "_convtest")
        os.makedirs(cls.tmp, exist_ok=True)
        cls._orig_db = config.CONV_DB_PATH
        cls._orig_export = config.CONV_EXPORT_DIR
        config.CONV_DB_PATH = os.path.join(cls.tmp, "test.db")
        config.CONV_EXPORT_DIR = os.path.join(cls.tmp, "export")
        try:
            if C._CONN is not None:
                C._CONN.close()
        except Exception:
            pass
        C._CONN = None  # 强制重连到临时库

    @classmethod
    def tearDownClass(cls):
        try:
            if C._CONN is not None:
                C._CONN.close()
        except Exception:
            pass
        C._CONN = None
        config.CONV_DB_PATH = cls._orig_db
        config.CONV_EXPORT_DIR = cls._orig_export

    def test_create_append_load_export(self):
        cid = C.create_conversation("测试会话")
        self.assertTrue(cid.startswith("conv_"))

        c1 = C.new_context_id()
        self.assertEqual(C.append_turn(cid, "问题一？", c1), 1)
        C.finish_turn(c1, "答案一", sources=[{"title": "来源A", "url": "http://a"}])

        c2 = C.new_context_id()
        self.assertEqual(C.append_turn(cid, "问题二？", c2), 2)
        C.finish_turn(c2, "答案二", insufficient=True)

        turns = C.load_turns(cid)
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0]["question"], "问题一？")
        self.assertEqual(turns[0]["answer"], "答案一")
        self.assertEqual(turns[1]["seq"], 2)
        self.assertEqual(turns[1]["status"], "done")

        conv = C.get_conversation(cid)
        self.assertEqual(conv["turn_count"], 2)

        hist = C.get_history(cid, max_turns=4)
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[-1]["q"], "问题二？")
        self.assertEqual(hist[-1]["a"], "答案二")

        path = C.export_markdown(cid, os.path.join(self.tmp, "out.md"))
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("问题一？", text)
        self.assertIn("答案二", text)
        self.assertIn("来源A", text)
        self.assertIn("测试会话", text)

        C.delete_conversation(cid)
        self.assertEqual(C.load_turns(cid), [])
        self.assertIsNone(C.get_conversation(cid))

    def test_turn_limit(self):
        cid = C.create_conversation("上限测试")
        n = config.MAX_TURNS_PER_CONVERSATION
        for i in range(n):
            self.assertIsNotNone(C.append_turn(cid, f"q{i}"))
        self.assertIsNone(C.append_turn(cid, "overflow"))
        C.delete_conversation(cid)

    def test_rename_and_search(self):
        cid = C.create_conversation("旧标题")
        C.rename_conversation(cid, "南邮校区问题")
        self.assertEqual(C.get_conversation(cid)["title"], "南邮校区问题")
        hits = [c["id"] for c in C.search_conversations("校区")]
        self.assertIn(cid, hits)
        C.delete_conversation(cid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
