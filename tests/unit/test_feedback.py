"""单测：profile/feedback.py 反馈跟踪（docs/18 §5.1 M3）。

覆盖：record_success / record_failure / get_stats / list_tracked /
失败原因分类 / 未知原因归入 other / JSONL 持久化 / 空数据查询。
"""
from __future__ import annotations

import json

import pytest

from deskpilot.profile.feedback import (
    FAILURE_REASONS,
    ProfileFeedbackTracker,
    _safe_process_name,
)


@pytest.fixture
def tracker(tmp_path):
    return ProfileFeedbackTracker(feedback_dir=str(tmp_path / "feedback"))


# ── 基本记录与统计 ──────────────────────────────────────────────────


async def test_record_success(tracker):
    """记录成功复用并查询统计"""
    tracker.record_success("notepad.exe", revision=1)
    tracker.record_success("notepad.exe", revision=1)
    stats = tracker.get_stats("notepad.exe")
    assert stats["success"] == 2
    assert stats["failure"] == 0
    assert stats["total"] == 2
    assert stats["success_rate"] == 1.0
    assert stats["last_failure_reason"] is None


async def test_record_failure(tracker):
    """记录失败复用并含原因分类"""
    tracker.record_failure("photoshop.exe", revision=2, reason="element_miss")
    tracker.record_failure("photoshop.exe", revision=2, reason="action_failed")
    stats = tracker.get_stats("photoshop.exe")
    assert stats["success"] == 0
    assert stats["failure"] == 2
    assert stats["total"] == 2
    assert stats["success_rate"] == 0.0
    assert stats["last_failure_reason"] == "action_failed"
    assert stats["failure_reasons"] == {"element_miss": 1, "action_failed": 1}


async def test_mixed_success_and_failure(tracker):
    """混合成功与失败记录"""
    tracker.record_success("notepad.exe", 1)
    tracker.record_failure("notepad.exe", 1, reason="timeout")
    tracker.record_success("notepad.exe", 1)
    stats = tracker.get_stats("notepad.exe")
    assert stats["success"] == 2
    assert stats["failure"] == 1
    assert stats["total"] == 3
    assert abs(stats["success_rate"] - 2 / 3) < 0.01


async def test_get_stats_empty(tracker):
    """无记录时返回空统计"""
    stats = tracker.get_stats("nonexistent.exe")
    assert stats["success"] == 0
    assert stats["failure"] == 0
    assert stats["total"] == 0
    assert stats["success_rate"] == 0.0
    assert stats["last_failure_reason"] is None
    assert stats["failure_reasons"] == {}


async def test_list_tracked(tracker):
    """列出所有已跟踪的进程名"""
    tracker.record_success("notepad.exe", 1)
    tracker.record_failure("photoshop.exe", 1, reason="element_miss")
    tracked = tracker.list_tracked()
    assert "notepad.exe" in tracked
    assert "photoshop.exe" in tracked


async def test_list_tracked_empty(tracker):
    """无记录时返回空列表"""
    assert tracker.list_tracked() == []


# ── 失败原因分类 ────────────────────────────────────────────────────


async def test_unknown_reason_mapped_to_other(tracker):
    """未知失败原因归入 other"""
    tracker.record_failure("test.exe", 1, reason="unknown_reason_xyz")
    stats = tracker.get_stats("test.exe")
    assert "other" in stats["failure_reasons"]
    assert stats["last_failure_reason"] == "other"


async def test_all_valid_reasons(tracker):
    """所有合法原因类型均可正常记录"""
    for i, reason in enumerate(FAILURE_REASONS):
        tracker.record_failure("test.exe", 1, reason=reason)
    stats = tracker.get_stats("test.exe")
    assert stats["failure"] == len(FAILURE_REASONS)
    for reason in FAILURE_REASONS:
        assert reason in stats["failure_reasons"]


# ── JSONL 持久化 ────────────────────────────────────────────────────


async def test_jsonl_persistence(tracker):
    """事件以 JSONL 格式持久化存储"""
    tracker.record_success("notepad.exe", 1)
    tracker.record_failure("notepad.exe", 1, reason="timeout")
    # 直接读取 JSONL 文件验证格式
    path = tracker.feedback_dir / "notepad.exe.jsonl"
    assert path.exists()
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    event0 = json.loads(lines[0])
    assert event0["outcome"] == "success"
    assert event0["process_name"] == "notepad.exe"
    assert event0["revision"] == 1
    assert "ts" in event0
    event1 = json.loads(lines[1])
    assert event1["outcome"] == "failure"
    assert event1["reason"] == "timeout"


async def test_append_does_not_overwrite(tracker):
    """追加写入不覆盖历史事件"""
    tracker.record_success("app.exe", 1)
    tracker.record_success("app.exe", 2)
    tracker.record_success("app.exe", 3)
    stats = tracker.get_stats("app.exe")
    assert stats["success"] == 3


# ── 工具函数 ────────────────────────────────────────────────────────


def test_safe_process_name():
    """进程名安全化"""
    assert _safe_process_name("notepad.exe") == "notepad.exe"
    assert _safe_process_name("My App.exe") == "my_app.exe"
    assert _safe_process_name("") == "unknown"
    assert _safe_process_name("  TEST.EXE  ") == "test.exe"
