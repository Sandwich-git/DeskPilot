"""单测：profile/registry.py 网络共享最小闭环（docs/15）+ 九维度脱敏/安全增强（docs/18）
+ 多后端演进（docs/18 §2）。

覆盖：发布/检索/下载/sha256 完整性/经验降权/高危扫描/隐私脱敏（9 维度）/
动作白名单/元素上限/Protocol 契约/ManifestEntry 扩展/GitHubRegistry/
多后端路由/L3 全链路与回退。
"""
from __future__ import annotations

import json

import pytest

from deskpilot.profile.models import (
    LaunchMethod,
    MenuPath,
    Shortcut,
    SoftwareProfile,
    UIAElement,
)
from deskpilot.profile.registry import (
    GitHubRegistry,
    LocalDirRegistry,
    ManifestEntry,
    RegistryBackend,
    _is_safe_remote_action,
    get_registry_backend,
    sanitize_for_publish,
    secure_remote_profile,
)
from deskpilot.profile.store import SoftwareProfileStore


def _profile(app_name="Notepad", process_name="notepad.exe", **extra):
    kwargs = dict(
        app_name=app_name,
        process_name=process_name,
        title_pattern="* - 记事本",
        launch_method=LaunchMethod(command=r"C:\Users\secret\AppData\Local\notepad.exe"),
        menu_structure=[MenuPath(path=["文件", "保存"], shortcut="Ctrl+S")],
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")],
        completeness=0.8,
    )
    kwargs.update(extra)
    return SoftwareProfile(**kwargs)


@pytest.fixture
def registry(tmp_path):
    return LocalDirRegistry(registry_dir=str(tmp_path / "registry"))


# ── 发布 ────────────────────────────────────────────────────────────


