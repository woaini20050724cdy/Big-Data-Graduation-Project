# 需求文档：项目 Review、数据采集与回答质量优化

> 版本：v1　编写时间：2026-12-23
> 依据：[回答质量归因与优化记录.md](file:///d:/develop/大数据实践RAG问答系统/docs/回答质量归因与优化记录.md)（检索架构与 P0/P1 归因）、[复杂问题测试记录.md](file:///d:/develop/大数据实践RAG问答系统/docs/复杂问题测试记录.md)（20 条复杂问题实测）
> 适用系统：Web 版 `app/`（FastAPI + SSE）+ 静态前端 + 阿里百炼 `deepseek-v4.1-flash-1017`
> 复现工具：[scripts/quality_suite.py](file:///d:/develop/大数据实践RAG问答系统/scripts/quality_suite.py)（18 条四类回归）、[scripts/deep_suite.py](file:///d:/develop/大数据实践RAG问答系统/scripts/deep_suite.py)（20 条复杂问题）

---

## 1. 背景与现状

### 1.1 系统现状（代码核实）

| 维度 | 现状 |
| --- | --- |
| 检索 | jieba BM25 + bge-small-zh-v1.5/faiss 稠密召回，各自最大值归一化后 `0.6×dense + 0.4×bm25` 融合；`top_k=3` 进生成，10 条宽池做核心词覆盖率门控 |
| 生成 | 百炼 API，`LLM_TEMPERATURE=0.0`，`LLM_TIMEOUT=40s` |
| 结构化直答 | `structured_answer` 顺序：school_fact → table_lookup → table_sum → table_total → table_list → plan_sum → fee_calc → area_share → teacher_ratio，命中即返回（0—12ms） |
| 语料 | `data/raw/pages` 1684 个 HTML + `data/raw/files` 700 个附件；采集白名单仅 `njupt.edu.cn` |
| 结构化数据 | 仅 `data/structured/fees_2026.json`；`zhcp_2026.json`、`teacher_ratio.json`、`lab_centers.json` 缺失 |
| 录取分数 | 1 个 xlsx，30 个省级 sheet，**无江苏**、无年份列、无科类列 |

### 1.2 质量现状

| 评测集 | 结果 |
| --- | --- |
| 四类回归（18 条：复杂计算 / 口语模糊 / 逻辑推理 / 最新资讯） | OK 18/18，无拒答、无编造 |
| 复杂问题（20 条多步计算 / 跨表推理） | **OK 6（30%）/ GAP 8（40%）/ WRONG 6（30%）** |

性能已达标（结构化 0—12ms、常规 RAG 1.5—3.2s、冷启动 26.6s），**瓶颈集中在数据覆盖、结构化完备度、规则粒度与兜底策略**。

### 1.3 问题归并（来自 20 条实测的 6 条错答）

| 编号 | 现象 | 机制原因 |
| --- | --- | --- |
| Q-01 | 一问多字段只答一个（校区+地址、专任教师+在校生） | `school_fact` 规则表按序命中即返回，不做多字段聚合 |
| Q-02 | 跨类别差额、仅住宿费子项不计算 | `fee_calc` 差额分支只认“优势学科/上浮”；无类别时退化为输出整表 |
| Q-03 | 数值题无数据时贴无关原文（教师题贴目录页日期、面积题贴学院简介） | `_relevant_snippet` 只校验核心词命中，不校验片段是否含数值/结论 |
| Q-04 | 明确数据缺口（江苏分数线、表格覆盖范围）不能直接说明原因 | 结构化路径无 `missing` 语义覆盖“无专业名”的问法，无表的元信息查询 |
| Q-05 | 三份关键结构化数据缺失导致整类问题落空 | 数据未抽取（质量报告 PDF、综合评价简章未结构化） |
| Q-06 | 口径漂移（问“工科比文科多多少”答成“文科优势学科上浮差额”） | 结构化命中后未复述/校验口径 |

---

## 2. 目标与验收指标

| 指标 | 现状 | 目标 |
| --- | --- | --- |
| 复杂问题 OK 率（20 条） | 30% | ≥ 70% |
| 答非所问（WRONG） | 6 条 | **0 条**（允许 GAP，但不允许错答） |
| 编造率 | 0 | 保持 0 |
| 结构化缺项（`/health` 暴露） | 3 份 | 0 份 |
| 数据源层级 | 1 层（L1 校内） | ≥ 4 层（L1—L4） |
| 引用可溯源（域名+层级+标题） | 部分（PDF 仍显示哈希名） | 100% |
| 冷启动首问 | 26.6s | 服务启动预热后 < 5s |
| 回归门槛 | 人工执行 | 脚本化，改动前后自动比对 |

---

## 3. 项目 Review 结论（R1 范围）

### 3.1 已确认的良好实践

1. 结构化确定性路径先于检索与模型执行，数值题零幻觉、毫秒级（`31520`/`28000`/`613` 等均正确）。
2. 门控从“绝对分数阈值”切换为“核心词覆盖率”，解决了 dense 绝对分无区分度（无关问题可达 0.68）的问题。
3. 拒答语义为“未收录 + 已核对页面 + 不作推算”，无反编造记录。
4. `done` 事件已返回 `insufficient/faithful/extractive/intent/latency`，具备可观测基础。
5. 数据管线有清理与审计脚本（`clean_index.py`、`purge_binary_chunks.py`、`coverage_audit.py`、`data_audit.py`）。

### 3.2 待整改问题清单（Review 输出）

| 编号 | 问题 | 影响 | 处置需求 |
| --- | --- | --- | --- |
| Q-07 | `config.SCORE_THRESHOLD`（0.32）与 `BM25_MIN_THRESHOLD` 已被覆盖率门控取代，但仍保留且易被误用 | 维护误导 | REQ-01 |
| Q-08 | `structured_answer` 及各解析器存在裸 `except` 静默吞错 | 故障不可见 | REQ-02 |
| Q-09 | 附件来源标题为哈希文件名（`2f9c60b6-…pdf`） | 引用不可读、不可溯源 | REQ-03 |
| Q-10 | 两套评测脚本（`quality_suite.py` / `deep_suite.py`）逻辑重复，无统一入口与门槛 | 回归不可持续 | REQ-04 |
| Q-11 | `config.LLM_MODEL_PATH` 仍指向本地 Qwen，注释与“API 模式”不符；README/进展文档未同步 | 认知成本 | REQ-06 |
| Q-12 | 检索质量指标（命中来源、门控通过率、结构化命中率）未落指标，仅有时延 | 优化无据 | REQ-05 |

---

## 4. 需求清单

> 优先级：P0 本轮必做；P1 次轮；P2 可选/后续。每条含验收标准。

### R1 工程整改与可观测

| 编号 | 需求 | 验收标准 | 优先级 |
| --- | --- | --- | --- |
| REQ-01 | 清理失效配置：移除或标注 `SCORE_THRESHOLD` / `BM25_MIN_THRESHOLD`，门控参数统一到 `GATE_MIN_COVERAGE` 等显式项 | 全仓无引用失效配置；`config.py` 注释与实际行为一致 | P0 |
| REQ-02 | 结构化与解析路径的异常改为记录日志并返回 `None`，`/health` 暴露最近一次结构化异常 | 人为制造损坏 JSON，日志有记录、接口不 500 | P1 |
| REQ-03 | 附件入库补 `source_title`（取 PDF 元信息/原文件名）与 `source_url`，引用展示中文标题 | 教师/面积类问题的引用不再出现哈希名 | P1 |
| REQ-04 | 评测统一入口：`scripts/eval_suite.py` 合并 18+20 条，支持 `--group`、`--report`，输出 JSON+Markdown 到 `dev/reports/` | 一条命令产出对比报告；失败项清单可定位到用例 id | P0 |
| REQ-05 | 指标扩展：`done` 增加 `answer_path`（structured/rag/refuse）、`source_levels`、`gate_passed` | 前端与日志可按路径统计；抽样 10 条可核对 | P1 |
| REQ-06 | 文档一致性：`config.py` 顶部说明改为“API 模型 + 本地 bge 向量”，README/进展同步 | 新同事按文档可跑通 | P1 |

### R2 数据采集（多源权威知识库）

| 编号 | 需求 | 验收标准 | 优先级 |
| --- | --- | --- | --- |
| REQ-10 | `ALLOWED_DOMAINS` 升级为 `SOURCE_SITES`：`{domain, category, level, max_pages, delay, seeds[]}`，默认仅开启 L1 | 配置驱动增删站点，不改代码；L1 行为与原一致 | P0 |
| REQ-11 | 新增外部源采集适配：L2 江苏省教育考试院 `jseea.cn`、L3 阳光高考 `gaokao.chsi.com.cn`、L4 全国高校毕业生生源信息网 `ncss.cn` | 每站可单跑、可断点、失败站点不影响其他站 | P1 |
| REQ-12 | 表格优先结构化：命中 xls/xlsx/含表格 PDF 时先落 `data/structured/`，再入文本索引 | 新增省份分数线表可直接走结构化直答（毫秒级） | P0 |
| REQ-13 | chunk 元数据补 `source_domain / source_level / crawled_at / year`；`rebuild_manifest.py::DOMAIN_CATEGORY` 扩展外部域分类 | 检索结果可按层级过滤与外显 | P1 |
| REQ-14 | 去重与冲突仲裁：唯一键 `(指标, 省份, 年份, 专业)`，冲突按 **L1 > L2 > L3 > L4 > L5** 取值，答案注明层级与 URL | 双源冲突样例可复现仲裁结果 | P1 |
| REQ-15 | 合规限速：外部源 `delay ≥ 1.0s`、`max_pages ≤ 20`，遵守 robots，仅公开页、不绕登录 | 抓取日志含每站配额消耗；无违规目标 | P0 |
| REQ-16 | 采集可观测：`coverage_audit.py` 支持按“主题 × 来源层级”统计覆盖度并出报告 | 可回答“江苏分数线为何缺”并定位到站点/表格 | P2 |

### R3 回答质量优化

| 编号 | 需求 | 验收标准 | 优先级 |
| --- | --- | --- | --- |
| REQ-20 | 补齐三份结构化数据：`zhcp_2026.json`（综合评价分选科计划）、`teacher_ratio.json`（专任/外聘/折合/生师比）、`lab_centers.json`（实验教学中心面积） | 复杂问题 plan-1/2/3、mix-2、tch-1/2、area-1/2 共 **7 条由 GAP/WRONG 转 OK** | P0 |
| REQ-21 | 江苏及省外分数线：接入 L2/L3 后落 `admission_scores_<省>_<年>.json`；未接入前对无 sheet 省份返回“未收录 + 覆盖范围” | tab-3 转 OK；无数据时不再贴无关原文 | P1 |
| REQ-22 | 表内年份与科类字段：从来源页面/文件名抽取年份，物理类/历史类等科类入结构化 | 问“2026 年江苏物理类”与问往年可区分，不跨年作答 | P1 |
| REQ-23 | `fee_calc` 扩展：①任意两类差额（含住宿费）；②“仅住宿费×年数”；③答案复述口径 | fee-3、fee-4 转 OK | P0 |
| REQ-24 | `school_fact` 支持一题多字段聚合（校区+地址、专任教师+在校生、校训+校史等） | sch-1、sch-2 转 OK | P0 |
| REQ-25 | 新增 `table_meta`：可答“覆盖哪些省份/年份”“某年某省有哪些专业” | tab-4 转 OK | P1 |
| REQ-26 | 数值题收口：无结构化结果且片段不含数值/结论时，统一输出“未收录 + 已核对页面 + 不作推算”，禁止贴原文 | tch-2、area-1 不再出现无关原文；20 条中 WRONG=0 | P0 |
| REQ-27 | 新闻/列表类页面类型识别：按栏目/URL 路径过滤部门页与导航页 | 新闻类用例不出现“后勤管理处…”类标题 | P2 |
| REQ-28 | 结构化命中但存在多口径时，答案首句复述口径（如“口径：工科 vs 文科，含住宿费”） | mix-1 类问题不再口径漂移 | P1 |
| REQ-29 | 学习型重排：跨省/跨年语料接入后引入 cross-encoder 或字段过滤召回 | 同题不同年份的排序准确率可测（引入前后对比） | P2 |

### R4 评测与回归

| 编号 | 需求 | 验收标准 | 优先级 |
| --- | --- | --- | --- |
| REQ-30 | 用例集分为“能力项”（校内可覆盖）与“数据缺口项”（需外部源），判定区分 OK/GAP/WRONG | 报告能明确区分“不会答”与“没数据” | P0 |
| REQ-31 | 报告落盘 `dev/reports/`：逐题答案、意图、耗时、来源、判定，附本次与上次差异 | 可对比两次改动 | P0 |
| REQ-32 | 回归门槛：WRONG>0 或 OK 率下降即失败（非 0 退出码） | 可接入提交前检查 | P1 |

---

## 5. 数据结构与接口变更

### 5.1 新增结构化数据（`data/structured/`）

```json
// zhcp_2026.json
{"year": 2026, "source": "https://zs.njupt.edu.cn/...",
 "combos": [{"first": "物理", "second": ["政治", "地理"],
             "majors": [{"name": "通信工程", "plan": 30}], "total": 120}]}

// teacher_ratio.json
{"year": "2023-2024", "full_time": 2500, "external": 320, "equivalent": 2660,
 "students": 30000, "ratio": 11.3, "source": "..."}

// lab_centers.json
{"year": 2024, "total_area": 52000,
 "centers": [{"name": "信息与通信实验教学中心", "area": 8600}], "source": "..."}

// admission_scores_<省>_<年>.json
{"province": "江苏", "year": 2026, "category": "物理类", "batch": "本科批",
 "rows": [{"major": "计算机科学与技术", "min_score": 625, "count": 40}], "source": "..."}
```

### 5.2 接口/事件扩展

| 位置 | 变更 |
| --- | --- |
| `GET /health` | `structured` 增 `missing` 明细与最近解析错误；新增 `corpus: {pages, files, domains, provinces, years}` |
| SSE `done` | 增 `answer_path`、`source_levels`、`gate_passed` |
| SSE `sources` | 每条增 `domain`、`level`、`title`（中文可读） |
| 配置 | `SOURCE_SITES` 替代 `ALLOWED_DOMAINS`；新增 `GATE_MIN_COVERAGE`、`EXTERNAL_MAX_PAGES`、`EXTERNAL_DELAY` |

---

## 6. 非功能需求

| 类别 | 要求 |
| --- | --- |
| 性能 | 结构化直答 < 50ms；RAG 首字 < 1.5s；服务预热后首问 < 5s |
| 合规 | 仅公开页面；robots 校验；单站限速（校内 0.4s、外部 1.0s）；保留 URL 与抓取时间；不绕过登录/验证码/付费墙 |
| 可追溯 | 答案与引用同源同文档；引用含标题、域名、层级、时间 |
| 可维护 | 采集站点、结构化解析器均配置/插件化；新增一所外部源不改主流程 |
| 可观测 | 每次问答可回答“走哪条路径、命中什么来源、为何拒答” |
| 回归 | 改动必须跑统一评测，WRONG 不得增加 |

---

## 7. 实施阶段（按依赖排序，不含时间）

| 阶段 | 内容 | 完成标志 |
| --- | --- | --- |
| **M1 止血** | REQ-01、REQ-04、REQ-20、REQ-23、REQ-24、REQ-26、REQ-30、REQ-31 | 三份结构化数据入库；复杂问题 OK ≥ 13/20、WRONG = 0 |
| **M2 扩源** | REQ-10、REQ-12、REQ-15、REQ-21、REQ-25；启动 L2 江苏考试院与 L3 阳光高考采集 | 江苏分数线可答且标注年份/批次/来源层级；tab-3/tab-4 转 OK |
| **M3 加固** | REQ-11、REQ-13、REQ-14、REQ-16、REQ-22、REQ-28、REQ-06 | 至少 4 层来源可检索；冲突可仲裁；引用 100% 可读可溯源 |
| **M4 提质** | REQ-27、REQ-29、REQ-05、REQ-32 | 重排与新闻识别上线，回归门槛接入 |

---

## 8. 风险与回退

| 风险 | 影响 | 应对 |
| --- | --- | --- |
| 外部站点改版/反爬 | 采集失败、数据陈旧 | 站点适配器隔离，失败跳过并告警，不影响 L1；解析器带样例快照测试 |
| PDF 表格抽取误差 | 数值错误（比缺数据更严重） | 双源交叉校验 + 抽样人工核对；不确定即标 `insufficient` |
| 门控/兜底放宽 | 错答回潮 | 以评测门槛（REQ-32）为准入门槛，禁止未跑评测提交 |
| 结构化与 RAG 结论冲突 | 口径不一致 | 结构化优先并注明口径；冲突记日志待复核 |
| 存储膨胀（抓取量上升） | 构建变慢 | 按站点/层级配额控制；索引增量重建 |

---

## 9. 验收清单

- [ ] 20 条复杂问题：WRONG = 0，OK ≥ 14（70%）
- [ ] 18 条四类回归：保持 OK 18/18
- [ ] `/health` 结构化缺项为空，且能显示语料覆盖（域名/省份/年份）
- [ ] 江苏分数线、全国生源规模类问题有答案或明确“未收录 + 可查入口”
- [ ] 任一回答的引用含中文标题、域名、来源层级、抓取时间
- [ ] 一条命令产出评测报告（`dev/reports/`），可与上一版对比
- [ ] 采集可单站运行、可断点、遵守 robots 与限速，日志可审计
