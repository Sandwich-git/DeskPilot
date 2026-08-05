"""LangGraph StateGraph 构建（docs/03 §5.5）。

MVP 不启用（operator 用简单循环）；Day 8+ 迁移时装配。
依赖可选组 [orchestration]：langgraph>=1.0,<1.1。
"""
from __future__ import annotations


def build_operator_graph():
    """构建 OperatorAgent 状态图（perceive→plan→execute→verify→handle_error）。"""
    raise NotImplementedError("Day 8+ 增强（可选组 orchestration）")
