# 技术架构（Web 版）

本文说明南京邮电大学校园信息 RAG 问答系统从「桌面端单机程序」演进为「常驻 Web 服务」后的架构、
协议与关键设计决策。数据侧流程见 [数据采集与处理流程.md](数据采集与处理流程.md)。

---

## 1. 总体架构

```
┌────────────────────────────┐        ┌──────────────────────────────────────┐
│ 浏览器（Vue 3 SPA）         │        │ 后端服务（uvicorn + FastAPI）          │
│  智能问答 / 测试评估 /      │  HTTP  │  routers: health chat conversations   │
│  数据与索引 / 关于          │◀──────▶│           sources feedback eval admin │
│  Pinia store + fetch SSE   │  +SSE  │  services: rag llm retrieval eval     │
└────────────────────────────┘        │  repositories: conversation usage ops │
                                      └───────┬───────────────┬──────────────┘
                                              │               │
                        ┌─────────────────────▼──┐   ┌────────▼───────────────┐
                        │ 检索：faiss + BM25      │   │ 生成：后端降级链         │
                        │ data/index（热替换）    │   │ api(免费额度) → local    │
                        └────────────────────────┘   │ → 抽取式                │
                                                     └────────┬───────────────┘
                                                              │
                                    ┌─────────────────────────▼──────────────┐
                                    │ SQLite（WAL）：会话 / 额度 / 反馈 /     │
                                    │ 评估批次与逐题 / 后台任务               │
                                    └────────────────────────────────────────┘
```

- **前端与后端解耦**：前端构建为静态产物（`frontend/dist`），开发时由 Vite 代理 `/api`，生产可由 FastAPI
  `StaticFiles` 直接托管，或由 nginx 托管 + 反代 `/api`。
- **跨端复用的核心**：`src/`（检索、RAG 业务判断、意图、结构化查表、评估指标）不依赖 Web 框架，
  被服务层与命令行脚本共用，保证「Web / 脚本 / 旧桌面端」三路径结果一致。

## 2. 进程模型与生命周期

| 关注点 | 设计 |
| --- | --- |
| 常驻服务 | uvicorn 单进程；冷启动成本只在服务启动时付一次（索引 + 词向量 + 表库） |
| 启动预热 | lifespan 起后台任务：`retrieval.ensure_loaded()` → 结构化表库单例预热；失败不阻塞启动，`/api/health` 返回 `degraded` + `warnings` |
| 索引热替换 | 建索引任务成功后回调 `retrieval.reload()` 并 `AnswerCache.clear()`，问答无需重启 |
| 长任务 | 采集/建索引/审计走子进程（`asyncio.create_subprocess_exec`），评估走 asyncio 任务；统一由 `app/tasks/runner.py` 管理，同一时刻只允许一个同类任务 |
| 单例装配 | `app/api/deps.py` 以 `lru_cache` 提供检索、生成、缓存、RAG 服务实例，路由层不 new 对象 |

## 3. 关键时序

### 3.1 流式问答

```
浏览器                    chat router                  RAGService              生成后端
  │ POST /api/chat/stream    │                            │                      │
  ├─────────────────────────▶│ append_turn(pending)       │                      │
  │                          ├───────────────────────────▶│ stage: retrieval      │
  │                          │                            ├─ 检索 + 置信度        │
  │◀── event: stage ─────────┤                            │                      │
  │                          │                            ├─ 缓存命中？→ delta    │
  │                          │                            ├─ stream(messages) ──▶│
  │◀── event: delta × N ─────┤◀───────────────────────────┤◀── piece × N ────────┤
  │                          │                            ├─ 忠实度软校验（只追加）│
  │◀── event: sources ───────┤◀───────────────────────────┤                      │
  │◀── event: done ──────────┤ finish_turn(答案/来源/耗时) │                      │
  │  （点“停止”= 断开连接）   │ except CancelledError → cancelled 落库                │
```

要点：

- **先落库再生成**：`append_turn` 先写入 pending 轮（拿到 `turn_id`），保证断线也有记录可查；
- **停止即真停**：客户端断开触发 `asyncio.CancelledError`，生成器被关闭，解码真正中止，该轮状态落 `cancelled`；
- **耗时埋点**：`done` 事件携带 `retrieval_ms / first_token_ms / decode_ms / total_ms`，同时写入
  `dev/reports/latency.jsonl`，供 `bench/latency.py` 之外的离线分析使用。

