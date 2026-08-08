"""单测：微信类（聊天/自绘界面）软件的操作能力链验证（离线，不需要真实微信）。

验证目标：对 UIA 树稀疏的聊天类软件，当前项目的通道阶梯是否具备
「搜索联系人 → 输入内容 → 发送」链路所需的全部机制：
1. 应用族识别（WeChat.exe → chat，G12/P0-2）
2. 手工 Profile 驱动路径推理（Ctrl+F 搜索 / Enter 发送，P0-4 同机制）
3. 探查空转场景的语义键鼠兜底链（uia_coverage=low → degradation，阶段 C）
4. 剪贴板通道动作构造与安全分级（P0-3/C13）
5. RuleDecider「输入」意图解析（TYPE_TEXT 焦点直输兜底，微信输入框适用）
6. 完整五步计划的护栏放行（含「发送」关键词提级 HIGH 的预期行为）

诚实边界：本测试证明「机制就绪」，不证明真实微信端到端成功
（那需要 tests/integration/test_wechat_like.py 在有微信的环境中运行）。
"""
from __future__ import annotations

import pytest

from deskpilot.agents.operator import RuleDecider
from deskpilot.models import Action, ActionType, Observation, RiskLevel, Task
from deskpilot.profile import app_families as af
from deskpilot.profile.consumer import ProfileConsumer
from deskpilot.profile.degradation import DegradationStrategy
from deskpilot.profile.models import Shortcut, SoftwareProfile
from deskpilot.profile.planner import PathPlanner
from deskpilot.safety import rules
from deskpilot.safety.guard import SafetyGuard

# ── 手工微信 Profile（探查拿不到信息时的人工知识注入形态）───────────

def _wechat_profile() -> SoftwareProfile:
    """模拟 inspect 微信后的骨架 Profile + 人工补充的已知操作知识"""
    return SoftwareProfile(
        app_name="WeChat",
        process_name="WeChat.exe",
        app_family=af.CHAT,
        completeness=0.1,          # 探查空转：菜单/元素几乎为零（C02 场景）
        uia_coverage="low",
        menu_structure=[],
        interactive_elements=[],
        known_shortcuts=[
            Shortcut(key="Ctrl+F", action="查找"),
            Shortcut(key="Enter", action="发送消息"),
        ],
    )


# ── 1. 应用族识别 ───────────────────────────────────────────────────

def test_wechat_process_detected_as_chat_family():
    assert af.detect_family("WeChat.exe") == af.CHAT
    assert af.detect_family("Weixin.exe") == af.CHAT
    assert af.detect_family("wxwork.exe") == af.CHAT  # 企业微信同族


# ── 2. 手工 Profile 驱动路径推理 ────────────────────────────────────

async def test_planner_search_contact_via_profile_shortcut():
    planner = PathPlanner(ProfileConsumer(_wechat_profile()))
    path = await planner.plan_path("查找")
    assert path.method == "shortcut"
    assert path.shortcut == "Ctrl+F"


async def test_planner_send_message_via_profile_shortcut():
    planner = PathPlanner(ProfileConsumer(_wechat_profile()))
    path = await planner.plan_path("发送消息")
    assert path.method == "shortcut"
    assert path.shortcut == "Enter"


# ── 3. 探查空转场景的语义兜底链（阶段 C）───────────────────────────

async def test_degradation_semantic_chain_when_uia_empty():
    """无 Profile 快捷键命中 + 无 scanner → 常识兜底（chat 族 Ctrl+F 查找）"""
    empty = SoftwareProfile(app_name="WeChat", process_name="WeChat.exe",
                            app_family=af.CHAT, completeness=0.0)
    strategy = DegradationStrategy(ProfileConsumer(empty), scanner=None)
    path = await strategy.handle_incomplete_profile("查找", Observation())
    assert path.method == "common_shortcut"
    assert path.shortcut == "Ctrl+F"


