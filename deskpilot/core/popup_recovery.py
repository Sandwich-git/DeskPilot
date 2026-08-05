"""PopupRecoveryPlanner：弹窗恢复规划器（docs/10 §2.4）。

错误类型 → 修正策略（规则驱动）：
- 文件名非法（正文含"不能包含/无效/illegal"）→ 消毒文件名 → 重建计划
- 文件已存在/覆盖确认 → 肯定按钮应答或换名
- 其他错误 → 上报（escalate）

恢复预算：单任务最多 max_recoveries 次，防无限循环；相同错误指纹去重。
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from deskpilot.core.popup_detector import AFFIRM_BUTTONS, NEGATE_BUTTONS
from deskpilot.core.popup_models import DialogResult, PopupType
from deskpilot.models import Action, ActionType

logger = logging.getLogger(__name__)

# 文件名非法特征（错误正文关键词）
INVALID_FILENAME_KEYWORDS = ("不能包含", "无效的文件名", "非法", "无效的字符",
                             "invalid file name", "cannot contain", "illegal")
# 文件已存在/覆盖特征
FILE_EXISTS_KEYWORDS = ("已存在", "已经存在", "替换", "覆盖",
                        "already exists", "replace", "overwrite")


class RecoveryPlan(BaseModel):
    """恢复计划"""
    model_config = ConfigDict(extra="ignore")

    strategy: str                                        # sanitize_filename/confirm/escalate
    corrected_actions: list[dict] = Field(default_factory=list)  # 修正后的动作序列
    popup_response_button: Optional[str] = None          # 需点击的弹窗按钮名
    description: str = ""


class PopupRecoveryPlanner:
    """弹窗恢复规划器（签名依据 docs/10 §2.4）"""

    INVALID_FILENAME_CHARS = '\\/:*?"<>|'

    def __init__(self, max_recoveries: int = 2):
        self.max_recoveries = max_recoveries
        self._seen_error_fingerprints: set[str] = set()

    def plan_recovery(self, popup: DialogResult,
                      actions: list[Action]) -> Optional[RecoveryPlan]:
        """按弹窗类型与正文特征选择恢复策略"""
        if popup.popup_type != PopupType.ERROR:
            # 确认框：选择肯定按钮（由 operator 结合 SafetyGuard 决策）
            if popup.popup_type == PopupType.CONFIRMATION:
                return self._plan_confirmation(popup)
            return None

        body = popup.body or popup.title
        # 相同错误指纹去重（防恢复死循环）
        fingerprint = self._error_fingerprint(body)
        if fingerprint in self._seen_error_fingerprints:
            logger.warning("相同错误重复出现，停止恢复循环: %s", fingerprint)
            return RecoveryPlan(strategy="escalate", description="重复错误，升级人工")
        self._seen_error_fingerprints.add(fingerprint)

        # 文件名非法 → 消毒 + 重建计划
        if any(kw in body for kw in INVALID_FILENAME_KEYWORDS):
            return self._plan_sanitize_filename(actions)

        # 文件已存在 → 确认覆盖
        if any(kw in body for kw in FILE_EXISTS_KEYWORDS):
            return self._plan_confirmation(popup)

        return RecoveryPlan(strategy="escalate",
                            description=f"未识别错误，升级人工: {body[:60]}")

    def reset(self) -> None:
        """重置错误指纹（新任务开始时调用）"""
        self._seen_error_fingerprints.clear()

    # ── 策略实现 ─────────────────────────────────────────────────────

    def _plan_sanitize_filename(self, actions: list[Action]) -> Optional[RecoveryPlan]:
        """文件名非法：消毒 TYPE_TEXT 文本，前置 Ctrl+A 全选覆盖输入"""
        corrected: list[Action] = []
        sanitized_any = False
        text_step_seen = False
        for action in actions:
            if action.type == ActionType.TYPE_TEXT:
                text = str(action.params.get("text", ""))
                clean = self.sanitize_filename(text)
                if clean != text:
                    sanitized_any = True
                if not text_step_seen:
                    # 前置全选（覆盖非法旧文件名）
                    corrected.append(Action(
                        type=ActionType.PRESS_SHORTCUT, shortcut="Ctrl+A",
                        target="文件名框", task_summary=action.task_summary,
                        params=dict(action.params, focus_window="foreground"),
                    ))
                    text_step_seen = True
                corrected.append(Action(
                    type=ActionType.TYPE_TEXT, target=action.target,
                    params=dict(action.params, text=clean),
                    task_summary=action.task_summary,
                ))
            else:
                corrected.append(action)
        if not sanitized_any:
            return RecoveryPlan(strategy="escalate",
                                description="错误疑似文件名非法，但未找到可消毒的文本步骤")
        return RecoveryPlan(
            strategy="sanitize_filename",
            corrected_actions=[a.model_dump(mode="json") for a in corrected],
            description="消毒文件名非法字符并重建执行计划",
        )

    def _plan_confirmation(self, popup: DialogResult) -> RecoveryPlan:
        """确认框：优先肯定按钮；破坏性确认（含否定语义）升级人工"""
        affirm = self.pick_affirm_button(popup)
        # 破坏性操作检测：正文含删除/清空等不可逆语义 → 升级人工
        destructive = any(kw in (popup.body or "") for kw in ("删除", "清空", "永久"))
        if destructive:
            return RecoveryPlan(strategy="escalate",
                                description="破坏性确认框，升级人工审批")
        if affirm:
            return RecoveryPlan(strategy="confirm",
                                popup_response_button=affirm,
                                description=f"自动应答确认框: {affirm}")
        return RecoveryPlan(strategy="escalate", description="无可应答按钮，升级人工")

    # ── 工具 ─────────────────────────────────────────────────────────

    def sanitize_filename(self, filename: str) -> str:
        """文件名消毒：剔除非法字符 \\ / : * ? \" < > |"""
        cleaned = "".join(c for c in filename if c not in self.INVALID_FILENAME_CHARS)
        return cleaned.strip() or "unnamed"

    def pick_affirm_button(self, popup: DialogResult) -> Optional[str]:
        """选择肯定按钮（确定/是/替换/保存）；无则返回 None"""
        for btn in popup.buttons:
            if btn.name.lower() in AFFIRM_BUTTONS:
                return btn.name
        # 宽松匹配：按钮名包含肯定词
        for btn in popup.buttons:
            low = btn.name.lower()
            if any(a in low for a in AFFIRM_BUTTONS):
                if not any(n in low for n in NEGATE_BUTTONS):
                    return btn.name
        return None

    @staticmethod
    def _error_fingerprint(body: str) -> str:
        """错误指纹：正文前 40 字符归一化"""
        return re.sub(r"\s+", "", (body or "")[:40]).lower()