### 3.2 后台任务（采集 / 建索引 / 审计）

```
POST /api/admin/jobs → runner.start_process(kind, cmd)
                         │ 子进程 stdout/stderr 逐行 → log_tail（末 120 行）+ 进度正则 [i/N]
                         ▼
             事件总线（每任务一组 asyncio.Queue）──▶ GET /api/admin/jobs/{id}/stream（SSE）
                         │                               snapshot → update/log → done
                         └ 结束：succeeded / failed / cancelled；成功回调热替换索引
```

- 进度解析：脚本输出 `[12/3368]` 形式即被识别为 `progress`；
- 只有「同一 kind 无运行中任务」才允许启动，避免两个建索引进程互相覆盖 `data/index`；
- 停止：先 `terminate()` 子进程，再取消协程任务。

### 3.3 测试评估

```
POST /api/eval/runs → create_eval_run → runner.start_task(EvalService.run)
                        │  逐题：rag.answer() → 指标 → ops.add_eval_case（逐题落库）
                        │  resume=true 时跳过该批次已完成题号（省额度）
                        ▼
        SSE /api/admin/jobs/{job_id}/stream：case（含 metrics+summary）/ progress / done
        GET /api/eval/runs/{id}/export → src.evaluate.export_excel → xlsx
```

- 评估并发固定 1：免费额度有 RPM/RPD 限制，串行也便于逐题落库与断点续跑；
- 指标口径与 `scripts/eval_suite.py` 对齐：OK / GAP / WRONG 三分判定（主指标 OK 率）+ 数字匹配 / 来源命中；
  来源命中按答案 `[n]` 引用对应的来源判定（无引用时回退全部来源），测试集可用 `source_aliases` 声明同文档别名；
- 护栏指标：`rag.answer()` 在评估模式下回传 `contexts`（最终送入生成的上下文块 + 与来源表一致的 cite_id）与延迟
  `latency.first_token_ms`，由 `src/evaluate.py` 计算 Context Recall / Context Precision、引用编号一致性（含越界引用数）
  与 TTFT（汇总 P50 / P95，界面展示 P50）；结构化直答与已知缺口不走检索/生成，不计入对应分母；
- 已删除分词 F1、无检索对照（`comparison` 开关）、信息不足识别率、要点覆盖与来源利用率；命令行 `scripts/run_eval.py` 复用同一套函数。

## 4. 事件协议

### 4.1 问答 SSE（`POST /api/chat/stream`）

| event | data 关键字段 | 说明 |
| --- | --- | --- |
| `stage` | `stage: retrieval｜generation` | 驱动前端阶段条 |
| `delta` | `text` | 增量文本（可为整段，如结构化/缓存/拒答路径） |
| `sources` | `sources[]`（`id/title/url/score/category/is_file`） | 引用来源 |
| `done` | `insufficient/faithful/extractive/cached/intent/backend/latency` + `turn_id/conversation_id` | 收尾元信息 |
| `error` | `code/message` | 生成失败（错误码见 `llm_service.classify_error`） |

`ping=15s` 的心跳以 SSE 注释行下发，前端解析时跳过 `:` 开头的行。

### 4.2 任务 SSE（`GET /api/admin/jobs/{id}/stream`）

`snapshot`（连上先推全量状态）→ `log` / `update`（进度）→ `case`（评估逐题）→ `done`。

## 5. 数据模型（SQLite，WAL）

| 表 | 作用 | 关键字段 |
| --- | --- | --- |
| `conversations` / `turns` | 会话与轮次（`user_version` 1→2 增量迁移） | `turn_id` 作为反馈外键；耗时四段、`backend`、`status(pending/done/cancelled/failed)` |
| `usage` | 额度账本（按 `profile + day` 累计） | `calls/prompt_tokens/completion_tokens`，用于免费额度守门 |
| `feedback` | 单条回答评价 | `turn_id/rating(-1/0/1)/comment` |
| `eval_runs` / `eval_cases` | 评估批次与逐题 | 指标 JSON、`elapsed_ms`、来源 JSON、断点续跑按 `(run_id, seq)` |
| `jobs` | 后台任务 | `kind/status/progress/log_tail/params/result/error` |

