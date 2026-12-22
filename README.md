# 南京邮电大学校园信息 RAG 问答系统

基于南京邮电大学公开网站资料、本地部署 **Qwen3-0.6B** 的检索增强生成（RAG）桌面问答系统。
全程**离线可运行**，不调用任何外部模型服务；采用轻量级桌面框架 **PySide6**，纯 CPU 即可在 8GB 内存的个人电脑上试运行。

> 课程实践：大数据项目实践 · 2026/2027 学年第 1 学期

---

## 一、系统能力

| 模块 | 说明 |
| --- | --- |
| 数据采集（可选附加） | requests + BeautifulSoup 限域/限深/限页爬取 NJUPT 公开网站，下载并解析 PDF/Word/Excel 附件 |
| 数据处理 | 正文抽取、清洗、按语义分块（420 字 / 重叠 80 字），保留 URL 与抓取时间 |
| 检索 | **混合检索**：BM25（jieba 中文分词，自实现）+ 稠密向量（bge-small-zh-v1.5 + faiss）加权融合 |
| 生成 | 本地 **Qwen3-0.6B（GGUF Q8_0，llama.cpp）**，关闭思考模式，带引用标注 |
| 桌面 GUI | PySide6 三面板：数据采集 / 智能问答 / 测试评估，多线程不卡顿 |
| 测试验证 | 测试集 + 检索质量(Recall@k/来源命中率) + 答案质量(精确匹配/分词F1/关键词覆盖) + **对照实验** |

> **数据采集是可选附加功能**：主程序只依赖 `data/index/` 即可完成检索与问答，不需要爬虫；采集脚本/界面仅用于构建或更新语料。正式交付以“检索 + 问答 + 评估”为主链路，采集不计入核心功能。

## 二、技术选型（轻量 + 离线 + 8GB 内存）

- **GUI**：PySide6（桌面原生，非 Web/Electron，多线程流式输出）
- **模型**：Qwen3-0.6B 量化 `Q8_0.gguf`（约 610MB），经 llama.cpp 纯 CPU 推理
- **词向量**：`bge-small-zh-v1.5`（约 91MB，512 维）
- **索引**：faiss（内积索引）+ 自实现 BM25（jieba 已内置到 `vendor/`）

## 三、目录结构

> **约定**：`data/` 只放**学校相关资料**；开发产物放 `dev/`，运行期用户数据放 `runtime/`。

```
├── main.py                # 启动 GUI
├── config.py              # 全局配置（路径/模型/检索/爬虫参数）
├── requirements.txt
├── models/                # 模型文件（下载后）
│   ├── Qwen3-0.6B-Q8_0.gguf
│   └── bge-small-zh-v1.5/
├── data/                  # 只存学校相关资料
│   ├── raw/               # 原始 HTML / 正文 / 下载文件 / manifest.jsonl
│   ├── processed/         # 分块文档 docs.jsonl
│   ├── index/             # faiss 索引 + BM25 + docs
│   └── structured/        # 结构化表格/键值（学费、计划、生师比、实验中心面积等）
├── dev/                   # 开发产物（非学校资料）
│   ├── reports/           # 评估/测试/覆盖度报告
│   ├── logs/              # 运行日志（含 engine_stderr.log）
│   ├── backups/           # 索引历史备份
│   └── conv_test/         # 会话存储临时测试
├── runtime/               # 运行期用户数据
│   ├── conversations.db   # 聊天记录（SQLite）
│   └── conversations/     # 对话 Markdown 导出
├── docs/                  # 说明文档
│   └── 数据采集与处理流程.md  # 数据来源/格式/处理/RAG/可答范围
├── src/                   # 核心代码
│   ├── crawler.py         # 爬虫
│   ├── preprocess.py      # 清洗分块
│   ├── embedding.py       # 词向量
│   ├── retriever.py       # BM25 + faiss 混合检索
│   ├── llm.py             # Qwen3 本地推理封装
│   ├── rag.py             # RAG 流水线
│   ├── intent.py          # 意图识别
│   ├── structured.py      # 结构化查表/计算
│   ├── conversation.py    # 对话历史（SQLite）
│   └── evaluate.py        # 测试与对照实验
├── gui/app.py             # PySide6 界面（左会话栏 + 右侧聊天）
├── scripts/               # 命令行脚本（采集/索引/评估）
│   ├── README.md          # 脚本索引
│   ├── DATA_PIPELINE.md   # 数据采集/处理流水线说明
│   ├── run_data_pipeline.py    # 流水线入口（可选）
│   ├── crawl_njupt_full.py     # 全站采集
│   ├── crawl_targeted.py       # 定向补采
│   ├── crawl_admission.py      # 招生章程补采
│   ├── rebuild_manifest.py     # manifest 修复
│   ├── parse_attachments.py    # 附件正文解析（不编码）
│   ├── parse_doc_wps.ps1      # Windows 下用 WPS COM 解析 .doc
│   ├── recover_attachments.py  # 附件恢复（兼容保留）
│   ├── reparse_pdf_html.py     # PDF 重解析
│   ├── purge_binary_chunks.py  # 剔除二进制坏块
│   ├── clean_index.py          # 去重/去噪
│   ├── data_audit.py           # 数据/索引审计
│   ├── coverage_audit.py       # 关键词覆盖审计
│   ├── build_index.py          # 建索引
│   ├── download_models.py      # 下载模型
│   ├── run_eval.py             # 评估
│   └── test_agent.py           # 自动提问测试
└── tests/testset.json     # 测试集
```

