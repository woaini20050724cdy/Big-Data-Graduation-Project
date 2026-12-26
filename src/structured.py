# -*- coding: utf-8 -*-
"""结构化表格问答：把招生数据/质量报告/招生简章解析成结构化数据，做确定性查表/聚合/计算。

大模型不擅长精确取数与多步算术，这里把“计算”下沉到代码：
- 规则负责理解问题、抽取参数（省份、专业、年份、科类、目标列）；
- 代码负责查表、求和、比值，保证数字准确。

数据来源（data/structured/）：
- fees_2026.json、zhcp_2026.json、teacher_ratio.json、lab_centers.json
- admission_scores_<省>_<年>.json（表格优先结构化，带年份/科类/批次/来源）
"""
from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import re
import threading
import time

import config

try:
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None

log = logging.getLogger("structured")

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_LAST_ERROR: str | None = None
_MANIFEST = None

_PROVINCES = ("北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江",
              "上海", "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南",
              "湖北", "湖南", "广东", "广西", "海南", "重庆", "四川", "贵州",
              "云南", "西藏", "陕西", "甘肃", "青海", "宁夏", "新疆")


def _record_error(msg: str) -> None:
    """记录最近一次结构化解析异常（/health 暴露 + 日志可查）。"""
    global _LAST_ERROR
    _LAST_ERROR = msg[:300]
    log.warning("结构化异常：%s", _LAST_ERROR)


def last_error() -> str | None:
    return _LAST_ERROR


def reset_caches() -> None:
    """清空全部进程内缓存（数据重建后调用）。"""
    global _MANIFEST, _STORE, _PLAN_CACHE, _FEES_CACHE, _LAB_CACHE, _TEACHER_CACHE
    _MANIFEST = None
    _STORE = None
    _PLAN_CACHE = None
    _FEES_CACHE = None
    _LAB_CACHE = None
    _TEACHER_CACHE = None


# ------------------------------------------------------------------ 数据版本 / 热更新
_DATA_VER: str | None = None
_DATA_VER_AT = 0.0
_SEEN_VER: str | None = None
_VER_TTL_S = 1.0


def data_version(force: bool = False) -> str:
    """data/structured 目录指纹（文件名+mtime_ns+size）。

    用于答案缓存的 key（结构化数据重建后旧缓存自动失效）与进程内热更新判定。
    1 秒内复用结果，避免每次问答都扫盘。
    """
    global _DATA_VER, _DATA_VER_AT
    now = time.time()
    if not force and _DATA_VER is not None and now - _DATA_VER_AT < _VER_TTL_S:
        return _DATA_VER
    h = hashlib.sha1()
    try:
        entries = []
        for e in os.scandir(config.STRUCTURED_DIR):
            if e.is_file() and e.name.endswith(".json"):
                st = e.stat()
                entries.append((e.name, st.st_mtime_ns, st.st_size))
        for name, mt, sz in sorted(entries):
            h.update(f"{name}:{mt}:{sz}\n".encode("utf-8"))
    except OSError:
        pass
    _DATA_VER = h.hexdigest()[:16]
    _DATA_VER_AT = now
    return _DATA_VER


def ensure_fresh() -> bool:
    """结构化数据文件变化时清空进程内缓存（后台 rebuild 完成后无需重启服务）。"""
    global _SEEN_VER
    v = data_version()
    if _SEEN_VER is None:
        _SEEN_VER = v
        return False
    if v != _SEEN_VER:
        reset_caches()
        _SEEN_VER = v
        log.info("结构化数据已更新（version=%s），进程内缓存已刷新", v)
        return True
    return False


# ------------------------------------------------------------------ 年份条件校验
def query_years(query: str, loose: bool = False) -> set[int]:
    """提取问题点名的学年/年份：'2025学年'→{2025}，'2023-2024学年'→{2023,2024}。

    loose=True 时把裸年份（如“2025年学费”）也视为条件，用于只看单一年份数据的规则。
    """
    q = query or ""
    years: set[int] = set()
    for m in re.finditer(r"(20\d{2})\s*(?:[-—–~至]\s*(20\d{2})\s*)?学\s*年", q):
        years.add(int(m.group(1)))
        if m.group(2):
            years.add(int(m.group(2)))
    for m in re.finditer(
            r"(20\d{2})\s*年\s*(?:度|版)?\s*(?:的)?\s*(?:本科)?"
            r"(?:教学质量报告|招生章程|综合评价|招生简章|报告)", q):
        years.add(int(m.group(1)))
    if loose:
        for m in re.finditer(r"(20\d{2})\s*年", q):
            years.add(int(m.group(1)))
    return years


def _covered_years(data_year) -> set[int]:
    if isinstance(data_year, (int, float)):
        return {int(data_year)}
    return {int(x) for x in re.findall(r"20\d{2}", str(data_year or ""))}


def year_ok(years: set[int], data_year) -> bool:
    """请求年份是否被数据年份覆盖：未点名年份视为通过；学年区间按端点匹配。"""
    if not years:
        return True
    dy = _covered_years(data_year)
    if not dy:
        return True
    if years <= dy:
        return True
    if len(years) <= 2 and (min(years) in dy or max(years) in dy):
        return True
    return False


def fmt_years(years) -> str:
    ys = sorted(int(y) for y in years)
    if len(ys) >= 2:
        return f"{ys[0]}-{ys[-1]}"
    return str(ys[0]) if ys else ""


def _read_json(path: str):
    """读取 JSON；损坏/缺失时记录异常并返回 None（不抛、不静默）。"""
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:  # noqa: BLE001
        _record_error(f"读取失败 {os.path.basename(path)}: {type(exc).__name__}: {exc}")
        return None


def _manifest():
    """懒加载 manifest（id -> 条目），用于由表格文件反查原始 URL。"""
    global _MANIFEST
    if _MANIFEST is None:
        _MANIFEST = {}
        path = os.path.join(config.RAW_DIR, "manifest.jsonl")
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        try:
                            e = json.loads(line)
                        except Exception as exc:  # noqa: BLE001
                            log.warning("manifest 行解析失败：%s", str(exc)[:80])
                            continue
                        if e.get("id"):
                            _MANIFEST[e["id"]] = e
            except OSError as exc:
                _record_error(f"manifest 读取失败：{type(exc).__name__}: {exc}")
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
    def __init__(self, source, sheet, columns, rows, year=None, url="", level="L1", title=""):
        self.source = source
        self.sheet = sheet
        self.columns = columns
        self.rows = rows
        self.year = year
        self.url = url
        self.level = level
        self.title = title

    def __repr__(self):
        return f"<Table {self.year} {self.source}#{self.sheet} {len(self.rows)}行>"


_ADMISSION_COLS = ["批次", "选考科目", "专业", "人数", "最高分", "最低分", "平均分"]


