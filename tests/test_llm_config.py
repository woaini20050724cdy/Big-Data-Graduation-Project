# -*- coding: utf-8 -*-
"""运行时模型/API 配置测试：加密落盘、掩码展示、热覆盖 Settings、校验与清除。"""
import json
import os
import sys

import pytest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.core import llm_config as lc  # noqa: E402
from app.core.settings import Settings  # noqa: E402


@pytest.fixture()
def cfg_env(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "CONFIG_PATH", tmp_path / "llm_config.json")
    monkeypatch.setattr(lc, "SECRET_PATH", tmp_path / ".llm_secret")
    s = Settings(_env_file=None, bailian_api_key="env-key-0000", bailian_model="qwen-flash",
                 api_chain="bailian,local", llm_backend="auto")
    return s


def test_save_encrypts_and_masks(cfg_env):
    s = cfg_env
    out = lc.save_config({
        "llm_backend": "api",
        "api_chain": "bailian,custom,local",
        "providers": {
            "bailian": {"model": "kimi-k3.1-pro", "api_key": "sk-secret-1234567890"},
            "custom": {"base_url": "https://api.moonshot.cn/v1", "model": "kimi-k2",
                       "api_key": "sk-custom-abcdefgh"},
        },
    }, s)
    raw_text = lc.CONFIG_PATH.read_text(encoding="utf-8")
    assert "sk-secret-1234567890" not in raw_text
    assert "fernet:" in raw_text
    assert lc.SECRET_PATH.exists()
    # 生效到 settings
    assert s.llm_backend == "api"
    assert s.api_chain == "bailian,custom,local"
    assert s.bailian_model == "kimi-k3.1-pro"
    assert s.bailian_api_key == "sk-secret-1234567890"
    assert s.custom_base_url == "https://api.moonshot.cn/v1"
    # 对外视图只给掩码
    pub = lc.public_config(s)
    dumped = json.dumps(pub, ensure_ascii=False)
    assert "sk-secret-1234567890" not in dumped
    assert pub["providers"]["bailian"]["api_key_masked"] == "sk-****7890"
    assert pub["providers"]["bailian"]["api_key_set"] is True
    assert out["override_saved"] is True


def test_mask_echo_keeps_key_and_remove_clears(cfg_env):
    s = cfg_env
    lc.save_config({"providers": {"bailian": {"api_key": "sk-keep-99998888"}}}, s)
    # 掩码回显不会覆盖原 key
    lc.save_config({"providers": {"bailian": {"model": "qwen-plus",
                                             "api_key": "sk-****8888"}}}, s)
    assert s.bailian_api_key == "sk-keep-99998888"
    assert s.bailian_model == "qwen-plus"
    # 清除 key
    lc.save_config({"providers": {"bailian": {"remove_key": True}}}, s)
    assert s.bailian_api_key == ""


def test_apply_to_fresh_settings(cfg_env):
    s = cfg_env
    lc.save_config({"providers": {"bailian": {"model": "qwen-max",
                                             "api_key": "sk-apply-11112222"}}}, s)
    fresh = Settings(_env_file=None, bailian_api_key="env-key-0000", bailian_model="qwen-flash")
    lc.apply_to_settings(fresh)
    assert fresh.bailian_model == "qwen-max"
    assert fresh.bailian_api_key == "sk-apply-11112222"


def test_validation_rejects_bad_input(cfg_env):
    s = cfg_env
    with pytest.raises(ValueError):
        lc.save_config({"llm_backend": "bad"}, s)
    with pytest.raises(ValueError):
        lc.save_config({"api_chain": "bailian,unknown"}, s)
    with pytest.raises(ValueError):
        lc.save_config({"providers": {"bailian": {"base_url": "ftp://x"}}}, s)
    with pytest.raises(ValueError):
        lc.save_config({"api_chain": "custom,local", "providers": {"custom": {}}}, s)
    assert not lc.CONFIG_PATH.exists()


def test_reset_falls_back(cfg_env):
    s = cfg_env
    lc.save_config({"providers": {"bailian": {"model": "qwen-max",
                                             "api_key": "sk-reset-33334444"}}}, s)
    assert s.bailian_api_key == "sk-reset-33334444"
    lc.reset_config(s)
    assert not lc.CONFIG_PATH.exists()
    assert lc.public_config(s)["override_saved"] is False
    # 就地回退到 .env 口径：不再残留运行时覆盖值（模型/Key 恢复为 .env 或空）
    assert s.bailian_model != "qwen-max"
    assert s.bailian_api_key != "sk-reset-33334444"