## 四、环境与安装

- Python 3.10+（本项目在 3.12 验证）
- 无独立显卡要求；8GB 内存可小样本试运行

```bash
# 1) 安装依赖（jieba 已内置到 vendor/，无需安装）
pip install -r requirements.txt

# 2) 下载模型（国内网络走 ModelScope，自动断点续传）
python scripts/download_models.py all
```

> 模型与数据分别存放在 `models/`、`data/`。下载完成后即可断网运行。

## 五、使用

### 5.1 桌面 GUI（推荐）

```bash
python main.py
```

1. **数据采集** 页（可选附加）：设置最大页数 →「开始采集」→「构建索引」；
2. **智能问答** 页：输入问题 →「提问」，下方显示答案与带 URL 的引用来源；
3. **测试评估** 页：一键运行测试集评估与对照实验，查看指标表格；评估完成后可点「导出 Excel」，把汇总/逐题/对照结果直接用于报告。

### 5.2 命令行

```bash
python scripts/build_index.py                # 分块 + 建索引
python scripts/run_eval.py                   # 测试集评估 + 对照实验
python scripts/run_eval.py --excel           # 评估后导出 dev/reports/evaluation.xlsx
python scripts/test_agent.py                 # 自动提问/判定/反馈
python scripts/run_data_pipeline.py audit    # 数据完整度 + 索引质量审计
```

数据采集/处理是**可选附加功能**，完整流程（全站采集→定向补采→附件恢复→重建→审计）见
[scripts/DATA_PIPELINE.md](scripts/DATA_PIPELINE.md)；也可直接：

```bash
python scripts/run_data_pipeline.py all      # 全流程（耗时长）
python scripts/run_data_pipeline.py index    # 只重建索引
```

## 六、RAG 流程

```
用户问题
   │
   ▼
混合检索（BM25 40% + 稠密 60%，faiss 内积） → Top-5 相关分块
   │
   ▼
组装带编号上下文（每条含来源标题与 URL）
   │
   ▼
Qwen3-0.6B 本地生成（/no_think 关闭思考，temperature=0.2）
   │
   ▼
答案 + [1][2] 引用标注 + 来源列表
```

**信息不足处理**：当最高检索相似度低于阈值 `SCORE_THRESHOLD=0.35` 时，直接返回「根据现有公开资料，暂无法回答该问题」，**不强行生成**，避免幻觉。

## 七、测试与对照实验

测试集见 `tests/testset.json`，每项含：`question`（问题）、`gold`（参考答案）、`source_urls`（期望来源）、`keywords`（关键词）。

评估指标：
- **检索质量**：来源命中率 / Recall@k（期望来源是否被检索到）
- **答案质量**：精确匹配、分词 F1（jieba 分词）、关键词覆盖率、数字匹配率

对照实验（`data/report/comparison.json`）：

| 方案 | 说明 |
| --- | --- |
| 无检索（纯 LLM） | 不提供任何上下文，直接问模型 |
| 仅 BM25 | 只走词法检索 |
| 仅稠密向量 | 只走向量检索 |
| 混合 RAG | 完整流水线（默认方案） |

> 一次完整评估后可运行 `python scripts/gen_report.py`，自动生成带环境参数、逐题结果与结论的可读报告 `data/report/实验报告.md`。

## 八、责任边界与注意事项

1. **数据来源**：全部内容来自南京邮电大学及其职能部门/学院公开网站，每条引用均保留原始 URL 与抓取时间；
2. **时效性**：公开资料会更新，`manifest.jsonl` 记录抓取时间，建议定期重新采集；涉及招生/收费等政策性数字请以学校当年官方文件为准；
3. **信息不足**：检索置信度低时不强答，明确告知“暂无法回答”；
4. **生成责任**：0.6B 小模型回答仅供参考，不构成任何官方解释；系统仅对“是否忠实于所给资料”负责，不对资料本身的准确性背书。

