"""契约单测：profile/models.py（SoftwareProfile / UIAElement / schema 兼容，C05/C07）。"""
from __future__ import annotations

from deskpilot.profile.models import (
    SCHEMA_VERSION,
    LaunchMethod,
    MenuPath,
    Shortcut,
    SoftwareProfile,
    UIAElement,
)


def test_uia_element_fallback_id_c05():
    # 空名元素的兜底标识（C05）：AutomationId+ClassName+bbox
    el = UIAElement(name=None, control_type="Button", automation_id="btn1",
                    class_name="Btn", bounding_rect=(10, 20, 30, 40))
    assert el.fallback_id == "btn1|Btn|(10, 20, 30, 40)"
    assert "?" in UIAElement(name=None, control_type="X").fallback_id


def test_profile_json_roundtrip_notepad():
    # 对齐 docs/02 §9 记事本案例的字段
    profile = SoftwareProfile(
        app_name="Notepad",
        process_name="notepad.exe",
        window_class="ApplicationFrameWindow",
        title_pattern="* - 记事本",
        launch_method=LaunchMethod(command="notepad.exe"),
        menu_structure=[MenuPath(path=["文件", "保存"], shortcut="Ctrl+S")],
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")],
    )
    data = profile.model_dump_json()
    restored = SoftwareProfile.model_validate_json(data)
    assert restored.app_name == "Notepad"
    assert restored.menu_structure[0].shortcut == "Ctrl+S"
    assert restored.schema_version == SCHEMA_VERSION


def test_schema_compatible_same_major_c07():
    p = SoftwareProfile(app_name="X")
    assert p.is_schema_compatible
    p2 = SoftwareProfile(app_name="X", schema_version="1.1")
    assert p2.is_schema_compatible  # minor 差异容忍


def test_schema_incompatible_major_c07():
    p = SoftwareProfile(app_name="X", schema_version="2.0")
    assert not p.is_schema_compatible  # major 差异 → 失效重探


def test_profile_defaults_markers():
    p = SoftwareProfile(app_name="X")
    assert p.coverage == "full"
    assert p.uia_coverage == "high"
    assert p.completeness == 0.0
    assert p.interactive_elements == []


def test_profile_extra_fields_ignored():
    # extra=ignore：未来版本新增字段不导致加载失败（前向兼容）
    p = SoftwareProfile.model_validate({"app_name": "X", "future_field": 123})
    assert p.app_name == "X"
