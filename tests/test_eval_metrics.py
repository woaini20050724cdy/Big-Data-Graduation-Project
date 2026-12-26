# -*- coding: utf-8 -*-
"""评估指标口径回归：来源命中（按引用）、OK/GAP/WRONG 判定、汇总、50 题题库完整性。"""
import json
import os

from src.evaluate import (cited_source_ids, judge_answer, normalize_url, score_case,
                          source_hit_detail, summarize)


def test_normalize_url_variants():
    a = normalize_url("https://www.njupt.edu.cn/17220/list.htm")
    b = normalize_url("http://njupt.edu.cn/17220/list.htm/")
    c = normalize_url("HTTPS://WWW.NJUPT.EDU.CN/17220/list.htm?from=home#top")
    assert a == b == c


def test_source_hit_prefers_cited_source():
    sources = [
        {"id": 1, "url": "https://a.example.edu.cn/1.htm", "title": "首页"},
        {"id": 2, "url": "http://lib.njupt.edu.cn/1379/list.htm", "title": "本馆简介"},
    ]
    expected = ["http://lib.njupt.edu.cn/1379/list.htm"]
    hit = source_hit_detail(sources, expected, "答案依据本馆简介[2]。")
    assert hit["hit"] is True and hit["basis"] == "cited" and hit["cited"] == [2]
    # 只引用了首页 → 不算命中（即便来源表里含期望页）
    miss = source_hit_detail(sources, expected, "答案依据首页[1]。")
    assert miss["hit"] is False and miss["basis"] == "cited"
    # 无引用编号 → 回退全部来源
    fallback = source_hit_detail(sources, expected, "答案没有引用编号。")
    assert fallback["hit"] is True and fallback["basis"] == "all"
    # 期望为空 → None（不进分母）
    assert source_hit_detail(sources, [], "任意") is None


def test_source_hit_alias():
    sources = [{"id": 1, "url": "https://jwc.njupt.edu.cn/2025/1229/c1770a295517/page.htm"}]
    hit = source_hit_detail(sources, ["https://jwc.njupt.edu.cn/x.pdf"],
                            "见[1]", aliases=["https://jwc.njupt.edu.cn/2025/1229/c1770a295517/page.htm"])
    assert hit and hit["hit"] is True


def test_cited_source_ids_dedup_sorted():
    assert cited_source_ids("见[2][1]，再[2]。") == [1, 2]


def test_judge_answer_three_way():
    item = {"expect": [["科技查新", "文献"]], "keywords": ["科技查新"]}
    assert judge_answer(item, "图书馆提供文献信息服务与科技查新[1]。")["verdict"] == "OK"
    assert judge_answer(item, "图书馆提供图书借阅。")["verdict"] == "WRONG"
    # 该答却拒答/声明资料不足 → WRONG（非 gap 题）
    assert judge_answer(item, "资料中未收录该信息，建议咨询图书馆。")["verdict"] == "WRONG"
    # gap 题如实说明 → GAP
    gap = {"gap_ok": True, "keywords": ["宿舍楼"]}
    assert judge_answer(gap, "资料中未收录各校区宿舍楼的栋数统计，建议咨询后勤管理处。")["verdict"] == "GAP"
    # 命中禁用词 → WRONG
    forb = {"expect": [["公办"]], "forbid": ["民办"]}
    assert judge_answer(forb, "该校是民办高校，也是公办。")["verdict"] == "WRONG"


def test_score_case_and_summarize():
    item = {
        "question": "q", "gold": "611分", "keywords": ["611"],
        "expect": [["611"]], "source_urls": ["https://a/x"],
    }
    m = score_case(item, "最低分611分[1]。", [{"id": 1, "url": "https://a/x"}])
    assert m["verdict"] == "OK" and m["source_hit"] is True
    assert m["num_match"] == 1.0
    m_bad = score_case(item, "最低分612分[1]。", [{"id": 1, "url": "https://a/x"}])
    assert m_bad["verdict"] == "WRONG" and m_bad["num_match"] == 0.0
    s = summarize([m, m_bad], total=2)
    assert s["ok_rate"] == 0.5 and s["wrong_rate"] == 0.5
    assert "f1" not in s and "insufficient" not in s


def test_testset_50_integrity():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "tests", "testset.json")
    data = json.load(open(path, encoding="utf-8"))
    assert len(data) == 50
    assert len({it["id"] for it in data}) == 50
    assert len({it["question"] for it in data}) == 50
    assert sum(1 for it in data if it.get("gap_ok")) == 5
    calc = [it for it in data if it.get("calc")]
    assert len(calc) == 10
    for it in data:
        assert it["question"] and it["gold"] and it["keywords"]
        if it.get("gap_ok"):
            assert it["source_urls"] == []
        else:
            assert it["source_urls"], it["id"]
            assert it.get("expect"), it["id"]


