# 旧桌面端（legacy，已冻结）

Web 版（`app/` + `frontend/`）是当前唯一的交付形态。本目录保留重构前的 **PySide6 桌面应用**，
仅作历史参考与行为对照，不再新增功能、不再随主流程验证。

```
legacy/
├── main.py      # 桌面入口（拉起 GUI）
├── engine.py    # 引擎子进程（stdin/stdout 行 JSON 协议）
└── gui/app.py   # PySide6 三 Tab：数据采集 / 智能问答 / 测试评估
```

## 运行方式

```bash
pip install PySide6            # 主 requirements.txt 已不再包含桌面依赖
python legacy/main.py
```

- `legacy/main.py` 会自动把项目根加入 `sys.path`，因此仍复用根目录的 `config.py`、`src/`、`data/`；
- `legacy/gui/app.py` 以子进程方式启动 `legacy/engine.py`（`BASE_DIR/legacy/engine.py`）；
- 索引、模型、数据库路径与 Web 版完全一致（都由 `config.py` / `.env` 决定），两者不要同时运行，
  以免争用 `data/index/` 与 `runtime/conversations.db`。

## 与 Web 版的对应关系

| 桌面端 | Web 版 |
| --- | --- |
| `engine.py` 行 JSON：`chunk / sources / done` | `POST /api/chat/stream`：`delta / sources / done` |
| GUI 三 Tab | 路由 `#/`、`#/eval`、`#/admin`、`#/about` |
| 线程 + 子进程隔离（规避 Windows DLL 冲突） | 常驻 uvicorn 服务，长任务走子进程 + SSE |

业务判断（意图路由、混合检索、置信度阈值、忠实度软校验、结构化查表）在 `src/` 中由两端共用，
因此同一问题的回答口径一致。桌面端已不再需要「必须离线 / 必须本地模型」的约束：
Web 版默认走云端免费额度，`NJUPT_LLM_BACKEND=local` 时才切回纯本地推理。
