# -*- coding: utf-8 -*-
"""兼容层：会话存储实现已迁移到 ``app/repositories/conversation.py``。

旧桌面端（``gui/app.py``）与脚本仍可按原方式 ``from src import conversation`` 使用，
行为与表结构保持一致（新增了耗时字段，向后兼容）。
"""
from app.repositories import conversation as _impl
from app.repositories.conversation import *  # noqa: F401,F403


def __getattr__(name):
    return getattr(_impl, name)