## 九、已知限制

- 0.6B 模型能力有限，复杂数值推理（如多文档数字合计）可能不精确，故测试集以“事实检索 + 简单聚合”类问题为主；
- 校园站点部分页面为 JS 动态渲染或需登录，静态爬虫覆盖有限；
- `fwlc.njupt.edu.cn`（服务流程）等个别子站响应慢，爬虫会跳过并记录日志。

## 十、Windows 重要说明（必读）

- **GUI 与引擎分进程**：GUI 进程只加载 Qt；索引/词向量/大模型都在独立子进程 `engine.py` 中加载并应答。
  这样既避免 Windows 上 Qt 与 torch/llama 原生库冲突（`c10.dll` WinError 1114），也让 GUI 不被重计算阻塞（不再卡顿）。
  `main.py` 会自动拉起引擎子进程，**无需手动启动**；引擎启动约 15s，期间「发送」按钮置灰、状态栏显示“引擎加载中…”。
- **两级降级兜底**：即使环境再出问题，系统也不会中断——
  词向量不可用时自动降级为纯 BM25 检索；大模型不可用时自动降级为“抽取式回答”（返回最相关资料中剔除导航样板后的相关句子）。
  状态栏会实时显示 `检索：混合检索 / 仅BM25(降级)`、`生成：Qwen3就绪 / 抽取式(降级)`。
- **安装依赖**：`requirements.txt` 为纯 ASCII，避免中文 Windows 下 pip 以 GBK 读取导致 `UnicodeDecodeError`；
  如仍遇编码问题，可临时 `set PYTHONUTF8=1` 后再执行 `pip install -r requirements.txt`。

## 十一、回答质量与可信性

- **忠实度核查（软校验）**：生成后校验答案——低置信（实词覆盖不足/数字不在资料）只**加注“请以原文为准”而不直接拒答**；仅 211/985/排名/金额/学费/分数线等高风险事实无据时才拒答，避免小模型编造的同时不再“能答也不答”。
- **意图识别与路由**（`src/intent.py`）：把问题分为 meta/oos/calc/table/numeric/list/factual/overview 八类，按意图选择数据源与作答策略（计算→工具、表格→查表、数值→确定性抽取、列举→列全、事实→短答、概述→学校简介）。
- **数值题确定性抽取**：`school_fact` 直接从「学校简介」正文正则取“专任教师2400余人/本科招生专业52个”，`numeric_extract` 兜底“主题词+数字”片段，不再让 0.6B 猜数字。
- **噪声块过滤**：采集/分块时剔除“图片标题列表、导航菜单”类噪声块（如「校园景色」页把“校训”当图片名），避免检索被带偏。
- **同义扩展与意图路由**：查询做同义扩展（`南邮→南京邮电大学`、`建立/创办↔成立`、`是什么/介绍→简介/概况`）；概述类问题（“南邮是什么/介绍一下南邮”）自动优先「学校简介」页，避免被新闻页带偏。
- **超时与停止**：单次生成超过 `LLM_TIMEOUT`（默认 30s）自动停止；问答页提供「停止」按钮可随时中止生成。
- **元问题即时作答**：「你能做什么」「你是谁」「帮助」等直接返回能力说明，不触发检索/生成。
- **测试评估**：评估与对照实验在引擎子进程内执行（GUI 只展示），不依赖外部模型服务，断网可跑。
- **索引构建**：分块、词向量编码、建索引同样在引擎子进程执行（GUI 显示进度、不卡顿、不触发 DLL 冲突）。
- **采集可控**：数据采集页只暴露 4 个参数（最大页数、每站点页数、抓取深度、是否下载附件）；单页附件最多 5 个、全局 150 个、单文件 20MB 上限，避免附件多的页面卡死；提供「停止采集」。
- **主语省略**：问题未提“南京邮电大学/南邮”但含校园主题词（校训/招生/校区…）时，自动补全主语后再检索。
- **结构化表格问答**：录取人数/最高分/最低分/平均分等数值题，先走 `src/structured.py` 的确定性查表（自动识别省份、专业、批次），命中即返回准确数字并附 xlsx 原始来源，避免小模型“猜数字”。
- **结构化计算工具**：另支持 4 类多步计算——综合评价选科计划合计、工科优势学科学费+住宿费×4、外聘折算系数与生师比反推、实验教学中心面积占比（数据在 `data/structured/`），算术由代码完成，结果附来源。
- **本地来源**：附件（xlsx/pdf/docx…）的来源显示为本地文件路径，点击用系统程序打开，tooltip 保留原网页 URL（`config.SHOW_LOCAL_SOURCE` 可关）。
