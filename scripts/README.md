# scripts/ 脚本目录

> 问答主链路只需要 `main.py` + `data/index/`；本目录脚本用于数据构建、评估、模型下载与开发辅助。

## 数据采集与处理（可选附加）

| 脚本 | 用途 |
|---|---|
| `run_data_pipeline.py` | 流水线统一入口（repair/crawl/targeted/admission/recover/index/audit） |
| `crawl_njupt_full.py` | 全站 BFS 采集（限域/限页/限深/附件预算） |
| `crawl_targeted.py` | 按缺口关键词从本地链接图定向补采 |
| `crawl_admission.py` | 招生章程/录取规则定向采集 |
| `crawl.py` | 早期最小爬虫示例（兼容保留） |
| `rebuild_manifest.py` | 从旧索引/HTML 链接图恢复 manifest |
| `parse_attachments.py` | 统一解析 docx/xls/xlsx/pdf/pptx，只写 .txt 不编码 |
| `parse_doc_wps.ps1` | Windows 下用 WPS COM 批量解析 .doc（推荐） |
| `recover_attachments.py` | 早期快速恢复脚本（兼容保留） |
| `reparse_pdf_html.py` | 重新下载并解析“被当 HTML 的 PDF” |
| `purge_binary_chunks.py` | 从索引剔除二进制坏块（不重编码） |
| `clean_index.py` | 去占位符/重复块/导航块（复用 dense） |
| `data_audit.py` | 资料完整度 + 索引质量审计 |
| `coverage_audit.py` | 110 关键词覆盖审计（政策/新闻分类） |
| `crawl_coverage.py` | 采集侧统计报告 |

详细流程、质量门禁与已知限制见 **[DATA_PIPELINE.md](DATA_PIPELINE.md)**。

## 索引构建

```bash
python scripts/build_index.py       # 分块 + bge 编码 + faiss/BM25
python scripts/clean_index.py       # 去重/去噪（可选）
```

## 评估与测试

```bash
python scripts/run_eval.py          # 测试集主评估 + 对照实验
python scripts/run_eval.py --excel  # 评估后导出 Excel（汇总/逐题/对照/说明）
python scripts/gen_report.py        # 生成可读实验报告
python scripts/test_agent.py        # 自动提问/判定/反馈（50 题）
```

## 模型与依赖

```bash
python scripts/download_models.py all   # Qwen3-0.6B + bge-small-zh-v1.5
python scripts/vendor_deps.py           # 内置 jieba（可选）
```

## 开发辅助（非流水线）

- `_user_sim.py`、`_user_sim2.py`：模拟用户提问的临时脚本。
- `_test_switch.py`：模型/配置切换的实验脚本。

这些脚本只用于开发排查，不参与产品运行，可按需删除。
