"""单测：profile/store.py 三层缓存 + 原子写 + ProfileLoader（C07 兼容策略）。"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from deskpilot.exceptions import ProfileNotFoundException
from deskpilot.profile.models import MenuPath, Shortcut, SoftwareProfile, UIAElement
from deskpilot.profile.store import ProfileLoader, SoftwareProfileStore, _sanitize_name


def _profile(app_name="Notepad", schema="1.0", inspected_at=None):
    return SoftwareProfile(
        schema_version=schema,
        app_name=app_name,
        process_name="notepad.exe",
        menu_structure=[MenuPath(path=["文件", "保存"], shortcut="Ctrl+S")],
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")],
        interactive_elements=[UIAElement(name="保存", control_type="MenuItem")],
        inspected_at=inspected_at or datetime.now(),
    )


@pytest.fixture
def store(tmp_path):
    return SoftwareProfileStore(cache_dir=str(tmp_path), ttl_seconds=3600)


# ── 保存与加载 ───────────────────────────────────────────────────────

async def test_save_and_load_roundtrip(store):
    await store.save(_profile())
    loaded = await store.get_by_app_name("Notepad")
    assert loaded is not None
    assert loaded.app_name == "Notepad"
    assert loaded.known_shortcuts[0].key == "Ctrl+S"


async def test_load_miss_returns_none(store):
    assert await store.get_by_app_name("不存在的软件") is None


async def test_l1_memory_cache_hit(store):
    await store.save(_profile())
    # 删除磁盘文件后仍能从 L1 命中
    for f in store.cache_dir.glob("*.json"):
        f.unlink()
    loaded = await store.get_by_app_name("Notepad")
    assert loaded is not None


async def test_l2_disk_load_new_instance(tmp_path):
    s1 = SoftwareProfileStore(cache_dir=str(tmp_path))
    await s1.save(_profile())
    # 新实例（L1 为空）→ 从 L2 磁盘加载
    s2 = SoftwareProfileStore(cache_dir=str(tmp_path))
    loaded = await s2.get_by_app_name("Notepad")
    assert loaded is not None


# ── 原子写与 .bak 回退 ──────────────────────────────────────────────

async def test_save_creates_bak_on_overwrite(store):
    await store.save(_profile())
    await store.save(_profile())  # 二次保存
    bak_files = list(store.cache_dir.glob("*.bak"))
    assert len(bak_files) == 1


async def test_no_tmp_file_left_after_save(store):
    await store.save(_profile())
    assert list(store.cache_dir.glob("*.tmp")) == []


# ── C07 schema 兼容策略 ─────────────────────────────────────────────

async def test_schema_minor_compatible(tmp_path):
    s1 = SoftwareProfileStore(cache_dir=str(tmp_path))
    await s1.save(_profile(schema="1.1"))
    s2 = SoftwareProfileStore(cache_dir=str(tmp_path))
    loaded = await s2.get_by_app_name("Notepad")
    assert loaded is not None  # minor 差异容忍


async def test_schema_major_incompatible_returns_none(tmp_path):
    s1 = SoftwareProfileStore(cache_dir=str(tmp_path))
    await s1.save(_profile(schema="2.0"))
    s2 = SoftwareProfileStore(cache_dir=str(tmp_path))
    loaded = await s2.get_by_app_name("Notepad")
    assert loaded is None  # major 差异视为失效


# ── TTL 失效 ────────────────────────────────────────────────────────

async def test_ttl_expired_returns_none(tmp_path):
    s1 = SoftwareProfileStore(cache_dir=str(tmp_path), ttl_seconds=3600)
    old = datetime.now() - timedelta(hours=2)
    await s1.save(_profile(inspected_at=old))
    s1.memory_cache.clear()  # 强制走磁盘
    loaded = await s1.get_by_app_name("Notepad")
    assert loaded is None


# ── 列表/导出/导入 ──────────────────────────────────────────────────

async def test_list_all(store):
    await store.save(_profile("Notepad"))
    await store.save(_profile("Calculator"))
    profiles = await store.list_all()
    assert len(profiles) == 2


async def test_export_and_import(store, tmp_path):
    await store.save(_profile())
    export_path = tmp_path / "exported" / "notepad_profile.json"
    profile = await store.get_by_app_name("Notepad")
    await store.export(profile, str(export_path))
    assert export_path.exists()

    imported = await store.import_from_file(str(export_path))
    assert imported.app_name == "Notepad"


# ── 文件名安全化 ────────────────────────────────────────────────────

def test_sanitize_name():
    assert _sanitize_name("Notepad") == "notepad"
    assert _sanitize_name("VS Code") == "vs_code"
    assert _sanitize_name("记事本") == "记事本"
    assert _sanitize_name("") == "unknown"


# ── ProfileLoader ───────────────────────────────────────────────────

async def test_loader_planning_raises_when_missing(store):
    loader = ProfileLoader(store)
    with pytest.raises(ProfileNotFoundException):
        await loader.load_for_planning("不存在的软件")


async def test_loader_planning_returns_summary(store):
    await store.save(_profile())
    loader = ProfileLoader(store)
    summary = await loader.load_for_planning("Notepad")
    assert summary.app_name == "Notepad"
    assert summary.element_count == 1


async def test_loader_execution_returns_element(store):
    await store.save(_profile())
    loader = ProfileLoader(store)
    element = await loader.load_for_execution("Notepad", "保存")
    assert element is not None
    assert element.name == "保存"


async def test_loader_execution_missing_profile_returns_none(store):
    loader = ProfileLoader(store)
    assert await loader.load_for_execution("不存在", "保存") is None


# ── v2.0 缺口 3：list_all L1 列表缓存 ────────────────────────────────


async def test_list_all_uses_l1_cache(store):
    """缺口 3：首次 list_all 读磁盘，第二次直接返回缓存"""
    await store.save(_profile("Notepad"))
    await store.save(_profile("Calculator"))

    # 首次调用（磁盘枚举）
    profiles1 = await store.list_all()
    assert len(profiles1) == 2

    # 第二次调用应命中缓存（验证 _list_cache 已填充）
    assert store._list_cache is not None
    profiles2 = await store.list_all()
    assert len(profiles2) == 2
    # 缓存返回的是同一对象引用
    assert profiles2 is store._list_cache


async def test_list_all_cache_invalidated_on_save(store):
    """缺口 3：save 后列表缓存应失效，list_all 重新读磁盘"""
    await store.save(_profile("Notepad"))

    # 填充缓存
    profiles1 = await store.list_all()
    assert len(profiles1) == 1
    assert store._list_cache is not None

    # save 应失效列表缓存
    await store.save(_profile("Calculator"))
    assert store._list_cache is None

    # 重新 list_all 应重新枚举
    profiles2 = await store.list_all()
    assert len(profiles2) == 2
