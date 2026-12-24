# -*- coding: utf-8 -*-
"""生成 ``data/structured/*.json``：从**采集到的原始页面 / 附件 / 表格**确定性抽取结构化数据。

产出：
- fees_2026.json            收费标准（学科类学费/上浮/住宿费）
- zhcp_2026.json            综合评价招生分选科计划（combos 结构）
- teacher_ratio.json        专任/外聘/折合教师、折合在校生、生师比
- lab_centers.json          实验教学中心面积（表 3-2）
- admission_scores_<省>_<年>.json  分省分年份录取分数（表格优先结构化）

用法::

    python scripts/build_structured.py            # 生成 + 打印状态
    python scripts/build_structured.py --check    # 只检查，不写文件
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import config  # noqa: E402

_PAGES = os.path.join(config.RAW_DIR, "pages")
_MANIFEST = os.path.join(config.RAW_DIR, "manifest.jsonl")
_TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", re.S | re.I)
_WS_RE = re.compile(r"\s+")

_FEE_MARKS = ("普通本科新生学费预收标准", "收费标准")


def _plain(html: str) -> str:
    """HTML → 纯文本（去脚本/样式/标签，压缩空白）。"""
    t = _TAG_RE.sub(" ", html or "")
    t = t.replace("&nbsp;", " ").replace("&amp;", "&")
    return _WS_RE.sub(" ", t)


def _num(text: str, pattern: str, group: int = 1) -> int:
    m = re.search(pattern, text)
    return int(m.group(group)) if m else 0


def _manifest_entries() -> list[dict]:
    if not os.path.exists(_MANIFEST):
        return []
    out = []
    with open(_MANIFEST, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    return out


def _page_url(path: str) -> str:
    """由 manifest 反查原始 URL（失败则给招生网首页）。"""
    base = os.path.basename(path)
    for e in _manifest_entries():
        p = e.get("path") or e.get("file") or ""
        if p and os.path.basename(p.replace("\\", "/")) == base:
            return e.get("url", "")
    return ""


def _write_json(name: str, data: dict) -> str:
    os.makedirs(config.STRUCTURED_DIR, exist_ok=True)
    out = os.path.join(config.STRUCTURED_DIR, name)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return out


# ------------------------------------------------------------------ 收费
def parse_fees(text: str) -> dict:
    """从一段章程正文中解析收费标准；字段缺失返回空 dict。"""
    tuition = {}
    for cat, pat in (
        ("文科", r"文科类专业每生每年\s*(\d+)\s*元"),
        ("理科", r"理科类专业每生每年\s*(\d+)\s*元"),
        ("工科", r"工科类专业每生每年\s*(\d+)\s*元"),
        ("艺术", r"艺术类专业每生每年\s*(\d+)\s*元"),
    ):
        v = _num(text, pat)
        if v:
            tuition[cat] = v
    if len(tuition) < 3:
        return {}

    uplift = _num(text, r"上浮\s*(\d+(?:\.\d+)?)\s*%")
    uplift_ratio = round(uplift / 100, 4) if uplift else 0.0

    acc = _num(text, r"住宿费暂按\s*(\d+)\s*元")
    if not acc:
        acc = _num(text, r"住宿费标准为每生每年\s*\d+\s*元至\s*(\d+)\s*元", 1)
    if not acc:
        acc = _num(text, r"住宿费\D{0,12}?(\d{3,4})\s*元")

    return {"学费": tuition, "优势学科上浮": uplift_ratio, "住宿费": acc}


def scan_pages() -> tuple[dict, str, int]:
    """扫描全部原始网页，返回 (最佳收费数据, 来源文件, 章程年度)。"""
    best: tuple[int, dict, str] = (0, {}, "")
    for path in sorted(glob.glob(os.path.join(_PAGES, "*.html"))):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read()
        except OSError:
            continue
        if not any(m in raw for m in _FEE_MARKS):
            continue
        text = _plain(raw)
        if "普通本科新生学费预收标准" not in text:
            continue
        m = re.search(r"(\d{4})\s*年普通本科招生章程", text)
        year = int(m.group(1)) if m else 0
        fees = parse_fees(text)
        score = year * 10 + sum(1 for k in ("文科", "理科", "工科", "艺术")
                                if k in fees.get("学费", {})) + (1 if fees.get("住宿费") else 0)
        best_score = best[0] * 10 + sum(1 for k in ("文科", "理科", "工科", "艺术")
                                        if k in best[1].get("学费", {})) + (1 if best[1].get("住宿费") else 0)
        if score > best_score:
            best = (year, fees, path)
    year, fees, path = best
    return fees, path, year


def write_fees(fees: dict, path: str, year: int) -> str:
    data = {
        "年度": year,
        "来源": f"南京邮电大学{year}年普通本科招生章程" if year else "南京邮电大学本科招生章程",
        "来源条款": "收费标准（学费预收标准 / 优势学科上浮 / 住宿费）",
        "来源URL": _page_url(path) or "https://zs.njupt.edu.cn/2562/list.htm",
        "学费": fees["学费"],
        "优势学科上浮": fees["优势学科上浮"],
        "住宿费": fees["住宿费"],
        "住宿费说明": "暂按标准预收，结合实际住宿条件核定，据实结算、多退少补",
        "备注": "学分制收费，按学年预收",
    }
    return _write_json("fees_2026.json", data)


# ------------------------------------------------------------------ 综合评价选科计划
def parse_zhcp_table(html: str) -> dict | None:
    """解析「招生专业及计划」表（合并单元格：首选科目/再选科目纵向合并）。"""
    tb = ""
    for m in re.finditer(r"<table[^>]*>.*?</table>", html or "", re.S | re.I):
        block = m.group(0)
        if "首选科目" in block and "再选科目" in block and "计划" in block and "专业" in block:
            tb = block
            break
    if not tb:
        return None

    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", tb, re.S | re.I)
    combos: list[dict] = []
    cur_first, cur_second = None, None
    total_declared = None
    for r in rows:
        cells = re.findall(r"<td[^>]*>(.*?)</td>", r, re.S | re.I)
        vals = [_WS_RE.sub("", _TAG_RE.sub(" ", c).replace("&nbsp;", " ")).strip() for c in cells]
        vals = [v for v in vals if v != ""]
        if not vals:
            continue
        if "首选科目" in vals[0] or "招生专业及计划" in vals[0]:
            continue
        if vals[0] == "合计":
            if len(vals) >= 2 and vals[-1].isdigit():
                total_declared = int(vals[-1])
            continue
        if len(vals) >= 4 and vals[0] in ("历史", "物理"):
            cur_first, cur_second = vals[0], vals[1]
            major, plan = vals[2], vals[3]
        elif len(vals) >= 2 and cur_first is not None:
            major, plan = vals[0], vals[1]
        else:
            continue
        if not re.match(r"^\d+$", plan or ""):
            continue
        major = major.replace("\n", "").strip()
        plan_n = int(plan)
        combo = next((c for c in combos
                      if c["first"] == cur_first and c["second"] == [cur_second]), None)
        if combo is None:
            combo = {"first": cur_first, "second": [cur_second], "majors": [], "total": 0}
            combos.append(combo)
        combo["majors"].append({"name": major, "plan": plan_n})
        combo["total"] += plan_n

    if not combos:
        return None
    total = sum(c["total"] for c in combos)
    if total_declared is not None and total_declared != total:
        print(f"[WARN] 计划合计不一致：表内合计 {total_declared}，分项求和 {total}")
    return {
        "year": 2026,
        "source_title": "南京邮电大学2026年综合评价招生简章",
        "combos": combos,
        "total": total,
        "declared_total": total_declared if total_declared is not None else total,
    }


def scan_zhcp() -> tuple[dict | None, str]:
    """在 raw/pages 中定位 2026 综合评价招生简章正文并解析。"""
    for path in sorted(glob.glob(os.path.join(_PAGES, "*.html"))):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read()
        except OSError:
            continue
        if "综合评价招生简章" not in raw or "首选科目" not in raw:
            continue
        data = parse_zhcp_table(raw)
        if data and data.get("combos"):
            data["source"] = _page_url(path) or "https://zs.njupt.edu.cn/_t151/2026/0428/c2585a301108/page.htm"
            return data, path
    return None, ""


# ------------------------------------------------------------------ 质量报告（教师 / 实验中心）
def parse_quality_report(text: str) -> tuple[dict, dict]:
    """从本科教学质量报告正文解析教师折算数据与实验教学中心面积表。"""
    norm = _WS_RE.sub("", text or "")

    def grab(pat, default=0):
        m = re.search(pat, norm)
        if not m:
            return default
        v = m.group(1)
        return float(v) if "." in v else int(v)

    full_time = grab(r"专任教师(\d+)人")
    external = grab(r"(?:聘请校外教师|外聘教师)(\d+)人")
    equivalent = grab(r"折合教师总数为([\d.]+)")
    students = grab(r"折合在校生人数为?([\d.]+)")
    ratio = grab(r"生师比为([\d.]+)")
    year_m = re.search(r"(20\d{2})[—\-–~至](20\d{2})学年", norm)
    year = f"{year_m.group(1)}-{year_m.group(2)}" if year_m else "2023-2024"
    teacher = ({"year": year, "full_time": full_time, "external": external,
                "equivalent": equivalent, "students": students, "ratio": ratio}
               if full_time and external and equivalent and students else {})

    # 表 3-2 实验教学中心一览表
    lab: dict = {}
    seg_m = re.search(r"南京邮电大学实验教学中心一览表(.*?)(?:表3-3|表3—3|表\s*3-3)", text or "", re.S)
    if not seg_m:
        seg_m = re.search(r"实验教学中心一览表(.*?)省级及以上实验教学平台", text or "", re.S)
    if seg_m:
        lines = [ln.strip() for ln in seg_m.group(1).splitlines() if ln.strip()]
        i = 0
        while i < len(lines) and not re.fullmatch(r"\d+", lines[i]):
            i += 1
        centers, total_area = [], 0
        while i < len(lines):
            if lines[i] == "合计":
                if i + 1 < len(lines) and re.fullmatch(r"\d+", lines[i + 1]):
                    total_area = int(lines[i + 1])
                break
            if not re.fullmatch(r"\d+", lines[i]):
                i += 1
                continue
            i += 1
            toks = []
            while i < len(lines) and not re.fullmatch(r"\d+", lines[i]):
                toks.append(lines[i])
                i += 1
            area = int(lines[i]) if i < len(lines) and re.fullmatch(r"\d+", lines[i]) else 0
            i += 1
            if toks and area:
                joined = _WS_RE.sub("", "".join(toks))
                # 中心名以固定后缀结束，其后为学院名（可能跨多行）
                m2 = re.search(r"(实验教学中心|实验教学部|实验室|实验中心)", joined)
                if m2:
                    name, college = joined[:m2.end()], joined[m2.end():]
                else:
                    name, college = joined, ""
                centers.append({"name": name, "college": college, "area": area})
        if centers and total_area:
            lab = {"year": 2024, "total_area": total_area, "centers": centers,
                   "count": len(centers),
                   "sum_area": sum(c["area"] for c in centers)}
    return teacher, lab


def scan_quality_report() -> tuple[dict, dict, str]:
    """定位质量报告附件（txt）并解析。"""
    entries = _manifest_entries()
    page_url = ""
    for e in entries:
        if "本科教学质量报告" in (e.get("title") or "") and e.get("type") == "html":
            page_url = e.get("url") or page_url
            break
    best_tmp, best_pdf_url = "", ""
    for e in entries:
        title = e.get("title") or ""
        if ("本科教学质量报告" in title or "教学质量报告" in title) and e.get("type") == "pdf":
            txt_path = os.path.join(config.RAW_DIR, e.get("file") or "")
            if os.path.exists(txt_path):
                with open(txt_path, "r", encoding="utf-8", errors="ignore") as f:
                    text = f.read()
                if "实验教学中心" in text and "专任教师" in text:
                    best_tmp, best_pdf_url = text, e.get("url") or ""
                    break
    if not best_tmp:
        for p in glob.glob(os.path.join(config.RAW_DIR, "files", "*.txt")):
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            if "实验教学中心" in text and "折合教师" in _WS_RE.sub("", text):
                best_tmp = text
                break
    if not best_tmp:
        return {}, {}, ""
    source = page_url or best_pdf_url
    teacher, lab = parse_quality_report(best_tmp)
    if teacher:
        teacher.update({"source": source, "source_pdf": best_pdf_url,
                        "source_title": "南京邮电大学2023-2024学年本科教学质量报告",
                        "section": "3.1.2 生师比 / 2.3 学生情况"})
    if lab:
        lab.update({"source": source, "source_pdf": best_pdf_url,
                    "source_title": "南京邮电大学2023-2024学年本科教学质量报告",
                    "section": "表3-2 南京邮电大学实验教学中心一览表"})
    return teacher, lab, page_url or best_pdf_url


# ------------------------------------------------------------------ 录取分数（表格优先结构化）
def build_admission_scores() -> dict:
    """把 data/raw/files 下录取分数 xlsx 抽取为 admission_scores_<省>_<年>.json。

    按 (省, 年) 唯一；同键多文件内容一致时去重，不一致时按 L1 优先保留并记录冲突。
    """
    import pandas as pd

    result = {"files": 0, "provinces": set(), "years": set(), "conflicts": 0}
    seen: dict[str, tuple[str, str]] = {}
    manifest = _manifest_entries()
    url_by_name = {}
    title_by_name = {}
    url_by_uuid = {}
    _uuid_re = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    for e in manifest:
        f = (e.get("file") or "").replace("\\", "/")
        base = os.path.basename(f)
        # manifest 的 file 指向 .txt 旁车文件，去掉后缀才是 xlsx 本体
        if base.endswith(".txt"):
            base = base[:-4]
        url_by_name[base] = e.get("url") or ""
        title_by_name[base] = e.get("title") or ""
        # 同一原始文件可能被不同页面多次下载（md5 前缀不同、UUID 相同）
        m = _uuid_re.search(e.get("url") or "")
        if m:
            url_by_uuid.setdefault(m.group(0), e.get("url") or "")

    for path in sorted(glob.glob(os.path.join(config.RAW_DIR, "files", "*.xls*"))):
        if path.endswith(".txt"):
            continue
        try:
            xl = pd.read_excel(path, sheet_name=None, header=None)
        except Exception:
            continue
        if not xl:
            continue
        first_name = next(iter(xl))
        head = xl[first_name]
        if head.empty:
            continue
        first_cell = " ".join(str(v) for v in head.iloc[0].tolist()[:3] if str(v) != "nan")
        if "录取分数" not in first_cell:
            continue
        ym = re.search(r"(20\d{2})\s*年", first_cell)
        year = int(ym.group(1)) if ym else 0
        if not year:
            continue
        src_url = url_by_name.get(os.path.basename(path), "")
        if not src_url:
            m = _uuid_re.search(os.path.basename(path))
            if m:
                src_url = url_by_uuid.get(m.group(0), "")
        src_title = _WS_RE.sub("", first_cell) or title_by_name.get(os.path.basename(path), "")
        for sheet, df in xl.items():
            prov = str(sheet).strip()
            if not prov or prov.lower().startswith("sheet"):
                continue
            header_idx = None
            for i in range(min(5, len(df))):
                vals = [str(v) for v in df.iloc[i].tolist()]
                if any("专业" in v for v in vals) and any(
                        ("最低分" in v or "人数" in v) for v in vals):
                    header_idx = i
                    break
            if header_idx is None:
                continue
            cols = [str(v).replace("\n", "").replace(" ", "").strip()
                    for v in df.iloc[header_idx].tolist()]
            rows = []
            cur_batch, cur_subj = "", ""
            for j in range(header_idx + 1, len(df)):
                vals = df.iloc[j].tolist()
                rec = {cols[k]: ("" if str(vals[k]) == "nan" else vals[k])
                       for k in range(min(len(cols), len(vals)))}
                if str(rec.get("批次", "")).strip():
                    cur_batch = str(rec["批次"]).strip()
                if str(rec.get("选考科目", "")).strip():
                    cur_subj = str(rec["选考科目"]).strip()
                major = str(rec.get("专业", rec.get("专业名称", ""))).strip()
                major = _WS_RE.sub(" ", major).replace("\n", " ")
                if not major or major == "nan":
                    continue
                try:
                    min_score = int(float(rec.get("最低分", "")))
                except Exception:
                    continue

                def _to_float(v):
                    try:
                        return float(v)
                    except Exception:
                        return None
                rows.append({
                    "major": major,
                    "min_score": min_score,
                    "max_score": _to_float(rec.get("最高分")),
                    "avg_score": _to_float(rec.get("平均分")),
                    "count": _to_float(rec.get("人数")),
                    "batch": cur_batch,
                    "category": cur_subj,
                })
            if not rows:
                continue
            cat_set = [c for c in dict.fromkeys(r["category"] for r in rows) if c]
            # 工作簿标题取自首个 sheet，按当前 sheet 省份替换尾部括号
            sheet_title = re.sub(r"[（(][^（）()]*[）)]\s*$", f"（{prov}）", src_title) if src_title else ""
            data = {
                "province": prov, "year": year,
                "category": cat_set[0] if len(cat_set) == 1 else "多科类",
                "categories": cat_set,
                "batches": list(dict.fromkeys(r["batch"] for r in rows if r["batch"])),
                "rows": rows,
                "source": src_url,
                "source_title": sheet_title,
                "source_level": "L1",
            }
            key = f"{prov}_{year}"
            text = json.dumps(data, ensure_ascii=False, sort_keys=True)
            # 冲突判定只看数据本体，来源 URL/标题差异不算冲突
            core = {k: data[k] for k in ("province", "year", "category",
                                         "categories", "batches", "rows")}
            core_text = json.dumps(core, ensure_ascii=False, sort_keys=True)
            if key in seen:
                if seen[key][0] != core_text:
                    result["conflicts"] += 1
                    print(f"[WARN] 冲突：{key} 多来源内容不一致，保留 L1 首个版本")
                continue
            seen[key] = (core_text, text)
            result["provinces"].add(prov)
            result["years"].add(year)

    os.makedirs(config.STRUCTURED_DIR, exist_ok=True)
    for old in glob.glob(os.path.join(config.STRUCTURED_DIR, "admission_scores_*.json")):
        os.remove(old)
    for key, (_core, full_text) in seen.items():
        prov, year = key.rsplit("_", 1)
        out = os.path.join(config.STRUCTURED_DIR, f"admission_scores_{prov}_{year}.json")
        with open(out, "w", encoding="utf-8") as f:
            f.write(full_text)
    result["files"] = len(seen)
    result["provinces"] = sorted(result["provinces"])
    result["years"] = sorted(result["years"])
    return result


def _status() -> dict:
    from src.structured import structured_status
    return structured_status()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查，不写文件")
    args = ap.parse_args()

    fees, path, year = scan_pages()
    if fees:
        print("[收费] 年度=%s 学费=%s 上浮=%s 住宿费=%s"
              % (year, fees["学费"], fees["优势学科上浮"], fees["住宿费"]))
        if not args.check:
            print("[写入]", write_fees(fees, path, year))
    else:
        print("[FAIL] 未在 data/raw/pages 找到含收费标准的招生章程原文")

    zhcp, zpath = scan_zhcp()
    if zhcp:
        print("[综评] 合计=%s 组合=%s 来源=%s"
              % (zhcp["total"], [(c["first"], c["second"], c["total"]) for c in zhcp["combos"]],
                 os.path.basename(zpath)))
        if not args.check:
            print("[写入]", _write_json("zhcp_2026.json", zhcp))
    else:
        print("[缺失] zhcp_2026.json ← 未在 raw/pages 找到 2026 综合评价招生简章（含选科计划表）")

    teacher, lab, _qurl = scan_quality_report()
    if teacher:
        print("[教师] 专任=%s 外聘=%s 折合=%s 折合在校生=%s 生师比=%s"
              % (teacher["full_time"], teacher["external"], teacher["equivalent"],
                 teacher["students"], teacher["ratio"]))
        if not args.check:
            print("[写入]", _write_json("teacher_ratio.json", teacher))
    else:
        print("[缺失] teacher_ratio.json ← 未找到含教师折算数据的 2023-2024 本科教学质量报告")
    if lab:
        print("[实验中心] 中心数=%s 合计面积=%s 求和校验=%s"
              % (lab["count"], lab["total_area"], lab["sum_area"]))
        if not args.check:
            print("[写入]", _write_json("lab_centers.json", lab))
    else:
        print("[缺失] lab_centers.json ← 未找到质量报告 表3-2 实验教学中心面积")

    adm = build_admission_scores()
    if adm["files"]:
        print("[录取分数] 结构化 %d 个(省×年) 文件，省份 %d 个，年份 %s，冲突 %d"
              % (adm["files"], len(adm["provinces"]), adm["years"], adm["conflicts"]))
    else:
        print("[缺失] admission_scores_*.json ← 未在 raw/files 解析到录取分数 xlsx")

    from src.structured import reset_caches
    reset_caches()
    st = _status()
    print("[状态] fees=%s plan_2026=%s teacher_ratio=%s lab_centers=%s tables=%s"
          % (st["fees"], st["plan_2026"], st["teacher_ratio"], st["lab_centers"], st["tables"]))
    return 0 if all((st["fees"], st["plan_2026"], st["teacher_ratio"], st["lab_centers"])) else 1


if __name__ == "__main__":
    raise SystemExit(main())