class TableStore:
    """懒加载录取分数表：优先读 data/structured/admission_scores_*.json，缺失时回退 xlsx。"""

    def __init__(self, files_dir=None):
        self.files_dir = files_dir or os.path.join(config.RAW_DIR, "files")
        self.tables = []
        self._loaded = False

    def _load_structured(self) -> bool:
        paths = sorted(glob.glob(os.path.join(config.STRUCTURED_DIR, "admission_scores_*.json")))
        if not paths:
            return False
        for p in paths:
            data = _read_json(p)
            if not isinstance(data, dict) or not data.get("rows"):
                continue
            try:
                year = int(data.get("year") or 0)
            except Exception:
                year = 0
            rows = []
            for r in data.get("rows") or []:
                rows.append({
                    "批次": r.get("batch", ""),
                    "选考科目": r.get("category", ""),
                    "专业": r.get("major", ""),
                    "人数": r.get("count", ""),
                    "最高分": r.get("max_score", ""),
                    "最低分": r.get("min_score", ""),
                    "平均分": r.get("avg_score", ""),
                })
            self.tables.append(Table(
                source=os.path.basename(p), sheet=str(data.get("province") or ""),
                columns=list(_ADMISSION_COLS), rows=rows, year=year or None,
                url=data.get("source") or "", level=data.get("source_level") or "L1",
                title=data.get("source_title") or ""))
        return bool(self.tables)

    def _load_xlsx(self):
        if pd is None or not os.path.isdir(self.files_dir):
            return
        for path in sorted(glob.glob(os.path.join(self.files_dir, "*.xls*"))):
            if path.endswith(".txt"):
                continue
            try:
                raw = pd.read_excel(path, sheet_name=None, header=None)
            except Exception as exc:  # noqa: BLE001
                log.info("跳过无法解析的表格 %s：%s", os.path.basename(path), str(exc)[:60])
                continue
            for sheet, df in raw.items():
                if df.empty:
                    continue
                df = df.fillna("")
                header_idx, year = None, None
                for i in range(min(6, len(df))):
                    vals = [str(v) for v in df.iloc[i].tolist()]
                    joined = " ".join(vals)
                    if year is None:
                        ym = re.search(r"(20\d{2})\s*年", joined)
                        if ym:
                            year = int(ym.group(1))
                    has_major = any("专业" in v for v in vals)
                    has_metric = any(("人数" in v or "最低分" in v or "批次" in v) for v in vals)
                    if has_major and has_metric:
                        header_idx = i
                        break
                if header_idx is None:
                    continue
                cols = [_norm_col(v) for v in df.iloc[header_idx].tolist()]
                rows = []
                cur_batch, cur_subj = "", ""
                for j in range(header_idx + 1, len(df)):
                    vals = df.iloc[j].tolist()
                    rec = {cols[i]: vals[i] for i in range(min(len(cols), len(vals)))}
                    if str(rec.get("批次", "")).strip():
                        cur_batch = str(rec["批次"]).strip()
                    elif "批次" in rec:
                        rec["批次"] = cur_batch
                    sck = next((k for k in ("选考科目", "选科") if k in rec), None)
                    if sck:
                        if str(rec.get(sck, "")).strip():
                            cur_subj = str(rec[sck]).strip()
                        else:
                            rec[sck] = cur_subj
                    major = str(rec.get("专业", rec.get("专业名称", ""))).strip()
                    if not major:
                        continue
                    rows.append(rec)
                if rows:
                    self.tables.append(Table(os.path.basename(path), str(sheet), cols, rows,
                                             year=year, url=source_url(os.path.basename(path))))

    def load(self):
        if self._loaded:
            return self
        self._loaded = True
        self._load_structured()
        if not self.tables:
            self._load_xlsx()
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
    """表库单例：进程内只加载一次。"""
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


def _subject_col(table):
    for c in table.columns:
        if "选考" in c or "选科" in c:
            return c
    return None


def _province_in(text):
    """从问题里抽省份名（“江苏省” → 江苏）。"""
    for p in _PROVINCES:
        if p in (text or ""):
            return p
    return None


def _year_in(query):
    """年份：支持“2025年”“2023级”“2023届”及相对年份（去年/今年/前年，按当前年份换算）。"""
    q = query or ""
    m = re.search(r"(20\d{2})\s*(?:年|级|届)", q)
    if m:
        return int(m.group(1))
    m = re.search(r"(20\d{2})\s*[-—~至]\s*(20\d{2})", q)
    if m:
        return int(m.group(2))
    # 相对年份（review P1-5）：以当前自然年为基准换算
    try:
        import datetime as _dt
        cur = _dt.date.today().year
    except Exception:  # noqa: BLE001
        cur = 2026
    rel = {"今年": cur, "去年": cur - 1, "前年": cur - 2, "明年": cur + 1}
    for k, v in rel.items():
        if k in q:
            return v
    return None


def _category_in(query):
    """科类：物理/历史（“物理类”等，也接受“首选物理/首选历史”与“物理+化学”组合）。"""
    q = query or ""
    m = re.search(r"(物理|历史)\s*[+＋]\s*(化学|生物|政治|地理|不限)", q)
    if m:
        return m.group(0).replace("＋", "+").replace(" ", "")
    if "历史类" in q or "首选历史" in q:
        return "历史"
    if "物理类" in q or "首选物理" in q or "理工类" in q:
        return "物理"
    return None


def _score_tables(store):
    """全部录取分数表（按年份+省份去重；REQ-14 冲突按层级 L1>L2>L3>L4>L5 仲裁）。"""
    out, seen = [], set()
    ordered = sorted(store.tables, key=lambda t: getattr(t, "level", "L5") or "L5")
    for t in ordered:
        if not ({"专业", "人数", "最低分"} <= set(t.columns)):
            continue
        key = (t.year, t.sheet)
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    return out


def _years_of(tables):
    return sorted({t.year for t in tables if t.year})


def _pick_table(tables, prov=None, year=None, query=""):
    years = _years_of(tables)
    target_year = year or (max(years) if years else None)
    cand = [t for t in tables if (target_year is None or t.year == target_year)]
    if prov:
        hit = next((x for x in cand if x.sheet and x.sheet.startswith(prov)), None)
        return hit, target_year
    for p in ("江苏", *list(_PROVINCES)):
        hit = next((x for x in cand if x.sheet == p), None)
        if hit:
            return hit, target_year
    return (cand[0] if cand else None), target_year


def _row_matches_category(row, subj_col, category):
    if not category or not subj_col:
        return True
    s = str(row.get(subj_col, "") or "")
    if not s.strip():
        return True
    return category in s


def _missing_hit(tables, prov, year, col=""):
    years = _years_of(tables)
    target_year = year or (max(years) if years else None)
    cand = [x for x in tables if target_year is None or x.year == target_year]
    return {"missing": True, "sheet": prov, "year": target_year,
            "covered": sorted({x.sheet for x in cand}), "years": years,
            "column": col}


def _match_major_rows(table, query, category=None):
    """按专业名称 + 科类/批次过滤表格行（多用于跨年对比与加权统计）。"""
    mcol = _major_col(table)
    if mcol is None:
        return []
    sc = _subject_col(table)
    batch_col = next((c for c in table.columns if "批次" in c), None)
    batch = next((b for b in ("普通类", "本科批", "艺术类", "中外合作", "地方专项",
                              "国家专项", "综合评价", "乡村") if b in (query or "")), None)
    out = []
    for r in table.rows:
        if batch and batch_col:
            cell = str(r.get(batch_col, "")).strip()
            if cell and batch not in cell:
                continue
        if not _row_matches_category(r, sc, category):
            continue
        major = str(r.get(mcol, "")).strip()
        base = re.split(r"[（(]", major)[0].strip() or major
        q = query or ""
        if major and (major in q or base in q
                      or (len(base) >= 4 and base[:4] in q)
                      or (len(major) >= 4 and major[:4] in q)):
            out.append(r)
    return out


def table_compare(query, store=None):
    """跨年对比：同一省/专业在两个年份的录取列值之差（如 2026 相比 2025 降低多少分）。"""
    q = query or ""
    years = sorted({int(y) for y in re.findall(r"(20\d{2})", q)})
    if len(years) < 2:
        return None
    if not re.search(r"相比|对比|降低|下降|提高|增加|减少|低多少|高多少|差多少|少了|多了|比.*(低|高|多|少)", q):
        return None
    if "加权" in q or "平均" in q and "平均分" not in q:
        return None
    col = pick_column(q)
    if col is None:
        return None
    prov = _province_in(q)
    if not prov:
        return None
    category = _category_in(q)
    store = store or _store()
    tables = _score_tables(store)
    if not tables:
        return None
    vals, used = {}, []
    for t in tables:
        if t.year not in years:
            continue
        if not (t.sheet or "").startswith(prov):
            continue
        rows = _match_major_rows(t, q, category)
        if not rows:
            continue
        use_col = col
        raw = rows[0].get(use_col)
        num = _to_number(raw)
        if num is None and use_col == "最低分位次" and "最低分" in rows[0]:
            use_col = "最低分"
            raw = rows[0].get(use_col)
            num = _to_number(raw)
        if num is None:
            continue
        vals[t.year] = (num, str(rows[0].get(_major_col(t) or "专业", "")).strip())
        used.append({"year": t.year, "title": t.title, "url": t.url})
    if len(vals) < 2:
        return None
    ys = sorted(vals)
    y1, y2 = ys[0], ys[-1]
    used.sort(key=lambda x: x["year"])
    v1, v2 = vals[y1][0], vals[y2][0]
    unit = "分" if "分" in col else ("位" if "位次" in col else "")
    return {"years": ys, "y1": y1, "y2": y2, "v1": v1, "v2": v2,
            "diff": round(v2 - v1, 4), "column": col, "unit": unit,
            "province": prov, "category": category or "",
            "major": vals[y2][1], "tables": used}


