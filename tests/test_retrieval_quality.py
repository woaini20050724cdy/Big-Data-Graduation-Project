# -*- coding: utf-8 -*-
"""数据采集/索引优化回归：URL 归属去重、PDF 清洗、超长条款拆分、查询扩展守卫、数值抽取。

不依赖索引与模型：全部为纯函数级验证。
"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)


def test_url_key_strips_alias_segment():
    from src.discover import _url_key
    a = _url_key("https://yzb.njupt.edu.cn/_t632/2026/0304/c7800a297362/page.htm")
    b = _url_key("http://yzb.njupt.edu.cn/2026/0304/c7800a297362/page.htm")
    assert a == b
    # 非别名路径不受影响
    c = _url_key("https://jwc.njupt.edu.cn/2024/0101/c1536a1/page.htm")
    assert "/_t" not in c and c.startswith("http://")


def test_pdf_clean_removes_page_marks_and_flattens():
    from src.preprocess import clean_pdf_text
    raw = ("·I·\n南邮精神：信达天下\n第一条\n“信达天下”的“信”一是“诚信”，\n"
           "泛指美德，南邮人\n以良好的信用享誉世界\n·81·\n第二条 本规定适用于普通高等学校\n")
    out = clean_pdf_text(raw)
    assert "·I·" not in out and "·81·" not in out
    assert "南邮人" in out and "南邮人\n以" not in out
    assert "第二条" in out


def test_chunk_policy_splits_oversized_prefix():
    from src.preprocess import chunk_policy
    prefix = "".join(f"第{i}段说明文字，用于拼出很长的前言。" for i in range(120))  # ~2400 字
    text = prefix + "\n第一条 学生应当遵守校纪校规。\n第二条 本办法自发布之日起施行。"
    chunks = chunk_policy(text, doc_title="测试办法")
    assert chunks, "应产出至少一块"
    lens = [len(t) for t, _ in chunks]
    assert max(lens) <= 1200, f"超长前言未被拆分：max={max(lens)}"
    assert any("本办法自发布之日起施行" in t for t, _ in chunks)


def test_expand_query_skips_overview_for_policy_question():
    from src.retriever import expand_query
    q = "南京邮电大学推免（保研）的条件和流程是什么"
    ex = expand_query(q)
    assert "简介" not in ex and "概况" not in ex
    # 概述类问题仍保留同义扩展
    assert "简介" in expand_query("南京邮电大学是什么类型的大学")


def test_numeric_extract_skips_year_and_prefers_total():
    from src.rag import numeric_extract
    ctx = ("南京邮电大学关于接收2026年推荐免试攻读研究生（含直博生）的通知\n"
           "南京邮电大学2026年硕士推免生拟录取人数统计\n总计 375")
    out = numeric_extract("2026年接收推免生多少人", ctx)
    assert out and "375" in out and "接收2026" not in out
    # 普通“主题词+数字”仍可用
    assert numeric_extract("专任教师有多少人", "学校现有专任教师2400余人。")


def test_embed_text_prepends_title_once():
    from src.retriever import embed_text
    doc = {"title": "南京邮电大学2026年硕士推免生拟录取人数统计", "text": "总计 375"}
    t = embed_text(doc)
    assert t.startswith(doc["title"]) and "总计 375" in t
    # 正文已以标题开头时不重复拼接
    body_doc = {"title": "学校简介", "text": "学校简介 南京邮电大学位于……"}
    assert embed_text(body_doc) == body_doc["text"]
