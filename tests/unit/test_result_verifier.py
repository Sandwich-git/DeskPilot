"""单测：profile/verifier.py 四信号加权验证（G7；含 C11 缺失信号归一化）。

权重：像素 0.2 + UIA 变化 0.3 + 预期元素 0.4 + 错误对话框 0.1。
验收场景：全信号 / 部分缺失 / 全缺失。
"""
from __future__ import annotations

import io

from PIL import Image, ImageDraw

from deskpilot.models import Action, ActionType, Observation
from deskpilot.profile.verifier import PASS_THRESHOLD, WEIGHTS, ResultVerifier


def _png(draw_rect=False) -> bytes:
    img = Image.new("RGB", (200, 100), (255, 255, 255))
    if draw_rect:
        ImageDraw.Draw(img).rectangle([50, 25, 150, 75], fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _obs(screenshot=None, elements=None):
    return Observation(layer="L1", elements=elements if elements is not None else [],
                       screenshot=screenshot)


def _action(expected_element=None):
    return Action(type=ActionType.TYPE_TEXT, params={"text": "x"},
                  expected_element=expected_element)


def test_weights_sum_to_one():
    # 四个基础信号权重和为 1.0；text_value 为 TYPE_TEXT 场景按需启用的确定性信号
    core = {k: v for k, v in WEIGHTS.items() if k != "text_value"}
    assert abs(sum(core.values()) - 1.0) < 1e-9
    assert WEIGHTS["text_value"] > 0


# ── 信号 5：TYPE_TEXT 文本值检查（按需启用）──────────────────

async def test_text_value_signal_enabled(monkeypatch):
    monkeypatch.setattr(ResultVerifier, "_text_value_contains",
                        staticmethod(lambda expected: True))
    result = await ResultVerifier().verify(_action(), _obs(), _obs(),
                                           text_check=True)
    assert any(c["signal"] == "text_value" and c["passed"]
               for c in result.checks)
    assert result.passed is True


async def test_text_value_signal_disabled_by_default(monkeypatch):
    calls: list[str] = []

    def _fake(expected):
        calls.append(expected)
        return True

    monkeypatch.setattr(ResultVerifier, "_text_value_contains",
                        staticmethod(_fake))
    await ResultVerifier().verify(_action(), _obs(), _obs())
    assert calls == []  # 默认不触发真实 UIA 读取


async def test_text_value_failure_lowers_confidence(monkeypatch):
    monkeypatch.setattr(ResultVerifier, "_text_value_contains",
                        staticmethod(lambda expected: False))
    result = await ResultVerifier().verify(_action(), _obs(), _obs(),
                                           text_check=True)
    # 文本未命中（0/0.5）+ 无错误弹窗（0.1）+ UIA 无变化 → 低置信度不通过
    assert result.passed is False


# ── 全信号场景 ───────────────────────────────────────────────────────

async def test_all_signals_pass():
    # 像素变化 + UIA 变化 + 预期元素命中 + 无错误对话框 → 高置信通过
    v = ResultVerifier()
    pre = _obs(screenshot=_png(False), elements=[{"name": "a"}])
    post = _obs(screenshot=_png(True), elements=[{"name": "a"}, {"name": "完成"}])
    action = _action(expected_element="完成")
    result = await v.verify(action, pre, post)
    assert result.passed is True
    assert result.confidence == 1.0
    assert len(result.checks) == 4


async def test_all_signals_present_but_fail():
    # 像素无变化 + UIA 无变化 + 预期元素未命中 + 有错误对话框 → 失败
    v = ResultVerifier()
    els = [{"name": "错误：无法完成操作", "control_type": "Window"}]
    pre = _obs(screenshot=_png(False), elements=[{"name": "a"}])
    post = _obs(screenshot=_png(False), elements=els)
    action = _action(expected_element="完成对话框")
    result = await v.verify(action, pre, post)
    assert result.passed is False
    assert result.confidence < PASS_THRESHOLD


async def test_expected_element_signal_weighted_highest():
    # 仅预期元素命中（0.4）+ 无错误对话框（0.1）= 0.5/0.5... 像素/UIA 均失败
    v = ResultVerifier()
    pre = _obs(screenshot=_png(False), elements=[{"name": "a"}])
    post = _obs(screenshot=_png(False), elements=[{"name": "a"}, {"name": "保存成功"}])
    action = _action(expected_element="保存成功")
    result = await v.verify(action, pre, post)
    # UIA 变化（数量增加）也通过 → (0.3+0.4+0.1)/(0.2+0.3+0.4+0.1) 但像素未变
    expected = (WEIGHTS["uia"] + WEIGHTS["expected_element"] + WEIGHTS["error_dialog"]) / 1.0
    assert result.passed is True
    assert abs(result.confidence - expected) < 1e-6


async def test_error_dialog_detected():
    v = ResultVerifier()
    post = _obs(screenshot=None, elements=[{"name": "Error occurred", "control_type": "Dialog"}])
    pre = _obs(screenshot=None, elements=[{"name": "a"}])
    result = await v.verify(_action(), pre, post)
    err_check = next(c for c in result.checks if c["signal"] == "no_error_dialog")
    assert err_check["passed"] is False


# ── 部分缺失场景 ─────────────────────────────────────────────────────

async def test_pixel_signal_only():
    # 无 UIA 元素信号（elements 缺失）、无预期元素 → 仅像素信号
    v = ResultVerifier()
    pre = Observation.model_construct(layer="L1", elements=None, screenshot=_png(False))
    post = Observation.model_construct(layer="L1", elements=None, screenshot=_png(True))
    result = await v.verify(_action(), pre, post)
    assert result.passed is True
    assert result.confidence == 1.0  # 归一化：0.2/0.2
    assert len(result.checks) == 1


async def test_uia_signal_only():
    # 无截图、无预期元素 → 仅 UIA + 错误对话框信号
    v = ResultVerifier()
    pre = _obs(screenshot=None, elements=[{"name": "a"}])
    post = _obs(screenshot=None, elements=[{"name": "b"}])
    result = await v.verify(_action(), pre, post)
    # UIA 变化通过（0.3）+ 无错误对话框（0.1）→ 0.4/0.4 = 1.0
    assert result.passed is True
    assert result.confidence == 1.0


async def test_corrupt_screenshot_treated_as_missing():
    v = ResultVerifier()
    pre = _obs(screenshot=b"not-a-png", elements=[{"name": "a"}])
    post = _obs(screenshot=b"also-bad", elements=[{"name": "b"}])
    result = await v.verify(_action(), pre, post)
    # 像素信号解析失败按缺失 → 仅剩 UIA + 错误对话框
    assert result.passed is True
    assert not any(c["signal"] == "pixel_changed" for c in result.checks)


# ── 全缺失场景（C11）────────────────────────────────────────────────

async def test_all_signals_missing_returns_none_c11():
    v = ResultVerifier()
    pre = Observation.model_construct(layer="L1", elements=None, screenshot=None)
    post = Observation.model_construct(layer="L1", elements=None, screenshot=None)
    result = await v.verify(_action(), pre, post)
    assert result.passed is None  # 待复核，不报错
    assert "全信号缺失" in (result.failure_reason or "")


# ── 像素信号细节 ─────────────────────────────────────────────────────

async def test_pixel_no_change_fails_pixel_signal():
    v = ResultVerifier()
    pre = _obs(screenshot=_png(False), elements=[{"name": "a"}])
    post = _obs(screenshot=_png(False), elements=[{"name": "a"}])
    result = await v.verify(_action(), pre, post)
    pixel_check = next(c for c in result.checks if c["signal"] == "pixel_changed")
    assert pixel_check["passed"] is False
    # UIA 无变化、无预期元素、无错误对话框 → 仅 error_dialog 通过 0.1/0.6 < 0.5
    assert result.passed is False


async def test_type_text_scenario_passes():
    # M1 场景：像素变化 + UIA 无变化 + 无错误 → 0.3/0.6 = 0.5 → 通过
    v = ResultVerifier()
    pre = _obs(screenshot=_png(False), elements=[{"name": "edit"}])
    post = _obs(screenshot=_png(True), elements=[{"name": "edit"}])
    result = await v.verify(_action(), pre, post)
    assert result.passed is True
    assert abs(result.confidence - 0.5) < 1e-6


# ── 弹窗事件联动（docs/10）───────────────────────────────────────

def _error_popup_events(body: str) -> list[dict]:
    return [{"dialog": {"popup_type": "error", "title": "另存为", "body": body},
             "step": 0, "handled": True, "handling": "auto_dismissed"}]


async def test_error_popup_fails_verification_with_body_reason():
    # 错误弹窗事件 → 错误信号失败，正文作为 failure_reason 回传（支撑重规划）
    v = ResultVerifier()
    pre = _obs(screenshot=_png(False), elements=[{"name": "edit"}])
    post = _obs(screenshot=_png(True), elements=[{"name": "edit"}])
    events = _error_popup_events("文件名不能包含以下字符: \\ / : * ?")
    result = await v.verify(_action(), pre, post, popup_events=events)
    assert result.passed is False
    assert "文件名不能包含" in (result.failure_reason or "")
    # checks 含弹窗正文
    err_check = next(c for c in result.checks if c["signal"] == "no_error_dialog")
    assert err_check["passed"] is False
    assert "文件名不能包含" in err_check.get("popup_body", "")


async def test_non_error_popup_does_not_fail():
    # 非错误弹窗（确认/通知）不触发错误信号失败，回退启发式
    v = ResultVerifier()
    pre = _obs(screenshot=_png(False), elements=[{"name": "edit"}])
    post = _obs(screenshot=_png(True), elements=[{"name": "edit"}])
    events = [{"dialog": {"popup_type": "notification", "body": "已完成"}}]
    result = await v.verify(_action(), pre, post, popup_events=events)
    # 无错误弹窗 + 像素变化 → 通过
    assert result.passed is True
