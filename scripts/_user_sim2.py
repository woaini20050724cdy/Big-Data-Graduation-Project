# -*- coding: utf-8 -*-
"""扩展用户模拟测试：原 30 题 + 新增 14 题，跑 RAG 管线产出结构化结果。

只读 src/ 与 data/，不修改任何代码。
"""
import sys, os, io, json, re

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from src.rag import get_pipeline  # noqa: E402
import config  # noqa: E402

# (问题, 核心关键词列表, 问题类型)
QUESTIONS = [
    # ---- 原 30 题 ----
    ("南邮有多少老师？", ["专任教师", "教职工"], "教师人数"),
    ("南京邮电大学现在有多少在校学生？", ["在校学生", "全日制在校生"], "学生人数"),
    ("南邮有几个校区？", ["校区"], "校区"),
    ("校训是什么？", ["校训", "厚德"], "校训"),
    ("南邮本科招多少个专业？", ["招生专业"], "招生专业"),
    ("今年招多少人？", ["招生计划", "录取人数"], "招生人数"),
    ("2026年江苏通信工程录取最低分是多少？", ["通信工程", "最低分"], "录取分数"),
    ("南邮学费多少钱一年？", ["学费", "5200", "5800"], "学费"),
    ("住宿费多少？", ["住宿费", "1500"], "住宿费"),
    ("学校有哪些奖学金？", ["奖学金"], "奖助学金"),
    ("助学金怎么申请？", ["助学金"], "奖助学金"),
    ("南邮食堂好吃吗？", ["食堂"], "食堂"),
    ("宿舍条件怎么样？", ["宿舍", "住宿条件"], "宿舍"),
    ("图书馆几点开门？", ["开放时间", "图书馆"], "图书馆"),
    ("图书馆能借几本书？", ["借阅", "借书"], "图书馆"),
    ("期末考试不及格能补考吗？", ["补考"], "教务"),
    ("能转专业吗？", ["转专业"], "教务"),
    ("有辅修吗？", ["辅修", "双学位"], "教务"),
    ("毕业生就业怎么样？", ["就业", "就业率"], "就业"),
    ("研究生复试线多少？", ["复试线", "复试分数线"], "研究生"),
    ("研究生奖学金有哪些？", ["研究生", "奖学金"], "研究生"),
    ("保研条件是什么？", ["推免", "保研"], "研究生"),
    ("南邮是哪年成立的？", ["1942", "成立"], "校史"),
    ("南邮的前身是什么？", ["战邮干训班", "前身"], "校史"),
    ("学校地址在哪？", ["地址", "文苑路"], "地址"),
    ("招生办电话是多少？", ["85866668", "咨询电话"], "电话"),
    ("南邮是211吗？", ["211", "985"], "边界"),
    ("南邮有哪些院士？", ["院士"], "师资"),
    ("校园卡丢了怎么补办？", ["校园卡", "补办"], "生活服务"),
    ("南邮有校车吗？", ["校车", "班车"], "生活服务"),
    # ---- 新增 14 题 ----
    ("南邮的专任教师有多少人？", ["专任教师", "2400"], "教师人数"),
    ("南京邮电大学招生咨询电话？", ["85866668", "电话"], "电话"),
    ("南京邮电大学仙林校区地址是哪里？", ["文苑路", "地址"], "地址"),
    ("南京邮电大学的前身是哪所学校？", ["战邮干训班", "前身"], "校史"),
    ("南邮现在一共有多少学生？", ["在校生", "33432"], "学生人数"),
    ("南京邮电大学有几个校区？分别叫什么？", ["仙林", "三牌楼", "锁金村"], "校区"),
    ("南邮本科生可以转专业吗？", ["转专业"], "教务"),
    ("南京邮电大学有辅修专业吗？", ["辅修"], "教务"),
    ("图书馆开放时间是几点到几点？", ["开放时间"], "图书馆"),
    ("南邮有校车或班车吗？", ["校车", "班车"], "生活服务"),
    ("南邮食堂有哪些？", ["食堂"], "食堂"),
    ("南京邮电大学是985还是211？", ["211", "985"], "边界"),
    ("南邮2026年推免生拟录取人数是多少？", ["推免", "拟录取"], "研究生"),
    ("南京邮电大学接收直博生的专业有哪些？", ["直博", "专业"], "研究生"),
]

REFUSAL_RE = re.compile(r"暂无法回答|无法回答|超出本系统|资料不足|未找到|无法确定|"
                        r"未提及|没有相关|未完整覆盖|未覆盖|不涉及|未收录")


def is_pure_refusal(text):
    t = (text or "").strip()
    if not REFUSAL_RE.search(t):
        return False
    body = t
    for m in REFUSAL_RE.findall(t):
        body = body.replace(m, "")
    body = body.strip("，。；:：、 \n")
    return len(body) < 12


def judge(answer, sources, insufficient, has_src):
    a = (answer or "").strip()
    if insufficient or is_pure_refusal(a):
        return "FAIL"
    if not sources and not has_src:
        return "PARTIAL" if len(a) >= 8 else "FAIL"
    if len(a) < 8:
        return "FAIL"
    if REFUSAL_RE.search(a):
        return "PARTIAL"
    return "PASS"


def load_corpus_text():
    path = os.path.join(BASE, "data", "index", "docs.jsonl")
    parts = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                parts.append(d.get("text", ""))
    return "\n".join(parts)


def main():
    corpus = load_corpus_text()
    pipe = get_pipeline()
    rows = []
    total = len(QUESTIONS)
    for i, (q, kws, typ) in enumerate(QUESTIONS, 1):
        try:
            res = pipe.answer(q)
        except Exception as e:
            rows.append({"id": i, "q": q, "type": typ, "keywords": kws,
                         "answer": f"[ERROR] {e}", "sources": [],
                         "intent": None, "insufficient": True,
                         "in_corpus": False, "matched_kw": "", "verdict": "FAIL",
                         "has_source": False})
            continue
        answer = res.get("answer") or ""
        sources = res.get("sources") or []
        src_brief = [{"title": s.get("title", ""), "url": s.get("url", ""),
                      "local_path": s.get("local_path", ""), "is_file": s.get("is_file", False)}
                     for s in sources]
        # 答案文本里是否自带来源；或结构化返回了 sources
        has_src = bool(src_brief) or ("（来源：" in answer) or ("本地文件：" in answer)
        matched = next((k for k in kws if k in corpus), "")
        rows.append({
            "id": i, "q": q, "type": typ, "keywords": kws,
            "answer": answer, "sources": src_brief,
            "intent": res.get("intent"), "insufficient": bool(res.get("insufficient")),
            "in_corpus": bool(matched), "matched_kw": matched,
            "verdict": judge(answer, sources, res.get("insufficient"), has_src),
            "has_source": has_src,
        })
        print(f"[{i}/{total}] {rows[-1]['verdict']:7s} src={has_src!s:5s} {q}")
    out = os.path.join(config.REPORT_DIR, "user_sim2.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print("written:", out)


if __name__ == "__main__":
    main()
