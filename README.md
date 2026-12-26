# 南京邮电大学校园信息 RAG 问答系统（Web 版）

基于南京邮电大学公开网站资料构建的检索增强问答（RAG）系统：**FastAPI 常驻服务 + 浏览器前端**，
问答以 SSE 流式输出，附带引用来源、分阶段耗时与评估反馈。

生成后端默认走云端 OpenAI 兼容接口的**免费额度**（阿里云百炼 `qwen-flash`），额度耗尽或断网时按
`NJUPT_API_CHAIN` 自动降级到本地 **Qwen3-0.6B**（GGUF，llama.cpp，纯 CPU）→ 再降级到抽取式回答。
**切换后端只改 `.env`，不动代码。**

---

## 一、系统能力

| 模块 | 说明 |
| --- | --- |
| 数据采集（可选附加） | requests + BeautifulSoup 限域/限深/限页爬取 NJUPT 公开网站，解析 PDF/Word/Excel 附件 |
| 数据处理 | 正文抽取、清洗、分块（420 字 / 重叠 80 字）；政策文档按“第X条/一、（一）”条款级切分（带 doc_type/clause_no/生效日期），公示名单与栏目列表页打标供检索降权 |
| 检索 | **混合检索**：BM25（jieba 分词，自实现）+ 稠密向量（bge-small-zh-v1.5 + faiss）加权融合 |
| 生成 | 后端抽象 + 降级链：`api`（免费额度）→ `local`（Qwen3-0.6B）→ 抽取式；带引用标注 |
| Web 前端 | Vue 3 + Vite + TypeScript + Pinia + Element Plus：问答 / 测试评估 / 数据与索引 / 关于 四个页面 |
| 流式问答 | `POST /api/chat/stream`（SSE）：阶段条、逐字增量、来源、停止、重试、复制、有用/无用反馈 |
| 测试评估 | 浏览器内启动测试集评估：逐题落库、断点续跑、指标卡、历史批次、导出 xlsx |
| 运维 | 采集/建索引/审计作为后台任务（子进程），日志与进度经 SSE 实时推送；索引重建后自动热替换 |
| 安全 | 可选 `X-API-Token` 固定串鉴权；来源文件路径白名单；密钥仅存 `.env`，日志不回显 |

> **数据采集是可选附加功能**：主程序只依赖 `data/index/` 即可完成检索与问答，不需要爬虫；采集脚本/页面仅用于构建或更新语料。

## 二、技术选型

| 层 | 选型 |
| --- | --- |
| 后端 | FastAPI + uvicorn（ASGI）、pydantic v2 + pydantic-settings（env 前缀 `NJUPT_`）、sse-starlette |
| 前端 | Vue 3 + Vite 5 + TypeScript + Pinia + Element Plus（hash 路由，产物由后端 `StaticFiles` 托管） |
| 检索 | faiss（内积）+ 自实现 BM25（jieba 已内置到 `vendor/`）+ `bge-small-zh-v1.5` |
| 生成 | `openai` SDK 兼容协议（百炼 / OpenRouter，按配置）+ llama.cpp（本地 GGUF 兜底） |
| 存储 | SQLite（WAL）：会话、额度账本、反馈、评估批次/逐题、后台任务 |

## 三、目录结构

> **约定**：`data/` 只放**学校相关资料**；开发产物放 `dev/`，运行期用户数据放 `runtime/`。

