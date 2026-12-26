# -*- coding: utf-8 -*-
"""回归：引用编号统一、数量证据门控、事实题抽取/取数、资料不足标记、收口来源一致。"""
import re


def test_build_context_citation_ids_match_sources():
    from src.rag import build_context

    docs = [
        ({"id": "a1", "title": "学生宿舍管理规定", "url": "https://x.edu.cn/a", "text": "第一条 宿舍..."}, 0.9),
        ({"id": "a2", "title": "学生宿舍管理规定", "url": "https://x.edu.cn/a", "text": "第二条 宿舍..."}, 0.8),
        ({"id": "b1", "title": "无线AP采购", "url": "https://x.edu.cn/b", "text": "采购..."}, 0.7),
    ]
    ctx, sources = build_context(docs)
    heads = [ln for ln in ctx.split("\n") if ln.startswith("[")]
    assert heads[0].startswith("[1]") and heads[1].startswith("[1]"), "同 URL 块共用来源编号"
    assert heads[2].startswith("[2]")
    assert [s["id"] for s in sources] == [1, 2]
    # 上下文里出现的编号必须都能对应到来源表（不越界）
    refs = {int(n) for n in re.findall(r"^\[(\d+)\]", ctx, flags=re.M)}
    assert refs <= {s["id"] for s in sources}


def test_gate_requires_count_evidence():
    from src.rag import count_evidence, relevance_gate

    res_irrelevant = [
        ({"title": "仙林校区开展活动", "text": "仙林校区和宿舍区联合举办活动。"}, 0.9),
        ({"title": "学生宿舍管理规定", "text": "学生宿舍应保持整洁，按时归寝。"}, 0.8),
    ]
    g = relevance_gate("仙林校区有几栋宿舍 住宿 楼", res_irrelevant, 0.6, intent="unknown")
    assert g["ok"] is False and g["count_required"] is True and g["count_ok"] is False
    res_ok = [({"title": "学校简介", "text": "仙林校区共有学生宿舍楼 18 栋。"}, 0.9)]
    g2 = relevance_gate("仙林校区有几栋宿舍楼", res_ok, 0.6, intent="unknown")
    assert g2["ok"] is True and g2["count_ok"] is True
    assert count_evidence("宿舍费是多少", "住宿费 1500 元/年")["required"] is False


def test_dorm_building_gap_registered():
    from src.known_gaps import match_known_gap

    for q in ["仙林校区有几栋宿舍楼", "各个校区分别有几栋宿舍楼", "宿舍楼有几栋", "有多少个宿舍楼"]:
        gap = match_known_gap(q)
        assert gap and gap["id"] == "dorm_building_count", q


def test_year_question_and_fragment_merge():
    from src.rag import extract_sentences

    text = ("南京邮电大学体育部是在\n1959\n年\n2\n月原邮电部成立的南京邮电学院体育教研室。\n"
            "1998\n年更名为南京邮电学院体育部。")
    out = extract_sentences("南京邮电大学在哪一年更名为南京邮电学院体育部", text)
    assert out.startswith("1998") and "更名" in out
    # 碎片行已合并：按“成立”问时不应从“月原…”残句开始
    out_build = extract_sentences("南京邮电学院体育教研室哪一年成立", text)
    assert "1959" in out_build and not out_build.startswith("月")
    text2 = "1958年经国务院批准改建为本科高校，定名南京邮电学院；2005年，更名为南京邮电大学。"
    out2 = extract_sentences("南京邮电大学在哪一年由南京邮电学院更名为南京邮电大学？", text2)
    assert "2005" in out2


def test_boilerplate_copyright_filtered():
    from src.rag import extract_sentences

    text = ("© 南京邮电大学学生工作部（处） ALL RIGHTS RESERVED.\n"
            "学生工作部（处）负责学风建设、资助工作与心理健康教育。")
    out = extract_sentences("学生工作部（处）负责哪些方面的工作？", text)
    assert out and "ALL RIGHTS RESERVED" not in out and "学风建设" in out


def test_school_fact_rename_year_without_address_noise():
    from src.rag import school_fact

    out = school_fact("南京邮电大学在哪一年由南京邮电学院更名为南京邮电大学？")
    assert out and "2005" in out and "地址" not in out


def test_insufficient_text_detection():
    from src.rag import is_insufficient_text, is_refusal_text

    t = "结论：资料未直接收录该细则。\n要点：\n· 可向后勤管理处咨询。"
    assert not is_refusal_text(t)       # 答案优先：不当作纯拒答替换模板
    assert is_insufficient_text(t)      # 但 insufficient 必须标记
    assert not is_insufficient_text("结论：学校于2005年更名为南京邮电大学。")
    assert is_insufficient_text("资料中未收录各校区宿舍楼的栋数统计。\n已查：…")


def test_numeric_extract_requires_target_unit():
    from src.rag import numeric_extract

    ctx = ("借阅规则2.\n1.1 在职教师（干部）、离退休人员、工勤人员、研究生、"
           "本科生每证限借30册；\n持通用借书证的校外人员每证限借4册。")
    out = numeric_extract("按南京邮电大学图书馆借阅规则，本科生每证限借多少册图书？", ctx)
    # 不得把“规则2.”这类条款序号当成答案；能抽到则必须是带“册”的数值
    assert out is None or ("册" in out and not out.startswith("规则"))
    assert numeric_extract("每个读者可以借阅多少册", "每个读者可借阅30册。") == "借阅30册"


def test_finalize_sources_override_and_filter_picked():
    from app.services.rag_service import RAGService

    svc = RAGService.__new__(RAGService)
    final, _ok, src = svc._soft_finalize("暂无法回答该问题。", "", "仙林校区有几栋宿舍楼", [], "factual")
    assert "资料中未收录" in final and src == []
    docs = [
        ({"title": "仙林校区开展活动", "text": "仙林校区举办活动。"}, 0.9),
        ({"title": "网球联赛落幕", "text": "网球联赛在体育馆举行。"}, 0.8),
        ({"title": "学生宿舍管理规定", "text": "学生宿舍应保持整洁。"}, 0.7),
    ]
    kept = RAGService._filter_picked("仙林校区有几栋宿舍 住宿 楼", docs)
    titles = [d["title"] for d, _ in kept]
    assert "学生宿舍管理规定" in titles and "网球联赛落幕" not in titles
