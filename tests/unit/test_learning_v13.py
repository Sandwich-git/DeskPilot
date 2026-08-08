"""learning v1.3 单测（PTrade 整改批次：P-06/P-10/P2-9）。

覆盖：commit 闭环校验（空区域拒绝+签名采集+page_context 解析）、
TaskPathRecorder 沉淀/重放门槛/LRU/失败移除、锚点自维护置信升降、
锚点质量报表。
"""
import io

from PIL import Image, ImageDraw

from deskpilot.profile.learning import (
    ANCHOR_FAIL_DECAY,
    ANCHOR_FLOOR,
    ANCHOR_SUCCESS_GAIN,
    MAX_TASK_PATHS,
    ExperienceLearner,
    TaskPathRecorder,
    anchor_quality_report,
    compact_step,
    parse_page_context,
)
from deskpilot.profile.models import SoftwareProfile, UIAElement


def _shot_with_icon(w=800, h=600, icon_xy=(300, 300)) -> bytes:
    img = Image.new("RGB", (w, h), (17, 17, 17))
    d = ImageDraw.Draw(img)
    x, y = icon_xy
    d.rectangle([x, y, x + 40, y + 40], outline=(230, 230, 230), width=3)
    d.line([x + 20, y + 4, x + 20, y + 36], fill=(230, 230, 230), width=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _profile():
    return SoftwareProfile(app_name="T", process_name="t.exe")


# ── P-06 commit 闭环校验 ────────────────────────────────────────────


def test_commit_rejects_empty_region_with_screenshot():
    learner = ExperienceLearner()
    shot = _shot_with_icon()
    res = learner.commit_vision_elements(
        [{"name": "研究页-空区域按钮", "bbox": [100, 100, 80, 60]}],
        (800, 600), screenshot_png=shot)
    assert res["stored"] == 0
    assert "区域无内容" in res["skipped"][0]["reason"]


def test_commit_stores_signature_and_page_context():
    learner = ExperienceLearner()
    shot = _shot_with_icon()
    res = learner.commit_vision_elements(
        [{"name": "研究页-新建文本文件", "bbox": [290, 290, 60, 60]}],
        (800, 600), screenshot_png=shot)
    assert res["stored"] == 1
    profile = _profile()
    assert learner.apply(profile) is True
    el = profile.interactive_elements[0]
    assert el.source == "vision"
    assert el.anchor_signature and len(el.anchor_signature) >= 10
    assert el.page_context == "研究页"
    assert profile.vision_calibrated is True


def test_commit_without_screenshot_keeps_v12_behavior():
    learner = ExperienceLearner()
    res = learner.commit_vision_elements(
        [{"name": "按钮", "bbox": [10, 10, 50, 50]}], (800, 600))
    assert res["stored"] == 1
    profile = _profile()
    learner.apply(profile)
    el = profile.interactive_elements[0]
    assert el.anchor_signature is None and el.page_context == ""


def test_parse_page_context_variants():
    assert parse_page_context("研究页-新建文本文件") == "研究页"
    assert parse_page_context("回测页-输出按钮") == "回测页"
    assert parse_page_context("无页前缀按钮") == ""
    assert parse_page_context("") == ""


# ── P-10 任务路径沉淀 ───────────────────────────────────────────────


def _action_dict(t="click_xy", target="X", xy=(10, 10)):
    return {"type": t, "target": target, "params": {"xy": list(xy)},
            "task_summary": "测试", "window_title": "W"}


def test_compact_step_strips_volatile_fields():
    step = compact_step(_action_dict())
    assert step["type"] == "click_xy" and step["params"] == {"xy": [10, 10]}
    assert "task_summary" not in step and "window_title" not in step


def test_path_record_finish_apply_new_path():
    rec = TaskPathRecorder()
    rec.begin()
    rec.record_step(_action_dict())
    rec.record_step(_action_dict(t="press_shortcut", target="保存"))
    rec.finish("切换研究页并新建文档", True)
    assert rec.has_pending
    profile = _profile()
    assert rec.apply(profile) is True
    assert len(profile.task_paths) == 1
    tp = profile.task_paths[0]
    assert tp.intent == "切换研究页并新建文档" and len(tp.steps) == 2
    assert tp.success_count == 1


def test_path_same_intent_merges_bump():
    rec = TaskPathRecorder()
    profile = _profile()
    for _ in range(2):
        rec.begin()
        rec.record_step(_action_dict())
        rec.finish("任务A", True)
        rec.apply(profile)
    assert len(profile.task_paths) == 1
    assert profile.task_paths[0].success_count == 2


def test_path_failure_not_recorded():
    rec = TaskPathRecorder()
    rec.begin()
    rec.record_step(_action_dict())
    rec.finish("失败任务", False)
    profile = _profile()
    assert rec.apply(profile) is False or len(profile.task_paths) == 0


def test_path_lru_cap():
    profile = _profile()
    rec = TaskPathRecorder()
    for i in range(MAX_TASK_PATHS + 5):
        rec.begin()
        rec.record_step(_action_dict(target=f"t{i}"))
        rec.finish(f"任务{i}", True)
        rec.apply(profile)
    assert len(profile.task_paths) == MAX_TASK_PATHS


def test_match_confidence_gate_and_removal():
    profile = _profile()
    rec = TaskPathRecorder()
    rec.begin()
    rec.record_step(_action_dict())
    rec.finish("任务B", True)
    rec.apply(profile)
    # success_count=1 → 拉普拉斯置信 2/3 ≥0.6 可匹配
    assert TaskPathRecorder.match(profile, "任务B") is not None
    # 连续 2 败移除
    TaskPathRecorder.record_replay_failure(profile, "任务B")
    TaskPathRecorder.record_replay_failure(profile, "任务B")
    assert len(profile.task_paths) == 0


def test_learner_path_facade_flush_persists():
    learner = ExperienceLearner()
    learner.path_begin()
    learner.path_record(_action_dict())
    learner.path_finish("任务C", True)
    assert learner.has_pending()
    profile = _profile()
    assert learner.apply(profile)
    assert profile.task_paths[0].intent == "任务C"
    assert profile.has_experience_entries  # TTL 豁免口径覆盖


# ── P2-9 锚点自维护 ────────────────────────────────────────────────


def _profile_with_anchor(conf=0.8):
    profile = _profile()
    profile.interactive_elements.append(
        UIAElement(name="研究页-新建文本文件", control_type="Button",
                   bounding_rect=(10, 10, 50, 50), source="vision",
                   confidence=conf))
    return profile


def test_anchor_failure_decays_confidence():
    learner = ExperienceLearner()
    profile = _profile_with_anchor(0.8)
    learner.record_anchor_failure("研究页-新建文本文件")
    assert learner.apply(profile) is True
    assert profile.interactive_elements[0].confidence == round(
        0.8 - ANCHOR_FAIL_DECAY, 3)


def test_anchor_failure_floor_not_deleted():
    learner = ExperienceLearner()
    profile = _profile_with_anchor(0.15)
    learner.record_anchor_failure("研究页-新建文本文件")
    learner.apply(profile)
    el = profile.interactive_elements[0]
    assert el.confidence == ANCHOR_FLOOR  # 下限保护，不删除留审计痕迹


def test_anchor_success_gains_confidence():
    learner = ExperienceLearner()
    profile = _profile_with_anchor(0.62)
    learner.record_anchor_success("研究页-新建文本文件")
    learner.apply(profile)
    assert profile.interactive_elements[0].confidence == round(
        0.62 + ANCHOR_SUCCESS_GAIN, 3)


def test_anchor_events_ignore_uia_elements():
    learner = ExperienceLearner()
    profile = _profile()
    profile.interactive_elements.append(
        UIAElement(name="确定", control_type="Button", source="uia",
                   confidence=1.0))
    learner.record_anchor_failure("确定")
    assert learner.apply(profile) is False


def test_anchor_quality_report_sorted_and_fields():
    profile = _profile_with_anchor(0.8)
    profile.interactive_elements.append(
        UIAElement(name="低置信锚点", control_type="Button",
                   bounding_rect=(0, 0, 10, 10), source="vision",
                   confidence=0.2))
    rows = anchor_quality_report(profile)
    assert len(rows) == 2
    assert rows[0]["name"] == "低置信锚点"  # 升序，低置信优先暴露
    assert rows[0]["verified"] is False and rows[0]["has_signature"] is False
    assert rows[1]["verified"] is True