def format_compare(hit):
    def f(x):
        return str(int(x)) if float(x).is_integer() else f"{x:.2f}"
    d = hit["diff"]
    if d < 0:
        word = "降低"
    elif d > 0:
        word = "提高"
    else:
        word = "持平"
    unit = hit.get("unit") or "分"
    cat = f"（{hit['category']}）" if hit.get("category") else ""
    if d == 0:
        tail = f"{hit['y2']}年较{hit['y1']}年持平（相差 0 {unit}）。"
    else:
        tail = f"{hit['y2']}年较{hit['y1']}年{word}{f(abs(d))}{unit}。"
    return (f"{hit['major']}（{hit['province']}{cat}）{hit['column']}："
            f"{hit['y1']}年 {f(hit['v1'])} {unit}，{hit['y2']}年 {f(hit['v2'])} {unit}；" + tail)


def table_weighted_compare(query, store=None):
    """加权平均最低分 vs 简单算术平均最低分（按各专业录取人数加权）。"""
    q = query or ""
    if not ("加权" in q and ("平均" in q or "均分" in q)
            and re.search(r"相差|差多少|简单|算术|之差", q)):
        return None
    prov = _province_in(q)
    year = _year_in(q)
    store = store or _store()
    tables = _score_tables(store)
    t, _ty = _pick_table(tables, prov=prov, year=year, query=q)
    if t is None:
        return None
    mcol = _major_col(t)
    sc = _subject_col(t)
    category = _category_in(q)
    batch_col = next((c for c in t.columns if "批次" in c), None)
    batch = next((b for b in ("普通类", "本科批", "艺术类", "中外合作", "地方专项",
                              "国家专项", "综合评价", "乡村") if b in q), None)
    cnt_col = next((c for c in t.columns if "人数" in c or c in ("count",)), None)
    score_col = next((c for c in t.columns if "最低分" in c or c == "min_score"), None)
    if not (cnt_col and score_col):
        return None
    rows = []
    for r in t.rows:
        if batch and batch_col:
            cell = str(r.get(batch_col, "")).strip()
            if cell and batch not in cell:
                continue
        if not _row_matches_category(r, sc, category):
            continue
        cnt = _to_number(r.get(cnt_col))
        score = _to_number(r.get(score_col))
        major = str(r.get(mcol, "")).strip() if mcol else ""
        if cnt and score is not None and major:
            rows.append({"major": major, "count": cnt, "score": score})
    if len(rows) < 2:
        return None
    total_cnt = sum(r["count"] for r in rows)
    if not total_cnt:
        return None
    weighted = sum(r["score"] * r["count"] for r in rows) / total_cnt
    simple = sum(r["score"] for r in rows) / len(rows)
    return {"province": prov or t.sheet, "year": t.year, "category": category or "",
            "batch": batch or "", "rows": rows, "total_count": total_cnt,
            "weighted": round(weighted, 4), "simple": round(simple, 4),
            "diff": round(abs(weighted - simple), 4),
            "source_url": t.url, "source_title": t.title}


def format_weighted(hit):
    rows = hit["rows"]
    n = len(rows)
    w_expr = "+".join(f"{int(r['score']) if float(r['score']).is_integer() else r['score']}×{int(r['count'])}"
                      for r in rows)
    s_expr = "+".join(str(int(r["score"]) if float(r["score"]).is_integer() else r["score"]) for r in rows)
    cnt = int(hit["total_count"]) if float(hit["total_count"]).is_integer() else hit["total_count"]
    cat = f"{hit['category']}类" if hit.get("category") else ""
    return (f"{hit['year']}年{hit['province']}省{hit.get('batch') or ''}{cat}共 {n} 个专业："
            f"按各专业录取人数加权计算的平均最低分 =（{w_expr}）÷{cnt} = {hit['weighted']:.2f} 分；"
            f"{n} 个专业最低分的简单算术平均 =（{s_expr}）÷{n} = {hit['simple']:.2f} 分；"
            f"两者相差 {hit['diff']:.2f} 分。")


def table_lookup(query, store=None):
    """确定性查表：年份+省份 sheet + 专业行 + 目标列。无该省/年数据时返回 missing。"""
    q = query or ""
    # 制度/推免/奖助等语境下（“六级最低要求是多少分”）不得被录取专业表“英语”截胡
    if re.search(r"管理办法|办法|规定|细则|章程|推免|免试|四六级|六级|四级|CET|"
                 r"奖学金|助学金|学位授予|转专业", q) and not re.search(
            r"录取|最低分|最高分|平均分|位次|投档|分数线", q):
        return None
    store = store or _store()
    if not store.tables:
        return None
    tables = _score_tables(store)
    if not tables:
        return None
    col = pick_column(query)
    if col is None:
        return None
    # 字段守卫：录取表的“人数”列是录取人数，只能回答录取/招生口径；
    # 问“2023级人数/在校生人数/学院人数”不得用录取表冒充（红线 3）
    if col == "人数" and not any(k in query for k in ("录取", "招生", "招收", "计划", "招多少")):
        return None
    prov = _province_in(query)
    year = _year_in(query)
    category = _category_in(query)
    t, _target_year = _pick_table(tables, prov=prov, year=year, query=query)
    if t is None:
        return _missing_hit(tables, prov, year, col) if prov else None
    mcol = _major_col(t)
    if mcol is None:
        return None
    sc = _subject_col(t)
    batch_col = next((c for c in t.columns if "批次" in c), None)
    batch = next((b for b in ("普通类", "本科批", "艺术类", "中外合作", "地方专项",
                              "国家专项", "综合评价", "乡村")
                  if b in query), None)
    for r in t.rows:
        if batch and batch_col:
            cell = str(r.get(batch_col, "")).strip()
            if cell and batch not in cell:
                continue
        if not _row_matches_category(r, sc, category):
            continue
        major = str(r.get(mcol, "")).strip()
        base = re.split(r"[（(]", major)[0].strip() or major
        if major and (major in query or base in query
                      or (len(base) >= 4 and base[:4] in query)
                      or (len(major) >= 4 and major[:4] in query)):
            use_col = col
            raw = r.get(use_col)
            num = _to_number(raw)
            if num is None and use_col == "最低分位次" and "最低分" in r:
                use_col = "最低分"
                raw = r.get(use_col)
                num = _to_number(raw)
            if num is None:
                continue
            return {"value": num, "raw": raw, "major": major, "sheet": t.sheet,
                    "year": t.year, "column": use_col, "batch": batch,
                    "category": str(r.get(sc, "")) if sc else "",
                    "data_kind": "admission",
                    "year_default": year is None,
                    "source": t.source, "source_url": t.url, "source_title": t.title}
    return None


def table_sum(query, store=None):
    """按选科/批次条件对某列求和。返回 dict 或 None。

    只处理“合计/总数/人数”类求和；问“最低分”等统计值时交给 score_summary，
    避免把各省各专业最低分错误相加。
    """
    q = query or ""
    if re.search(r"最低分|最高分|平均分|分数线", q) and not re.search(r"合计|总数|多少人|人数", q):
        return None
    store = store or _store()
    if not store.tables:
        return None
    tables = _score_tables(store)
    t, _y = _pick_table(tables, prov=_province_in(query), year=_year_in(query), query=query)
    if t is None:
        return None
    subj_col = _subject_col(t)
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
    return {"total": total, "n": n, "sheet": t.sheet, "year": t.year, "column": col,
            "subject": subj, "majors": majors, "source": t.source, "source_url": t.url,
            "source_title": t.title}


def table_total(query, store=None):
    """汇总本科录取人数：无省份时跨省求和，指定省份时只汇该省。"""
    if re.search(r"平均|加权|算术|相差|差多少|差几|之比|百分比|百分之", query or ""):
        return None
    if not any(k in query for k in ("录取人数", "招生人数", "录取总数")):
        return None
    if any(k in query for k in ("研究生", "考研", "硕士", "博士", "教师", "教职工",
                                "校友", "本科生人数", "在校生", "报名")):
        return None
    store = store or _store()
    tables = _score_tables(store)
    if not tables:
        return None
    prov = _province_in(query)
    years = _years_of(tables)
    target_year = _year_in(query) or (max(years) if years else None)
    cand = [t for t in tables if target_year is None or t.year == target_year]
    prov_t = next((t for t in cand if t.sheet == prov), None) if prov else None
    targets = [prov_t] if prov_t else cand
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
            "province": prov if prov_t else None, "year": target_year,
            "source": targets[0].source if targets else "",
            "source_url": targets[0].url if targets else "",
            "source_title": targets[0].title if targets else ""}


