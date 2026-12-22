# 附件解析脚本方案（只解析，不编码、不动索引）

> 目标：把 `data/raw` 中未解析的 `.doc/.xls/.pdf/.ppt` 等附件转成可读 `.txt`，供人工检查与后续索引使用。
> **边界：本方案只改写 `data/raw/**/*.txt`，绝不写 `data/index/`、不加载 embedding、不重建 faiss/BM25。**

## 1. 现状盘点

| 类型 | 二进制数 | 当前状态 |
|---|---:|---|
| `.docx` | 88 | 已恢复 81 个（252,491 字符）；7 个空/失败 |
| `.doc` | 144 | 全部未解析（占位符）；Word COM 报 `Word 未能引发事件 / RPC 不可用` |
| `.xls` | 21 | 全部未解析；`xlrd` 未安装 |
| `.pdf` | 约 25 | 9 个“被当 HTML”的已重解析；1 个扫描件为空；其余已正常解析 |
| `.pptx/.ppt` | 0 | 当前无 |
| manifest | 2,075 条 | 703 条无 chunk（空列表页、未解析附件、去重来源） |
| 索引 | 7,570 chunk | **本方案不触碰** |

环境事实：
- `soffice` 不在 PATH（LibreOffice 未安装）；
- `win32com` 可用，但 Word COM 批量/单文件均失败；
- `xlrd` 缺失，`pip install` 因临时目录/网络失败；
- `pymupdf(fitz)`、`python-docx`、`openpyxl`、`pandas` 可用。

## 2. `.doc` 解析引擎对比

| 方案 | 依赖 | 优点 | 缺点 | 建议 |
|---|---|---|---|---|
| **LibreOffice headless** | 安装 LibreOffice（约 300–400MB） | 支持 doc/docx/xls/ppt；批量转换稳定；离线 | 需安装；首次启动慢；复杂排版可能丢格式 | **首选**：先转 `.docx`，再用 python-docx 抽文本/表格 |
| Word COM | 本机 Word + pywin32 | 无需额外安装；保真度高 | 当前环境 RPC 失败；依赖 Word 授权/交互；易挂起 | 仅作可选引擎，不推荐批处理 |
| antiword / catdoc | 独立 exe | 轻量；纯文本 | Windows 需自行获取二进制；表格/图片丢失 | 备选：无 LibreOffice 时的降级 |
| 纯 Python OLE 解析 | `olefile` + 自写 WordDocument 流解析 | 无外部依赖 | 二进制格式复杂、易错、表格几乎不可用 | 不推荐 |
| 在线转换 | 网络服务 | 无本地依赖 | 违反断网/隐私要求 | 禁止 |

**结论**：`.doc` 走 `LibreOffice --headless --convert-to docx`，再用现有 `python-docx` 逻辑解析；`.xls` 优先 `xlrd`，失败则用 LibreOffice 转 `.xlsx` 后 `openpyxl`。Word COM 只保留为显式 `--engine word` 的实验选项。

## 3. 脚本设计

建议新增：`scripts/parse_attachments.py`（与 `recover_attachments.py` 解耦，后者保留为“快速恢复”）。

### 3.1 CLI

```bash
# 只盘点，不写文件
python scripts/parse_attachments.py --dry-run

# 只处理 .doc / .xls，最多 20 个
python scripts/parse_attachments.py --types doc,xls --limit 20

# 指定引擎（默认 auto：libreoffice -> word -> antiword）
python scripts/parse_attachments.py --engine libreoffice

# 强制重解析已有 .txt（默认跳过非占位符）
python scripts/parse_attachments.py --force
```

参数：
- `--types`：`doc,docx,xls,xlsx,ppt,pptx,pdf`，默认全部；
- `--engine`：`auto|libreoffice|word|antiword`（仅对 `.doc` 生效）；
- `--limit`：限制数量，便于小批验证；
- `--dry-run`：只输出“将处理哪些文件、用什么引擎、预计输出路径”，不写磁盘；
- `--force`：覆盖已有非占位 `.txt`（默认跳过）；
- `--report`：报告路径，默认 `dev/reports/attachment_parse.json`。

### 3.2 处理流程

```
manifest.jsonl
  → 筛选 type ∈ types 且 .txt 为空/占位符/过短
  → 由 .txt 反推二进制路径（去掉末尾 .txt）
  → 按扩展名选择 parser
  → 规范化文本（去控制符、分页符、表格单元格用 \t）
  → 质量门禁（长度、CJK、占位符、可打印率）
  → 备份旧 .txt（.bak）
  → 写回 .txt
  → 记录 report（成功/失败/字符数/引擎/错误）
```

### 3.3 函数划分

| 函数 | 职责 |
|---|---|
| `load_manifest()` | 读 manifest，建立 URL→条目映射 |
| `binary_path(entry)` | 由 `file` 去掉 `.txt` 得到二进制路径，校验存在 |
| `is_placeholder(text)` | 识别 `[文件解析失败/无法解析旧版/PDF 过大]` |
| `parse_docx(path)` | python-docx：段落 + 表格；失败回退 ZIP/XML |
| `convert_doc_to_docx(path)` | LibreOffice headless 转 `.docx` 到 `data/raw/converted/` |
| `parse_doc(path, engine)` | auto：libreoffice→word→antiword；逐级降级 |
| `parse_xls(path)` | `xlrd` 读所有 sheet；失败用 LibreOffice 转 `.xlsx` 再 `openpyxl` |
| `parse_pdf(path)` | PyMuPDF 抽文本；空文本标记 `scanned`，不写占位符 |
| `parse_pptx(path)` | python-pptx：每页文本 + 表格（可选） |
| `normalize(text)` | `\r→\n`、`\x07→\t`、`\x0c→\n`、压缩空行 |
| `quality_ok(text)` | 长度≥50、非占位、CJK/可打印比例达标 |
| `write_txt(path, text)` | 备份 `.bak` 后写 UTF-8 |
| `report(...)` | 汇总成功/失败/字符数/引擎/耗时 |

