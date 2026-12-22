# -*- coding: utf-8 -*-
"""安全：单用户 ``X-API-Token`` 鉴权 + 本地附件路径白名单校验。"""
from __future__ import annotations

from pathlib import Path

from fastapi import Header, HTTPException

from app.core.settings import BASE_DIR, get_settings

# 允许通过 /api/sources/open 读取的附件类型
ALLOWED_SOURCE_EXTS = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
                       ".txt", ".csv", ".rtf", ".md", ".json", ".html", ".htm"}


async def verify_token(x_api_token: str | None = Header(default=None)) -> None:
    """固定串鉴权；未配置 ``NJUPT_API_TOKEN`` 时不做校验（本地开发）。"""
    expected = get_settings().api_token
    if expected and x_api_token != expected:
        raise HTTPException(status_code=401, detail="invalid api token")


def resolve_source_path(raw: str) -> Path:
    """把来源 id（本地路径）解析为 ``data/raw`` 下的真实文件路径。

    禁止路径穿越：解析后的绝对路径必须仍在 ``data/raw`` 之内，且扩展名在白名单内。
    """
    if not raw:
        raise HTTPException(status_code=400, detail="missing id")
    root = (BASE_DIR / "data" / "raw").resolve()
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = (BASE_DIR / candidate).resolve()
    else:
        candidate = candidate.resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=403, detail="path not allowed") from None
    if candidate.suffix.lower() not in ALLOWED_SOURCE_EXTS:
        raise HTTPException(status_code=403, detail="file type not allowed")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    return candidate
