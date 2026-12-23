# -*- coding: utf-8 -*-
"""结构化表格问答：把招生数据 xlsx 解析成二维表，做确定性查表/聚合。

大模型不擅长精确取数与多步算术，这里把“计算”下沉到代码：
- 规则/模型负责理解问题、抽取参数（省份、专业、目标列）；
- 代码负责查表、求和、比值，保证数字准确。
"""
import os
import re
import glob
import json
import threading

import config

try:
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")

_MANIFEST = None


def _manifest():
    """懒加载 manifest（id -> 条目），用于由表格文件反查原始 URL。"""
    global _MANIFEST
    if _MANIFEST is None:
        _MANIFEST = {}
        path = os.path.join(config.RAW_DIR, "manifest.jsonl")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    if e.get("id"):
                        _MANIFEST[e["id"]] = e
    return _MANIFEST


def source_url(table_source):
    """由表格文件名（{hash}_name）反查原始下载 URL。"""
    if not table_source:
        return ""
    hid = table_source.split("_", 1)[0]
    e = _manifest().get(hid)
    return e.get("url", "") if e else ""


def _to_number(v):
    if isinstance(v, (int, float)):
        return float(v)
    m = _NUM_RE.search(str(v))
    return float(m.group()) if m else None


def _norm_col(c):
    return str(c).replace("\n", "").replace(" ", "").strip()


class Table:
    def __init__(self, source, sheet, columns, rows):
        self.source = source
        self.sheet = sheet
        self.columns = columns
        self.rows = rows

    def __repr__(self):
        return f"<Table {self.source}#{self.sheet} {len(self.rows)}行>"


class TableStore:
    """懒加载 data/raw/files 下的 xlsx/xls 表格。"""

    def __init__(self, files_dir=None):
        self.files_dir = files_dir or os.path.join(config.RAW_DIR, "files")
        self.tables = []
        self._loaded = False

    def load(self):
        if self._loaded:
            return self
        self._loaded = True
        if pd is None or not os.path.isdir(self.files_dir):
            return self
        for path in glob.glob(os.path.join(self.files_dir, "*.xls*")):
            try:
                raw = pd.read_excel(path, sheet_name=None, header=None)
            except Exception:
                continue
            for sheet, df in raw.items():
                df = df.fillna("")
                # 探测表头行：第一处含“专业”的行（跳过合并标题行）
                header_idx = None
                for i in range(min(6, len(df))):
                    vals = [str(v) for v in df.iloc[i].tolist()]
                    has_major = any("专业" in v for v in vals)
                    has_metric = any(("人数" in v or "最低分" in v or "批次" in v) for v in vals)
                    if has_major and has_metric:
                        header_idx = i
                        break
                if header_idx is None:
                    continue
                cols = [_norm_col(v) for v in df.iloc[header_idx].tolist()]
                rows = []
                for j in range(header_idx + 1, len(df)):
                    vals = df.iloc[j].tolist()
                    rows.append({cols[i]: vals[i] for i in range(len(cols))})
                if rows:
                    self.tables.append(Table(os.path.basename(path), str(sheet), cols, rows))
        return self

    def find_sheet(self, text):
        """按省份 sheet 名匹配问题文本。"""
        for t in self.tables:
            if t.sheet and (t.sheet in text or t.sheet.rstrip("省") in text):
                return t
        return None


_STORE = None
_STORE_LOCK = threading.Lock()


def _store():
    """表库单例：解析全部 xlsx 需数百毫秒到数秒，进程内只允许加载一次。

    旧实现每次 ``TableStore()`` 都重新 ``read_excel`` 一遍，单问为此多花 3~5 秒。
    """
    global _STORE
    if _STORE is None:
        with _STORE_LOCK:
            if _STORE is None:
                _STORE = TableStore().load()
    return _STORE


_COLUMN_RULES = [
    ("最低分位次", ("位次", "排名")),
    ("最低分", ("最低分", "最低")),
    ("最高分", ("最高分", "最高")),
    ("平均分", ("平均分", "平均")),
    ("人数", ("人数", "多少人", "几个", "招生人数", "录取人数")),
]


def pick_column(query):
    for col, kws in _COLUMN_RULES:
        if any(k in query for k in kws):
            return col
    return None


