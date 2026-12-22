# -*- coding: utf-8 -*-
"""回答反馈：赞/踩 + 备注，落到 ``feedback`` 表（供后续抽样复核）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.core.security import verify_token
from app.repositories import ops
from app.schemas.ops import FeedbackIn

router = APIRouter(prefix="/api/feedback", tags=["feedback"],
                   dependencies=[Depends(verify_token)])


@router.post("")
async def submit(body: FeedbackIn) -> dict:
    return ops.add_feedback(body.turn_id, body.rating, body.comment)


@router.get("")
async def list_feedback(limit: int = Query(default=50, ge=1, le=500)) -> list[dict]:
    return ops.list_feedback(limit)
