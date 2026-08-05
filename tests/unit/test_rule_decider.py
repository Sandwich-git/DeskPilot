"""单测：agents/operator.py RuleDecider 规则决策（LLM 降级主路径）。"""
from __future__ import annotations

from deskpilot.agents.operator import RuleDecider
from deskpilot.models import ActionType, Task


def _task(desc):
    return Task(id="t", description=desc, current_goal=desc)


class FakePlanner:
    """模拟 PathPlanner.plan_shortcut_sync（Profile 驱动快捷键）"""

    def __init__(self, mapping):
        self.mapping = mapping

    def plan_shortcut_sync(self, intent):
        for key, value in self.mapping.items():
            if key in intent:
                return value
        return None


def test_type_text_plain():
    action = RuleDecider().decide(_task("在记事本中输入 Hello DeskPilot"))
    assert action is not None
    assert action.type == ActionType.TYPE_TEXT
    assert action.params["text"] == "Hello DeskPilot"
    assert action.target_control_type == "Edit"


def test_type_text_quoted_priority():
    action = RuleDecider().decide(_task('在编辑器中输入 "Hello World" 并保存'))
    assert action is not None and action.params["text"] == "Hello World"


def test_type_text_chinese_quotes():
    action = RuleDecider().decide(_task("输入“你好世界”"))
    assert action is not None and action.params["text"] == "你好世界"


def test_click_pattern():
    action = RuleDecider().decide(_task("点击 确定按钮"))
    assert action is not None
    assert action.type == ActionType.CLICK
    assert action.target_element_name == "确定按钮"


def test_no_match_returns_none():
    assert RuleDecider().decide(_task("打开文件并分析数据")) is None


def test_type_english_keyword():
    action = RuleDecider().decide(_task("please type Hello"))
    assert action is not None and action.params["text"] == "Hello"


# ── 另存为计划（M2 Profile 驱动）────────────────────────────

def test_save_as_returns_three_step_plan():
    plan = RuleDecider().decide(_task("把记事本内容保存为 dp_test.txt"))
    assert isinstance(plan, list) and len(plan) == 3
    assert plan[0].type == ActionType.PRESS_SHORTCUT
    assert plan[0].shortcut == "Ctrl+Shift+S"  # 无 planner 时的默认兜底
    assert plan[1].type == ActionType.TYPE_TEXT
    assert plan[1].params["text"] == "dp_test.txt"
    assert plan[1].params["focus_window"] == "foreground"
    assert plan[2].type == ActionType.CLICK
    assert plan[2].target_element_name == "保存"


def test_save_as_uses_profile_shortcut():
    planner = FakePlanner({"另存为": "Ctrl+Shift+F12"})
    plan = RuleDecider().decide(_task("把内容另存为 out.txt"), planner=planner)
    assert isinstance(plan, list)
    assert plan[0].shortcut == "Ctrl+Shift+F12"  # Profile 优先


def test_save_as_quoted_filename():
    plan = RuleDecider().decide(_task('把文件保存为 "我的文档.txt"'))
    assert isinstance(plan, list)
    assert plan[1].params["text"] == "我的文档.txt"


def test_save_takes_precedence_over_type():
    # 「保存为」模式优先于「输入」模式（无「输入」关键词时不受干扰）
    plan = RuleDecider().decide(_task("保存为 a.txt"))
    assert isinstance(plan, list)