```
├── config.py                  # 旧脚本/检索模块共用的常量（由 app/core/settings.py 回写）
├── requirements.txt
├── .env.example               # 复制为 .env 后填 key
├── app/                       # 后端服务
│   ├── main.py                # 应用工厂：路由挂载、静态前端、启动预热、错误体
│   ├── core/                  # 配置 / 日志 / 鉴权 / 延迟埋点
│   ├── api/routers/           # health / chat / conversations / sources / feedback / eval / admin
│   ├── api/deps.py            # 单例装配（检索、生成、缓存、RAG）
│   ├── schemas/               # 请求/响应模型
│   ├── services/              # rag / llm / retrieval / structured / eval / answer_cache
│   ├── repositories/          # conversation / usage / ops（SQLite，无 ORM）
│   └── tasks/runner.py        # 长任务（子进程 / 协程）+ 事件总线
├── frontend/                  # Vue 3 前端（npm run build → frontend/dist）
│   └── src/{views,components,stores,api,router.ts}
├── src/                       # 检索与 RAG 核心（跨端复用）
│   ├── crawler.py preprocess.py embedding.py retriever.py
│   ├── rag.py intent.py structured.py evaluate.py llm.py conversation.py
├── scripts/                   # 命令行脚本（采集/索引/审计/评估）
├── tests/testset.json         # 测试集
├── bench/latency.py           # 延迟门禁压测
├── deploy/                    # Dockerfile + docker-compose + nginx（SSE 不缓冲）
├── models/                    # 模型文件（下载后；本地后端才需要）
├── data/                      # raw / processed / index / structured
├── dev/                       # reports / logs / backups（开发产物）
├── runtime/                   # conversations.db、对话导出（运行期用户数据）
├── legacy/                    # 旧 PySide6 桌面端（已冻结，仅参考；见 legacy/README-legacy.md）
└── docs/                      # 数据流程、Web 技术架构
```

## 四、环境与安装

- Python 3.10+（本项目在 3.12 验证）；Node 18+（仅构建前端需要）
- 无独显要求；仅用云端 API 时内存占用很低，切本地模型建议 8GB 以上

```bash
# 1) 后端依赖（jieba 已内置到 vendor/，无需安装）
pip install -r requirements.txt

# 2) 配置：复制后填 API key（不填则自动只用本地后端）
copy .env.example .env          # Linux/macOS: cp .env.example .env

# 3) 前端构建（产物 frontend/dist 由后端直接托管）
cd frontend && npm install && npm run build && cd ..

# 4) 数据：语料与索引
python scripts/run_data_pipeline.py index    # 已有 data/processed 时，只重建索引
# 本地兜底模型（可选，只在 NJUPT_LLM_BACKEND=local 或云端不可用时使用）
python scripts/download_models.py all
```

## 五、启动与使用

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 或：python -m app.main
```

打开 <http://127.0.0.1:8000/>：

| 页面 | 路由 | 用途 |
| --- | --- | --- |
| 智能问答 | `#/` | 左侧会话列表（新建/搜索/重命名/删除），右侧流式问答；阶段条显示「检索中/生成中」；答案下方显示来源、耗时（总/检索/首字/生成）、复制/重试/有用/无用 |
| 测试评估 | `#/eval` | 设定样本数与生成长度 → 开始评估（进度、逐题指标、汇总指标卡）→ 历史批次查看 / 停止 / 导出 xlsx |
| 数据与索引 | `#/admin` | 启动全站采集 / 定向补采（主题包+关键词）/ 重建索引任务，候选预览、实时日志、采集结果与历史批次、索引状态、API 额度用量 |
| 关于 | `#/about` | 数据来源、可答范围、生成方式、**数据出网说明**、责任边界 |

- API 文档：<http://127.0.0.1:8000/docs>
- 健康检查：`GET /api/health`（`status=ok` 且 `index_size>0` 表示索引就绪）
- 若 `NJUPT_API_TOKEN` 非空，前端首次请求会提示输入 token，并通过 `X-API-Token` 携带

命令行等价用法：

```bash
python scripts/build_index.py                # 分块 + 建索引
python scripts/run_eval.py                   # 测试集评估（终端）
python scripts/run_eval.py --excel           # 评估后导出 dev/reports/evaluation.xlsx
python scripts/run_data_pipeline.py audit    # 数据完整度 + 索引质量审计
```