async def test_publish_creates_manifest_and_file(registry):
    entry = await registry.publish(_profile())
    assert entry.profile_revision == 1
    assert entry.sha256 and entry.size > 0
    assert (registry.profiles_dir / entry.filename).exists()
    manifest = json.loads((registry.registry_dir / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest) == 1 and manifest[0]["process_name"] == "notepad.exe"


async def test_publish_revision_increments(registry):
    await registry.publish(_profile())
    entry2 = await registry.publish(_profile())
    assert entry2.profile_revision == 2
    # 清单只留最新条目
    manifest = json.loads((registry.registry_dir / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest) == 1 and manifest[0]["profile_revision"] == 2


def test_sanitize_privacy_and_experience():
    p = _profile(known_shortcuts=[
        Shortcut(key="Ctrl+S", action="保存"),
        Shortcut(key="Ctrl+F", action="查找", source="learned", success_count=5),
    ])
    clean = sanitize_for_publish(p)
    # 绝对路径脱敏为文件名
    assert clean.launch_method.command == "notepad.exe"
    # 本地经验不外流
    learned = next(s for s in clean.known_shortcuts if s.key == "Ctrl+F")
    assert learned.source == "inspection" and learned.success_count == 0


# ── 检索 ────────────────────────────────────────────────────────────


async def test_search_by_process_and_app_name(registry):
    await registry.publish(_profile())
    assert registry.search("notepad.exe") is not None
    assert registry.search("notepad") is not None      # 自动补 .exe
    assert registry.search("Notepad") is not None      # app_name 匹配
    assert registry.search("photoshop") is None


async def test_search_prefers_higher_completeness(registry):
    await registry.publish(_profile(app_name="Edit", process_name="edit.exe",
                                    completeness=0.3))
    await registry.publish(_profile(app_name="EditPro", process_name="edit.exe",
                                    completeness=0.9))
    best = registry.search("edit.exe")
    assert best is not None and best.app_name == "EditPro"


# ── 下载与完整性 ────────────────────────────────────────────────────


async def test_download_sha256_verified(registry):
    entry = await registry.publish(_profile())
    payload = registry.download(entry)
    assert payload is not None
    assert json.loads(payload)["app_name"] == "Notepad"
    # download_count 递增
    assert registry.search("notepad.exe").download_count == 1


async def test_download_tampered_returns_none(registry):
    entry = await registry.publish(_profile())
    # 篡改存储文件
    path = registry.profiles_dir / entry.filename
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert registry.download(entry) is None


# ── 下载侧安全处置 ──────────────────────────────────────────────────


def test_secure_remote_profile_downgrades_experience():
    p = _profile(known_shortcuts=[
        Shortcut(key="Ctrl+F", action="查找", source="learned", success_count=9),
        Shortcut(key="Ctrl+D", action="删除文件", source="inspection"),
    ])
    p.vision_calibrated = True
    secured = secure_remote_profile(p)
    assert secured.source == "community_remote"
    assert secured.vision_calibrated is False          # 标定状态不跨机继承
    lf = next(s for s in secured.known_shortcuts if s.key == "Ctrl+F")
    assert lf.source == "candidate" and lf.success_count == 0
    # 高危语义命中 → 禁用自动复用（条目保留）
    dg = next(s for s in secured.known_shortcuts if s.key == "Ctrl+D")
    assert dg.is_available is False


# ── L3 全链路（store._fetch_remote）────────────────────────────────


async def test_l3_full_chain_local_miss_fetches_remote(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(tmp_path / "registry"))
    # 实例 A：探查并 publish
    store_a = SoftwareProfileStore(cache_dir=str(tmp_path / "a"), ttl_seconds=3600)
    await store_a.save(_profile())
    await LocalDirRegistry().publish(await store_a.get_by_app_name("Notepad"))
    # 实例 B：本地零缓存 → L3 命中下载
    store_b = SoftwareProfileStore(cache_dir=str(tmp_path / "b"), ttl_seconds=3600)
    got = await store_b.get_by_app_name("Notepad")
    assert got is not None
    assert got.source == "community_remote"
    # 已落盘 L2：新实例直接本地命中
    store_c = SoftwareProfileStore(cache_dir=str(tmp_path / "b"), ttl_seconds=3600)
    again = await store_c.get_by_app_name("Notepad")
    assert again is not None and again.source == "community_remote"


async def test_l3_miss_falls_back_none(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(tmp_path / "empty_registry"))
    store = SoftwareProfileStore(cache_dir=str(tmp_path / "c"), ttl_seconds=3600)
    assert await store.get_by_app_name("Photoshop") is None


async def test_l3_schema_incompatible_rejected(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(tmp_path / "registry"))
    registry = LocalDirRegistry()
    await registry.publish(_profile())
    # 篡改清单 schema_version 模拟 major 不兼容
    entry = registry.search("notepad.exe")
    path = registry.profiles_dir / entry.filename
    data = json.loads(path.read_text(encoding="utf-8"))
    data["schema_version"] = "2.0"
    payload = json.dumps(data)
    path.write_text(payload, encoding="utf-8")
    import hashlib
    entry.sha256 = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    manifest_path = registry.registry_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest[0]["sha256"] = entry.sha256
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    # schema 不兼容 → 拒绝并回退（返回 None，触发本地探查链路）
    store = SoftwareProfileStore(cache_dir=str(tmp_path / "d"), ttl_seconds=3600)
    assert await store.get_by_app_name("Notepad") is None


async def test_l3_disabled_by_config(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKPILOT_REGISTRY_ENABLED", "false")
    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(tmp_path / "registry"))
    registry = LocalDirRegistry(registry_dir=str(tmp_path / "registry"))
    await registry.publish(_profile())
    store = SoftwareProfileStore(cache_dir=str(tmp_path / "e"), ttl_seconds=3600)
    assert await store.get_by_app_name("Notepad") is None


# ── 九维度脱敏增强（docs/18 §4.1）────────────────────────────────────


def _profile_with_elements(**extra):
    """构造含 UIA 元素的 Profile，用于脱敏/安全测试"""
    kwargs = dict(
        app_name="TestApp",
        process_name="testapp.exe",
        title_pattern="TestApp - 文档1",
        launch_method=LaunchMethod(command=r"C:\Program Files\TestApp\testapp.exe"),
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")],
        completeness=0.5,
    )
    kwargs.update(extra)
    return SoftwareProfile(**kwargs)


def test_sanitize_title_user_at_host():
    """#3 窗口标题脱敏：user@host 模式"""
    p = _profile_with_elements(title_pattern="PTrade - admin@SERVER01")
    clean = sanitize_for_publish(p)
    assert "admin@SERVER01" not in clean.title_pattern
    assert ".*" in clean.title_pattern


def test_sanitize_title_administrator():
    """#3 窗口标题脱敏：Administrator / 管理员 模式"""
    p = _profile_with_elements(title_pattern="Excel - Administrator")
    clean = sanitize_for_publish(p)
    assert "Administrator" not in clean.title_pattern
    assert ".*" in clean.title_pattern


def test_sanitize_title_user_dir():
    """#3 窗口标题脱敏：C:\\Users\\xxx 残留"""
    p = _profile_with_elements(title_pattern=r"Notepad - C:\Users\zhangsan\doc.txt")
    clean = sanitize_for_publish(p)
    assert r"C:\Users\zhangsan" not in clean.title_pattern


def test_sanitize_element_name_path():
    """#4 UIAElement.name 中的文件路径脱敏"""
    el = UIAElement(name=r"文件 C:\Users\secret\report.xlsx", control_type="ListItem")
    p = _profile_with_elements(interactive_elements=[el])
    clean = sanitize_for_publish(p)
    assert r"C:\Users\secret" not in clean.interactive_elements[0].name
    assert "report.xlsx" in clean.interactive_elements[0].name


def test_sanitize_element_help_text_cleared():
    """#5 help_text 清空"""
    el = UIAElement(name="保存", control_type="Button",
                    help_text=r"将文档保存到 C:\Users\secret\Documents")
    p = _profile_with_elements(interactive_elements=[el])
    clean = sanitize_for_publish(p)
    assert clean.interactive_elements[0].help_text == ""


def test_sanitize_anchor_signature_cleared():
    """#8 anchor_signature 清空 + #9 is_ref_anchor / ref_stability 重置"""
    el = UIAElement(name="工具栏", control_type="ToolBar",
                    anchor_signature=[0.1, 0.2, 0.3, 0.4],
                    is_ref_anchor=True, ref_stability="S1")
    p = _profile_with_elements(interactive_elements=[el])
    clean = sanitize_for_publish(p)
    assert clean.interactive_elements[0].anchor_signature is None
    assert clean.interactive_elements[0].is_ref_anchor is False
    assert clean.interactive_elements[0].ref_stability == ""


def test_sanitize_page_snapshots_and_fingerprints_cleared():
    """#6 page_snapshots 清空 + #7 state_fingerprints 清空"""
    p = _profile_with_elements(
        page_snapshots=[{"page": 1, "content": "sensitive data"}],
        state_fingerprints={"main": {"hash": "abc123"}},
        vision_calibrated=True,
        vision_stale=True,
    )
    clean = sanitize_for_publish(p)
    assert clean.page_snapshots == []
    assert clean.state_fingerprints == {}
    assert clean.vision_calibrated is False
    assert clean.vision_stale is False


def test_sanitize_no_elements_no_crash():
    """空元素列表不报错"""
    p = _profile_with_elements(interactive_elements=[])
    clean = sanitize_for_publish(p)
    assert clean.interactive_elements == []


# ── 动作白名单 + 元素上限（docs/18 §4.2）─────────────────────────────


def test_safe_action_whitelist():
    """白名单内动作通过检查"""
    # 无 action 或 keyboard_shortcut → 始终允许
    assert _is_safe_remote_action("") is True
    assert _is_safe_remote_action("keyboard_shortcut") is True
    # 标准快捷键 key 模式 → 不论 action 描述，放行
    assert _is_safe_remote_action("保存", key="Ctrl+S") is True
    assert _is_safe_remote_action("关闭", key="Alt+F4") is True
    assert _is_safe_remote_action("刷新", key="F5") is True
    assert _is_safe_remote_action("帮助", key="F1") is True
    # action 内容符合白名单
    assert _is_safe_remote_action("type:hello world") is True
    assert _is_safe_remote_action("click") is True
    assert _is_safe_remote_action("scroll_down") is True
    assert _is_safe_remote_action("scroll_up") is True


def test_unsafe_action_rejected():
    """白名单外动作拒绝"""
    # 非标准 key + 危险 action → 拒绝
    assert _is_safe_remote_action("execute_command:cmd.exe", key="") is False
    assert _is_safe_remote_action("delete_file:C:\\temp", key="") is False
    assert _is_safe_remote_action("run:powershell", key="") is False
    assert _is_safe_remote_action("type:" + "x" * 501, key="") is False  # 超长键入
    # 标准 key + 危险动作前缀 → 仍然拒绝
    assert _is_safe_remote_action("execute_command:cmd.exe /c del", key="Ctrl+D") is False


def test_secure_remote_action_whitelist_enforced():
    """远程 Profile 不在白名单的动作被禁用"""
    p = _profile_with_elements(known_shortcuts=[
        Shortcut(key="Ctrl+S", action="保存"),           # 安全
        Shortcut(key="Ctrl+D", action="execute_command:cmd.exe /c del"),  # 危险
    ])
    secured = secure_remote_profile(p)
    safe = next(s for s in secured.known_shortcuts if s.key == "Ctrl+S")
    dangerous = next(s for s in secured.known_shortcuts if s.key == "Ctrl+D")
    assert safe.is_available is True
    assert dangerous.is_available is False


def test_secure_remote_element_count_truncation(monkeypatch):
    """远程 Profile 元素数超过上限时截断"""
    monkeypatch.setenv("DESKPILOT_REMOTE_PROFILE_MAX_ELEMENTS", "3")
    elements = [UIAElement(name=f"el{i}", control_type="Button") for i in range(10)]
    p = _profile_with_elements(interactive_elements=elements)
    secured = secure_remote_profile(p)
    assert len(secured.interactive_elements) == 3


def test_secure_remote_element_count_no_truncation(monkeypatch):
    """远程 Profile 元素数在上限内不截断"""
    monkeypatch.setenv("DESKPILOT_REMOTE_PROFILE_MAX_ELEMENTS", "10000")
    elements = [UIAElement(name=f"el{i}", control_type="Button") for i in range(5)]
    p = _profile_with_elements(interactive_elements=elements)
    secured = secure_remote_profile(p)
    assert len(secured.interactive_elements) == 5


# ── RegistryBackend Protocol 契约（docs/18 §2.3）──────────────────


def test_local_dir_registry_implements_protocol():
    """LocalDirRegistry 实现 RegistryBackend Protocol"""
    registry = LocalDirRegistry()
    assert isinstance(registry, RegistryBackend)


def test_github_registry_implements_protocol(monkeypatch):
    """GitHubRegistry 实现 RegistryBackend Protocol"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_GITHUB_REPO", "test/repo")
    registry = GitHubRegistry()
    assert isinstance(registry, RegistryBackend)


# ── ManifestEntry 扩展字段（docs/18 §6.2）───────────────────────


def test_manifest_entry_version_fields_roundtrip():
    """ManifestEntry 新字段序列化往返"""
    entry = ManifestEntry(
        process_name="notepad.exe",
        app_name="Notepad",
        schema_version="1.3",
        sha256="abc123",
        app_version="Win11",
        os_version="Win11-23H2",
        compatible_os=["Win10", "Win11"],
    )
    data = entry.model_dump()
    restored = ManifestEntry.model_validate(data)
    assert restored.app_version == "Win11"
    assert restored.os_version == "Win11-23H2"
    assert restored.compatible_os == ["Win10", "Win11"]


def test_manifest_entry_version_fields_default_empty():
    """ManifestEntry 新字段默认值为空"""
    entry = ManifestEntry(
        process_name="test.exe", app_name="Test",
        schema_version="1.3", sha256="abc")
    assert entry.app_version == ""
    assert entry.os_version == ""
    assert entry.compatible_os == []


# ── 注册表后端工厂（docs/18 §2）──────────────────────────────────


def test_get_registry_backend_local(monkeypatch):
    """默认返回 LocalDirRegistry"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_BACKEND", "local")
    backend = get_registry_backend()
    assert isinstance(backend, LocalDirRegistry)


def test_get_registry_backend_github(monkeypatch):
    """配置 github 时返回 GitHubRegistry"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_BACKEND", "github")
    monkeypatch.setenv("DESKPILOT_REGISTRY_GITHUB_REPO", "test/repo")
    backend = get_registry_backend()
    assert isinstance(backend, GitHubRegistry)


def test_get_registry_backend_http(monkeypatch):
    """http 后端返回 HTTPRegistry（docs/18 §2.2 M5）"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_BACKEND", "http")
    monkeypatch.setenv("DESKPILOT_REGISTRY_ENDPOINT", "http://localhost:8900")
    from deskpilot.profile.registry import HTTPRegistry
    backend = get_registry_backend()
    assert isinstance(backend, HTTPRegistry)


# ── search 版本匹配（docs/18 §6.2）──────────────────────────────


async def test_search_version_matching(registry):
    """search 支持 app_version / os_version 参数"""
    await registry.publish(_profile(app_version="V1"))
    # 带版本参数检索不报错（LocalDirRegistry 当前忽略版本参数，返回最优）
    result = registry.search("notepad.exe", app_version="V1")
    assert result is not None
    result_miss = registry.search("notepad.exe", app_version="V99")
    # 无精确匹配时回退到通用条目
    assert result_miss is not None  # 回退到无版本限制的条目
