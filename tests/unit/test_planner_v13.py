"""planner/macros v1.3 单测（PTrade 整改批次：P-10/P-12/P-13）。

覆盖：vision 锚点动作携带 anchor_signature/anchor_bbox/page_context、
page_context 跨页过滤、经验路径重放阶梯、宏展开与前置条件库。
"""
from deskpilot.models import ActionType
from deskpilot.profile.consumer import ProfileConsumer
from deskpilot.profile.macros import DEFAULT_PRECONDITIONS, expand_macro, preconditions_for
from deskpilot.profile.models import SoftwareProfile, TaskPath, UIAElement
from deskpilot.profile.planner import PathPlanner


def _calibrated_profile():
    """已标定 Profile：两页各一个 vision 锚点 + TabItem 锚点"""
    p = SoftwareProfile(app_name="PTrade", process_name="PTrade.exe",
                        vision_calibrated=True)
    p.interactive_elements.append(UIAElement(
        name="研究页-新建文本文件", control_type="Button",
        bounding_rect=(535, 395, 132, 130), source="vision", confidence=0.8,
        page_context="研究页", anchor_signature=[0.1] * 11))
    p.interactive_elements.append(UIAElement(
        name="回测页-输出按钮", control_type="Button",
        bounding_rect=(68, 1260, 100, 32), source="vision", confidence=0.8,
        page_context="回测页", anchor_signature=[0.2] * 11))
    return p


# ── P-13 锚点动作携带签名与页上下文 ─────────────────────────────────


async def test_vision_anchor_action_carries_signature_and_page():
    p = _calibrated_profile()
    planner = PathPlanner(ProfileConsumer(p))
    path = await planner.plan_path("新建文本文件", current_page="研究页")
    assert path.method == "vision_anchor"
    step = path.steps[0]
    assert step.type == ActionType.CLICK_XY
    assert step.params["anchor_bbox"] == [535, 395, 132, 130]
    assert step.params["anchor_signature"] == [0.1] * 11
    assert step.params["page_context"] == "研究页"
    assert step.params["xy"] == (535 + 66, 395 + 65)


async def test_page_context_filters_cross_page_anchors():
    """当前在研究页：回测页元素不参与匹配（跨页误点防护）"""
    p = _calibrated_profile()
    planner = PathPlanner(ProfileConsumer(p))
    path = await planner.plan_path("输出按钮", current_page="研究页")
    assert path.method != "vision_anchor"  # 被页过滤拦截，无可用路径
    path2 = await planner.plan_path("输出按钮", current_page="回测页")
    assert path2.method == "vision_anchor"


async def test_no_page_context_keeps_backward_compat():
    p = _calibrated_profile()
    planner = PathPlanner(ProfileConsumer(p))
    path = await planner.plan_path("输出按钮")
    assert path.method == "vision_anchor"  # 缺省不过滤，行为向后兼容


# ── P-10 经验路径重放阶梯 ───────────────────────────────────────────


async def test_task_path_replay_hits():
    p = _calibrated_profile()
    p.task_paths.append(TaskPath(
        intent="切换研究页并新建文档", success_count=2,
        steps=[{"type": "click_xy", "target": "研究标签页",
                "params": {"xy": [97, 53]}},
               {"type": "click_xy", "target": "研究页-新建文本文件",
                "params": {"xy": [601, 460]}}]))
    planner = PathPlanner(ProfileConsumer(p))
    path = await planner.plan_path("切换研究页并新建文档")
    assert path.method == "task_path"
    assert len(path.steps) == 2
    assert path.steps[0].type == ActionType.CLICK_XY


async def test_task_path_low_confidence_not_replayed():
    p = _calibrated_profile()
    p.task_paths.append(TaskPath(
        intent="任务X", success_count=0, fail_count=2,  # 置信 1/4 < 0.6
        steps=[{"type": "click_xy", "target": "x", "params": {"xy": [1, 1]}}]))
    planner = PathPlanner(ProfileConsumer(p))
    path = await planner.plan_path("任务X")
    assert path.method != "task_path"


async def test_task_path_exclude_respected():
    p = _calibrated_profile()
    p.task_paths.append(TaskPath(
        intent="任务Y", success_count=3,
        steps=[{"type": "click_xy", "target": "y", "params": {"xy": [1, 1]}}]))
    planner = PathPlanner(ProfileConsumer(p))
    path = await planner.plan_path("任务Y", exclude={"task_path"})
    assert path.method != "task_path"


# ── P-12 宏模板与前置条件库 ─────────────────────────────────────────


def test_expand_macro_rename_file_sequence():
    steps = expand_macro("rename_file",
                         {"item_name": "untitled1.txt", "new_name": "RBM"})
    assert len(steps) == 4  # 点条目 → F2 → 键入 → Enter
    assert steps[0].type == ActionType.CLICK
    assert steps[1].type == ActionType.PRESS_SHORTCUT and steps[1].shortcut == "F2"
    assert steps[2].type == ActionType.TYPE_TEXT
    assert steps[2].params == {"text": "RBM", "method": "keyboard"}
    assert steps[3].shortcut == "Enter"


def test_expand_macro_rename_without_item_skips_click():
    steps = expand_macro("rename_file", {"new_name": "RBM"})
    assert len(steps) == 3 and steps[0].type == ActionType.PRESS_SHORTCUT


def test_expand_macro_missing_params_empty():
    assert expand_macro("rename_file", {}) == []
    assert expand_macro("unknown_macro", {}) == []


def test_preconditions_defaults_and_profile_override():
    assert preconditions_for("rename_file") == DEFAULT_PRECONDITIONS["rename_file"]
    assert "filebrowser_focus" in preconditions_for("重命名文件")
    assert preconditions_for("不存在意图") == []
    # Profile 沉淀优先
    override = {"rename_file": ["custom_cond"]}
    assert preconditions_for("rename_file", override) == ["custom_cond"]
