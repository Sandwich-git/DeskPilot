"""宿主通道录制/重放单测（v1.4 提速批次，O4）。

覆盖：apply_vars 变量注入、compact_step 可重放形态保留、
record_batch 录制合并、录制路径的 match 命中与置信门槛。
"""
from deskpilot.profile.learning import (
    TaskPathRecorder,
    apply_vars,
    compact_step,
)
from deskpilot.profile.models import SoftwareProfile


def _profile():
    return SoftwareProfile(app_name="T", process_name="t.exe")


# ── apply_vars ─────────────────────────────────────────────────────


def test_apply_vars_substitutes_text():
    steps = [{"type": "type_text", "params": {"text": "$new_name",
                                               "method": "keyboard"}}]
    out = apply_vars(steps, {"new_name": "MM3"})
    assert out[0]["params"]["text"] == "MM3"


def test_apply_vars_keeps_binding_refs():
    """$ROW.center 属绑定引用，不被变量替换误伤"""
    steps = [{"type": "click_xy", "params": {"xy": "$ROW.center"}}]
    out = apply_vars(steps, {"ROW": "不该命中"})
    assert out[0]["params"]["xy"] == "$ROW.center"


def test_apply_vars_empty_vars_passthrough():
    steps = [{"type": "click_xy", "params": {"text": "$x"}}]
    out = apply_vars(steps, None)
    assert out[0]["params"]["text"] == "$x"


def test_apply_vars_unknown_var_kept():
    steps = [{"type": "type_text", "params": {"text": "$missing"}}]
    out = apply_vars(steps, {"other": 1})
    assert out[0]["params"]["text"] == "$missing"


# ── compact_step 可重放形态保留 ────────────────────────────────────


def test_compact_step_keeps_anchor_ref():
    raw = {"type": "click_xy", "target": "X",
           "anchor_ref": "研究页-新建文本文件",
           "params": {"page_context": "研究页"},
           "task_summary": "易变字段应被丢弃"}
    step = compact_step(raw)
    assert step["anchor_ref"] == "研究页-新建文本文件"
    assert step["params"] == {"page_context": "研究页"}
    assert "task_summary" not in step


def test_compact_step_keeps_locate_form():
    raw = {"type": "locate", "strategy": "selected_row",
           "panel": "file_browser", "bind_to": "ROW",
           "target": ""}
    step = compact_step(raw)
    assert step["strategy"] == "selected_row"
    assert step["bind_to"] == "ROW"


def test_compact_step_strips_dead_xy():
    raw = {"type": "click_xy", "target": "X",
           "params": {"xy": [601, 460]}}
    step = compact_step(raw)
    assert step["params"]["xy"] == [601, 460]


# ── record_batch 录制与 match ─────────────────────────────────────


def test_record_batch_writes_path_with_replayable_forms():
    profile = _profile()
    steps = [
        {"type": "click_xy", "anchor_ref": "研究页-文件面板新建按钮"},
        {"type": "locate", "strategy": "selected_row", "bind_to": "ROW"},
        {"type": "click_xy", "target": "选中条目", "xy": "$ROW.center"},
        {"type": "press_shortcut", "shortcut": "F2"},
        {"type": "type_text", "params": {"text": "$new_name",
                                         "method": "keyboard"}},
    ]
    rec = TaskPathRecorder()
    assert rec.record_batch(profile, steps, "研究页新建并重命名") is True
    assert len(profile.task_paths) == 1
    tp = profile.task_paths[0]
    assert tp.intent == "研究页新建并重命名"
    assert tp.success_count == 1
    assert tp.steps[0]["anchor_ref"] == "研究页-文件面板新建按钮"
    assert tp.steps[1]["strategy"] == "selected_row"
    assert profile.has_experience_entries  # TTL 豁免口径覆盖


def test_record_batch_empty_rejected():
    profile = _profile()
    rec = TaskPathRecorder()
    assert rec.record_batch(profile, [], "X") is False
    assert rec.record_batch(profile, [{"type": "click_xy"}], "") is False


def test_recorded_path_matchable_and_replayable():
    profile = _profile()
    steps = [{"type": "press_shortcut", "shortcut": "F2"}]
    TaskPathRecorder().record_batch(profile, steps, "研究页新建并重命名")
    tp = TaskPathRecorder.match(profile, "研究页新建并重命名")
    assert tp is not None and tp.intent == "研究页新建并重命名"
    # 变量注入后可直接重放
    injected = apply_vars([dict(s) for s in tp.steps], {"new_name": "MM9"})
    assert injected[0]["shortcut"] == "F2"


def test_recorded_path_low_confidence_not_matched():
    profile = _profile()
    steps = [{"type": "press_shortcut", "shortcut": "F2"}]
    TaskPathRecorder().record_batch(profile, steps, "任务Z")
    tp = profile.task_paths[0]
    tp.fail_count = 1  # 置信 (1+1)/(1+1+2)=0.5 < 0.6
    assert TaskPathRecorder.match(profile, "任务Z") is None


def test_record_batch_same_intent_merges():
    profile = _profile()
    steps = [{"type": "press_shortcut", "shortcut": "F2"}]
    rec = TaskPathRecorder()
    rec.record_batch(profile, steps, "任务M")
    rec.record_batch(profile, steps, "任务M")
    assert len(profile.task_paths) == 1
    assert profile.task_paths[0].success_count == 2