def format_total(hit):
    scope = f"{hit['province']}省" if hit["province"] else f"{hit['sheets']} 个省份"
    yr = f"{hit['year']}年" if hit.get("year") else ""
    return f"{yr}{scope}合计录取 {int(hit['total'])} 人（共 {hit['n']} 条专业记录）。"


def table_list(query, store=None):
    """列出某省各专业录取最低分；指定省份无数据时返回 missing（不回退其他省）。"""
    if not any(k in query for k in ("各专业", "所有专业", "专业分数线", "录取分数线")):
        return None
    store = store or _store()
    tables = _score_tables(store)
    if not tables:
        return None
    prov = _province_in(query)
    year = _year_in(query)
    category = _category_in(query)
    t, _target_year = _pick_table(tables, prov=prov, year=year, query=query)
    if t is None:
        if prov:
            hit = _missing_hit(tables, prov, year)
            hit.update({"rows": [], "source": "", "source_url": ""})
            return hit
        return None
    mcol = _major_col(t)
    for r in t.rows:
        major = str(r.get(mcol, "")).strip() if mcol else ""
        if not major:
            continue
        base = re.split(r"[（(]", major)[0].strip() or major
        if major in query or base in query or (len(base) >= 4 and base[:4] in query):
            return None
    sc = _subject_col(t)
    rows = []
    for r in t.rows:
        if not _row_matches_category(r, sc, category):
            continue
        major = str(r.get(mcol, "")).strip() if mcol else ""
        score = _to_number(r.get("最低分"))
        if major and score is not None:
            rows.append((major, score))
    if not rows:
        return None
    rows.sort(key=lambda x: -x[1])
    return {"sheet": t.sheet, "year": t.year, "category": category, "rows": rows,
            "source": t.source, "source_url": t.url, "source_title": t.title}


def format_list(hit, query=""):
    def fmt(s):
        return str(int(s)) if float(s).is_integer() else s
    if hit.get("missing"):
        covered = "、".join(hit.get("covered") or [])
        years = hit.get("years") or []
        yr_txt = f"（现有年份：{'、'.join(str(y) for y in years)} 年）" if years else ""
        return (f"资料中的录取分数统计表未收录{hit['sheet']}（{hit.get('year') or '该年份'}）的数据；"
                f"现有表覆盖 {len(hit.get('covered') or [])} 个省份：{covered}。{yr_txt}"
                "为避免给出不准确的分数，本条不作推测。")
    items = "；".join(f"{m} {fmt(s)}" for m, s in hit["rows"][:15])
    more = "" if len(hit["rows"]) <= 15 else f" 等 {len(hit['rows'])} 个专业"
    yr = f"{hit['year']}年" if hit.get("year") else ""
    cat = f"（{hit['category']}类）" if hit.get("category") else ""
    return f"{yr}{hit['sheet']}各专业录取最低分{cat}：{items}{more}。"


def format_lookup(hit):
    if hit.get("missing"):
        covered = "、".join(hit.get("covered") or [])
        years = hit.get("years") or []
        yr_txt = f"（现有年份：{'、'.join(str(y) for y in years)} 年）" if years else ""
        return (f"资料中的录取分数统计表未收录{hit['sheet']}（{hit.get('year') or '该年份'}）的数据；"
                f"现有表覆盖 {len(hit.get('covered') or [])} 个省份：{covered}。{yr_txt}"
                "为避免给出不准确的分数，本条不作推测。")
    val = hit["value"]
    val = int(val) if float(val).is_integer() else val
    yr = f"，{hit['year']}年" if hit.get("year") else ""
    cat = f"，{hit['category']}" if hit.get("category") else ""
    batch = f"，{hit['batch']}" if hit.get("batch") else ""
    note = (f"（问题未指定年份，按现有最新 {hit['year']} 年表作答；如需其他年份请注明）"
            if hit.get("year_default") else "")
    return f"{hit['major']}（{hit['sheet']}{yr}{cat}{batch}）的{hit['column']}为 {val}。{note}"


def table_meta(query, store=None):
    """录取分数表的元信息：覆盖省份/年份/某年某省专业清单。"""
    q = query or ""
    asks_prov = any(k in q for k in ("多少省份", "哪些省份", "覆盖省", "哪些省", "省份"))
    asks_year = any(k in q for k in ("哪些年份", "哪几年", "年份", "哪一年", "几几年"))
    asks_major = "专业" in q and any(k in q for k in ("哪些", "有哪些", "清单", "列表", "包含"))
    if not (("录取" in q or "分数" in q or "统计表" in q) and (asks_prov or asks_year or asks_major)):
        return None
    store = store or _store()
    tables = _score_tables(store)
    if not tables:
        return {"missing": True}
    years = _years_of(tables)
    latest = max(years) if years else None
    provinces = sorted({t.sheet for t in tables if t.year == latest})
    out = {"years": years, "latest": latest, "provinces": provinces}
    if asks_major:
        prov = _province_in(q)
        year = _year_in(q) or latest
        if prov:
            t = next((x for x in tables if x.year == year and x.sheet == prov), None)
            if t is None:
                return {"missing": True, "province": prov, "year": year, "years": years,
                        "provinces": sorted({x.sheet for x in tables if x.year == year})}
            mcol = _major_col(t)
            majors = [str(r.get(mcol, "")).strip() for r in t.rows
                      if mcol and str(r.get(mcol, "")).strip()]
            out.update({"kind": "majors", "province": prov, "year": year, "majors": majors})
            return out
    if asks_year and not asks_prov:
        out.update({"kind": "years"})
        return out
    out.update({"kind": "provinces"})
    return out


def format_meta(hit):
    if hit.get("missing"):
        if hit.get("province"):
            return (f"资料中的录取分数统计表未收录{hit['province']}（{hit.get('year')}年）的数据；"
                    f"{hit.get('year')}年表覆盖 {len(hit.get('provinces') or [])} 个省份。")
        return "资料中未找到录取分数统计表。"
    years = hit.get("years") or []
    provinces = hit.get("provinces") or []
    if hit.get("kind") == "majors":
        majors = hit.get("majors") or []
        names = "、".join(majors[:20])
        more = "" if len(majors) <= 20 else f" 等 {len(majors)} 个专业"
        return (f"{hit['year']}年{hit['province']}录取分数统计表包含 {len(majors)} 个专业："
                f"{names}{more}。")
    if hit.get("kind") == "years":
        return (f"录取分数统计表覆盖 {len(years)} 个年份：{'、'.join(str(y) for y in years)} 年；"
                f"最新为 {hit['latest']} 年，覆盖 {len(provinces)} 个省份。")
    yr_txt = f"{years[0]}—{years[-1]}" if len(years) > 1 else (str(years[0]) if years else "")
    return (f"录取分数统计表（最新 {hit['latest']} 年）覆盖 {len(provinces)} 个省份："
            f"{'、'.join(provinces)}；共包含 {'、'.join(str(y) for y in years)} 年数据"
            f"（{yr_txt} 年）。")


def score_summary(query, store=None):
    """省内某科类录取最低分概览（如“2026年江苏省物理类录取最低分是多少”）。"""
    q = query or ""
    if not any(k in q for k in ("录取最低分", "最低分", "分数线", "投档线")):
        return None
    prov = _province_in(q)
    if not prov:
        return None
    category = _category_in(q)
    year = _year_in(q)
    store = store or _store()
    tables = _score_tables(store)
    if not tables:
        return None
    t, _target_year = _pick_table(tables, prov=prov, year=year, query=q)
    if t is None:
        years = _years_of(tables)
        target_year = year or (max(years) if years else None)
        cand = [x for x in tables if x.year == target_year]
        return {"missing": True, "province": prov, "year": target_year,
                "category": category, "covered": sorted({x.sheet for x in cand}),
                "years": years}
    mcol = _major_col(t)
    sc = _subject_col(t)
    batch_col = next((c for c in t.columns if "批次" in c), None)
    batch = next((b for b in ("本科批", "普通类", "地方专项", "国家专项", "艺术类", "综合评价")
                  if b in q), None)
    rows = []
    for r in t.rows:
        if not _row_matches_category(r, sc, category):
            continue
        if batch and batch_col and batch not in str(r.get(batch_col, "")):
            continue
        v = _to_number(r.get("最低分"))
        if v is None:
            continue
        rows.append((str(r.get(mcol, "")).strip(), v,
                     str(r.get(batch_col, "")) if batch_col else ""))
    if not rows:
        return {"missing": True, "province": prov, "year": t.year, "category": category,
                "covered": sorted({x.sheet for x in tables if x.year == t.year}),
                "years": _years_of(tables)}
    if not batch:
        pref = [x for x in rows if ("本科批" in x[2] or "普通类" in x[2])]
        if pref:
            rows = pref
    min_score = min(v for _, v, _ in rows)
    min_majors = sorted({m for m, v, _ in rows if v == min_score})
    max_score = max(v for _, v, _ in rows)
    return {"province": t.sheet, "year": t.year, "category": category or "",
            "batch": batch or (rows[0][2] if rows else ""),
            "min_score": min_score, "max_score": max_score,
            "majors": min_majors, "n": len(rows),
            "source": t.source, "source_url": t.url, "source_title": t.title}


