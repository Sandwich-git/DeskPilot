"""单测：safety/semantic_risk.py 语义风险三层过滤（docs/04 §2.2）。

覆盖（docs/07 §5.1，≥6 用例）：
1. 三层过滤顺序：静态快路径 > 关键词 > LLM（不越级调用）
2. 歧义判定条件：仅歧义动作进入 LLM 层
3. LLM 超时/不可用/非法输出 → 降级 MEDIUM
"""
from __future__ import annotations

import asyncio

from deskpilot.models import Action, ActionType, RiskLevel
from deskpilot.safety.semantic_risk import SemanticRiskAnalyzer


class _FakeAudit:
    def __init__(self):
        self.records = []

    async def log_risk_judgment(self, target, level, reason):
        self.records.append((target, level, reason))


class _FakeLLM:
    def __init__(self, answer="low", delay=0.0, raise_exc=None):
        self.answer = answer
        self.delay = delay
        self.raise_exc = raise_exc
        self.calls = 0

    async def complete(self, prompt):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raise_exc:
            raise self.raise_exc
        return self.answer


# ── 层 1：静态快路径（不消耗 LLM）─────────────────────────────────

async def test_static_high_returns_directly_without_llm():
    # 静态 click=LOW → 层 2 命中 task_summary 中「格式化」→ CRITICAL，不消耗 LLM
    llm = _FakeLLM()
    analyzer = SemanticRiskAnalyzer(llm_client=llm)
    action = Action(type=ActionType.CLICK, target="磁盘操作",
                    task_summary="格式化磁盘")
    level = await analyzer.analyze(action, _FakeAudit())
    assert level == RiskLevel.CRITICAL
    assert llm.calls == 0


async def test_low_risk_unambiguous_passes_without_llm():
    llm = _FakeLLM()
    analyzer = SemanticRiskAnalyzer(llm_client=llm)
    action = Action(type=ActionType.CLICK, target="保存按钮",
                    task_summary="保存文件")
    level = await analyzer.analyze(action, _FakeAudit())
    assert level == RiskLevel.LOW
    assert llm.calls == 0


# ── 层 2：关键词黑名单（不调用 LLM）───────────────────────────────

async def test_keyword_hit_returns_critical():
    llm = _FakeLLM()
    analyzer = SemanticRiskAnalyzer(llm_client=llm)
    action = Action(type=ActionType.CLICK, target_element_name="永久删除",
                    task_summary="清理")
    audit = _FakeAudit()
    level = await analyzer.analyze(action, audit)
    assert level == RiskLevel.CRITICAL
    assert llm.calls == 0
    assert audit.records and "关键词命中" in audit.records[0][2]


# ── 歧义判定条件：命中歧义词才进 LLM 层 ────────────────────────────

async def test_ambiguous_action_invokes_llm():
    llm = _FakeLLM(answer="high")
    analyzer = SemanticRiskAnalyzer(llm_client=llm)
    action = Action(type=ActionType.CLICK, target="应用到所有项目",
                    task_summary="批量修改设置")
    audit = _FakeAudit()
    level = await analyzer.analyze(action, audit)
    assert llm.calls == 1
    assert level == RiskLevel.HIGH


async def test_unambiguous_action_skips_llm():
    llm = _FakeLLM()
    analyzer = SemanticRiskAnalyzer(llm_client=llm)
    action = Action(type=ActionType.CLICK, target="确定", task_summary="点击确定")
    level = await analyzer.analyze(action, _FakeAudit())
    assert level == RiskLevel.LOW
    assert llm.calls == 0


# ── LLM 降级规则 ───────────────────────────────────────────────────

async def test_llm_timeout_degrades_to_medium():
    llm = _FakeLLM(delay=1.0)
    analyzer = SemanticRiskAnalyzer(llm_client=llm, llm_timeout=0.05)
    action = Action(type=ActionType.CLICK, target="应用到全部",
                    task_summary="批量操作")
    audit = _FakeAudit()
    level = await analyzer.analyze(action, audit)
    assert level == RiskLevel.MEDIUM
    assert any("降级" in r[2] for r in audit.records)


async def test_llm_exception_degrades_to_medium():
    llm = _FakeLLM(raise_exc=RuntimeError("connection refused"))
    analyzer = SemanticRiskAnalyzer(llm_client=llm)
    action = Action(type=ActionType.CLICK, target="立即执行所有",
                    task_summary="批量")
    level = await analyzer.analyze(action, _FakeAudit())
    assert level == RiskLevel.MEDIUM


async def test_llm_not_configured_degrades_to_medium():
    analyzer = SemanticRiskAnalyzer(llm_client=None)
    action = Action(type=ActionType.CLICK, target="确认所有更改",
                    task_summary="应用")
    level = await analyzer.analyze(action, _FakeAudit())
    assert level == RiskLevel.MEDIUM


async def test_llm_invalid_answer_parsed_as_medium():
    llm = _FakeLLM(answer="我不知道")
    analyzer = SemanticRiskAnalyzer(llm_client=llm)
    action = Action(type=ActionType.CLICK, target="应用到所有",
                    task_summary="批量")
    assert await analyzer.analyze(action, _FakeAudit()) == RiskLevel.MEDIUM


async def test_llm_answer_parsing():
    # LLM 输出带噪声仍可解析出等级
    llm = _FakeLLM(answer="critical!")
    analyzer = SemanticRiskAnalyzer(llm_client=llm)
    action = Action(type=ActionType.CLICK, target="应用到所有配置",
                    task_summary="批量更新")
    assert await analyzer.analyze(action, _FakeAudit()) == RiskLevel.CRITICAL
    assert llm.calls == 1
