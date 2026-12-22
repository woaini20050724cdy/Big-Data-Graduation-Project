# -*- coding: utf-8 -*-
"""运维类（反馈 / 评估 / 长任务）请求响应模型。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class FeedbackIn(BaseModel):
    turn_id: str = Field(min_length=1, max_length=80)
    rating: int = Field(ge=-1, le=1)
    comment: str = Field(default="", max_length=500)


class EvalStartIn(BaseModel):
    testset: str | None = None
    limit: int | None = Field(default=None, ge=1, le=200)
    max_tokens: int | None = Field(default=None, ge=32, le=1024)
    comparison: bool = False
    resume: bool = True


class EvalStartOut(BaseModel):
    run_id: str
    job_id: str


class JobStartIn(BaseModel):
    kind: Literal["crawl", "targeted", "admission", "index", "audit"]
    max_pages: int | None = Field(default=None, ge=1, le=200000)
