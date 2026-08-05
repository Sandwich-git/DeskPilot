"""AuditLogger：JSONL 操作审计日志（docs/04 §2.4）。

从 Day 4 起强制接入：每步记录 action/risk_level/result/duration，作为 M1/M2 验收证据链。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from deskpilot.config import get_settings

logger = logging.getLogger(__name__)


class AuditLogger:
    """操作审计日志（签名依据 docs/04 §2.4）"""

    def __init__(self, audit_dir: Optional[str] = None):
        settings = get_settings()
        self.audit_dir = Path(audit_dir or settings.audit_dir).expanduser()
        self.enabled = settings.audit_enabled
        self._task_id: Optional[str] = None
        if self.enabled:
            self.audit_dir.mkdir(parents=True, exist_ok=True)

    def start_task(self, task_id: str) -> None:
        self._task_id = task_id

    async def log(self, action: dict[str, Any], result: Optional[dict[str, Any]] = None,
                  context: Optional[dict[str, Any]] = None, agent_id: str = "operator") -> None:
        """写入一条审计记录（JSONL，异步接口但同步落盘）。"""
        if not self.enabled:
            return
        context = context or {}
        entry = {
            "timestamp": datetime.now().isoformat(),
            "agent_id": agent_id,
            "task_id": self._task_id,
            "action": action,
            "result": result,
            "risk_level": context.get("risk_level"),
            "approved_by": context.get("approved_by", "system"),
        }
        try:
            path = self.audit_dir / f"audit_{self._task_id or 'default'}.jsonl"
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as e:  # 审计失败不阻塞主流程，仅告警
            logger.warning("审计写入失败: %s", e)

    async def log_risk_judgment(self, context: dict[str, Any], level: str, reason: str) -> None:
        """记录风险判定日志。"""
        await self.log({"type": "risk_judgment", "reason": reason},
                       context={**context, "risk_level": level})
