"""单测：PopupRecoveryPlanner 恢复规划（docs/10 §2.4）。

覆盖：文件名消毒、非法文件名计划重建、确认框应答、破坏性升级、指纹去重防死循环。
"""
from __future__ import annotations

from deskpilot.core.popup_models import ButtonInfo, DialogResult, PopupType
from deskpilot.core.popup_recovery import PopupRecoveryPlanner
from deskpilot.models import Action, ActionType


def _error_dialog(body: str) -> DialogResult:
    return DialogResult(popup_type=PopupType.ERROR, title="另存为", body=body,
                        buttons=[ButtonInfo(name="确定")])


def _save_as_actions(filename: str) -> list[Action]:
    return [
        Action(type=ActionType.PRESS_SHORTCUT, shortcut="Ctrl+Shift+S", target="另存为"),
        Action(type=ActionType.TYPE_TEXT, target="文件名",
               params={"text": filename, "focus_window": "foreground", "method": "keyboard"}),
        Action(type=ActionType.CLICK, target="保存", target_element_name="保存",
               params={"focus_window": "foreground"}),
    ]


def test_sanitize_filename_strips_invalid_chars():
    p = PopupRecoveryPlanner()
    assert p.sanitize_filename('dp:err*.txt') == "dperr.txt"
    assert p.sanitize_filename('a\\b/c:d') == "abcd"
    assert p.sanitize_filename('normal.txt') == "normal.txt"
    assert p.sanitize_filename(':::') == "unnamed"  # 全非法 → 兜底名


def test_invalid_filename_recovery_rebuilds_plan():
    p = PopupRecoveryPlanner()
    dialog = _error_dialog("文件名不能包含以下字符: \\ / : * ? \" < > |")
    plan = p.plan_recovery(dialog, _save_as_actions("dp:err.txt"))
    assert plan is not None
    assert plan.strategy == "sanitize_filename"
    corrected = plan.corrected_actions
    # 应包含 Ctrl+A 全选 + 消毒后文本 + 原快捷键/点击
    types = [a["type"] for a in corrected]
    assert "press_shortcut" in types
    text_steps = [a for a in corrected if a["type"] == "type_text"]
    assert text_steps and text_steps[0]["params"]["text"] == "dperr.txt"
    # 前置 Ctrl+A（覆盖非法旧文件名）
    shortcut_steps = [a for a in corrected if a["type"] == "press_shortcut"]
    assert any(a["shortcut"] == "Ctrl+A" for a in shortcut_steps)


def test_unknown_error_escalates():
    p = PopupRecoveryPlanner()
    dialog = _error_dialog("发生了未知错误")
    plan = p.plan_recovery(dialog, _save_as_actions("a.txt"))
    assert plan is not None and plan.strategy == "escalate"


def test_duplicate_error_fingerprint_stops_loop():
    p = PopupRecoveryPlanner()
    dialog = _error_dialog("文件名不能包含以下字符")
    p.plan_recovery(dialog, _save_as_actions("dp:err.txt"))
    # 相同错误再次出现 → 指纹去重 → escalate（防恢复死循环）
    plan2 = p.plan_recovery(dialog, _save_as_actions("dp:err.txt"))
    assert plan2.strategy == "escalate"


def test_confirmation_affirm_button():
    p = PopupRecoveryPlanner()
    dialog = DialogResult(popup_type=PopupType.CONFIRMATION, title="确认",
                          body="文件已存在，是否替换？",
                          buttons=[ButtonInfo(name="是"), ButtonInfo(name="否")])
    plan = p.plan_recovery(dialog, [])
    assert plan.strategy == "confirm"
    assert plan.popup_response_button == "是"


def test_destructive_confirmation_escalates():
    p = PopupRecoveryPlanner()
    dialog = DialogResult(popup_type=PopupType.CONFIRMATION, title="确认删除",
                          body="确定要永久删除该文件吗？",
                          buttons=[ButtonInfo(name="是"), ButtonInfo(name="否")])
    plan = p.plan_recovery(dialog, [])
    assert plan.strategy == "escalate"  # 破坏性确认升级人工


def test_confirmation_no_affirm_escalates():
    p = PopupRecoveryPlanner()
    dialog = DialogResult(popup_type=PopupType.CONFIRMATION, title="提示",
                          body="是否继续？",
                          buttons=[ButtonInfo(name="帮助")])
    plan = p.plan_recovery(dialog, [])
    assert plan.strategy == "escalate"


def test_non_error_non_confirmation_returns_none():
    p = PopupRecoveryPlanner()
    dialog = DialogResult(popup_type=PopupType.NOTIFICATION, title="提示", body="完成")
    assert p.plan_recovery(dialog, []) is None
