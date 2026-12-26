# -*- coding: utf-8 -*-
"""服务配置：唯一配置入口（env 前缀 ``NJUPT_``，自动读取项目根目录 ``.env``）。

旧桌面端的 ``config.py`` 仍是 ``src/`` 内部常量的出处，启动时由
:meth:`Settings.apply_to_legacy_config` 把本对象的值回写过去，保证
「脚本 / 旧 GUI / 新服务」三条路径读到一致配置。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]

# 各供应商的默认取值（只有 key 非空的档位才会进入降级链）
PROVIDER_DEFAULTS: dict[str, dict] = {
    "bailian": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-flash",
        "rpm": 60,
        "rpd": 1500,
        "free_tokens": 1_000_000,
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openrouter/free",
        "rpm": 20,
        "rpd": 50,
        "free_tokens": 0,
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
        "rpm": 0,
        "rpd": 0,
        "free_tokens": 0,
    },
    # 任意 OpenAI 兼容端点（Moonshot/Kimi、智谱、硅基流动、自建网关等），需自行填写 base_url 与 model
    "custom": {
        "base_url": "",
        "model": "",
        "rpm": 60,
        "rpd": 1500,
        "free_tokens": 0,
    },
}


class ApiProfile(BaseModel):
    """一个 OpenAI 兼容供应商档位。"""

    name: str
    base_url: str
    model: str
    api_key: str
    rpm: int = 0
    rpd: int = 0
    free_tokens: int = 0

    @property
    def label(self) -> str:
        return f"api:{self.name}:{self.model}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="NJUPT_",
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---------------- 生成后端与降级链 ----------------
    llm_backend: Literal["api", "local", "auto"] = "auto"
    api_chain: str = "bailian,openrouter,local"
    api_egress: Literal["context", "question_only"] = "context"
    free_tier_stop: bool = True
    api_timeout: float = 30.0
    api_max_retries: int = 2
    api_concurrency: int = 4
    # 对百炼兼容模式下的推理型模型关闭“思考”（enable_thinking=false）：
    # 否则 reasoning 会吃掉 max_tokens 预算导致 content 为空（实测 deepseek-v4.1-flash 700 token 全为 reasoning）
    api_disable_thinking: bool = True

    # ① 阿里云百炼（免费额度优先）
    bailian_base_url: str = PROVIDER_DEFAULTS["bailian"]["base_url"]
    bailian_model: str = PROVIDER_DEFAULTS["bailian"]["model"]
    bailian_api_key: str = ""
    bailian_rpm: int = PROVIDER_DEFAULTS["bailian"]["rpm"]
    bailian_rpd: int = PROVIDER_DEFAULTS["bailian"]["rpd"]
    bailian_free_tokens: int = PROVIDER_DEFAULTS["bailian"]["free_tokens"]

    # ② OpenRouter 免费模型（备用）
    openrouter_base_url: str = PROVIDER_DEFAULTS["openrouter"]["base_url"]
    openrouter_model: str = PROVIDER_DEFAULTS["openrouter"]["model"]
    openrouter_api_key: str = ""
    openrouter_rpm: int = PROVIDER_DEFAULTS["openrouter"]["rpm"]
    openrouter_rpd: int = PROVIDER_DEFAULTS["openrouter"]["rpd"]
    openrouter_free_tokens: int = PROVIDER_DEFAULTS["openrouter"]["free_tokens"]

    # ③ 可选付费档位（默认不配置 key，因此不会进链路）
    deepseek_base_url: str = PROVIDER_DEFAULTS["deepseek"]["base_url"]
    deepseek_model: str = PROVIDER_DEFAULTS["deepseek"]["model"]
    deepseek_api_key: str = ""
    deepseek_rpm: int = PROVIDER_DEFAULTS["deepseek"]["rpm"]
    deepseek_rpd: int = PROVIDER_DEFAULTS["deepseek"]["rpd"]
    deepseek_free_tokens: int = PROVIDER_DEFAULTS["deepseek"]["free_tokens"]

    # ④ 自定义 OpenAI 兼容端点（需同时配置 base_url / model / api_key）
    custom_base_url: str = ""
    custom_model: str = ""
    custom_api_key: str = ""
    custom_rpm: int = PROVIDER_DEFAULTS["custom"]["rpm"]
    custom_rpd: int = PROVIDER_DEFAULTS["custom"]["rpd"]
    custom_free_tokens: int = PROVIDER_DEFAULTS["custom"]["free_tokens"]

    # ---------------- 本地兜底 ----------------
    local_model_path: Path = BASE_DIR / "models" / "Qwen3-0.6B-Q8_0.gguf"
    local_n_threads: int = 8
    local_max_tokens: int = 200

    # ---------------- 检索（沿用现有取值） ----------------
    retrieve_top_k: int = 3
    dense_weight: float = 0.6
    # 相关性门控：核心词在候选块中的覆盖率下限（dense 绝对阈值对中文长句无区分度，已废弃）
    gate_min_coverage: float = 0.6
    embed_threads: int = 2

    # ---------------- 生成参数 ----------------
    answer_max_tokens: int = 200
    answer_max_tokens_long: int = 320
    llm_timeout: float = 40.0
    intent_mode: Literal["rule", "hybrid", "llm"] = "rule"
    max_question_chars: int = 500
    # 答案缓存：容量与 TTL（秒）；索引/结构化数据/后端任一变化都会自动换 key
    answer_cache_maxsize: int = 256
    answer_cache_ttl_s: float = 3600.0

    # ---------------- 服务 ----------------
    host: str = "0.0.0.0"
    port: int = 8000
    api_token: str = ""
    cors_origins: str = "http://localhost:5173"
    index_dir: Path = BASE_DIR / "data" / "index"
    db_path: Path = BASE_DIR / "runtime" / "conversations.db"
    log_level: str = "INFO"
    metrics_enabled: bool = True
    metrics_path: Path = BASE_DIR / "dev" / "reports" / "latency.jsonl"
    warmup: bool = False

    @model_validator(mode="after")
    def _resolve_paths(self) -> "Settings":
        for name in ("index_dir", "db_path", "metrics_path", "local_model_path"):
            p = getattr(self, name)
            if not p.is_absolute():
                setattr(self, name, (BASE_DIR / p).resolve())
        return self

    # ---------------- 派生视图 ----------------
    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def api_profiles(self) -> list[ApiProfile]:
        """按 ``api_chain`` 顺序返回已配置 key 的档位（缺 key 的直接跳过）。"""
        profiles: list[ApiProfile] = []
        for raw in self.api_chain.split(","):
            name = raw.strip().lower()
            if not name or name == "local":
                continue
            if name not in PROVIDER_DEFAULTS:
                continue
            key = getattr(self, f"{name}_api_key", "")
            if not key:
                continue
            base_url = getattr(self, f"{name}_base_url", "")
            model = getattr(self, f"{name}_model", "")
            # 自定义端点必须同时有 base_url 与 model，否则不进链路
            if name == "custom" and (not base_url or not model):
                continue
            profiles.append(ApiProfile(
                name=name,
                base_url=base_url,
                model=model,
                api_key=key,
                rpm=getattr(self, f"{name}_rpm", 0),
                rpd=getattr(self, f"{name}_rpd", 0),
                free_tokens=getattr(self, f"{name}_free_tokens", 0),
            ))
        return profiles

    def chain_names(self) -> list[str]:
        return [n.strip().lower() for n in self.api_chain.split(",") if n.strip()]

    def apply_to_legacy_config(self) -> None:
        """把服务配置回写到旧 ``config`` 模块（src/ 内部读的是它）。"""
        import config

        config.INDEX_DIR = str(self.index_dir)
        config.CONV_DB_PATH = str(self.db_path)
        config.LLM_MODEL_PATH = str(self.local_model_path)
        config.LLM_N_THREADS = self.local_n_threads
        config.LLM_MAX_TOKENS = max(self.answer_max_tokens, self.local_max_tokens)
        config.LLM_TIMEOUT = self.llm_timeout
        config.RETRIEVE_TOP_K = self.retrieve_top_k
        config.DENSE_WEIGHT = self.dense_weight
        config.GATE_MIN_COVERAGE = self.gate_min_coverage
        config.INTENT_MODE = self.intent_mode


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    s = Settings()
    # 运行时配置（管理页保存的模型/API Key）覆盖 .env；文件不存在时等价于纯 .env
    try:
        from app.core.llm_config import apply_to_settings

        apply_to_settings(s)
    except Exception:  # noqa: BLE001 - 配置损坏不阻塞启动
        pass
    return s