### 3.4 不编码的保证

- 脚本只 import `json/os/subprocess/zipfile/...` 与解析库；
- **不 import** `src.embedding`、`src.retriever`、`faiss`、`torch`；
- 不写 `data/index/`、不调用 `build_index.py`；
- 报告里明确写 “next: 人工抽检后再运行 build_index.py”。

## 4. 分格式策略

### 4.1 `.docx`
1. `python-docx`：段落 + 表格（`row.cells` 用 `\t` 拼接）。
2. 失败回退：ZIP 解 `word/document.xml`，去标签、`</w:p>` 转换行。
3. 质量门禁：≥50 字；否则标记 `empty`。

### 4.2 `.doc`
1. **LibreOffice**：
   ```bash
   soffice --headless --convert-to docx --outdir data/raw/converted <file.doc>
   ```
   - 用 `-env:UserInstallation=file:///.../lo_profile` 避免锁；
   - 批量时一次传多个文件，减少启动次数；
   - 转换后用 `parse_docx`。
2. 失败回退 antiword（若 PATH 有）：`antiword -w 0 file.doc`。
3. Word COM 仅 `--engine word`：`DispatchEx("Word.Application")`，逐文件新实例；当前环境不可用，默认禁用。
4. 失败标记 `doc_convert_failed`，保留原占位 `.txt`，不覆盖为坏文本。

### 4.3 `.xls`
1. `pandas.read_excel(path, sheet_name=None, engine="xlrd")`；
2. 每个 sheet 输出 `== 工作表 <name> ==` + `df.to_csv(index=False)`；
3. 若 `xlrd` 缺失：`soffice --convert-to xlsx` → `openpyxl` 读；
4. `.xlsx` 直接用 `openpyxl`/pandas。

### 4.4 `.pdf`
1. `fitz.open` 逐页 `get_text()`；
2. 空文本：标记 `scanned`，**不写占位符**（避免污染索引）；
3. 超大 PDF（>120MB）跳过并记录；
4. OCR 作为独立可选阶段（PaddleOCR/Tesseract），不在本脚本默认路径。

### 4.5 `.ppt/.pptx`
- `.pptx`：python-pptx 抽每页文本/表格；
- `.ppt`：LibreOffice 转 `.pptx` 再解析（当前无文件，预留）。

## 5. 质量门禁与报告

写回前检查：
- 非空、长度 ≥50；
- 不含 `[文件解析失败/无法解析旧版/PDF 过大]`；
- 可打印字符比例 ≥0.8（允许中文）；
- 同一文件解析结果不得比现有 `.txt` 更短（除非 `--force`）。

报告 `dev/reports/attachment_parse.json`：
```json
{
  "total": 165,
  "by_type": {"doc": {"ok": 0, "failed": 144}, "xls": {"ok": 0, "failed": 21}},
  "chars": 0,
  "failures": [{"file": "...", "type": "doc", "engine": "libreoffice", "error": "..."}],
  "next": "人工抽检后运行 scripts/build_index.py"
}
```
同时输出 Markdown 摘要，列出成功/失败清单与样例。

## 6. 验证步骤（不编码）

1. `--dry-run`：确认待处理数量、二进制存在、引擎可用；
2. 小批：`--types doc --limit 5`，人工核对 2–3 个 `.txt`；
3. 全量 `.docx/.xls`（低风险）；
4. 全量 `.doc`（LibreOffice，预计 5–10 分钟）；
5. 关键词抽查：`学业奖学金`、`国家助学金`、`录取规则`、`住宿费`、`校车`；
6. 检查 `data/index` 的 mtime 未变化（证明未编码）；
7. 人工确认后，再单独运行 `python scripts/build_index.py`。

## 7. 风险与回退

| 风险 | 应对 |
|---|---|
| LibreOffice 未安装 | 脚本启动时探测 `soffice`，给出安装指引；无则只跑 docx/xls 并报告 |
| Word COM RPC 失败 | 默认不走 Word；显式 `--engine word` 时才尝试 |
| xlrd 安装失败 | LibreOffice 转 xlsx 兜底；或 `python-calamine` |
| .doc 转换乱码/丢表格 | 质量门禁 + 人工抽检；保留原 `.txt` 备份 |
| 扫描 PDF | 标记 `scanned`，后续 OCR 单独处理 |
| 覆盖坏文本 | 写前备份 `.bak`；默认不覆盖非占位 `.txt` |
| 误触索引 | 脚本不 import embedding/retriever，不写 `data/index` |

## 8. 工作量与交付

| 阶段 | 内容 | 预估 |
|---|---|---|
| 1 | 脚本骨架 + dry-run + 报告 | 0.5 天 |
| 2 | docx/xls/pdf 解析 + 质量门禁 | 0.5 天 |
| 3 | LibreOffice doc 适配 + 批量转换 | 0.5 天 |
| 4 | 小批验证 + 全量运行 + 人工抽检 | 0.5–1 天 |

交付物：
- `scripts/parse_attachments.py`
- `scripts/ATTACHMENT_PARSING_PLAN.md`（本文件）
- `dev/reports/attachment_parse.json/md`
- 不修改 `data/index/`；编码/重建由后续单独步骤完成。
