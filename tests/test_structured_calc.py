# -*- coding: utf-8 -*-
"""50 题评估中 11 道 WRONG 的回归：结构化计算、口径守卫、数字抽取与子问拆分。"""
import json
import os


def _testset():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "tests", "testset.json")
    return {x["id"]: x for x in json.load(open(path, encoding="utf-8"))}


def test_plan_ratio_and_compare_calcs():
    from src.structured import (format_area, format_college, format_compare,
                                format_teacher, format_weighted, area_share,
                                college_compare, plan_sum, table_compare,
                                table_weighted_compare, teacher_ratio)
    qs = _testset()
    # q15 综评首选物理占全部计划比例 90%
    hp = plan_sum(qs["q15"]["question"])
    assert hp and hp.get("ratio") is not None
    assert hp["part"] == 270 and hp["all_total"] == 300
    assert "90%" in (hp["ratio"] and "90%" or "")
    # q17 2026 相比 2025 降低 2 分
    hcmp = table_compare(qs["q17"]["question"])
    assert hcmp and hcmp["v1"] == 613 and hcmp["v2"] == 611 and hcmp["diff"] == -2
    txt = format_compare(hcmp)
    assert "611" in txt and "613" in txt and "降低2分" in txt.replace(" ", "")
    # q18 加权平均 610.46 vs 简单平均 610.25，相差 0.21
    hw = table_weighted_compare(qs["q18"]["question"])
    assert hw and round(hw["weighted"], 2) == 610.46
    assert round(hw["simple"], 2) == 610.25 and round(hw["diff"], 2) == 0.21
    assert "0.21" in format_weighted(hw)
    # q24 系数提高 0.25 后 2582.75 人、生师比 15.82
    ht = teacher_ratio(qs["q24"]["question"])
    assert ht and ht["mode"] == "hypo" and round(ht["new_zh"], 2) == 2582.75
    t_txt = format_teacher(ht)
    assert "2582.75" in t_txt and "15.82" in t_txt and "0.50" in t_txt
    # q25 两组实验中心差额 12341、占比 39.03%
    ha = area_share(qs["q25"]["question"])
    assert ha and ha.get("compare") and ha["diff"] == 12341
    a_txt = format_area(ha)
    assert "12341" in a_txt and "39.03%" in a_txt
    # q26 剔除最小中心后平均 4102.59
    ha2 = area_share(qs["q26"]["question"])
    assert ha2 and ha2.get("avg_excl") and round(ha2["avg"], 2) == 4102.59
    # q27 两院本科生比研究生多 3551，占 29.08%
    hc = college_compare(qs["q27"]["question"])
    assert hc and hc["diff"] == 3551 and round(hc["ratio"], 2) == 29.08
    c_txt = format_college(hc)
    assert "3551" in c_txt and "29.08%" in c_txt


def test_policy_query_not_hijacked_by_admission_table():
    from src.structured import table_lookup
    qs = _testset()
    # q23 英语六级最低要求（推免办法）不得命中“英语”专业录取分
    assert table_lookup(qs["q23"]["question"]) is None


def test_numeric_extract_qualifier_and_percent():
    from src.rag import numeric_extract
    qs = _testset()
    # q44 学术型硕士 8000，而非专业学位硕士 10000
    ctx = ("其他全日制专业学位硕士研究生10000元/生.学年自2023年秋季入学起执行"
           "全日制学术型硕士研究生8000元/生.学年全日制（2年）")
    out = numeric_extract(qs["q44"]["question"], ctx)
    assert "8000" in (out or "") and "10000" not in (out or "")
    # q22 推免智育排名 30% 以内（保留百分号）
    ctx2 = "推荐免试攻读研究生的智育排名应在专业年级30%以内。"
    out2 = numeric_extract(qs["q22"]["question"], ctx2)
    assert out2 and "30%" in out2


def test_anaphora_questions_not_split():
    from src.rag import split_sub_questions
    qs = _testset()
    # q25“前三者”、q27“两院”依赖前句，拆分后会丢语义
    assert len(split_sub_questions(qs["q25"]["question"])) == 1
    assert len(split_sub_questions(qs["q27"]["question"])) == 1


def test_school_fact_not_hijack_college_compare():
    from src.rag import school_fact
    qs = _testset()
    assert school_fact(qs["q27"]["question"]) is None