def test_citation_consistency():
    from src.evaluate import citation_metrics
    sources = [
        {"id": 1, "url": "https://a.example.edu.cn/x.htm"},
        {"id": 2, "url": "https://a.example.edu.cn/y.htm"},
    ]
    contexts = [
        {"url": "https://a.example.edu.cn/x.htm", "cite_id": 1, "text": "A"},
        {"url": "https://a.example.edu.cn/x.htm", "cite_id": 1, "text": "A2"},
        {"url": "https://a.example.edu.cn/y.htm", "cite_id": 2, "text": "B"},
    ]
    # 引用 [1][2] 合法、上下文 cite_id 一致
    m = citation_metrics("依据[1][2]回答。", sources, contexts)
    assert m["cite_ok"] is True and m["cite_invalid"] == 0
    # 引用越界 [3] → 不一致，无效引用计数 1
    bad = citation_metrics("依据[1][3]回答。", sources, contexts)
    assert bad["cite_ok"] is False and bad["cite_invalid"] == 1
    # 上下文块编号映射失效（cite_id=9 不在来源表）→ 不一致
    bad_ctx = citation_metrics("依据[1]。", sources,
                               [{"url": "https://a.example.edu.cn/x.htm", "cite_id": 9, "text": "A"}])
    assert bad_ctx["cite_ok"] is False
    # 结构化/缺口无引用无上下文 → 不计入
    assert citation_metrics("答案无引用。", sources[:1], None)["cite_ok"] is None
    # 机械抽取路径（answer_path=structured/numeric_extract）不产生 [n]，不拉低引用口径
    assert citation_metrics("研究生8000元", sources, contexts, applicable=False)["cite_ok"] is None
    m_mech = score_case({"question": "q", "gold": "8000", "keywords": ["8000"],
                         "expect": [["8000"]], "source_urls": ["https://a/x"]},
                        "8000元", sources, contexts=contexts, answer_path="numeric_extract")
    assert m_mech["cite_ok"] is None


def test_context_metrics_recall_precision():
    from src.evaluate import context_metrics
    item = {
        "question": "q", "keywords": ["科技查新", "文献传递"],
        "source_urls": ["http://lib.njupt.edu.cn/1379/list.htm"],
    }
    ctx = [
        {"url": "http://lib.njupt.edu.cn/1379/list.htm", "title": "本馆简介", "text": "本馆提供文献信息服务。"},
        {"url": "http://other.example.edu.cn/a", "title": "服务", "text": "提供科技查新与文献传递。"},
    ]
    m = context_metrics(item, ctx)
    assert m["ctx_recall"] == 1.0          # 两个要点词都出现在上下文
    assert m["ctx_precision"] == 1.0       # 一块来源命中 + 一块命中要点词
    assert m["ctx_chunks"] == 2 and m["ctx_rel"] == 2
    # 上下文全无关
    bad = context_metrics(item, [{"url": "http://other.example.edu.cn/b", "title": "新闻", "text": "校庆活动"}])
    assert bad["ctx_precision"] == 0.0 and bad["ctx_recall"] == 0.0
    # 未走检索/上下文路径 → None 不进分母
    assert context_metrics(item, None)["ctx_precision"] is None
    assert context_metrics({"gap_ok": True, "keywords": ["x"]}, ctx)["ctx_precision"] is None


def test_score_case_summarize_guardrail_metrics():
    item = {
        "question": "q", "gold": "611分", "keywords": ["611"],
        "expect": [["611"]], "source_urls": ["https://a/x"],
    }
    sources = [{"id": 1, "url": "https://a/x"}]
    contexts = [{"url": "https://a/x", "cite_id": 1, "title": "表", "text": "最低分 611 分"}]
    m = score_case(item, "最低分611分[1]。", sources, contexts=contexts, ttft_ms=520)
    assert m["verdict"] == "OK"
    assert m["ctx_recall"] == 1.0 and m["ctx_precision"] == 1.0
    assert m["cite_ok"] is True
    assert m["ttft_ms"] == 520.0
    s = summarize([m], total=1)
    assert s["ctx_n"] == 1 and s["citation_n"] == 1
    assert s["citation_consistency"] == 1.0
    assert "kw_cov" not in s and "source_utilization" not in s
    assert "source_util_n" not in s
    assert s["ttft_p50"] == 520.0 and s["ttft_p95"] == 520.0 and s["ttft_n"] == 1
    assert "hit_at_k" not in s and "mrr_at_k" not in s
    # 旧口径（无上下文/无 TTFT）不进护栏指标分母
    m_old = score_case(item, "最低分611分[1]。", sources)
    assert m_old["ctx_precision"] is None and m_old["ttft_ms"] is None
    s2 = summarize([m, m_old], total=2)
    assert s2["ctx_n"] == 1 and s2["ttft_n"] == 1