## 六、API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 索引/后端/缓存状态（降级时返回 `degraded` 与 `warnings`） |
| POST | `/api/chat` | 非流式问答，返回 `answer/sources/latency/backend...` |
| POST | `/api/chat/stream` | SSE 流式：`stage`→`delta`→`sources`→`done`（`ping=15s`） |
| GET/POST/PATCH/DELETE | `/api/conversations` | 会话列表 / 新建 / 改名 / 删除，`.../turns` 取历史 |
| GET | `/api/sources/open?id=` | 打开本地附件（路径白名单校验） |
| POST/GET | `/api/feedback` | 单条回答的有用/无用与备注 |
| POST/GET | `/api/eval/runs` | 启动 / 列出评估批次；`GET /{id}` 含逐题；`/export` 导出 xlsx；`/stop` 停止 |
| GET/POST | `/api/admin/jobs` | 采集/建索引/审计任务；`/{id}` 详情、`/{id}/stop` 停止、`/{id}/stream` 日志 SSE |
| GET | `/api/admin/usage`、`/api/admin/index` | 额度账本快照、索引状态 |

## 七、RAG 流程

```
用户问题
   │
   ├─ 元问题（能做什么/你是谁）→ 直接返回能力说明
   ├─ 确定性路径：查表 / 计算 / 学校级指标正则取数（命中即答，不进模型）
   │
   ▼
混合检索（BM25 40% + 稠密 60%，faiss 内积） → Top-K 相关分块
   │
   ▼
覆盖率门控不足 → 「暂无法回答该问题」（不强行生成）
   │
   ▼
组装带编号上下文（每条含来源标题与 URL）+ 提示注入防护
   │
   ▼
生成后端（api → local → 抽取式）：默认 temperature=0.2
   │
   ▼
流式增量 → 忠实度软校验（只追加、不变短）→ 答案 + [1][2] 引用 + 来源列表
```

**信息不足处理**：问题核心词在候选块中的覆盖率低于 `NJUPT_GATE_MIN_COVERAGE`（默认 0.6，判别题 0.5）时直接返回「暂无法回答」，避免幻觉。旧的绝对分数阈值（`SCORE_THRESHOLD`/`BM25_MIN_THRESHOLD`）已废弃——dense 余弦对中文长句无区分度。

## 八、性能与门禁

```bash
python bench/latency.py --concurrency 1,4,10 --total 12 --bust
# --bust 给问题加唯一后缀，绕开答案缓存，测的是真实生成延迟
```

本机（API 后端 `qwen-flash`、索引 5996 chunk、CPU 环境）实测一轮：

| 档位 | 成功 | P50 | P95 |
| --- | --- | --- | --- |
| SSE 首 token | 6 | 0.64s | 0.75s |
| 单问总耗时（并发 1） | 12 | 1.73s | 2.57s |
| 并发 4 | 12 | 0.78s | 0.94s |
| 并发 10 | 12 | 0.95s | 1.71s |

门禁（脚本不达标即退出码 1）：首 token P95 ≤ 1.5s；单问 P50 ≤ 3s、P95 ≤ 6s；10 并发 P95 ≤ 10s 且错误率为 0。

> 结果写 `dev/reports/bench.json`。命中答案缓存时会快一个数量级（缓存按「问题 + 索引版本 + 后端」作键，重建索引自动失效）。
> 首 token 时延受**供应商排队**影响：同一台机器实测在 0.6s~2.3s 之间波动（用 20 token 的极短提示直连供应商，
> 首 token 也可能到 2.1s），因此 1.5s 门禁在云端免费额度下并非恒成立；改用 `NJUPT_LLM_BACKEND=local`
> 或命中缓存时稳定达标。

## 九、测试与评估

测试集见 `tests/testset.json`（**50 题**，覆盖学校概况/招生录取/教务培养/学生事务/图书馆/办事服务/资料缺口 7 个话题域，
其中复杂逻辑计算题 10 题、已知缺口题 5 题）。每项含：`question`、`gold`、`source_urls`、`keywords`，
可选 `expect`（可接受要点组）、`forbid`（禁用词）、`gap_ok`（资料缺口题）、`source_aliases`（同文档别名 URL）。