def _major_col(table):
    for c in table.columns:
        if "专业" in c:
            return c
    return None


def table_lookup(query, store=None):
    """确定性查表：省份 sheet + 专业行 + 目标列。返回 dict 或 None。"""
    store = store or _store()
    if not store.tables:
        return None
    t = store.find_sheet(query)
    if t is None:
        return None
    col = pick_column(query)
    if col is None:
        return None
    mcol = _major_col(t)
    if mcol is None:
        return None
    batch_col = next((c for c in t.columns if "批次" in c), None)
    batch = next((b for b in ("普通类", "艺术类", "中外合作", "地方专项",
                              "国家专项", "综合评价", "乡村")
                  if b in query), None)
    for r in t.rows:
        if batch and batch_col:
            cell = str(r.get(batch_col, "")).strip()
            if cell and batch not in cell:   # 空批次视为匹配，避免误杀
                continue
        major = str(r.get(mcol, "")).strip()
        # 专业匹配：全名命中，或问题里的专业简称命中专业名前缀（“计算机科学”→“计算机科学与技术”）
        if major and (major in query or (len(major) >= 4 and major[:4] in query)):
            raw = r.get(col)
            num = _to_number(raw)
            if num is None:
                continue
            return {"value": num, "raw": raw, "major": major, "sheet": t.sheet,
                    "column": col, "batch": batch, "source": t.source}
    return None


def table_sum(query, store=None):
    """按选科/批次条件对某列求和。返回 dict 或 None。"""
    store = store or _store()
    if not store.tables:
        return None
    t = store.find_sheet(query)
    if t is None:
        return None
    subj_col = next((c for c in t.columns if "选考" in c or "选科" in c), None)
    if subj_col is None:
        return None
    m = re.search(r"(物理|历史)[+＋]([^，。？\s]{1,12})", query)
    if not m:
        return None
    subj = m.group(0).replace("＋", "+")
    col = pick_column(query) or "人数"
    total, n, majors = 0.0, 0, []
    for r in t.rows:
        s = str(r.get(subj_col, "")).replace(" ", "")
        if subj in s or s in subj:
            v = _to_number(r.get(col))
            if v is not None:
                total += v
                n += 1
                majors.append(str(r.get("专业", "")))
    if n == 0:
        return None
    return {"total": total, "n": n, "sheet": t.sheet, "column": col,
            "subject": subj, "majors": majors, "source": t.source}


def _score_tables(store):
    """录取分数表：含 专业/人数/最低分 列，并按 sheet（省份）去重。"""
    out, seen = [], set()
    for t in store.tables:
        if not ({"专业", "人数", "最低分"} <= set(t.columns)):
            continue
        if t.sheet in seen:
            continue
        seen.add(t.sheet)
        out.append(t)
    return out


def table_total(query, store=None):
    """汇总本科录取人数：无省份时跨省求和，指定省份时只汇该省。

    仅在明确问“本科录取/招生人数”时触发，避免“教师人数/校友人数/考研报名人数”误命中。
    """
    if not any(k in query for k in ("录取人数", "招生人数", "录取总数")):
        return None
    if any(k in query for k in ("研究生", "考研", "硕士", "博士", "教师", "教职工",
                                "校友", "本科生人数", "在校生", "报名")):
        return None
    store = store or _store()
    tables = _score_tables(store)
    if not tables:
        return None
    prov = next((t for t in tables if t.sheet in query), None)
    targets = [prov] if prov else tables
    total, n = 0.0, 0
    for t in targets:
        c = next((c for c in t.columns if "人数" in c), None)
        if not c:
            continue
        for r in t.rows:
            v = _to_number(r.get(c))
            if v is not None:
                total += v
                n += 1
    if n == 0:
        return None
    return {"total": total, "n": n, "sheets": len(targets),
            "province": prov.sheet if prov else None,
            "source": targets[0].source if targets else ""}


def format_total(hit):
    scope = f"{hit['province']}省" if hit["province"] else f"{hit['sheets']} 个省份"
    return f"{scope}合计录取 {int(hit['total'])} 人（共 {hit['n']} 条专业记录）。"


