# -*- coding: utf-8 -*-
"""会话相关的请求/响应模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class ConversationCreate(BaseModel):
    title: str = Field(default="新对话", max_length=80)


class ConversationPatch(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class BatchDeleteIn(BaseModel):
    """批量删除会话：至少 1 个、至多 500 个 id（去重由存储层处理）。"""
    ids: list[str] = Field(min_length=1, max_length=500)


class ConversationOut(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str
    turn_count: int
    status: str = "active"


class TurnOut(BaseModel):
    id: str
    conversation_id: str
    seq: int
    question: str
    answer: str = ""
    sources: list[dict] = []
    insufficient: bool = False
    faithful: bool = True
    extractive: bool = False
    top_score: float | None = None
    elapsed_ms: int | None = None
    retrieval_ms: int | None = None
    first_token_ms: int | None = None
    decode_ms: int | None = None
    backend: str | None = None
    status: str = "done"
    error: str | None = None
    created_at: str