def test_ttft_percentiles():
    from src.evaluate import summarize
    metrics = [{"verdict": "OK", "ttft_ms": v} for v in (100, 200, 300, 400, 500, 600, 700, 800, 900, 1000)]
    s = summarize(metrics, total=10)
    assert s["ttft_p50"] == 500.0
    assert s["ttft_p95"] == 1000.0   # 最近秩法：ceil(0.95*10)=10 → 第 10 个
    assert s["ttft_n"] == 10


def test_keypoint_coverage_scoring():
    from src.evaluate import keypoint_coverage
    item = {"keywords": ["厚德", "弘毅", "求是", "笃行"], "expect": [["厚德"], ["弘毅"]]}
    assert keypoint_coverage(item, "校训是厚德、弘毅、求是、笃行") == 1.0
    assert keypoint_coverage(item, "校训是厚德与弘毅") == 0.5
    # 无 keywords 时按 expect 要点组回退
    assert keypoint_coverage({"expect": [["甲"], ["乙"]]}, "只有甲") == 0.5
    # 资料缺口题不适用
    assert keypoint_coverage({"gap_ok": True, "keywords": ["宿舍楼"]}, "资料未收录") is None
    # 无标注不适用
    assert keypoint_coverage({"question": "q"}, "任意") is None


def test_numeric_hallucination_scoring():
    from src.evaluate import numeric_hallucination, number_tokens
    # 归一化：千分位/尾随 0/万
    assert "1500" in number_tokens("1,500 元") and "1500" in number_tokens("1500.00")
    assert "30000" in number_tokens("3万")
    # 上下文无数字 → 不计幻觉字段
    item = {"question": "学费多少钱", "gold": "1500 元/年"}
    ctx = [{"title": "收费", "text": "住宿费 1500 元/年。"}]
    m = numeric_hallucination(item, "住宿费 1500 元/年，合计 6000 元。", ctx)
    # 6000 不在上下文/问题，也不在 gold → 幻觉
    assert m["num_total"] == 2 and m["num_halluc"] == 1 and m["halluc_nums"] == ["6000"]
    assert m["halluc_rate"] == 0.5
    # gold 中的派生正确值不计幻觉
    item2 = {"question": "工科优势四含住宿费合计", "gold": "31520元"}
    m2 = numeric_hallucination(item2, "四年合计 31520 元。", ctx)
    assert m2["num_halluc"] == 0 and m2["halluc_rate"] == 0.0
    # 问题里的数字可复用
    m3 = numeric_hallucination({"question": "2026年学费是多少", "gold": "5800"}, "2026年为 5800 元", ctx)
    assert m3["num_halluc"] == 0
    # 引用角标 [n] 不当作数字幻觉
    m4 = numeric_hallucination(item, "住宿费 1500 元/年[1]。", ctx)
    assert m4["num_total"] == 1 and m4["num_halluc"] == 0
    # applicable=False（结构化/多子问合并等路径）→ 不统计
    assert numeric_hallucination(item, "住宿费 1500 元，另有 9999 元", ctx,
                                 applicable=False)["halluc_rate"] is None
    # 未走检索生成路径 → None；答案无数字 → rate None
    assert numeric_hallucination(item, "住宿费 1500 元", None)["halluc_rate"] is None
    assert numeric_hallucination(item, "约一千五百元", ctx)["num_total"] == 0


def test_summarize_includes_new_metrics():
    from src.evaluate import summarize
    m1 = {"verdict": "OK", "keypoint_cov": 1.0, "num_total": 2, "num_halluc": 0, "halluc_rate": 0.0}
    m2 = {"verdict": "WRONG", "keypoint_cov": 0.5, "num_total": 2, "num_halluc": 2, "halluc_rate": 1.0}
    m3 = {"verdict": "GAP", "keypoint_cov": None, "num_total": None, "num_halluc": None, "halluc_rate": None}
    s = summarize([m1, m2, m3], total=3)
    assert s["keypoint_cov"] == 0.75 and s["keypoint_n"] == 2
    assert s["halluc_rate"] == 0.5
    assert s["halluc_n"] == 2 and s["halluc_cases"] == 1 and s["halluc_nums_total"] == 2
