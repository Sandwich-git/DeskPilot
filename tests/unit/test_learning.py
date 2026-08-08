"""单测：经验沉淀层（Experience Learning Layer，docs/12 §9.1 U1-U12）。

离线验证：不依赖真实应用/窗口。覆盖快捷键经验沉淀全生命周期
（记录→合并→落盘→重载复用→负反馈降级）与视觉标定锚点的
校验/入库/编排/失效守卫。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from deskpilot.models import ActionType
from deskpilot.profile.consumer import ProfileConsumer
from deskpilot.profile.learning import (
    FAIL_STREAK_DISABLE,
    VISION_INITIAL_CONFIDENCE,
    ExperienceLearner,
)
from deskpilot.profile.models import (
    SCHEMA_VERSION,
    MenuPath,
    Shortcut,
    SoftwareProfile,
)
from deskpilot.profile.planner import PathPlanner
from deskpilot.profile.store import SoftwareProfileStore


def _profile(app_name: str = "WeChat") -> SoftwareProfile:
    return SoftwareProfile(app_name=app_name, process_name=f"{app_name}.exe",
                           uia_coverage="low")


def _store(tmp_path) -> SoftwareProfileStore:
    return SoftwareProfileStore(cache_dir=str(tmp_path), ttl_seconds=3600)


# ── U1/U2/U3：T1 沉淀 → 落盘 → 重载复用 → 去重合并 ─────────────────

async def test_u1_t1_success_flush_and_reload(tmp_path):
    """T1 重试切换成功 → flush → known_shortcuts 含 learned 条目且可重载"""
    profile = _profile()
    learner = ExperienceLearner()
    learner.record_success("查找", "Ctrl+F", method="shortcut", risk_level="LOW")
    assert await learner.flush(profile, _store(tmp_path)) is True

    entry = next(s for s in profile.known_shortcuts if s.key == "Ctrl+F")
    assert entry.source == "learned" and entry.success_count == 1

    reloaded = await _store(tmp_path).get_by_app_name("WeChat")
    assert reloaded is not None
    assert any(s.key == "Ctrl+F" and s.source == "learned"
               for s in reloaded.known_shortcuts)


async def test_u2_plan_path_hits_learned_shortcut(tmp_path):
    """重载后 plan_path 命中 learned 条目（method=shortcut）"""
    profile = _profile()
    learner = ExperienceLearner()
    learner.record_success("发送消息", "Enter")
    await learner.flush(profile, _store(tmp_path))

    reloaded = await _store(tmp_path).get_by_app_name("WeChat")
    path = await PathPlanner(ProfileConsumer(reloaded)).plan_path("发送消息")
    assert path.method == "shortcut"
    assert path.shortcut == "Enter"


async def test_u3_dedup_merge_increments():
    """同 (intent, key) 二次成功 → success_count=2"""
    profile = _profile()
    learner = ExperienceLearner()
    learner.record_success("查找", "Ctrl+F")
    learner.record_success("查找", "Ctrl+F")
    assert learner.apply(profile) is True

    entries = [s for s in profile.known_shortcuts if s.key == "Ctrl+F"]
    assert len(entries) == 1
    assert entries[0].success_count == 2
    assert entries[0].last_used_at is not None


# ── U4：负反馈降级 ──────────────────────────────────────────────────

async def test_u4_consecutive_failures_disable_entry():
    """连续 2 次复用失败 → is_available=False，planner 跳过"""
    profile = _profile()
    profile.known_shortcuts.append(
        Shortcut(key="Ctrl+F", action="查找", source="learned", success_count=1))
    learner = ExperienceLearner()
    for _ in range(FAIL_STREAK_DISABLE):
        learner.record_failure("查找", "Ctrl+F")
    learner.apply(profile)

    entry = profile.known_shortcuts[0]
    assert entry.is_available is False and entry.fail_count == FAIL_STREAK_DISABLE
    path = await PathPlanner(ProfileConsumer(profile)).plan_path("查找")
    assert path.method != "shortcut"


def test_u4b_inspection_entry_not_degraded():
    """探查条目（source=inspection）不做负反馈降级（UIA 实测数据可靠）"""
    profile = _profile()
    profile.known_shortcuts.append(Shortcut(key="Ctrl+S", action="保存"))
    learner = ExperienceLearner()
    learner.record_failure("保存", "Ctrl+S")
    learner.record_failure("保存", "Ctrl+S")
    learner.apply(profile)
    assert profile.known_shortcuts[0].is_available is True


# ── U5：candidate 生命周期 ──────────────────────────────────────────

def test_u5_candidate_promoted_on_reuse_success():
    """candidate 复用验证通过 → 晋升 learned"""
    profile = _profile()
    learner = ExperienceLearner()
    learner.record_success("发送消息", "Enter", source="candidate")
    learner.apply(profile)
    assert profile.known_shortcuts[0].source == "candidate"

    learner.record_success("发送消息", "Enter")  # 复用验证通过
    learner.apply(profile)
    assert profile.known_shortcuts[0].source == "learned"


def test_u5b_candidate_removed_on_reuse_failure():
    """candidate 复用失败 → 直接移除（未验证知识不容错）"""
    profile = _profile()
    profile.known_shortcuts.append(
        Shortcut(key="Enter", action="发送消息", source="candidate"))
    learner = ExperienceLearner()
    learner.record_failure("发送消息", "Enter")
    learner.apply(profile)
    assert profile.known_shortcuts == []


# ── U6：C07 schema 兼容 ─────────────────────────────────────────────

def test_u6_v10_json_loads_with_defaults():
    """v1.0 旧 JSON 加载不报错，新字段取默认值"""
    legacy = {"schema_version": "1.0", "app_name": "Notepad",
              "known_shortcuts": [
                  {"key": "Ctrl+S", "action": "保存", "is_available": True}]}
    profile = SoftwareProfile.model_validate_json(json.dumps(legacy))
    assert profile.is_schema_compatible is True
    sc = profile.known_shortcuts[0]
    assert sc.source == "inspection" and sc.success_count == 0
    assert sc.fail_count == 0 and sc.last_used_at is None
    assert sc.experience_confidence == pytest.approx(0.5)
    assert profile.vision_calibrated is False and profile.vision_stale is False
    assert SCHEMA_VERSION == "1.3"


# ── U7：TTL 豁免 ────────────────────────────────────────────────────

async def test_u7_ttl_exemption_for_learned(tmp_path):
    """含 learned 条目的过期 Profile 仍可加载；纯探查过期 Profile 淘汰"""
    store = SoftwareProfileStore(cache_dir=str(tmp_path), ttl_seconds=60)

    learned = _profile("WeChat")
    learned.inspected_at = datetime.now() - timedelta(hours=1)
    learned.known_shortcuts.append(
        Shortcut(key="Enter", action="发送消息", source="learned", success_count=1))
    await store.save(learned)
    store.memory_cache.clear()
    assert await store.get_by_app_name("WeChat") is not None

    pure = _profile("Notepad")
    pure.inspected_at = datetime.now() - timedelta(hours=1)
    await store.save(pure)
    store.memory_cache.clear()
    assert await store.get_by_app_name("Notepad") is None


# ── U8：沉淀护栏 ────────────────────────────────────────────────────

def test_u8_common_shortcut_not_sedimented():
    """常识快捷键来源与空意图/按键不沉淀"""
    learner = ExperienceLearner()
    learner.record_success("查找", "Ctrl+F", method="common_shortcut")
    learner.record_success("", "Ctrl+F")
    learner.record_success("查找", "")
    assert learner.has_pending() is False


# ── U9/U10/U11：vision 标定编排与守卫 ───────────────────────────────

def _commit_vision(profile: SoftwareProfile,
                   elements=None, size=(1280, 760)) -> dict:
    learner = ExperienceLearner()
    result = learner.commit_vision_elements(
        elements if elements is not None else [
            {"name": "发送按钮", "bbox": [1120, 680, 88, 32]}],
        size, dpi=144)
    assert learner.apply(profile) is True
    return result


async def test_u10_vision_anchor_plan_click_xy():
    """commit 后 plan_path 对 vision 元素产出 CLICK_XY，xy 为 bbox 客户区中心"""
    profile = _profile()
    _commit_vision(profile)
    assert profile.vision_calibrated is True
    assert profile.calibration_info.window_size == (1280, 760)

    path = await PathPlanner(ProfileConsumer(profile)).plan_path("发送按钮")
    assert path.method == "vision_anchor"
    action = path.steps[0]
    assert action.type == ActionType.CLICK_XY
    assert tuple(action.params["xy"]) == (1120 + 44, 680 + 16)


async def test_u9_size_guard_branches():
    """尺寸守卫：一致直用 / stale 停用 / 未标定不出 vision 路径"""
    profile = _profile()
    _commit_vision(profile)
    planner = PathPlanner(ProfileConsumer(profile))
    assert (await planner.plan_path("发送按钮")).method == "vision_anchor"

    profile.vision_stale = True  # 缩放点击验证失败 → vision 档整体停用
    assert (await planner.plan_path("发送按钮")).steps == []

    uncalibrated = _profile()
    assert (await PathPlanner(ProfileConsumer(uncalibrated))
            .plan_path("发送按钮")).steps == []


async def test_u11_priority_shortcut_gt_vision_gt_menu():
    """快捷键 > vision 锚点 > 菜单路径"""
    profile = _profile()
    _commit_vision(profile, elements=[{"name": "保存", "bbox": [10, 40, 60, 24]}])
    profile.known_shortcuts.append(
        Shortcut(key="Ctrl+S", action="保存", source="learned", success_count=1))
    profile.menu_structure.append(
        MenuPath(path=["文件", "保存"], shortcut=None))
    planner = PathPlanner(ProfileConsumer(profile))

    path = await planner.plan_path("保存")
    assert path.method == "shortcut" and path.shortcut == "Ctrl+S"

    # 无快捷键时 vision（初始 0.8 ≥ 0.6 已验证档）先于菜单
    profile.known_shortcuts = []
    path = await planner.plan_path("保存")
    assert path.method == "vision_anchor"


async def test_u11b_unverified_vision_after_direct_click():
    """未达验证门槛（confidence<0.6）的标定元素降档：菜单命中时让位"""
    profile = _profile()
    _commit_vision(profile, elements=[{"name": "保存", "bbox": [10, 40, 60, 24]}])
    profile.interactive_elements[0].confidence = 0.3  # 模拟复用失败衰减
    profile.menu_structure.append(MenuPath(path=["文件", "保存"]))
    path = await PathPlanner(ProfileConsumer(profile)).plan_path("保存")
    assert path.method == "menu"


# ── U12：commit 校验 ────────────────────────────────────────────────

def test_u12_commit_validation():
    """bbox 越界/空名/超量条目被拒并列入 skipped"""
    learner = ExperienceLearner()
    result = learner.commit_vision_elements([
        {"name": "正常", "bbox": [0, 0, 10, 10]},
        {"name": "", "bbox": [0, 0, 10, 10]},
        {"name": "越界", "bbox": [900, 0, 500, 10]},
        {"name": "坏bbox", "bbox": [1, 2]},
    ], (1000, 800))
    assert result["stored"] == 1
    assert len(result["skipped"]) == 3

    over = learner.commit_vision_elements(
        [{"name": f"e{i}", "bbox": [0, 0, 5, 5]} for i in range(101)], (1000, 800))
    assert over["stored"] == 0 and over["skipped"][0]["reason"].startswith("元素数量超限")

    # 重复标定按名称覆盖旧 bbox 并重置置信度
    profile = _profile()
    _commit_vision(profile, elements=[{"name": "按钮", "bbox": [0, 0, 10, 10]}])
    profile.interactive_elements[0].confidence = 0.95
    _commit_vision(profile, elements=[{"name": "按钮", "bbox": [5, 5, 20, 20]}])
    vision_els = [e for e in profile.interactive_elements if e.source == "vision"]
    assert len(vision_els) == 1
    assert vision_els[0].bounding_rect == (5, 5, 20, 20)
    assert vision_els[0].confidence == VISION_INITIAL_CONFIDENCE
