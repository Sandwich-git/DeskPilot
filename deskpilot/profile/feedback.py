"""ProfileFeedbackTracker：远程 Profile 复用反馈跟踪（docs/18 §5.1 M3）。

本地 JSONL 记录远程 Profile 的复用成功/失败事件，供 CLI 查询统计
和手动上报使用。Phase 1 轻量方案——纯本地统计，不上报社区。

数据格式（JSONL，每行一条事件）：
    {"ts": "2026-08-08T12:00:00", "process_name": "notepad.exe",
     "revision": 1, "outcome": "success"}
    {"ts": "2026-08-08T12:01:00", "process_name": "photoshop.exe",
     "revision": 2, "outcome": "failure", "reason": "element_miss"}
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from deskpilot.config import get_settings

logger = logging.getLogger(__name__)

# 失败原因分类（docs/18 §5.1）
FAILURE_REASONS = ("element_miss", "action_failed", "timeout", "layout_changed", "other")


class ProfileFeedbackTracker:
    """本地跟踪远程 Profile 的复用成功/失败（docs/18 §5.1 Phase 1 轻量方案）。

    数据存储在 ~/.deskpilot/feedback/<process_name>.jsonl，
    每个进程名一个文件，追加写入，不修改历史事件。
    """

    def __init__(self, feedback_dir: Optional[str] = None):
        settings = get_settings()
        self.feedback_dir = Path(feedback_dir or settings.feedback_dir).expanduser()

    def record_success(self, process_name: str, revision: int) -> None:
        """记录一次成功复用（docs/18 §5.1 record_success）"""
        self._append_event(process_name, revision, "success")

    def record_failure(self, process_name: str, revision: int,
                       reason: str = "other") -> None:
        """记录一次失败复用（docs/18 §5.1 record_failure）。

        reason 分类：element_miss / action_failed / timeout / layout_changed / other
        """
        if reason not in FAILURE_REASONS:
            logger.warning("未知失败原因 %r，归入 other", reason)
            reason = "other"
        self._append_event(process_name, revision, "failure", reason=reason)

    def get_stats(self, process_name: str) -> dict:
        """返回指定进程的反馈统计（docs/18 §5.1 get_stats）。

        返回格式：
            {"success": int, "failure": int, "total": int,
             "success_rate": float, "last_failure_reason": str | None,
             "failure_reasons": dict[str, int]}
        """
        events = self._load_events(process_name)
        success = sum(1 for e in events if e["outcome"] == "success")
        failure = sum(1 for e in events if e["outcome"] == "failure")
        total = success + failure

        # 失败原因分布
        failure_reasons: dict[str, int] = {}
        for e in events:
            if e["outcome"] == "failure" and "reason" in e:
                r = e["reason"]
                failure_reasons[r] = failure_reasons.get(r, 0) + 1

        # 最近一次失败原因
        last_failure_reason = None
        for e in reversed(events):
            if e["outcome"] == "failure":
                last_failure_reason = e.get("reason")
                break

        return {
            "success": success,
            "failure": failure,
            "total": total,
            "success_rate": success / total if total > 0 else 0.0,
            "last_failure_reason": last_failure_reason,
            "failure_reasons": failure_reasons,
        }

    def list_tracked(self) -> list[str]:
        """列出所有有反馈记录的进程名"""
        if not self.feedback_dir.exists():
            return []
        return sorted(
            p.stem for p in self.feedback_dir.glob("*.jsonl")
            if p.stat().st_size > 0
        )

    # ── 内部 ─────────────────────────────────────────────────────────

    def _append_event(self, process_name: str, revision: int,
                      outcome: str, *, reason: str = "") -> None:
        """追加一条事件到 JSONL 文件"""
        self.feedback_dir.mkdir(parents=True, exist_ok=True)
        safe_name = _safe_process_name(process_name)
        path = self.feedback_dir / f"{safe_name}.jsonl"
        event = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "process_name": process_name,
            "revision": revision,
            "outcome": outcome,
        }
        if reason:
            event["reason"] = reason
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError as e:
            logger.warning("反馈记录写入失败: %s", e)

    def _load_events(self, process_name: str) -> list[dict]:
        """加载指定进程的所有反馈事件"""
        safe_name = _safe_process_name(process_name)
        path = self.feedback_dir / f"{safe_name}.jsonl"
        if not path.exists():
            return []
        events = []
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    events.append(json.loads(line))
        except Exception as e:
            logger.warning("反馈数据解析失败（跳过损坏行）: %s", e)
        return events


def _safe_process_name(process_name: str) -> str:
    """进程名安全化（文件名友好）"""
    import re
    return re.sub(r"[^a-z0-9_.-]", "_", process_name.strip().lower()) or "unknown"
