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


class KeywordCrawlParams(BaseModel):
    """定向补采（离线关键词/主题包）参数。"""
    keywords: list[str] = Field(default_factory=list, max_length=20)
    profile_ids: list[str] = Field(default_factory=list, max_length=20)
    hosts: list[str] = Field(default_factory=list, max_length=20)
    max_pages: int | None = Field(default=None, ge=1, le=500)
    max_depth: int | None = Field(default=None, ge=0, le=3)
    download_files: bool = True
    discover_only: bool = False
    auto_index: bool = True
    audit: bool = True
    run_id: str | None = Field(default=None, max_length=64)


class CrawlDiscoverIn(BaseModel):
    """定向补采候选预览（只读本地链接图，不联网）。"""
    keywords: list[str] = Field(default_factory=list, max_length=20)
    profile_ids: list[str] = Field(default_factory=list, max_length=20)
    hosts: list[str] = Field(default_factory=list, max_length=20)
    limit: int = Field(default=20, ge=1, le=100)


class JobStartIn(BaseModel):
    # 后台任务类型：全站采集 / 定向补采（离线关键词）/ 重建索引
    kind: Literal["crawl", "keyword_crawl", "index"]
    max_pages: int | None = Field(default=None, ge=1, le=200000)
    params: KeywordCrawlParams | None = None
