"""单测：profile/registry.py 网络共享最小闭环（docs/15）。

覆盖：发布/检索/下载/sha256 完整性/经验降权/高危扫描/隐私脱敏/
L3 全链路与回退。
"""
from __future__ import annotations

import json

import pytest

from deskpilot.profile.models import (
    LaunchMethod,
    MenuPath,
    Shortcut,
    SoftwareProfile,
)
from deskpilot.profile.registry import (
    LocalDirRegistry,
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
