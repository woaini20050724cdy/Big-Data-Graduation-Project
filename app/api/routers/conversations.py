# -*- coding: utf-8 -*-
"""会话路由：增删改查、历史轮次、Markdown 导出。"""
from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.security import verify_token
from app.repositories import conversation as conv_store
from app.schemas.conversation import (BatchDeleteIn, ConversationCreate,
                                      ConversationOut, ConversationPatch, TurnOut)

router = APIRouter(prefix="/api/conversations", tags=["conversations"],
                   dependencies=[Depends(verify_token)])


def _to_conv(row: dict) -> ConversationOut:
    return ConversationOut(
        id=row["id"], title=row["title"], created_at=row["created_at"],
        updated_at=row["updated_at"], turn_count=row["turn_count"],
        status=row.get("status", "active"),
    )


def _to_turn(row: dict) -> TurnOut:
    return TurnOut(
        id=row["id"], conversation_id=row["conversation_id"], seq=row["seq"],
        question=row["question"], answer=row["answer"], sources=row.get("sources") or [],
        insufficient=bool(row["insufficient"]), faithful=bool(row["faithful"]),
        extractive=bool(row["extractive"]), top_score=row["top_score"],
        elapsed_ms=row["elapsed_ms"], retrieval_ms=row.get("retrieval_ms"),
        first_token_ms=row.get("first_token_ms"), decode_ms=row.get("decode_ms"),
        backend=row.get("backend"), status=row["status"], error=row["error"],
        created_at=row["created_at"],
    )


@router.get("", response_model=list[ConversationOut])
async def list_conversations(q: str = Query(default=""), limit: int = Query(default=50, ge=1, le=200)):
    rows = conv_store.search_conversations(q) if q else conv_store.list_conversations(limit)
    return [_to_conv(r) for r in rows]


@router.post("", response_model=ConversationOut)
async def create_conversation(body: ConversationCreate) -> ConversationOut:
    cid = conv_store.create_conversation(body.title)
    return _to_conv(conv_store.get_conversation(cid))


@router.post("/batch-delete")
async def batch_delete_conversations(body: BatchDeleteIn) -> dict:
    """批量删除会话（含其全部轮次与导出文件）。不存在的 id 静默跳过。"""
    ids = list(dict.fromkeys(body.ids))
    deleted = conv_store.delete_conversations(ids)
    return {"ok": True, "deleted": deleted, "requested": len(ids),
            "not_found": len(ids) - deleted}


@router.delete("")
async def clear_conversations(confirm: bool = Query(default=False)) -> dict:
    """清空全部会话历史（含归档）。必须显式 confirm=true，防误触。"""
    if not confirm:
        raise HTTPException(status_code=400,
                            detail="清空全部会话需显式确认：DELETE /api/conversations?confirm=true")
    deleted = conv_store.clear_conversations()
    return {"ok": True, "deleted": deleted}


@router.patch("/{cid}", response_model=ConversationOut)
async def rename_conversation(cid: str, body: ConversationPatch) -> ConversationOut:
    if conv_store.get_conversation(cid) is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    conv_store.rename_conversation(cid, body.title)
    return _to_conv(conv_store.get_conversation(cid))


@router.delete("/{cid}")
async def delete_conversation(cid: str) -> dict:
    if conv_store.get_conversation(cid) is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    conv_store.delete_conversation(cid)
    return {"ok": True}


@router.get("/{cid}/turns", response_model=list[TurnOut])
async def list_turns(cid: str) -> list[TurnOut]:
    if conv_store.get_conversation(cid) is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return [_to_turn(r) for r in conv_store.load_turns(cid)]


@router.post("/{cid}/export")
async def export_conversation(cid: str) -> dict:
    if conv_store.get_conversation(cid) is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    path = conv_store.export_markdown(cid)
    return {"path": os.path.abspath(path), "exists": os.path.isfile(path)}
