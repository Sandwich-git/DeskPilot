"""单测：Profile → SKILL.md 转换器（docs/18 §7.2 M7）。

覆盖：
- profile_to_skill_md 基本输出（frontmatter + 快捷键 + 菜单 + 窗口信息）
- 空 Profile 降级输出
- 任务路径/语义标签/交互元素 条件渲染
- profile_to_skill_file 文件写入
- list_skill_exports 摘要生成
"""
from __future__ import annotations

from deskpilot.profile.models import (
    LaunchMethod,
    MenuPath,
    Shortcut,
    SoftwareProfile,
    TaskPath,
    UIAElement,
)
from deskpilot.profile.skill_export import (
    list_skill_exports,
    profile_to_skill_file,
    profile_to_skill_md,
)


def _profile(**kwargs):
    defaults = dict(
        app_name="TestApp",
        process_name="testapp.exe",
        window_class="TestWndClass",
        title_pattern="* - TestApp",
        launch_method=LaunchMethod(command="testapp.exe"),
        completeness=0.75,
        known_shortcuts=[
            Shortcut(key="Ctrl+S", action="Save", is_available=True),
            Shortcut(key="Ctrl+O", action="Open", is_available=True),
            Shortcut(key="Ctrl+Q", action="Quit", is_available=False),
        ],
        menu_structure=[
            MenuPath(path=["File", "Save"], shortcut="Ctrl+S"),
            MenuPath(path=["File", "Open"], shortcut="Ctrl+O"),
            MenuPath(path=["Edit", "Copy"]),
        ],
    )
    defaults.update(kwargs)
    return SoftwareProfile(**defaults)


# ── profile_to_skill_md 基本输出 ──────────────────────────────────


def test_skill_md_contains_frontmatter():
    """输出包含 frontmatter（--- 包裹）"""
    md = profile_to_skill_md(_profile())
    assert md.startswith("---")
    assert "---" in md[3:]
    assert "name: deskpilot-testapp" in md
    assert "version: 1.0.0" in md
    assert "author: DeskPilot Community" in md
    assert "completeness: 0.75" in md


def test_skill_md_contains_shortcuts():
    """输出包含可用快捷键（is_available=False 的排除）"""
    md = profile_to_skill_md(_profile())
    assert "`Ctrl+S`" in md
    assert "`Ctrl+O`" in md
    assert "`Ctrl+Q`" not in md  # is_available=False


def test_skill_md_contains_menus():
    """输出包含菜单路径"""
    md = profile_to_skill_md(_profile())
    assert "File → Save" in md
    assert "File → Open" in md
    assert "`Ctrl+S`" in md  # 菜单快捷键


def test_skill_md_contains_window_info():
    """输出包含窗口信息"""
    md = profile_to_skill_md(_profile())
    assert "process_name: `testapp.exe`" in md
    assert "window_class: `TestWndClass`" in md
    assert "title_pattern: `* - TestApp`" in md
    assert "launch: `testapp.exe`" in md


def test_skill_md_contains_limitations():
    """输出包含已知限制"""
    md = profile_to_skill_md(_profile())
    assert "已知限制" in md
    assert "自绘 UI" in md


# ── 空 Profile 降级 ────────────────────────────────────────────────


def test_skill_md_empty_profile():
    """空 Profile 降级输出（无快捷键/菜单/元素）"""
    profile = _profile(
        known_shortcuts=[],
        menu_structure=[],
        interactive_elements=[],
    )
    md = profile_to_skill_md(profile)
    assert "无可用快捷键" in md
    assert "无菜单结构" in md
    assert "无交互元素" not in md  # 空元素列表不渲染该 section


# ── 条件渲染 ───────────────────────────────────────────────────────


def test_skill_md_with_elements():
    """有交互元素时渲染元素摘要"""
    profile = _profile(
        interactive_elements=[
            UIAElement(control_type="Button", name="OK",
                       automation_id="btn_ok"),
            UIAElement(control_type="Edit", name="Input",
                       automation_id="txt_input",
                       semantic_tag="搜索框"),
        ]
    )
    md = profile_to_skill_md(profile)
    assert "交互元素" in md
    assert "**OK**" in md
    assert "**Input**" in md
    assert "搜索框" in md


def test_skill_md_with_task_paths():
    """有经验路径时渲染任务路径"""
    profile = _profile(
        task_paths=[
            TaskPath(intent="save_file", steps=[{"action": "shortcut"}] * 3,
                     success_count=5, fail_count=1),
        ]
    )
    md = profile_to_skill_md(profile)
    assert "经验任务路径" in md
    assert "save_file" in md
    assert "3 步" in md


def test_skill_md_with_semantic_tags():
    """有语义标签时渲染标签"""
    profile = _profile(semantic_tags=["editor", "code"])
    md = profile_to_skill_md(profile)
    assert "语义标签" in md
    assert "`editor`" in md
    assert "`code`" in md


def test_skill_md_with_app_family():
    """app_family 出现在 tags 中"""
    profile = _profile(app_family="editor")
    md = profile_to_skill_md(profile)
    assert "editor" in md


# ── profile_to_skill_file ─────────────────────────────────────────


def test_skill_file_write(tmp_path, monkeypatch):
    """profile_to_skill_file 写入文件"""
    monkeypatch.setenv("DESKPILOT_PROFILE_CACHE_DIR", str(tmp_path / "profiles"))
    profile = _profile()
    path = profile_to_skill_file(profile, output_dir=str(tmp_path / "skills"))
    assert path.exists()
    assert path.name == "SKILL.md"
    content = path.read_text(encoding="utf-8")
    assert "TestApp" in content
    assert "Ctrl+S" in content


def test_skill_file_default_dir(tmp_path, monkeypatch):
    """默认输出目录为 ~/.deskpilot/skills/"""
    monkeypatch.setenv("DESKPILOT_PROFILE_CACHE_DIR", str(tmp_path / "profiles"))
    profile = _profile()
    path = profile_to_skill_file(profile)
    assert path.parent.name == "testapp"
    assert path.name == "SKILL.md"


# ── list_skill_exports ─────────────────────────────────────────────


def test_list_skill_exports_empty():
    """空列表返回空"""
    assert list_skill_exports([]) == []


def test_list_skill_exports():
    """摘要生成"""
    profiles = [
        _profile(app_name="App1", process_name="app1.exe"),
        _profile(app_name="App2", process_name="app2.exe",
                 known_shortcuts=[], menu_structure=[]),
    ]
    exports = list_skill_exports(profiles)
    assert len(exports) == 2
    assert exports[0]["app_name"] == "App1"
    assert exports[0]["shortcut_count"] == 2  # 2 available
    assert exports[0]["menu_count"] == 3
    assert exports[1]["shortcut_count"] == 0
    assert exports[1]["menu_count"] == 0


def test_list_skill_exports_task_paths():
    """has_task_paths 标记"""
    profiles = [
        _profile(task_paths=[
            TaskPath(intent="test", steps=[{"action": "click"}]),
        ]),
    ]
    exports = list_skill_exports(profiles)
    assert exports[0]["has_task_paths"] is True