_PROVINCES = ("北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江",
              "上海", "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南",
              "湖北", "湖南", "广东", "广西", "海南", "重庆", "四川", "贵州",
              "云南", "西藏", "陕西", "甘肃", "青海", "宁夏", "新疆")


def _province_in(text):
    """从问题里抽省份名（“江苏省” → 江苏）。"""
    for p in _PROVINCES:
        if p in (text or ""):
            return p
    return None


def table_list(query, store=None):
    """列出某省各专业录取最低分。

    - 指定省份但表库无该省 → 返回 missing 命中，如实说明覆盖范围（**不回退到第一张表**，
      旧实现会因此把“江苏”问题答成“北京”数据）；
    - 问题点名了具体专业 → 不列全表，交给 table_lookup / 通用 RAG。
    """
    if not any(k in query for k in ("各专业", "所有专业", "专业分数线", "录取分数线")):
        return None
    store = store or _store()
    tables = _score_tables(store)
    if not tables:
        return None
    prov = _province_in(query)
    if prov:
        t = next((x for x in tables if x.sheet and x.sheet.startswith(prov)), None)
        if t is None:
            return {"sheet": prov, "rows": [], "source": tables[0].source,
                    "missing": True, "covered": [x.sheet for x in tables]}
    else:
        t = next((x for x in tables if x.sheet == "江苏"), tables[0])
    # 点名具体专业（含“计算机科学”→“计算机科学与技术”这类前缀匹配）→ 不列全表
    for r in t.rows:
        major = str(r.get("专业", "")).strip()
        if not major:
            continue
        if major in query or (len(major) >= 4 and major[:4] in query):
            return None
    rows = []
    for r in t.rows:
        major = str(r.get("专业", "")).strip()
        score = _to_number(r.get("最低分"))
        if major and score is not None:
            rows.append((major, score))
    if not rows:
        return None
    return {"sheet": t.sheet, "rows": rows, "source": t.source}


def format_list(hit):
    def fmt(s):
        return str(int(s)) if float(s).is_integer() else s
    if hit.get("missing"):
        covered = "、".join(hit.get("covered") or [])
        return (f"资料中的录取分数统计表未收录{hit['sheet']}的数据；"
                f"现有表覆盖 {len(hit.get('covered') or [])} 个省份：{covered}。"
                "为避免给出不准确的分数，本条不作推测。")
    items = "；".join(f"{m} {fmt(s)}" for m, s in hit["rows"][:15])
    more = "" if len(hit["rows"]) <= 15 else f" 等 {len(hit['rows'])} 个专业"
    return f"{hit['sheet']}各专业录取最低分：{items}{more}。"


def format_lookup(hit):
    val = hit["value"]
    val = int(val) if float(val).is_integer() else val
    return f"{hit['major']}（{hit['sheet']}）的{hit['column']}为 {val}。"


_PLAN_CACHE = None


def _load_plan():
    global _PLAN_CACHE
    if _PLAN_CACHE is None:
        _PLAN_CACHE = []
        path = os.path.join(config.STRUCTURED_DIR, "zhcp_2026.json")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                _PLAN_CACHE = json.load(f)
    return _PLAN_CACHE


def plan_sum(query):
    """综合评价计划合计：按“首选 + 再选”科目筛选后求和。"""
    data = _load_plan()
    if not data:
        return None
    first = "物理" if "物理" in query else ("历史" if "历史" in query else None)
    if not first:
        return None
    m = re.search(r"再选([^，。？\s]{1,12})", query)
    if m:
        subs = set(re.findall(r"政治|地理|化学|生物", m.group(1)))
        if not subs:
            return None
    else:
        subs = None   # 未指定再选 → 只按首选筛选
    total, n, majors = 0, 0, []
    for r in data:
        if r.get("首选") != first:
            continue
        if subs is not None:
            req = r.get("再选", "不限")
            if req != "不限" and req not in subs:   # 再选受限且考生未选该科 → 不可报
                continue
        total += int(r.get("计划", 0))
        n += 1
        majors.append(r.get("专业", ""))
    if n == 0:
        return None
    return {"total": total, "n": n, "first": first,
            "subs": sorted(subs) if subs else [], "majors": majors}