def format_summary(hit):
    if hit.get("missing"):
        covered = "、".join(hit.get("covered") or [])
        years = hit.get("years") or []
        yr_txt = f"（现有年份：{'、'.join(str(y) for y in years)} 年）" if years else ""
        return (f"资料中的录取分数统计表未收录{hit.get('province')}（{hit.get('year') or ''}）"
                f"{hit.get('category') or ''}类的数据；现有表覆盖：{covered}。{yr_txt}"
                "为避免给出不准确的分数，本条不作推测。")
    cat = f"{hit['category']}类" if hit.get("category") else ""
    batch = f"{hit['batch']}" if hit.get("batch") else ""
    majors = "、".join(hit["majors"][:5])
    return (f"{hit['year']}年{hit['province']}省{batch}{cat}各专业录取最低分中，"
            f"最低为 {int(hit['min_score'])} 分（{majors}）；"
            f"该口径共 {hit['n']} 个专业，最低分区间 {int(hit['min_score'])}—{int(hit['max_score'])} 分。"
            "（口径：仅按录取最低分统计，不含位次换算）")


# ------------------------------------------------------------------ 综合评价计划
_PLAN_CACHE = None


def _load_plan():
    global _PLAN_CACHE
    if _PLAN_CACHE is None:
        _PLAN_CACHE = _read_json(os.path.join(config.STRUCTURED_DIR, "zhcp_2026.json")) or {}
    return _PLAN_CACHE


def plan_sum(query):
    """综合评价计划合计：按“首选 + 再选”科目筛选后求和（支持 combos 与旧扁平结构）。"""
    data = _load_plan()
    if not data:
        return None
    q = query or ""
    # 守卫（review P1-4 追问）：必须确实在问招生计划/综合评价，避免“2026 江苏 物理类 住宿费”
    # 这类带选科词的追问被误判成综合评价计划查询
    if not re.search(r"计划|可报|综合评价|招生计划|专业数", q):
        return None
    plan_year = data.get("year", 2026) if isinstance(data, dict) else 2026
    first = "物理" if "物理" in q else ("历史" if "历史" in q else None)
    ask_all = ("综合评价" in q and bool(re.search(r"计划|招生", q))
               and bool(re.search(r"合计|总共|总数|多少|规模", q))
               and not re.search(r"哪个|更多|比较|对比|还是|普通批", q))
    if not first and not ask_all:
        return None
    req_years = query_years(q, loose=True)
    if not year_ok(req_years, plan_year):
        return {"missing": True, "requested": sorted(req_years), "year": plan_year,
                "source_url": (data.get("source") if isinstance(data, dict) else "") or ""}
    if not first:
        # “综合评价招生计划合计多少人”→ 全部组合总和（不按选科筛选）
        if ask_all:
            rows = []
            if isinstance(data, dict) and data.get("combos"):
                for c in data["combos"]:
                    for mj in c.get("majors") or []:
                        rows.append({"专业": mj.get("name", ""), "计划": mj.get("plan", 0)})
            if rows:
                total = sum(int(r.get("计划", 0)) for r in rows)
                return {"total": total, "n": len(rows), "first": None,
                        "year": data.get("year", 2026), "subs": [], "unlimited": True,
                        "majors": [r.get("专业", "") for r in rows],
                        "source_url": data.get("source") or ""}
        return None
    m = re.search(r"再选([^，。？\s]{1,12})", q)
    subs = None
    only_unlimited = False
    if m:
        frag = m.group(1)
        if "不限" in frag:
            only_unlimited = True
            subs = {"不限"}
        else:
            subs = set(re.findall(r"政治|地理|化学|生物", frag))
            if not subs:
                return None
    year = data.get("year", 2026) if isinstance(data, dict) else 2026
    rows = []
    if isinstance(data, dict) and data.get("combos"):
        for c in data["combos"]:
            if c.get("first") != first:
                continue
            second = c.get("second") or []
            if only_unlimited:
                if "不限" not in second:
                    continue
            elif subs is not None:
                if "不限" not in second and not (set(second) & subs):
                    continue
            for mj in c.get("majors") or []:
                rows.append({"专业": mj.get("name", ""), "计划": mj.get("plan", 0)})
    elif isinstance(data, list):
        for r in data:
            if r.get("首选") != first:
                continue
            req = r.get("再选", "不限")
            if only_unlimited and req != "不限":
                continue
            if subs is not None and not only_unlimited and req != "不限" and req not in subs:
                continue
            rows.append(r)
    if not rows:
        return None
    total = sum(int(r.get("计划", 0)) for r in rows)
    majors = [r.get("专业", "") for r in rows]
    subs_out = sorted(s for s in (subs or set()) if s != "不限")
    # 占比类计算（如“首选物理的计划合计占全部招生计划的百分之几”）
    if re.search(r"占|百分之|比例|占比", q) and re.search(r"全部|总计划|招生计划|所有", q):
        all_total = 0
        if isinstance(data, dict) and data.get("combos"):
            for c in data["combos"]:
                for mj in c.get("majors") or []:
                    all_total += int(mj.get("plan", 0) or 0)
        elif isinstance(data, list):
            for r in data:
                all_total += int(r.get("计划", 0) or 0)
        if all_total:
            return {"ratio": total / all_total * 100, "part": total, "all_total": all_total,
                    "first": first, "year": year, "subs": subs_out,
                    "unlimited": only_unlimited or subs is None, "n": len(rows),
                    "majors": majors,
                    "source_url": (data.get("source") if isinstance(data, dict) else "") or ""}
    return {"total": total, "n": len(rows), "first": first, "year": year,
            "subs": subs_out,
            "unlimited": only_unlimited or subs is None, "majors": majors,
            "source_url": (data.get("source") if isinstance(data, dict) else "") or ""}


def format_plan(hit):
    parts = "、".join(hit["majors"][:12])
    more = "" if len(hit["majors"]) <= 12 else f" 等 {len(hit['majors'])} 个专业"
    yr = f"{hit.get('year', 2026)}年" if hit.get("year") else ""
    if hit.get("ratio") is not None:
        pct = f"{hit['ratio']:.2f}".rstrip("0").rstrip(".")
        subs = "、".join(hit["subs"]) if hit.get("subs") else ""
        scope = f"首选{hit['first']}" + (f"、再选{subs}" if subs else "（各再选组合）")
        return (f"{yr}综合评价招生中，{scope}可报专业 {hit['n']} 个，计划合计 {hit['part']} 人；"
                f"全部招生计划 {hit['all_total']} 人，前者占 {pct}%"
                f"（{hit['part']}÷{hit['all_total']}）。")
    if not hit.get("first"):
        return (f"{yr}综合评价招生计划：共 {hit['n']} 个专业（含各选科组合），"
                f"计划合计 {hit['total']} 人。（专业：{parts}{more}）")
    subs = "、".join(hit["subs"]) if hit.get("subs") else "不限"
    return (f"{yr}综合评价（首选{hit['first']}、再选{subs}）：可报专业 {hit['n']} 个，"
            f"计划合计 {hit['total']} 人。（专业：{parts}{more}）")


# ------------------------------------------------------------------ 学费 / 住宿费
_FEES_CACHE = None
_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10}
_DIFF_WORDS = ("多交", "多出", "多花", "少交", "差多少", "贵多少", "便宜多少",
               "多多少", "少多少", "高多少", "低多少")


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
        _FEES_CACHE = _read_json(os.path.join(config.STRUCTURED_DIR, "fees_2026.json")) or {}
    return _FEES_CACHE