async def test_degradation_prefers_manual_profile_over_common():
    """人工 Profile 快捷键优先于常识库（置信度口径）"""
    strategy = DegradationStrategy(ProfileConsumer(_wechat_profile()), scanner=None)
    path = await strategy.handle_incomplete_profile("发送消息", Observation())
    assert path.method == "shortcut"
    assert path.shortcut == "Enter"


# ── 4. 剪贴板通道：动作构造 + 安全分级（P0-3）──────────────────────

def test_clipboard_action_constructible_and_risk_medium():
    action = Action(type=ActionType.CLIPBOARD_WRITE, target="输入框",
                    params={"text": "你好", "paste": True},
                    task_summary="给张三发送你好")
    assert action.params["paste"] is True
    assert rules.classify_static_risk(action.type.value) == RiskLevel.MEDIUM


def test_send_keyword_escalates_to_high():
    """预期行为：「发送」命中 network 关键词 → HIGH（审计记录，confirm 模式需审批）"""
    hit = rules.match_sensitive("给张三发送你好")
    assert hit is not None and hit[1] == "network"
    assert rules.risk_from_keyword_category(hit[1]) == RiskLevel.HIGH


def test_send_message_phrasing_is_keyword_blind_spot():
    """已知盲区（诚实记录）：「发消息」不含关键词「发送」，静态层维持 LOW。

    含义：微信类场景的发送提级依赖任务措辞命中关键词或语义风险层
    （semantic_risk，可选装配）；若需堵上该盲区，应在 SENSITIVE_PATTERNS
    补充「发消息」等变体（需安全模块负责人评审，不在本测试范围）。
    """
    assert rules.match_sensitive("给张三发消息") is None


# ── 5. RuleDecider「输入」意图 → TYPE_TEXT（焦点直输兜底适用微信）──

def test_rule_decider_input_plan_for_wechat_task():
    task = Task(id="t1", description="在微信中输入 Hello")
    decision = RuleDecider().decide(task)
    assert isinstance(decision, Action)
    assert decision.type == ActionType.TYPE_TEXT
    assert decision.params["text"] == "Hello"


# ── 6. 完整五步计划护栏放行（auto 模式）────────────────────────────

@pytest.fixture
def guard(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKPILOT_AUDIT_DIR", str(tmp_path / "audit"))
    from deskpilot.config import get_settings

    get_settings.cache_clear()
    return SafetyGuard()


def _wechat_plan() -> list[Action]:
    """搜索 → 输联系人名 → 选中 → 粘贴消息 → 发送"""
    return [
        Action(type=ActionType.PRESS_SHORTCUT, shortcut="Ctrl+F",
               target="查找", task_summary="给张三发送你好"),
        Action(type=ActionType.TYPE_TEXT, target="搜索框",
               params={"text": "张三", "method": "keyboard",
                       "focus_window": "foreground"},
               task_summary="给张三发送你好"),
        Action(type=ActionType.PRESS_SHORTCUT, shortcut="Enter",
               target="选中联系人", task_summary="给张三发送你好"),
        Action(type=ActionType.CLIPBOARD_WRITE, target="输入框",
               params={"text": "你好", "paste": True},
               task_summary="给张三发送你好"),
        Action(type=ActionType.PRESS_SHORTCUT, shortcut="Enter",
               target="发送消息", task_summary="给张三发送你好"),
    ]


async def test_full_wechat_plan_passes_guard_in_auto_mode(guard):
    """auto 模式（未装配审批）：全部五步放行；含「发送」措辞的步骤提级 HIGH 后记录放行"""
    results = []
    for action in _wechat_plan():
        results.append((action, await guard.approve(action)))
    assert all(ok for _, ok in results)
    # task_summary 含「发送」→ 关键词命中提级 HIGH（护栏识别到位）
    assert results[-1][0].risk_level == RiskLevel.HIGH
    # 剪贴板步为 MEDIUM（静态分级；关键词提级 HIGH 会覆盖，见 guard 两级判定）
    assert results[3][0].risk_level in (RiskLevel.MEDIUM, RiskLevel.HIGH)