def format_plan(hit):
    subs = "、".join(hit["subs"]) if hit["subs"] else "不限"
    parts = "、".join(hit["majors"][:12])
    return (f"首选{hit['first']}、再选{subs}的考生，可报专业 {hit['n']} 个，"
            f"计划合计 {hit['total']} 人。（专业：{parts}）")


_FEES_CACHE = None
_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10}


def _parse_years(query, default=4):
    """解析“两年/四年/3年”等学年数，排除“2026年”这类年份。"""
    m = re.search(r"(?<!\d)([一二两三四五六七八九十]|\d{1,2})\s*年", query or "")
    if not m:
        return default
    g = m.group(1)
    return int(g) if g.isdigit() else _CN_NUM.get(g, default)


def _load_fees():
    global _FEES_CACHE
    if _FEES_CACHE is None:
        path = os.path.join(config.STRUCTURED_DIR, "fees_2026.json")
        _FEES_CACHE = {}
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                _FEES_CACHE = json.load(f)
    return _FEES_CACHE


def fee_calc(query):
    """学费 + 住宿费：指定类别算预收额；未指定类别时列出全部收费标准。

    另支持两类常见追问：
    - 差额：优势学科比普通专业每年/四年多交多少；
    - 比例：两类专业“（学费+住宿费）”之比。
    """
    fees = _load_fees()
    if not fees:
        return None
    cats = [c for c in ("文科", "理科", "工科", "艺术") if c in query]
    cat = cats[0] if cats else None
    acc = fees.get("住宿费", 0)
    years = _parse_years(query)

    # ① 两类专业费用之比（如“文科总费用约为艺术生的百分之多少”）
    if len(cats) >= 2 and any(k in query for k in ("百分之", "占比", "比例")):
        a = fees["学费"].get(cats[0], 0) + acc
        b = fees["学费"].get(cats[1], 0) + acc
        if a and b:
            return {"ratio": a / b * 100, "a_cat": cats[0], "b_cat": cats[1],
                    "a": a, "b": b}

    # ② 优势学科上浮差额
    if (any(k in query for k in ("多交", "多出", "多花", "少交", "差多少", "贵多少", "便宜多少"))
            and ("优势学科" in query or "上浮" in query)):
        cat = cat or "工科"
        base = fees["学费"].get(cat) or 0
        up = fees.get("优势学科上浮", 0.0)
        if base and up:
            return {"diff_cat": cat, "base": base, "uplift": up,
                    "per_year_diff": round(base * up, 2),
                    "years": years, "total_diff": round(base * up * years, 2)}

    if cat is None:
        if any(k in query for k in ("学费", "住宿费", "收费标准", "收费", "住宿")):
            return {"general": True, "fees": fees}
        return None
    base = fees["学费"].get(cat)
    if not base:
        return None
    uplift = fees.get("优势学科上浮", 0.0) if (
        "优势学科" in query or "上浮" in query) else 0.0
    tuition = round(base * (1 + uplift), 2)
    per_year = round(tuition + acc, 2)
    return {"cat": cat, "base": base, "uplift": uplift, "tuition": tuition,
            "accommodation": acc, "years": years, "per_year": per_year,
            "total": round(per_year * years, 2)}


def format_fee(hit):
    def fmt(x):
        return str(int(x)) if float(x).is_integer() else f"{x:.2f}"
    if hit.get("ratio"):
        return (f"{hit['a_cat']}类专业每年（学费+住宿费）{fmt(hit['a'])} 元，"
                f"{hit['b_cat']}类 {fmt(hit['b'])} 元，"
                f"前者约为后者的 {hit['ratio']:.1f}%。")
    if hit.get("diff_cat"):
        return (f"{hit['diff_cat']}类优势学科专业学费上浮 {hit['uplift']:.0%}，"
                f"每年比普通{hit['diff_cat']}类多交 {fmt(hit['per_year_diff'])} 元"
                f"（{fmt(hit['base'])}×{hit['uplift']:.0%}）；"
                f"按 {hit['years']} 年计共多 {fmt(hit['total_diff'])} 元。")
    if hit.get("general"):
        fees = hit["fees"]
        parts = "、".join(f"{k} {v} 元/学年" for k, v in fees["学费"].items())
        return (f"学费标准：{parts}；优势学科专业在此基础上上浮 "
                f"{fees['优势学科上浮']:.0%}；住宿费 {fees['住宿费']} 元/生·学年（预收，多退少补）。")
    uplift = f"（上浮 {hit['uplift']:.0%}，即 {fmt(hit['tuition'])} 元/年）" if hit["uplift"] else ""
    return (f"{hit['cat']}类专业学费 {fmt(hit['base'])} 元/年{uplift}；"
            f"加住宿费 {fmt(hit['accommodation'])} 元/年，每年 {fmt(hit['per_year'])} 元，"
            f"{hit['years']} 年预收合计 {fmt(hit['total'])} 元。")