def fee_calc(query):
    """学费 + 住宿费：预收额 / 任意两类差额 / 仅住宿费×年数 / 比例 / 收费标准全表。"""
    fees = _load_fees()
    if not fees:
        return None
    q = query or ""
    fee_year = fees.get("年度") or 2026
    req_years = query_years(q, loose=True)
    # 守卫 A（review P0-4）：本表仅本科口径；问硕士/博士/研究生/非全日制等不得套用本科收费
    if any(k in q for k in ("硕士", "博士", "研究生", "非全日制", "专硕", "学硕", "直博")):
        return None
    # 守卫 B（review P0-2）：必须先有“学费/住宿费/收费标准”等主题词，且排除他类收费（网费/水电/医保…）
    _TUI_KW = ("学费", "住宿费", "宿舍费", "收费标准", "预收", "上浮", "多退少补",
               "总费用", "四年总", "四年费用", "住宿费用")
    if not any(k in q for k in _TUI_KW):
        return None
    _OTHER_FEE = ("网费", "校园网", "宽带", "网络", "水电", "电费", "水费", "医保", "保险",
                  "重修费", "重修", "停车", "校园卡", "补办", "报名费", "考试费", "话费",
                  "流量", "快递", "洗衣", "军训", "体检", "住宿条件", "宿舍条件")
    if any(k in q for k in _OTHER_FEE) and not any(k in q for k in ("学费", "住宿费", "宿舍费")):
        return None
    # 字段守卫：必须是费用语境才走学费/住宿费计算（“宿舍桃苑的位置”不答住宿费）
    _FEE_CTX = ("学费", "住宿费", "宿舍费", "收费", "费用", "元", "多交", "少交", "多花", "少花",
                "贵多少", "便宜多少", "贵不贵", "预收", "合计", "总额", "上浮", "总费用",
                "百分之", "占比", "比例", "多少钱", "差额")
    if not any(k in q for k in _FEE_CTX):
        return None
    if not year_ok(req_years, fee_year):
        return {"kind": "missing", "requested": sorted(req_years), "year": fee_year,
                "source_url": fees.get("来源URL") or ""}
    found = sorted((q.find(c), c) for c in ("文科", "理科", "工科", "艺术") if c in q)
    cats = [c for _, c in found]
    cat = cats[0] if cats else None
    acc = fees.get("住宿费", 0)
    years = _parse_years(q)
    uplift_ratio = fees.get("优势学科上浮", 0.0)
    has_up = ("优势学科" in q or "上浮" in q)
    comparative = any(k in q for k in _DIFF_WORDS)

    # ① 两类专业费用之比（如“文科总费用约为艺术生的百分之多少”）
    if len(cats) >= 2 and any(k in q for k in ("百分之", "占比", "比例")):
        a = fees["学费"].get(cats[0], 0) + acc
        b = fees["学费"].get(cats[1], 0) + acc
        if a and b:
            return {"kind": "ratio", "ratio": a / b * 100, "a_cat": cats[0], "b_cat": cats[1],
                    "a": a, "b": b, "years": years,
                    "caliber": f"{cats[0]}类 vs {cats[1]}类，含住宿费"}

    # ② 仅住宿费 × 年数（同时问学费时走下方收费标准/合计分支，避免只答住宿费）
    if not cats and ("住宿" in q or "宿舍费" in q) and "学费" not in q:
        return {"kind": "acc_only", "accommodation": acc, "years": years,
                "total": round(acc * years, 2),
                "caliber": f"住宿费 {acc} 元/年 × {years} 年"}

    # ③ 任意两类差额（跨类别 + 可选优势学科上浮 + 可选住宿费）
    if len(cats) >= 2 and (comparative or "比" in q):
        a_cat, b_cat = cats[0], cats[1]
        up_a = uplift_ratio if has_up else 0.0
        up_b = uplift_ratio if (has_up and f"{b_cat}类优势学科" in q) else 0.0
        a_tuition = round(fees["学费"].get(a_cat, 0) * (1 + up_a), 2)
        b_tuition = round(fees["学费"].get(b_cat, 0) * (1 + up_b), 2)
        include_acc = "住宿" in q or "总费用" in q
        a_total = round(a_tuition + (acc if include_acc else 0), 2)
        b_total = round(b_tuition + (acc if include_acc else 0), 2)
        per_year = round(a_total - b_total, 2)
        return {"kind": "diff2", "a_cat": a_cat, "b_cat": b_cat,
                "a_tuition": a_tuition, "b_tuition": b_tuition,
                "uplift": up_a, "include_acc": include_acc,
                "accommodation": acc if include_acc else 0,
                "per_year_diff": per_year, "years": years,
                "total_diff": round(per_year * years, 2),
                "asked_years": ("四年" in q or bool(re.search(r"[一二两三四五]年", q))),
                "caliber": (f"{a_cat}类" + ("优势学科（学费上浮）" if up_a else "")
                            + f" vs {b_cat}类，" + ("含住宿费" if include_acc else "仅学费口径"))}

    # ④ 同类优势学科上浮差额
    if comparative and has_up:
        cat2 = cat or "工科"
        base = fees["学费"].get(cat2, 0)
        if base and uplift_ratio:
            return {"kind": "uplift", "diff_cat": cat2, "base": base, "uplift": uplift_ratio,
                    "per_year_diff": round(base * uplift_ratio, 2),
                    "years": years, "total_diff": round(base * uplift_ratio * years, 2),
                    "caliber": f"{cat2}类优势学科（学费上浮 {uplift_ratio:.0%}） vs 普通{cat2}类"}

    if cat is None:
        if any(k in q for k in ("学费", "住宿费", "宿舍费", "收费标准", "收费", "住宿")):
            return {"kind": "general", "fees": fees}
        return None
    base = fees["学费"].get(cat)
    if not base:
        return None
    uplift = uplift_ratio if has_up else 0.0
    tuition = round(base * (1 + uplift), 2)
    per_year = round(tuition + acc, 2)
    return {"kind": "single", "cat": cat, "base": base, "uplift": uplift, "tuition": tuition,
            "accommodation": acc, "years": years, "per_year": per_year,
            "total": round(per_year * years, 2),
            "caliber": f"{cat}类专业，学费+住宿费，按 {years} 年标准不变估算"}


def format_fee(hit):
    def fmt(x):
        return str(int(x)) if float(x).is_integer() else f"{x:.2f}"
    kind = hit.get("kind")
    if kind == "ratio":
        return (f"口径：{hit['a_cat']}类 vs {hit['b_cat']}类（含住宿费）。"
                f"{hit['a_cat']}类专业每年（学费+住宿费）{fmt(hit['a'])} 元，"
                f"{hit['b_cat']}类 {fmt(hit['b'])} 元，"
                f"前者约为后者的 {hit['ratio']:.1f}%。")
    if kind == "acc_only":
        return (f"口径：{hit['caliber']}。住宿费 {fmt(hit['accommodation'])} 元/年，"
                f"按 {hit['years']} 年预收合计 {fmt(hit['total'])} 元"
                f"（暂按标准预收，多退少补）。")
    if kind == "diff2":
        a_t = hit["a_tuition"]
        b_t = hit["b_tuition"]
        acc_note = (f"；另加住宿费 {fmt(hit['accommodation'])} 元/年" if hit["include_acc"] else "")
        head = (f"口径：{hit['caliber']}。{hit['a_cat']}类"
                + (f"优势学科（学费上浮 {hit['uplift']:.0%}）" if hit["uplift"] else "")
                + f"学费 {fmt(a_t)} 元/年，{hit['b_cat']}类 {fmt(b_t)} 元/年{acc_note}；")
        d = hit["per_year_diff"]
        word = "多" if d >= 0 else "少"
        d_abs, t_abs = abs(d), abs(hit["total_diff"])
        if hit.get("asked_years"):
            return (head + f"每年{word} {fmt(d_abs)} 元，"
                           f"按 {hit['years']} 年计共{word} {fmt(t_abs)} 元。")
        return (head + f"每年{word} {fmt(d_abs)} 元"
                       f"（按 {hit['years']} 年计共{word} {fmt(t_abs)} 元）。")
    if kind == "uplift" or hit.get("diff_cat"):
        return (f"口径：{hit.get('caliber', '同类专业学费上浮差额')}。"
                f"{hit['diff_cat']}类优势学科专业学费上浮 {hit['uplift']:.0%}，"
                f"每年比普通{hit['diff_cat']}类多交 {fmt(hit['per_year_diff'])} 元"
                f"（{fmt(hit['base'])}×{hit['uplift']:.0%}）；"
                f"按 {hit['years']} 年计共多 {fmt(hit['total_diff'])} 元。")
    if kind == "general" or hit.get("general"):
        fees = hit["fees"]
        parts = "、".join(f"{k} {v} 元/学年" for k, v in fees["学费"].items())
        return (f"学费标准：{parts}；优势学科专业在此基础上上浮 "
                f"{fees['优势学科上浮']:.0%}；住宿费 {fees['住宿费']} 元/生·学年（预收，多退少补）。")
    uplift = f"（上浮 {hit['uplift']:.0%}，即 {fmt(hit['tuition'])} 元/年）" if hit["uplift"] else ""
    return (f"口径：{hit.get('caliber', hit['cat'] + '类专业')}。"
            f"{hit['cat']}类专业学费 {fmt(hit['base'])} 元/年{uplift}；"
            f"加住宿费 {fmt(hit['accommodation'])} 元/年，每年 {fmt(hit['per_year'])} 元，"
            f"{hit['years']} 年预收合计 {fmt(hit['total'])} 元。")


