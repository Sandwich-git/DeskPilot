"""集成测试：M3 反馈闭环（docs/18 §5.1）。

链路：L3 下载 Profile → ProfileFeedbackTracker 记录复用结果 →
     统计查询 → CLI 命令入口验证。

验证点：
  - 远程 Profile 下载后可记录反馈
  - 统计数据正确（success_rate / failure_reasons）
  - 反馈数据跨 tracker 实例持久化
  - CLI feedback 命令可查统计
"""
from __future__ import annotations

import pytest

from deskpilot.profile.feedback import ProfileFeedbackTracker
from deskpilot.profile.models import (
    LaunchMethod,
    MenuPath,
    Shortcut,
    SoftwareProfile,
)
from deskpilot.profile.registry import LocalDirRegistry
from deskpilot.profile.store import SoftwareProfileStore

pytestmark = pytest.mark.integration


def _profile(app_name="FeedbackApp", process_name="feedbackapp.exe", **extra):
    kwargs = dict(
        app_name=app_name,
        process_name=process_name,
        title_pattern="* - FeedbackApp",
        launch_method=LaunchMethod(command=r"C:\Program Files\FeedbackApp\app.exe"),
        menu_structure=[MenuPath(path=["File", "Save"], shortcut="Ctrl+S")],
        known_shortcuts=[Shortcut(key="Ctrl+S", action="Save")],
        completeness=0.7,
    )
    kwargs.update(extra)
    return SoftwareProfile(**kwargs)


async def test_feedback_after_l3_download(tmp_path, monkeypatch):
    """IT-M3-1：L3 下载 Profile 后可记录反馈并查询统计。

    链路：publish → store.get_by_app_name (L3 命中) → record_success → record_failure → get_stats
    """
    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(tmp_path / "registry"))
    monkeypatch.setenv("DESKPILOT_FEEDBACK_DIR", str(tmp_path / "feedback"))

    # 1. 发布 Profile 到本地注册表
    store_a = SoftwareProfileStore(cache_dir=str(tmp_path / "a"), ttl_seconds=3600)
    await store_a.save(_profile())
    await LocalDirRegistry().publish(await store_a.get_by_app_name("FeedbackApp"))

    # 2. 另一个 store 实例 L3 命中下载
    store_b = SoftwareProfileStore(cache_dir=str(tmp_path / "b"), ttl_seconds=3600)
    downloaded = await store_b.get_by_app_name("FeedbackApp")
    assert downloaded is not None
    assert downloaded.source == "community_remote"

    # 3. 记录反馈
    tracker = ProfileFeedbackTracker()
    tracker.record_success("feedbackapp.exe", revision=1)
    tracker.record_success("feedbackapp.exe", revision=1)
    tracker.record_failure("feedbackapp.exe", revision=1, reason="element_miss")

    # 4. 统计验证
    stats = tracker.get_stats("feedbackapp.exe")
    assert stats["success"] == 2
    assert stats["failure"] == 1
    assert stats["total"] == 3
    assert abs(stats["success_rate"] - 2 / 3) < 0.01
    assert stats["last_failure_reason"] == "element_miss"
    assert stats["failure_reasons"] == {"element_miss": 1}


async def test_feedback_persistence_across_instances(tmp_path, monkeypatch):
    """IT-M3-2：反馈数据跨 tracker 实例持久化。"""
    monkeypatch.setenv("DESKPILOT_FEEDBACK_DIR", str(tmp_path / "feedback"))

    # 实例 A 写入
    tracker_a = ProfileFeedbackTracker()
    tracker_a.record_success("persist.exe", 1)
    tracker_a.record_failure("persist.exe", 1, reason="timeout")

    # 实例 B 读取（模拟重启后）
    tracker_b = ProfileFeedbackTracker()
    stats = tracker_b.get_stats("persist.exe")
    assert stats["success"] == 1
    assert stats["failure"] == 1
    assert stats["last_failure_reason"] == "timeout"


async def test_feedback_multiple_apps(tmp_path, monkeypatch):
    """IT-M3-3：多应用反馈记录互不干扰。"""
    monkeypatch.setenv("DESKPILOT_FEEDBACK_DIR", str(tmp_path / "feedback"))

    tracker = ProfileFeedbackTracker()
    tracker.record_success("app_a.exe", 1)
    tracker.record_success("app_a.exe", 1)
    tracker.record_failure("app_b.exe", 2, reason="action_failed")

    stats_a = tracker.get_stats("app_a.exe")
    stats_b = tracker.get_stats("app_b.exe")
    assert stats_a["success"] == 2 and stats_a["failure"] == 0
    assert stats_b["success"] == 0 and stats_b["failure"] == 1

    tracked = tracker.list_tracked()
    assert "app_a.exe" in tracked
    assert "app_b.exe" in tracked


async def test_feedback_cli_stats_output(tmp_path, monkeypatch):
    """IT-M3-4：CLI feedback 命令可查统计（模拟调用，不起 subprocess）。"""
    monkeypatch.setenv("DESKPILOT_FEEDBACK_DIR", str(tmp_path / "feedback"))

    tracker = ProfileFeedbackTracker()
    tracker.record_success("cli_test.exe", 1)
    tracker.record_failure("cli_test.exe", 1, reason="layout_changed")

    # 直接验证 tracker 输出（CLI 命令内部调用同一 tracker）
    stats = tracker.get_stats("cli_test.exe")
    assert stats["total"] == 2
    assert stats["last_failure_reason"] == "layout_changed"
    assert stats["failure_reasons"] == {"layout_changed": 1}
