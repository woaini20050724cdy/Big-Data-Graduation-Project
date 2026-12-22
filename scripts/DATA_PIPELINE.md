# 数据采集与处理流水线（可选附加功能）

> 数据采集**不属于问答主链路**：主程序只依赖 `data/index/` 即可运行。本目录脚本用于构建/更新语料，供开发、评测和答辩复现使用。

## 1. 流水线总览

```
manifest 修复 → 全站采集 → 定向补采 → 招生章程补采
      → 附件恢复（docx/pdf/doc/xls）→ PDF 重解析
      → 分块 + 编码 + 建索引 → 去重/去噪 → 审计与覆盖率报告
```

统一入口：

```bash
python scripts/run_data_pipeline.py --list
python scripts/run_data_pipeline.py all          # 全流程（耗时长）
python scripts/run_data_pipeline.py index        # 只重建索引
python scripts/run_data_pipeline.py audit        # 只跑审计
python scripts/run_data_pipeline.py audit --dry-run
```

## 2. 阶段、脚本与产出

| 阶段 | 命令 | 主要脚本 | 产出 |
|---|---|---|---|
| manifest 修复 | `run_data_pipeline.py repair` | `rebuild_manifest.py` | 从历史索引/HTML 链接图反推旧条目，恢复被覆盖的 manifest |
| 全站采集 | `run_data_pipeline.py crawl` | `crawl_njupt_full.py` | 多子域 BFS 页面、附件、manifest（合并写入） |
| 定向补采 | `run_data_pipeline.py targeted` | `crawl_targeted.py` | 按缺口关键词从本地链接图找候选并补抓 |
| 招生章程 | `run_data_pipeline.py admission` | `crawl_admission.py` | `zs.njupt.edu.cn` 招生章程/录取规则页面 |
| 附件恢复 | `run_data_pipeline.py recover` | `parse_attachments.py`、`reparse_pdf_html.py` | 重写 `.docx/.xls/.xlsx/.pdf` 的占位 `.txt`，重解析“PDF 被当 HTML”的条目；`.doc` 需单独跑 `doc` 或 `doc_wps` 阶段 |
| 旧版 doc（WPS） | `run_data_pipeline.py doc_wps` | `parse_doc_wps.ps1` | Windows 上推荐；WPS COM 批处理，144 个 `.doc` 已全部恢复 |
| 旧版 doc（LO） | `run_data_pipeline.py doc` | `parse_attachments.py --types doc --engine libreoffice` | 需安装 LibreOffice；无引擎时脚本会明确报错，不会写坏文本 |
| 索引重建 | `run_data_pipeline.py index` | `build_index.py`、`clean_index.py` | `data/index/{docs.jsonl,dense.npy,bm25.pkl}`；自动过滤二进制/占位符并去重 |
| 审计 | `run_data_pipeline.py audit` | `data_audit.py`、`coverage_audit.py`、`crawl_coverage.py` | `dev/reports/data_audit.md`、`coverage.md`、`crawl_coverage.md` |

## 3. 脚本清单

### 3.1 采集
- `crawl_njupt_full.py`：全站 BFS（限域 `njupt.edu.cn`、限页/限深/限站点配额），从主页“机构设置/院系设置”发现子域；附件按预算下载并抽文本。
- `crawl_targeted.py`：扫描 `data/raw/pages/*.html` 的链接图，按缺口关键词（校车、校医院、交换项目等）筛候选，只抓未入库 URL。
- `crawl_admission.py`：面向 `zs.njupt.edu.cn` 的招生章程/录取规则定向采集。
- `crawl.py`：早期最小爬虫示例（保留兼容，日常用 `crawl_njupt_full.py`）。

### 3.2 修复与恢复
- `rebuild_manifest.py`：不联网，从旧 `docs.jsonl` + 本地 HTML 链接图恢复孤儿页/附件 URL；只保留文件真实存在的条目。
- `parse_attachments.py`：统一解析 `.docx/.xls/.xlsx/.pdf/.pptx`（`.doc` 走 LibreOffice/antiword/Word COM），支持 `--dry-run/--summary/--limit/--force`；只写 `.txt`，不编码。
- `parse_doc_wps.ps1`：Windows 专用 `.doc` 批处理（WPS COM `KWPS.Application`），单实例循环、无 BOM UTF-8 写回；本机已用它恢复 144/144 个 `.doc`。
- `recover_attachments.py`：早期快速恢复脚本（docx/pdf/doc/xls），保留兼容；新任务优先用 `parse_attachments.py`。
- `reparse_pdf_html.py`：找出 `type=html` 但正文以 `%PDF` 开头的条目，按 URL 重新下载并用 PyMuPDF 解析。
- `purge_binary_chunks.py`：从已有索引中剔除“文档类 URL 且中文<5%”的二进制坏块（按行切片 dense，不重编码）。
- `clean_index.py`：去占位符、完全重复块、导航主导短块；复用 dense 按行切片，只重建 BM25+faiss。

### 3.3 索引与审计
- `build_index.py`：`build_documents()` → bge 编码 → faiss+BM25 落盘。
- `data_audit.py`：manifest 完整性（缺失/孤儿/重复）、分块质量（长度/占位/重复/导航）、索引一致性（dense/bm25 行数、NaN、范数）、BM25 检索冒烟。
- `coverage_audit.py`：110 关键词逐项覆盖、政策页/新闻页分类、正文示例，输出 `coverage.md/.json`。
- `crawl_coverage.py`：复用 `coverage.json` 生成采集侧统计。

## 4. 质量门禁

重建后至少检查：

```bash
python scripts/run_data_pipeline.py audit
```

| 检查项 | 期望 |
|---|---|
| `docs/dense/bm25` 行数 | 三者一致 |
| 向量 NaN/Inf、范数 | 0 个 NaN；L2 范数 ≈ 1.0 |
| 解析失败占位块 | 0 |
| 完全重复块 | 0（或极低） |
| 低中文块（CJK<5%） | <5% |
| 关键词覆盖 | 110 词中 ✅≥100；政策页命中≥100 |
| 关键政策词 | 平行志愿/调档比例/录取规则/学业奖学金/国家助学金 均 >0 |

## 5. 已知限制

1. **`.doc`（旧二进制 Word）**：本机 Word COM 报“Word 未能引发事件 / RPC 不可用”，但 **WPS COM（`KWPS.Application`）可用**；`parse_doc_wps.ps1` 已恢复 144/144 个 `.doc`（+256,372 字符）。无 WPS 时可用 LibreOffice/antiword 的 `doc` 阶段兜底。
2. **`.xls`**：`xlrd 2.0.2` 已解压到 `vendor/`，19/19 已解析；LibreOffice 转 `.xlsx` 可作兜底。
3. **扫描版 PDF**：24 个 PDF 抽不出文字，需 OCR（PaddleOCR/Tesseract），当前未接入。
4. **孤儿原始文件**：`data/raw` 中约 330 个历史文件未进 manifest，未参与索引；可按需清理。
5. **来源集中度**：单个长 PDF/docx 可能贡献较多 chunk，检索侧建议每 URL 最多 2 块 + reranker。

## 6. 目录与报告

- 原始数据：`data/raw/{pages,files,manifest.jsonl}`
- 分块：`data/processed/docs.jsonl`
- 索引：`data/index/{docs.jsonl,dense.npy,bm25.pkl}`
- 报告：`dev/reports/{data_audit.md,coverage.md,crawl_coverage.md,project_review.md}`
- 备份：`data/index/*.bak`、`data/raw/manifest.jsonl.*.bak`