# ------------------------------------------------------------------ 实验教学中心面积 / 教师
_LAB_CACHE = None
_TEACHER_CACHE = None


def _load_json(name, cache_attr):
    global _LAB_CACHE, _TEACHER_CACHE
    if cache_attr == "lab":
        if _LAB_CACHE is None:
            _LAB_CACHE = _read_json(os.path.join(config.STRUCTURED_DIR, name)) or {}
        return _LAB_CACHE
    if _TEACHER_CACHE is None:
        _TEACHER_CACHE = _read_json(os.path.join(config.STRUCTURED_DIR, name)) or {}
    return _TEACHER_CACHE


def structured_status():
    """结构化数据的可用性快照（供 /health 与建模脚本检查；不触发 xlsx 解析）。"""
    ensure_fresh()
    fees = _load_fees()
    plan = _load_plan()
    lab = _read_json(os.path.join(config.STRUCTURED_DIR, "lab_centers.json"))
    teacher = _read_json(os.path.join(config.STRUCTURED_DIR, "teacher_ratio.json"))
    adm_files = glob.glob(os.path.join(config.STRUCTURED_DIR, "admission_scores_*.json"))
    years, provs = set(), set()
    for p in adm_files:
        m = re.search(r"admission_scores_(.+)_(\d{4})\.json$", os.path.basename(p))
        if m:
            provs.add(m.group(1))
            years.add(int(m.group(2)))
    st = {
        "structured_dir": config.STRUCTURED_DIR,
        "fees": bool(fees),
        "lab_centers": bool(lab),
        "teacher_ratio": bool(teacher),
        "plan_2026": bool(plan),
        "tables": len(adm_files) if adm_files else len(
            glob.glob(os.path.join(config.RAW_DIR, "files", "*.xls*"))),
        "admission_scores": {"files": len(adm_files), "provinces": len(provs),
                             "years": sorted(years)},
        "last_error": _LAST_ERROR,
    }
    missing = []
    if not st["fees"]:
        missing.append("fees_2026.json")
    if not st["plan_2026"]:
        missing.append("zhcp_2026.json")
    if not st["teacher_ratio"]:
        missing.append("teacher_ratio.json")
    if not st["lab_centers"]:
        missing.append("lab_centers.json")
    st["missing"] = missing
    return st


def _center_key(name):
    for suf in ("实验教学中心", "实验教学部", "实验室", "实验中心"):
        name = str(name).replace(suf, "")
    return name.strip()


def _match_centers(text, centers):
    """按中心名称（去后缀）匹配文本中提到的实验教学中心。"""
    q = text or ""
    matched = []
    for c in centers:
        key = _center_key(c["name"])
        if key and (key in q or (len(key) >= 4 and key[:4] in q)):
            matched.append(c)
    # 短键泛词消歧：“工程”同时命中“信息与通信工程”时，丢弃被包含的短键中心
    if len(matched) > 1:
        keys = [_center_key(c["name"]) for c in matched]
        matched = [c for c, k in zip(matched, keys)
                   if not any(k != k2 and k in k2 for k2 in keys)]
    return matched


def area_share(query):
    """实验教学中心面积：两组差额与占比 / 剔除最小后的平均 / 多中心占比 / 单中心面积。"""
    q = query or ""
    if not (("实验教学中心" in q) or ("实验中心" in q) or ("实验教学部" in q)
            or ("实验室" in q and "面积" in q)):
        return None
    data = _load_json("lab_centers.json", "lab")
    if not data:
        return None
    data_year = data.get("year") or 2024
    req_years = query_years(q, loose=True)
    if not year_ok(req_years, data_year):
        return {"missing": True, "requested": sorted(req_years), "year": data_year,
                "source_url": data.get("source") or ""}
    total = data.get("total_area") or data.get("总面积") or 0
    raw_centers = data.get("centers") or data.get("中心") or []
    centers = [{"name": c.get("name") or c.get("名称", ""),
                "area": c.get("area") or c.get("面积", 0)} for c in raw_centers]
    if not total or not centers:
        return None

    # ① 剔除某中心后的其余中心平均面积（如“剔除面积最小的 X 后，其余 17 个中心平均面积”）
    if re.search(r"平均", q) and re.search(r"剔除|去掉|去除|除去|扣除", q):
        excl = _match_centers(q, centers)
        ex = min(excl, key=lambda c: c["area"]) if excl else min(centers, key=lambda c: c["area"])
        rest = [c for c in centers if c is not ex]
        if rest:
            base = total if total else sum(c["area"] for c in centers)
            diff_area = base - ex["area"]
            return {"avg_excl": True, "excluded": ex["name"],
                    "excluded_area": ex["area"], "rest_total": diff_area,
                    "n": len(rest), "avg": round(diff_area / len(rest), 2),
                    "total": total, "source_url": data.get("source") or ""}

    # ② 两组中心面积之差 + 前者占比（“A、B、C 三个中心之和，比 D、E、F 三个中心之和多多少；前者占百分之几”）
    m_cmp = re.search(r"比", q)
    if m_cmp and re.search(r"多多少|少多少|差多少|之差|多几|少几", q):
        left = _match_centers(q[:m_cmp.start()], centers)
        right = _match_centers(q[m_cmp.end():], centers)
        if left and right:
            sl = sum(c["area"] for c in left)
            sr = sum(c["area"] for c in right)
            return {"compare": True, "left": [c["name"] for c in left],
                    "right": [c["name"] for c in right],
                    "left_sum": sl, "right_sum": sr, "diff": sl - sr,
                    "ratio": sl / total, "total": total,
                    "source_url": data.get("source") or ""}

    matched = _match_centers(q, centers)
    if not matched:
        return None
    asks_total = any(k in q for k in ("占", "比例", "占比", "之和", "合计", "总共", "一共", "合计面积"))
    if len(matched) == 1 and not asks_total:
        c = matched[0]
        return {"single": True, "name": c["name"], "area": c["area"], "total": total,
                "ratio": c["area"] / total, "source_url": data.get("source") or ""}
    s = sum(c["area"] for c in matched)
    return {"single": False, "sum": s, "total": total, "ratio": s / total,
            "centers": [c["name"] for c in matched],
            "source_url": data.get("source") or ""}


def format_area(hit):
    if hit.get("avg_excl"):
        return (f"剔除面积最小的 {hit['excluded']}（{hit['excluded_area']} 平方米）后，"
                f"其余 {hit['n']} 个实验教学中心平均面积 ="
                f"（{hit['total']} - {hit['excluded_area']} = {hit['rest_total']}）÷ {hit['n']} "
                f"≈ {hit['avg']} 平方米。")
    if hit.get("compare"):
        d = hit["diff"]
        word = "多" if d >= 0 else "少"
        return (f"{'、'.join(hit['left'])} 面积合计 {hit['left_sum']} 平方米，"
                f"{'、'.join(hit['right'])} 面积合计 {hit['right_sum']} 平方米；"
                f"前者比后者{word} {abs(d)} 平方米；"
                f"前者占报告表内总面积（{hit['total']} 平方米）的 {hit['ratio']:.2%}。")
    if hit.get("single"):
        return (f"{hit['name']}面积 {hit['area']} 平方米"
                f"（报告表内实验教学中心总面积 {hit['total']} 平方米，占 {hit['ratio']:.2%}）。")
    return (f"{'、'.join(hit['centers'])} 面积合计 {hit['sum']} 平方米，"
            f"占报告表内总面积（{hit['total']} 平方米）的 {hit['ratio']:.2%}。")


