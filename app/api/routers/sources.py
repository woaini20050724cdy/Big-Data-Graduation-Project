# -*- coding: utf-8 -*-
"""来源路由：本地附件预览/下载（白名单 + 禁止路径穿越）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse

from app.core.security import resolve_source_path, verify_token

router = APIRouter(prefix="/api/sources", tags=["sources"],
                   dependencies=[Depends(verify_token)])


@router.get("/open")
async def open_source(id: str = Query(..., description="来源的 local_path")):
    path = resolve_source_path(id)
    return FileResponse(str(path), filename=path.name)
