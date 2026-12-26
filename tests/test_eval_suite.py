# -*- coding: utf-8 -*-
"""P1-9 回归：统一评测套件接入 50 题测试集、判定升级与门槛。"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)


def _cases():
    from scripts import eval_suite as es
    return es._normalize()


def test_normalize_groups_and_testset_wiring():
    cases = _cases()
    by_group = {}
    for c in cases:
        by_group[c["group"]] = by_group.get(c["group"], 0) + 1
    assert by_group["testset"] == 50, by_group
    assert by_group["multi"] == 10, by_group
    assert by_group["route"] == 24, by_group
    ts = [c for c in cases if c["group"] == "testset"]
    assert all(c["id"].startswith("ts-") for c in ts), "50 题 ID 加 ts- 前缀避免与旧 random50 冲突"
    # 旧字段 forbid_text/forbid_contains 已合并进 forbid
    q17 = next(c for c in ts if c["id"] == "ts-q17")
    assert "提高" in q17["forbid"]
    # 路由反例：rt-12 必须含要素；所有 route 禁止 structured
    rt12 = next(c for c in cases if c["id"] == "rt-12")
    assert rt12["expect"] and "structured" in rt12["forbid_paths"]


def test_verdict_route_no_longer_ok_by_path_only():
    from scripts import eval_suite as es
    cases = {c["id"]: c for c in _cases()}
    rt01 = cases["rt-01"]          # 数据缺口，无 expect
    assert es._verdict("资料中未收录各校区实验楼的栋数。", {"answer_path": "known_gap"}, rt01) == "GAP"
    assert es._verdict("仙林校区有 12 栋实验楼。", {"answer_path": "llm"}, rt01) == "WRONG"
    assert es._verdict("文苑路9号", {"answer_path": "structured"}, rt01) == "WRONG"
    rt12 = cases["rt-12"]          # 可答：必须含“示范中心 + 2”
    assert es._verdict("示范中心2个", {"answer_path": "numeric_extract"}, rt12) == "OK"
    assert es._verdict("学校设有一批实验教学平台供学生使用。", {"answer_path": "llm"}, rt12) == "WRONG"
    # 数据缺口题：同义“无法给出 / 未提供”也应判 GAP（修 is_insufficient_text 覆盖面）
    rt15 = cases["rt-15"]
    assert es._verdict("结论：现有资料无法给出计算机学院教师总数，也没有明确的统计时间和统计口径。",
                       {"answer_path": "llm"}, rt15) == "GAP"


def test_verdict_testset_points_forbid_and_numbers():
    from scripts import eval_suite as es
    cases = {c["id"]: c for c in _cases()}
    q16 = cases["ts-q16"]          # expect 31520
    assert es._verdict("工科优势学科四年合计 31520 元。", {"answer_path": "llm"}, q16) == "OK"
    assert es._verdict("工科优势学科四年合计 30000 元。", {"answer_path": "llm"}, q16) == "WRONG"
    assert es._verdict("资料中未收录该信息，建议咨询。", {"answer_path": "llm"}, q16) == "WRONG"
    q17 = cases["ts-q17"]          # forbid: 提高/升高
    assert es._verdict("2025年613分，2026年611分，提高了2分。", {"answer_path": "llm"}, q17) == "WRONG"
    assert es._verdict("2025年613分，2026年611分，降低了2分。", {"answer_path": "llm"}, q17) == "OK"
    q46 = cases["ts-q46"]          # 资料缺口
    assert es._verdict("资料中未收录各校区宿舍楼的栋数统计，建议咨询后勤管理处。",
                       {"answer_path": "llm"}, q46) == "GAP"
    assert es._verdict("仙林校区有 18 栋宿舍楼。", {"answer_path": "llm"}, q46) == "WRONG"


def test_verdict_must_nums_and_path_assert():
    from scripts import eval_suite as es
    case = {"expect": [["合计"]], "must_nums": ["31520"], "gap_ok": False,
            "forbid": [], "forbid_paths": ["structured"]}
    assert es._verdict("合计 31520 元", {"answer_path": "llm"}, case) == "OK"
    assert es._verdict("合计很多", {"answer_path": "llm"}, case) == "WRONG"
    assert es._verdict("合计 31520 元", {"answer_path": "structured"}, case) == "WRONG"
    # 无 expect 时按 gold 数字核对
    gold_case = {"gold": "2024年招生375人", "expect": [], "gap_ok": False, "forbid": []}
    assert es._verdict("2024年招生375人。", {"answer_path": "llm"}, gold_case) == "OK"
    assert es._verdict("今年招生很多。", {"answer_path": "llm"}, gold_case) == "WRONG"


def test_gate_reasons_route_and_multi():
    from scripts import eval_suite as es
    rows = ([{"group": "route", "verdict": "GAP"}, {"group": "route", "verdict": "OK"}]
            + [{"group": "multi", "verdict": "OK"}] * 8
            + [{"group": "multi", "verdict": "GAP"}] * 2)
    assert es._gate_reasons(rows, {"available": False}) == []
    rows[0] = {"group": "route", "verdict": "WRONG"}
    reasons = es._gate_reasons(rows, {"available": False})
    assert any("route" in r for r in reasons)
    # multi 7/10 < 8 → 未通过
    rows2 = [{"group": "route", "verdict": "GAP"}] + [{"group": "multi", "verdict": "OK"}] * 7 \
        + [{"group": "multi", "verdict": "GAP"}] * 3
    assert any("multi" in r for r in es._gate_reasons(rows2, {"available": False}))


def test_compare_skips_old_schema():
    from scripts import eval_suite as es
    prev_old = {"ts": "old", "cases": [{"id": "a", "verdict": "WRONG"}]}
    c = es._compare(prev_old, [{"id": "a", "verdict": "OK"}])
    assert c["available"] is True and c["compatible"] is False
    assert es._gate_reasons([{"group": "regression", "verdict": "OK"}], c) == []
    prev_new = {"ts": "new", "version": es.SUITE_VERSION,
                "cases": [{"id": "a", "verdict": "WRONG"}]}
    c2 = es._compare(prev_new, [{"id": "a", "verdict": "OK"}])
    assert c2["compatible"] is True and c2["ok_rate_delta"] == 1.0


def test_verdict_multi_gap_and_ok():
    from scripts import eval_suite as es
    cases = {c["id"]: c for c in _cases()}
    mt01 = cases["mt-01"]
    # 正确拒答（未列材料）→ GAP（gap_ok 允许）；附身体质测试 → WRONG
    assert es._verdict("资料中未收录转专业需要准备的材料清单，建议咨询教务处。",
                       {"answer_path": "llm"}, mt01) == "GAP"
    assert es._verdict("资料记载如下：受试者需先做好准备活动（体质测试）",
                       {"answer_path": "llm"}, mt01) == "WRONG"
    mt02 = cases["mt-02"]
    assert es._verdict("艺术类学费 6800 元/年。", {"answer_path": "structured"}, mt02) == "OK"
