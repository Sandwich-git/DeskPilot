"""批形态宏单测（v1.4 提速批次，O2）：expand_macro_batch。"""
from deskpilot.profile.macros import MACRO_BATCHES, expand_macro_batch


def test_rename_file_batch_form():
    steps = expand_macro_batch("rename_file", {"new_name": "MM2"})
    assert len(steps) == 5
    # 第 1 步：locate 动态取证
    assert steps[0]["type"] == "locate"
    assert steps[0]["strategy"] == "selected_row"
    assert steps[0]["bind_to"] == "ROW"
    # 第 2 步：绑定引用点击
    assert steps[1]["xy"] == "$ROW.center"
    # 第 4 步：变量已注入
    assert steps[3]["params"]["text"] == "MM2"
    assert steps[2]["shortcut"] == "F2" and steps[4]["shortcut"] == "Enter"


def test_rename_file_missing_var_returns_empty():
    assert expand_macro_batch("rename_file", {}) == []
    assert expand_macro_batch("rename_file", {"other": 1}) == []


def test_rename_file_chinese_alias():
    steps = expand_macro_batch("重命名文件", {"new_name": "X"})
    assert len(steps) == 5


def test_create_file_from_launcher_anchors():
    steps = expand_macro_batch("create_file_from_launcher", {})
    assert len(steps) == 2
    assert steps[0]["anchor_ref"] == "研究页-文件面板新建按钮"
    assert steps[1]["anchor_ref"] == "研究页-新建文本文件"
    # 第 2 步带 best_effort 效果验证（启动页类歧义场景）
    assert steps[1]["expected_effect"]["mode"] == "best_effort"


def test_unknown_macro_returns_empty():
    assert expand_macro_batch("不存在宏", {}) == []
    assert expand_macro_batch("", {}) == []


def test_macro_batches_registry_shape():
    """注册表步骤均可被 BatchRunner 消费（type 合法）"""
    valid_types = {"click_xy", "locate", "press_shortcut", "type_text",
                   "click", "right_click", "double_click", "expand",
                   "select", "toggle", "scroll", "drag", "wait"}
    for name, steps in MACRO_BATCHES.items():
        for step in steps:
            assert step["type"] in valid_types, f"{name}: {step}"