不使用 ORM：仓储层直接 `sqlite3` + 进程内单连接 + 锁（`app/repositories/ops.py`、`conversation.py`）。

## 6. 生成后端抽象与「免费额度优先」

- `LLMBackend` 接口：`stream(messages, max_tokens, temperature, top_p)` / `complete(...)` / `health()`；
  实现为 `OpenAIBackend`（OpenAI 兼容协议，可指向百炼 / OpenRouter / 任意兼容端点）与 `LocalBackend`（llama.cpp）。
- **链式降级**：`NJUPT_API_CHAIN=bailian,openrouter,local` 逐档尝试；缺 key、`RPM/RPD` 用尽、
  免费额度耗尽（`NJUPT_FREE_TIER_STOP=1`）或调用报错时自动换下一档；全部不可用则回落到抽取式回答。
- **额度守门**：`usage` 账本按档位累计 token，达到 `NJUPT_*_FREE_TOKENS` 即拒绝该 API 档位；
  与供应商控制台的「额度用尽即停」形成双重保险，**默认配置不会产生费用**。
- **出网粒度**：`NJUPT_API_EGRESS=context｜question_only` 控制发给 API 的内容；`local` 后端全程不出网。
- 答案缓存：键为「问题 + 索引版本 + 生效后端」，仅缓存单轮问答；重建索引自动清空。

## 7. 前端结构

| 关注点 | 实现 |
| --- | --- |
| 路由 | `hash` 路由（`#/`、`#/eval`、`#/admin`、`#/about`）：静态托管下无 SPA fallback，hash 路由免配置 |
| 状态 | Pinia：`chat`（会话/消息/流式状态）、`health`（20s 轮询）、`jobs`（任务日志与进度） |
| SSE 客户端 | `fetch + ReadableStream`：先统一 `\r\n→\n`，按 `\n\n` 切块，解析 `event:`/`data:`，跳过注释心跳 |
| 消息渲染 | 引用角标 `[1]` 切分为可点击片段；耗时分解；反馈按钮只在 `done` 状态展示 |
| 错误处理 | 统一从响应体取 `message`/`detail`；401 时提示补 `X-API-Token` |

界面元素刻意保持精简：顶部只放健康徽标与后端名，**不在页面上做后端/模型切换**——切换只改 `.env`
（`NJUPT_LLM_BACKEND` / `NJUPT_API_CHAIN`），避免运行期出现无法解释的行为差异。

## 8. 性能

- 单次问答耗时 ≈ 检索（百毫秒级）+ 首 token（云端 0.4~0.7s）+ 解码（1~2s）；
- 关键优化：结构化表库改为进程内单例（原实现每问重新 `read_excel` 全部 xlsx，单问多花 3~5s）；
- 门禁与实测见 README「性能与门禁」与 `bench/latency.py`；
- 并发：问答路径全异步，检索编码走线程池受限（`NJUPT_EMBED_THREADS`），生成受供应商 RPM 约束。

## 9. 与旧桌面端的关系

旧桌面端（PySide6 GUI + `engine.py` 子进程行 JSON 协议）的业务判断被完整复用：`src/rag.py` 的意图路由、
置信度、忠实度软校验、结构化抽表均未改写，只在 `app/services/rag_service.py` 中以异步事件流重新封装，
因此 **Web 版与旧版回答口径一致**，切换 `NJUPT_LLM_BACKEND=local` 即可回到「不出网、纯本地」的旧行为。

## 10. 运维要点

- 一条命令起服务：`python -m uvicorn app.main:app --port 8000`；容器化见 `deploy/`；
- 健康检查：`GET /api/health`（`index_size>0` 且 `status=ok`）；
- 日志：标准输出 + `dev/logs/`；日志与错误体不回显 API key；
- 备份：`runtime/conversations.db`（会话/反馈/评估）、`data/index/`（可重建）、`dev/reports/`（审计与压测报告）。
