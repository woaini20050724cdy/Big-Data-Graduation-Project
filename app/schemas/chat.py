# -*- coding: utf-8 -*-
"""问答相关的请求/响应模型（SSE 事件字段见 §7.1 契约）。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    conversation_id: str | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)
    stream: bool = True


class SourceOut(BaseModel):
    id: int
    title: str = ""
    url: str = ""
    local_path: str = ""
    is_file: bool = False
    score: float = 0.0
    category: str = ""


class LatencyOut(BaseModel):
    retrieval_ms: float = 0.0
    first_token_ms: float = 0.0
    decode_ms: float = 0.0
    total_ms: float = 0.0


class ChatResponse(BaseModel):
    turn_id: str
    conversation_id: str
    answer: str
    sources: list[SourceOut] = []
    insufficient: bool = False
    faithful: bool = True
    extractive: bool = False
    cached: bool = False
    intent: str = "unknown"
    backend: str = ""
    latency: LatencyOut = LatencyOut()


class StageEvent(BaseModel):
    event: Literal["stage"] = "stage"
    stage: Literal["retrieval", "generation"]


class DeltaEvent(BaseModel):
    event: Literal["delta"] = "delta"
    text: str


class SourcesEvent(BaseModel):
    event: Literal["sources"] = "sources"
    sources: list[SourceOut] = []


class ErrorEvent(BaseModel):
    event: Literal["error"] = "error"
    code: str
    message: str


class DoneEvent(BaseModel):
    event: Literal["done"] = "done"
    turn_id: str = ""
    conversation_id: str = ""
    insufficient: bool = False
    faithful: bool = True
    extractive: bool = False
    cached: bool = False
    intent: str = "unknown"
    backend: str = ""
    latency: LatencyOut = LatencyOut()