def college_compare(query):
    """学院简介口径：两所学院本科/研究生规模对比与占全校在校生比例。"""
    q = query or ""
    if not re.search(r"两院|学院简介|学院概况|学院口径|本科生.*研究生|研究生.*本科生", q):
        return None
    data = _read_json(os.path.join(config.STRUCTURED_DIR, "college_stats.json")) or {}
    colleges = data.get("colleges") or []
    if not colleges:
        return None
    matched = []
    for c in colleges:
        short = re.sub(r"^南京邮电大学", "", c.get("college") or "")
        key = short.split("、")[0]
        if len(key) >= 3 and key in q:
            matched.append((q.find(key), c))
    matched.sort(key=lambda x: x[0])
    if len(matched) < 2:
        return None
    details, ug, grads, total_students = [], 0, 0, 0
    for _pos, c in matched:
        u = int(c.get("undergraduates") or 0)
        tot = c.get("total_students")
        if tot is not None:
            g = int(tot) - u
            total_students += int(tot)
        else:
            g = int(c.get("graduates") or 0)
            total_students += u + g
        if u <= 0 or g <= 0:
            return None
        ug += u
        grads += g
        details.append({"college": re.sub(r"^南京邮电大学", "", c.get("college") or ""),
                        "ug": u, "grad": g, "total": u + g,
                        "source_url": c.get("source_url") or ""})
    asks_ratio = bool(re.search(r"占|比例|百分之|占比", q))
    asks_diff = bool(re.search(r"多多少|少多少|差多少|相差|比.*多|比.*少", q))
    if not asks_diff and not asks_ratio:
        return None
    ratio, den = None, None
    m = re.search(r"(\d{4,6})\s*人", q)
    if asks_ratio and m:
        den = int(m.group(1))
        if den:
            ratio = total_students / den * 100
    if asks_ratio and ratio is None:
        return None
    return {"details": details, "ug": ug, "grad": grads, "diff": ug - grads,
            "total_students": total_students, "ratio": ratio, "denominator": den,
            "asks_diff": asks_diff, "asks_ratio": asks_ratio}


def format_college(hit):
    parts = [f"{d['college']}本科生 {d['ug']} 人、研究生（硕士加博士）{d['grad']} 人"
             for d in hit["details"]]
    label = "两院" if len(hit["details"]) == 2 else "各学院"
    ans = "按学院简介口径：" + "；".join(parts) + f"。{label}本科生合计 {hit['ug']} 人，研究生合计 {hit['grad']} 人"
    if hit.get("asks_diff") or not hit.get("asks_ratio"):
        word = "多" if hit["diff"] >= 0 else "少"
        ans += f"，本科生比研究生{word} {abs(hit['diff'])} 人"
    ans += "。"
    if hit.get("asks_ratio") and hit.get("ratio") is not None:
        ans += (f"{label}在校生合计 {hit['total_students']} 人，占全校全日制在校生 "
                f"{hit['denominator']} 人的 {hit['ratio']:.2f}%。")
    return ans


def teacher_ratio(query):
    """教师折算 / 生师比：反推外聘折算系数并复算，或直接回答折合教师总数与生师比。"""
    q = query or ""
    topic = any(k in q for k in ("生师比", "师生比", "折合", "外聘折算", "外聘系数", "折算系数"))
    if not topic and any(k in q for k in ("专任教师", "外聘教师", "教师总数", "折合教师")):
        # 点名了报告/学年（或年份）的教师数：应走报告口径（缺失也要如实说明），不能用简介的当前值
        topic = any(k in q for k in ("报告", "学年")) or bool(query_years(q, loose=True))
    if not topic:
        return None
    data = _load_json("teacher_ratio.json", "teacher")
    if not data:
        return None
    zr = data.get("full_time") or data.get("专任教师") or 0
    wp = data.get("external") or data.get("外聘教师") or 0
    zh = data.get("equivalent") or data.get("折合教师") or 0
    xs = data.get("students") or data.get("折合在校生") or 0
    if not (zr and wp and zh and xs):
        return None
    data_year = data.get("year") or "2023-2024"
    req_years = query_years(q, loose=True)
    if not year_ok(req_years, data_year):
        return {"mode": "missing", "requested": sorted(req_years), "year": data_year,
                "source_url": data.get("source") or ""}
    coef = (zh - zr) / wp
    ratio = xs / zh
    mode = "coef" if ("反推" in q or "系数" in q) else "direct"
    out = {"mode": mode, "coef": coef, "ratio": ratio,
           "reported_ratio": data.get("ratio") or ratio,
           "zr": zr, "wp": wp, "zh": zh, "xs": xs,
           "year": data_year, "source_url": data.get("source") or ""}
    # 假设情景：系数提高/增加 delta 后复算折合教师总数与生师比（如“若系数提高0.25…”）
    m_delta = re.search(r"(?:提高|增加|上调|上升)\s*([0-9]*\.?[0-9]+)", q)
    if mode == "coef" and m_delta and re.search(r"若|假设|如果|变为|复算|分别", q):
        try:
            delta = float(m_delta.group(1))
        except ValueError:
            delta = None
        if delta is not None:
            new_coef = coef + delta
            new_zh = zr + wp * new_coef
            out.update({"mode": "hypo", "hypo_delta": delta, "new_coef": new_coef,
                        "new_zh": round(new_zh, 4),
                        "new_ratio": (xs / new_zh) if new_zh else 0.0})
    return out


def format_teacher(hit):
    if hit.get("mode") == "hypo":
        def f(x):
            return f"{float(x):.4f}".rstrip("0").rstrip(".")
        return (f"根据{hit['year']}学年本科教学质量报告：专任教师 {hit['zr']} 人、"
                f"外聘教师 {hit['wp']} 人、折合教师 {hit['zh']} 人、折合在校生 {hit['xs']} 人。"
                f"外聘折算系数 =（{hit['zh']} - {hit['zr']}）÷ {hit['wp']} = {hit['coef']:.2f}。"
                f"若该系数由现值提高 {f(hit['hypo_delta'])} 至 {f(hit['new_coef'])}："
                f"折合教师总数 = {hit['zr']} + {hit['wp']}×{f(hit['new_coef'])} = {f(hit['new_zh'])} 人；"
                f"折合在校生 {hit['xs']} 人不变时，生师比 = {hit['xs']} ÷ {f(hit['new_zh'])} "
                f"≈ {hit['new_ratio']:.2f}:1。")
    if hit.get("mode") == "coef":
        return (f"根据{hit['year']}学年本科教学质量报告：专任教师 {hit['zr']} 人、"
                f"外聘教师 {hit['wp']} 人、折合教师 {hit['zh']} 人、折合在校生 {hit['xs']} 人。"
                f"外聘折算系数 =（{hit['zh']} - {hit['zr']}）÷ {hit['wp']} = {hit['coef']:.2f}；"
                f"复算生师比 = {hit['xs']} ÷ {hit['zh']} = {hit['ratio']:.2f}:1"
                f"（报告公布值 {hit['reported_ratio']}:1）。")
    return (f"{hit['year']}学年本科教学质量报告：折合教师总数 {hit['zh']} 人"
            f"（专任教师 {hit['zr']} 人、外聘教师 {hit['wp']} 人），"
            f"折合在校生 {hit['xs']} 人，生师比 {hit['ratio']:.2f}:1。"
            f"（外聘折算系数 =（{hit['zh']}-{hit['zr']}）÷{hit['wp']} = {hit['coef']:.2f}）")


def format_sum(hit):
    total = hit["total"]
    total = int(total) if float(total).is_integer() else total
    parts = "、".join(hit["majors"][:10])
    yr = f"{hit['year']}年" if hit.get("year") else ""
    return (f"{yr}选科“{hit['subject']}”可报专业 {hit['n']} 个，{hit['column']}合计 {total}。"
            f"（专业：{parts}）")