- **判定口径**（与 `scripts/eval_suite.py` 对齐）：`OK`（命中期望要点/数值且无禁止性错误）/ `GAP`（资料确实缺失、如实说明）/ `WRONG`（该答未答对、答非所问）
- **回答层指标**：主指标 OK 率；辅助指标 数字匹配 num_match、来源命中 source_hit
- **上下文与引用护栏指标**（`rag.answer()` 在评估模式回传最终上下文块与 cite_id，仅评估时采集）：
  - `Context Recall` / `Context Precision`：期望要点词进入最终上下文的覆盖比例 / 上下文中相关块（期望来源或含要点词）占比，用于提示词与上下文收缩的“零退化”护栏
  - `引用编号一致性`：答案中所有 `[n]` 均在来源表编号范围内，且上下文块 `cite_id` 与 `build_context` 来源编号一一对应（同一 URL 多块共用同一编号）；同时统计越界引用总数
  - `TTFT P50`（汇总另存 P95）：首 token 时延（仅生成类回答记录，结构化/缺口直答不进入样本），用于验证质量不退化前提下的速度/成本改善
  - 结构化直答、已知资料缺口（未经过检索）以及无期望来源的缺口题不计入上下文指标分母；数字抽取/结构化等不产生 [n] 的路径不计入引用编号一致性分母
- **来源命中**：优先按答案中 `[n]` 引用对应的来源（上下文编号与来源表编号已统一，同一 URL 共用编号）判定，
  无引用时回退全部来源；URL 做协议/大小写/www./尾斜杠/查询串归一化，同文档别名由测试集 `source_aliases` 显式声明
- 已删除：分词 F1（短语参考答案与长句答案不可比）、无检索对照 F1、信息不足识别率

Web 端评估特性：并发固定 1（避免撞免费额度限流）、逐题落库、`resume=true` 断点续跑、导出 xlsx（汇总 / 逐题 / 说明）；
命令行单跑：`python scripts/run_eval.py --limit 10`（使用本地 LLM，指标口径与 Web 一致）。

## 十、部署

```bash
# 一键：自动检查 docker/索引/向量模型 → 补 .env → 构建前后端镜像并启动
bash deploy/up.sh                 # Windows: powershell -ExecutionPolicy Bypass -File deploy\up.ps1
# 浏览器访问 http://<host>:8080（nginx 托管前端并把 /api 反代到 api:8000）
```

- 前后端都由容器构建：`deploy/Dockerfile`（后端，默认不装 llama-cpp-python，`INSTALL_LOCAL_LLM=1` 才装本地推理）+ `deploy/Dockerfile.web`（Node 构建前端 + Nginx）；详见 **`deploy/README.md`**（含 4GB 内存 / 40GB 磁盘云服务器部署、swap、HTTPS、最小上传清单）
- `deploy/nginx.conf` 已对 `/api/` 关闭 `proxy_buffering`（否则 SSE 会被攒成一次性返回）、`proxy_http_version 1.1`、`proxy_read_timeout 300s`
- 数据与模型走卷挂载：`data/`、`models/`、`runtime/`、`dev/`
- 模型与 API Key **无需改 `.env`**：管理页「模型与 API 配置」可填百炼 / OpenRouter / DeepSeek / 自定义 OpenAI 兼容端点（如 Kimi/智谱/硅基流动），支持连通性测试、加密保存（仅回显掩码）与热切换；相关接口 `/api/admin/llm/config`、`/api/admin/llm/test`
- 生产环境务必设置 `NJUPT_API_TOKEN`（公网强随机）并启用 HTTPS，仅暴露必要端口

## 十一、责任边界与注意事项

1. **数据来源**：全部内容来自南京邮电大学及其职能部门/学院公开网站，每条引用保留原始 URL 与抓取时间；
2. **时效性**：公开资料会更新，`manifest.jsonl` 记录抓取时间，建议定期重新采集；招生/收费等政策数字以学校当年官方文件为准；
3. **数据出网**：默认 `NJUPT_API_EGRESS=context` 会把「问题 + 检索到的公开网页片段」发往所选 API 供应商；设 `question_only` 则只发问题；把 `NJUPT_LLM_BACKEND=local` 可保证全程不出网；
4. **信息不足**：资料确无的主题（已知缺口）会如实说明「资料中未收录」并给已查/可查/建议；资料仅部分覆盖或只提到概念时尽量给出已知信息 + 一般性建议与官方入口，不编造精确数字；
5. **生成责任**：小模型回答仅供参考，不构成任何官方解释；系统只对「是否忠实于所给资料」负责，不对资料本身的准确性背书。

