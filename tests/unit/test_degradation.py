"""单测：profile/degradation.py 三档降级（docs/02 C08；阈值边界 0.8/0.5）。

覆盖：覆盖度评分、三档阈值边界、空 Profile 处理、scanner 注入与缺失。
"""
from __future__ import annotations

from deskpilot.models import Action, ActionType, Observation
from deskpilot.profile.consumer import ProfileConsumer
from deskpilot.profile.degradation import DegradationStrategy, build_realtime_scanner
from deskpilot.profile.models import MenuPath, Shortcut, SoftwareProfile, UIAElement
from deskpilot.profile.planner import OperationPath


def _scan_path():
    return OperationPath(
        steps=[Action(type=ActionType.CLICK, target="x")],
        method="realtime_scan")


def _profile(completeness: float = 0.9):
    return SoftwareProfile(
        app_name="Notepad",
        process_name="notepad.exe",
        completeness=completeness,
        menu_structure=[MenuPath(path=["文件", "保存"], shortcut="Ctrl+S")],
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")],
        interactive_elements=[UIAElement(name="关于", control_type="MenuItem")],
    )


def _strategy(profile=None, scanner=None):
    return DegradationStrategy(ProfileConsumer(profile or _profile()), scanner=scanner)


# ── 覆盖度评分 ──────────────────────────────────────────────────────

def test_completeness_shortcut_hit():
    assert _strategy().check_profile_completeness("保存") == 1.0


def test_completeness_menu_hit():
    s = _strategy()
    s.consumer.profile.known_shortcuts = []  # 去掉快捷键，只剩菜单
    assert s.check_profile_completeness("保存") == 0.9


def test_completeness_element_hit():
    s = _strategy()
    s.consumer.profile.known_shortcuts = []
    s.consumer.profile.menu_structure = []
    assert s.check_profile_completeness("关于") == 0.8


def test_completeness_no_hit_fallback_global():
    s = _strategy(_profile(completeness=0.6))
    assert s.check_profile_completeness("完全无关xyz") == 0.3  # 0.5 × 0.6


def test_completeness_empty_intent():
    assert _strategy().check_profile_completeness("") == 0.0


# ── 三档阈值边界 ────────────────────────────────────────────────────

def test_tier_of_boundaries():
    s = _strategy()
    assert s.tier_of(0.8) == "direct"
    assert s.tier_of(1.0) == "direct"
    assert s.tier_of(0.79) == "supplement"
    assert s.tier_of(0.5) == "supplement"
    assert s.tier_of(0.49) == "realtime_scan"
    assert s.tier_of(0.0) == "realtime_scan"


# ── handle_incomplete_profile 三档行为 ─────────────────────────────

async def test_direct_tier_uses_planner():
    path = await _strategy().handle_incomplete_profile("保存", Observation())
    assert path.method == "shortcut"
    assert path.shortcut == "Ctrl+S"


async def test_supplement_tier_falls_back_to_scanner():
    # 构造 0.5-0.8 档：Profile 无「打印」入口，全局 completeness=1.0 → 0.5
    hits = []

    def scanner(intent, state):
        hits.append(intent)
        return _scan_path()

    s = _strategy(_profile(completeness=1.0), scanner=scanner)
    # 覆盖度 0.5 属 supplement 档：planner 空路径 → scanner 兜底
    path = await s.handle_incomplete_profile("打印", Observation())
    assert hits == ["打印"]
    assert path.method == "realtime_scan"


async def test_realtime_tier_skips_profile():
    # 空 Profile（completeness=0）→ 直接实时扫描，不走 planner
    calls = []

    def scanner(intent, state):
        calls.append(intent)
        return _scan_path()

    empty = SoftwareProfile(app_name="Unknown", completeness=0.0)
    path = await DegradationStrategy(ProfileConsumer(empty), scanner=scanner) \
        .handle_incomplete_profile("保存", Observation())
    assert calls == ["保存"]
    assert path.method == "realtime_scan"


async def test_empty_profile_no_scanner_returns_empty_path():
    empty = SoftwareProfile(app_name="Unknown", completeness=0.0)
    path = await DegradationStrategy(ProfileConsumer(empty)) \
        .handle_incomplete_profile("保存", Observation())
    assert path.steps == []
    assert path.method == ""


# ── build_realtime_scanner：Observation 内模糊匹配 ──────────────────

async def test_build_realtime_scanner_matches_observation_elements():
    scanner = build_realtime_scanner()
    obs = Observation(elements=[
        {"name": "打印", "control_type": "Button", "automation_id": "btn_print"},
    ])
    path = scanner("打印", obs)
    assert path is not None
    assert path.steps[0].target_element_name == "打印"
    assert path.steps[0].target_automation_id == "btn_print"


def test_build_realtime_scanner_no_match():
    scanner = build_realtime_scanner()
    assert scanner("不存在", Observation(elements=[{"name": "其他"}])) is None