_LAB_CACHE = None
_TEACHER_CACHE = None


def _load_json(name, cache_attr):
    global _LAB_CACHE, _TEACHER_CACHE
    if cache_attr == "lab":
        if _LAB_CACHE is None:
            _LAB_CACHE = _read_structured(name)
        return _LAB_CACHE
    if _TEACHER_CACHE is None:
        _TEACHER_CACHE = _read_structured(name)
    return _TEACHER_CACHE


def _read_structured(name):
    path = os.path.join(config.STRUCTURED_DIR, name)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def structured_status():
    """结构化数据的可用性快照（供 /health 与建模脚本检查；不触发 xlsx 解析）。"""
    return {
        "structured_dir": config.STRUCTURED_DIR,
        "fees": bool(_load_fees()),
        "lab_centers": bool(_read_structured("lab_centers.json")),
        "teacher_ratio": bool(_read_structured("teacher_ratio.json")),
        "plan_2026": bool(_load_plan()),
        "tables": len(glob.glob(os.path.join(config.RAW_DIR, "files", "*.xls*"))),
    }


def _center_key(name):
    for suf in ("实验教学中心", "实验室", "实验教学部"):
        name = name.replace(suf, "")
    return name.strip()


def area_share(query):
    """多个实验教学中心面积之和占表内总面积的比例。

    必须明确涉及“实验教学中心/实验中心/实验室 + 面积”，避免“选物理”被误判。
    """
    if not (("实验教学中心" in query) or ("实验中心" in query)
            or ("实验室" in query and "面积" in query)):
        return None
    data = _load_json("lab_centers.json", "lab")
    total = data.get("总面积", 0) if data else 0
    if not total:
        return None
    matched = []
    for c in data.get("中心", []):
        key = _center_key(c["名称"])
        if key and (key in query or (len(key) >= 4 and key[:4] in query)):
            matched.append(c)
    if not matched:
        return None
    s = sum(c["面积"] for c in matched)
    return {"sum": s, "total": total, "ratio": s / total,
            "centers": [c["名称"] for c in matched]}


def format_area(hit):
    return (f"{'、'.join(hit['centers'])} 面积合计 {hit['sum']} 平方米，"
            f"占报告表内总面积（{hit['total']} 平方米）的 {hit['ratio']:.2%}。")


def teacher_ratio(query):
    """由专任/外聘/折合教师反推外聘折算系数，并复算生师比。"""
    if not any(k in query for k in ("生师比", "折合", "外聘折算", "外聘系数")):
        return None
    data = _load_json("teacher_ratio.json", "teacher")
    zr = data.get("专任教师", 0) if data else 0
    wp = data.get("外聘教师", 0) if data else 0
    zh = data.get("折合教师", 0) if data else 0
    xs = data.get("折合在校生", 0) if data else 0
    if not (zr and wp and zh and xs):
        return None
    return {"coef": (zh - zr) / wp, "ratio": xs / zh,
            "zr": zr, "wp": wp, "zh": zh, "xs": xs}


def format_teacher(hit):
    return (f"外聘折算系数 =（折合教师 {hit['zh']} - 专任 {hit['zr']}）÷ 外聘 {hit['wp']} = {hit['coef']:.2f}；"
            f"复算生师比 = 折合在校生 {hit['xs']} ÷ 折合教师 {hit['zh']} = {hit['ratio']:.2f}:1。")


def format_sum(hit):
    total = hit["total"]
    total = int(total) if float(total).is_integer() else total
    parts = "、".join(hit["majors"][:10])
    return (f"选科“{hit['subject']}”可报专业 {hit['n']} 个，{hit['column']}合计 {total}。"
            f"（专业：{parts}）")