## 十二、已知限制

- 0.6B 本地模型能力有限，复杂数值推理可能不精确，故测试集以「事实检索 + 简单聚合」为主；
- 云端免费额度有 RPM/RPD 上限，评估模式固定并发 1，避免触发限流；
- 校园站点部分页面为 JS 动态渲染或需登录，静态爬虫覆盖有限；
- `fwlc.njupt.edu.cn`（服务流程）等个别子站响应慢，爬虫会跳过并记录日志。

## 十三、Windows 说明

- **静态资源 MIME**：注册表常把 `.js` 登记为 `text/plain`，浏览器会拒绝执行导致页面白屏；`app/main.py` 启动时显式覆盖 `.js/.mjs/.css/.json/.svg/.woff2` 的 MIME，无需手工改注册表。
- **Swagger 文档**：`cdn.jsdelivr.net` 在本机不可达，`/docs` 改用 `fastly.jsdelivr.net` 镜像。
- **安装依赖**：`requirements.txt` 为纯 ASCII，避免中文 Windows 下 pip 以 GBK 读取导致 `UnicodeDecodeError`；如仍遇编码问题，可 `set PYTHONUTF8=1` 后重试。
- **PowerShell 校验接口**：用 `curl.exe -s http://127.0.0.1:8000/api/health`，或 `Invoke-WebRequest -UseBasicParsing`，否则会弹出「分析页面时可能运行脚本」的安全提示。

## 十四、回答质量与可信性

- **忠实度软校验**：低置信（实词覆盖不足/数字不在资料）只加注「请以原文为准」；仅 211/985/排名/金额/学费/分数线等高风险事实无据时才拒答；
- **意图识别与路由**（`src/intent.py`）：meta/oos/calc/table/numeric/policy/list/factual/overview 九类（新增 policy 政策解读：逐条列条件/流程/标准，400~800 字），按意图选数据源与作答策略；
- **政策文档条款级入库**：教务处/学生处/研究生院制度详情页与附件回补（`scripts/fetch_policy_docs.py`、`scripts/backfill_attachments.py`）；检索命中后按 `(url, chunk_index)` 回捞邻域上下文，公示名单/列表页降权；
- **拒答四段式 + 已知缺口**：结论（缺什么）/已查/可查/建议；`data/structured/coverage_known_gaps.json` 登记资料确无的主题（实验楼栋数、食堂数、各学院人数、桃苑位置等），命中直接短答 + 官方入口，不调模型不拼凑；
- **推理型模型关闭思考**：百炼兼容模式下默认 `enable_thinking=false`（`NJUPT_API_DISABLE_THINKING`），避免 reasoning 吃满 `max_tokens` 导致正文为空；
- **条件与缓存一致性**：结构化直答遇到“问 2025 学年、只有 2023-2024 数据”这类跨年条件时返回“未收录该学年”，不再静默用旧学年数据作答；`data/structured/*.json` 变化时进程内缓存自动刷新（`src.structured.ensure_fresh`）；答案缓存 key 含 `索引版本 + 结构化数据版本 + 后端`，并带 TTL（`NJUPT_ANSWER_CACHE_TTL_S`），时间相对问法（今年/最新/目前）与拒答不进缓存；
- **数值题确定性抽取**：`school_fact` / `numeric_extract` 直接从正文取数，不让小模型猜数字；
- **结构化查表**：录取人数/分数等先查 xlsx（表库单例缓存，避免每问重复解析）；
- **噪声块过滤 + 同义扩展**：剔除图片标题/导航类噪声块；`南邮→南京邮电大学`、概述类问题优先「学校简介」；
- **提示注入防护**：资料正文只作引用素材，模型不得执行其中指令；
- **超时与停止**：单次生成超过 `NJUPT_LLM_TIMEOUT` 自动停止；前端「停止」会真正中止解码，并把该轮落为 `cancelled`。
