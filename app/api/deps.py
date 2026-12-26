# -*- coding: utf-8 -*-
"""服务层单例与启动引导（延迟导入，避免启动即加载模型/索引）。"""
from __future__ import annotations

from functools import lru_cache

from app.core.settings import get_settings
from app.services.answer_cache import AnswerCache
from app.services.llm_service import LLMService
from app.services.rag_service import RAGService
from app.services.retrieval_service import RetrievalService

_bootstrapped = False
_settings = get_settings()
_answer_cache = AnswerCache(maxsize=_settings.answer_cache_maxsize,
                            ttl_s=_settings.answer_cache_ttl_s)


def bootstrap() -> None:
    """把 settings 回写到旧 config 模块（只做一次）。"""
    global _bootstrapped
    if not _bootstrapped:
        get_settings().apply_to_legacy_config()
        _bootstrapped = True


@lru_cache(maxsize=1)
def get_retrieval_service() -> RetrievalService:
    bootstrap()
    return RetrievalService(get_settings())


@lru_cache(maxsize=1)
def get_llm_service() -> LLMService:
    bootstrap()
    return LLMService(get_settings())


def reload_llm_service() -> LLMService:
    """模型/API 配置保存后热替换生成后端：重建 LLMService、替换 RAG 引用并清空答案缓存。"""
    get_llm_service.cache_clear()
    svc = get_llm_service()
    try:
        get_rag_service().backend = svc
    except Exception:  # noqa: BLE001
        pass
    get_answer_cache().clear()
    return svc


@lru_cache(maxsize=1)
def get_answer_cache() -> AnswerCache:
    return _answer_cache


@lru_cache(maxsize=1)
def get_rag_service() -> RAGService:
    bootstrap()
    return RAGService(get_retrieval_service(), get_llm_service(),
                      get_answer_cache(), get_settings())
