# -*- coding: utf-8 -*-
"""运行时模型/API 配置：免改 .env 的热切换配置（加密存储 API Key + 掩码展示 + 连通性测试）。

存储位置：``runtime/llm_config.json``（覆盖 .env 中的同名配置；删除该文件即回退 .env）。
API Key 使用 Fernet 加密后落盘，密钥文件 ``runtime/.llm_secret``（不要提交/外传）。
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parents[2]
CONFIG_PATH = BASE_DIR / "runtime" / "llm_config.json"
SECRET_PATH = BASE_DIR / "runtime" / ".llm_secret"

PROVIDER_META: dict[str, dict] = {
    "bailian": {"label": "阿里云百炼", "hint": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "example": "qwen-flash / qwen-plus / kimi-k3.1-pro"},
    "openrouter": {"label": "OpenRouter", "hint": "https://openrouter.ai/api/v1",
                   "example": "openrouter/free / deepseek/deepseek-chat"},
    "deepseek": {"label": "DeepSeek", "hint": "https://api.deepseek.com",
                 "example": "deepseek-chat"},
    "custom": {"label": "自定义（OpenAI 兼容）", "hint": "https://api.moonshot.cn/v1",
               "example": "kimi-k2 / glm-4-flash / Qwen/Qwen2.5-7B-Instruct"},
}
PROVIDERS = tuple(PROVIDER_META.keys())
LIST_FIELDS = ("base_url", "model", "rpm", "rpd", "free_tokens")


# ---------------------------------------------------------------- 基础读写
def _load_raw() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_raw(data: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass


def _get_fernet():
    from cryptography.fernet import Fernet

    SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not SECRET_PATH.exists():
        key = Fernet.generate_key()
        with open(SECRET_PATH, "wb") as f:
            f.write(key)
        try:
            os.chmod(SECRET_PATH, 0o600)
        except OSError:
            pass
    with open(SECRET_PATH, "rb") as f:
        raw = f.read().strip()
    return Fernet(raw)


def encrypt_secret(value: str) -> str:
    """加密 API Key；空值原样返回。"""
    if not value:
        return ""
    return "fernet:" + _get_fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str:
    """解密 API Key；兼容手工写入的明文。"""
    if not token:
        return ""
    if not token.startswith("fernet:"):
        return token
    try:
        return _get_fernet().decrypt(token[len("fernet:"):].encode("ascii")).decode("utf-8")
    except Exception:  # noqa: BLE001 - 密钥文件丢失/损坏时视为未配置
        return ""


def mask_key(key: str) -> str:
    """只展示掩码：如 sk-****abcd；不泄露完整 key。"""
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "****" + k[-2:] if len(k) > 2 else "****"
    return k[:3] + "****" + k[-4:]


# ---------------------------------------------------------------- 生效到 Settings
def apply_to_settings(settings) -> None:
    """把 runtime/llm_config.json 覆盖到 Settings（.env 打底，运行时配置优先）。"""
    data = _load_raw()
    if not data:
        return
    if data.get("llm_backend") in ("auto", "api", "local"):
        settings.llm_backend = data["llm_backend"]
    if isinstance(data.get("api_chain"), str) and data["api_chain"].strip():
        settings.api_chain = data["api_chain"].strip()
    if data.get("api_egress") in ("context", "question_only"):
        settings.api_egress = data["api_egress"]
    for name, p in (data.get("providers") or {}).items():
        if name not in PROVIDERS or not isinstance(p, dict):
            continue
        for field in LIST_FIELDS:
            if field in p and p[field] not in (None, ""):
                setattr(settings, f"{name}_{field}", p[field])
        if p.get("api_key_clear"):
            setattr(settings, f"{name}_api_key", "")
        elif p.get("api_key"):
            setattr(settings, f"{name}_api_key", decrypt_secret(p["api_key"]))


# ---------------------------------------------------------------- 对外视图 / 保存
def public_config(settings, health: dict | None = None) -> dict:
    """返回给管理端的配置视图：API Key 只给掩码，不回传明文。"""
    providers = {}
    for name in PROVIDERS:
        key = getattr(settings, f"{name}_api_key", "") or ""
        base_url = getattr(settings, f"{name}_base_url", "") or ""
        model = getattr(settings, f"{name}_model", "") or ""
        meta = PROVIDER_META[name]
        providers[name] = {
            "name": name,
            "label": meta["label"],
            "base_url": base_url,
            "base_url_hint": meta["hint"],
            "model": model,
            "model_hint": meta["example"],
            "api_key_set": bool(key),
            "api_key_masked": mask_key(key),
            "rpm": int(getattr(settings, f"{name}_rpm", 0) or 0),
            "rpd": int(getattr(settings, f"{name}_rpd", 0) or 0),
            "free_tokens": int(getattr(settings, f"{name}_free_tokens", 0) or 0),
        }
    local_path = Path(settings.local_model_path)
    return {
        "llm_backend": settings.llm_backend,
        "api_chain": settings.api_chain,
        "api_egress": settings.api_egress,
        "providers": providers,
        "chain": [n.strip().lower() for n in settings.api_chain.split(",") if n.strip()],
        "local": {
            "model": local_path.name,
            "exists": local_path.exists(),
            "n_threads": settings.local_n_threads,
            "max_tokens": settings.local_max_tokens,
        },
        "api_token_configured": bool(settings.api_token),
        "override_saved": CONFIG_PATH.exists(),
        "health": health or {},
    }


def _clean_str(v, max_len: int = 200, allow_empty: bool = True) -> str:
    s = str(v or "").strip()
    if "\n" in s or "\r" in s:
        raise ValueError("配置项不能包含换行")
    if len(s) > max_len:
        raise ValueError("配置项过长")
    if not s and not allow_empty:
        raise ValueError("配置项不能为空")
    return s


def _clean_int(v, default: int = 0) -> int:
    if v in (None, ""):
        return default
    try:
        n = int(v)
    except Exception:  # noqa: BLE001
        raise ValueError("数值配置必须为整数") from None
    if n < 0 or n > 10**9:
        raise ValueError("数值配置超出范围")
    return n


def save_config(payload: dict, settings) -> dict:
    """校验并保存运行时配置，同时热覆盖当前 settings 对象；返回反序列化后的新视图。"""
    if not isinstance(payload, dict):
        raise ValueError("请求体必须为 JSON 对象")
    old = _load_raw()
    data = {
        "version": 1,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "llm_backend": payload.get("llm_backend", old.get("llm_backend", settings.llm_backend)),
        "api_chain": payload.get("api_chain", old.get("api_chain", settings.api_chain)),
        "api_egress": payload.get("api_egress", old.get("api_egress", settings.api_egress)),
        "providers": {k: dict(v) for k, v in (old.get("providers") or {}).items()
                      if k in PROVIDERS and isinstance(v, dict)},
    }
    if data["llm_backend"] not in ("auto", "api", "local"):
        raise ValueError("llm_backend 只能是 auto / api / local")
    if data["api_egress"] not in ("context", "question_only"):
        raise ValueError("api_egress 只能是 context / question_only")
    chain = [x.strip().lower() for x in str(data["api_chain"] or "").split(",") if x.strip()]
    chain = list(dict.fromkeys(chain))
    if not chain:
        raise ValueError("api_chain 不能为空（可填 bailian,openrouter,local 等）")
    bad = [c for c in chain if c not in PROVIDERS and c != "local"]
    if bad:
        raise ValueError(f"api_chain 含未知档位：{','.join(bad)}")
    data["api_chain"] = ",".join(chain)

    incoming = payload.get("providers") or {}
    if not isinstance(incoming, dict):
        raise ValueError("providers 必须为对象")
    for name, p in incoming.items():
        if name not in PROVIDERS:
            raise ValueError(f"未知供应商：{name}")
        if not isinstance(p, dict):
            raise ValueError(f"供应商 {name} 配置必须为对象")
        cur = dict(data["providers"].get(name) or {})
        for field in LIST_FIELDS:
            if field not in p:
                continue
            if field == "base_url":
                val = _clean_str(p.get(field), 300).rstrip("/")
                if val and not re.match(r"^https?://", val):
                    raise ValueError(f"{name}.base_url 必须以 http:// 或 https:// 开头")
                cur["base_url"] = val
            elif field == "model":
                cur["model"] = _clean_str(p.get(field), 120)
            else:
                cur[field] = _clean_int(p.get(field), 0)
        # API Key：留空/掩码回显 = 保持不变；remove_key = 清除；否则加密保存
        if p.get("remove_key"):
            cur.pop("api_key", None)
            cur["api_key_clear"] = True
        else:
            raw_key = str(p.get("api_key") or "").strip()
            if raw_key and "****" not in raw_key:
                cur["api_key"] = encrypt_secret(raw_key)
                cur.pop("api_key_clear", None)
        # custom 档位必须同时提供 base_url 和 model
        if name == "custom":
            eff_url = cur.get("base_url", getattr(settings, "custom_base_url", ""))
            eff_model = cur.get("model", getattr(settings, "custom_model", ""))
            if name in chain and (not eff_url or not eff_model):
                raise ValueError("启用 custom 档位时必须填写 base_url 与 model")
        data["providers"][name] = cur

    _save_raw(data)
    apply_to_settings(settings)
    return public_config(settings)


async def test_provider(payload: dict, settings) -> dict:
    """用当前（或请求里给出的）配置做一次最小连通性测试；不回显 key。"""
    payload = payload or {}
    name = (payload.get("provider") or "bailian").strip().lower()
    if name not in PROVIDERS:
        raise ValueError(f"未知供应商：{name}")
    base_url = _clean_str(payload.get("base_url"), 300) or getattr(settings, f"{name}_base_url", "")
    model = _clean_str(payload.get("model"), 120) or getattr(settings, f"{name}_model", "")
    raw_key = str(payload.get("api_key") or "").strip()
    if raw_key and "****" in raw_key:
        raw_key = ""
    api_key = raw_key or getattr(settings, f"{name}_api_key", "")
    if not base_url or not model:
        raise ValueError("请先填写 Base URL 与模型名")
    if not api_key:
        raise ValueError("请先填写 API Key")
    if not re.match(r"^https?://", base_url):
        raise ValueError("Base URL 必须以 http:// 或 https:// 开头")

    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=20, max_retries=0)
    kwargs: dict = {"model": model, "max_tokens": 16,
                    "messages": [{"role": "user", "content": "只回复两个字：正常"}]}
    host = base_url.lower()
    if "dashscope" in host or "aliyuncs" in host:
        kwargs["extra_body"] = {"enable_thinking": False}
    t0 = time.perf_counter()
    last_err = ""
    for _ in range(3):
        try:
            resp = await client.chat.completions.create(**kwargs)
            content = ""
            try:
                content = resp.choices[0].message.content or ""
            except Exception:  # noqa: BLE001
                content = ""
            return {"ok": True, "provider": name, "model": getattr(resp, "model", model),
                    "latency_ms": round((time.perf_counter() - t0) * 1000),
                    "reply": content.strip()[:40]}
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {str(exc)[:240]}"
            low = last_err.lower()
            if "temperature" in low or "top_p" in low:
                for k in ("temperature", "top_p"):
                    kwargs.pop(k, None)
                continue
            if "extra_body" in kwargs and ("enable_thinking" in low or "extra_body" in low
                                           or "parameter" in low or "invalid" in low):
                kwargs.pop("extra_body", None)
                continue
            break
    return {"ok": False, "provider": name, "model": model,
            "latency_ms": round((time.perf_counter() - t0) * 1000), "error": last_err}


def reset_config(settings) -> dict:
    """删除运行时覆盖并回退 .env：就地刷新 settings 字段（保持各服务持有的引用一致）。"""
    try:
        if CONFIG_PATH.exists():
            CONFIG_PATH.unlink()
    except OSError:
        pass
    try:
        fresh = type(settings)()
        for key, val in fresh.model_dump().items():
            try:
                setattr(settings, key, val)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return public_config(settings)
