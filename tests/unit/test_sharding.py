"""单测：profile/shard_models.py + profile/sharding.py（docs/14 v2.0 分片与检索）。

覆盖验收标准（docs/14 §10）：目录读写往返、索引自愈、关键词打分排序、
预算截断、零命中降级、v1.x 单文件行为不变、migrate 往返一致、
迁移中断恢复、分片应用 list_all 可见性、意图长句（含噪声词）命中。
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from deskpilot.profile.models import (
    DragDescriptor,
    MenuPath,
    Shortcut,
    SoftwareProfile,
    UIAElement,
)
from deskpilot.profile.shard_models import (
    INDEX_FILE,
    ProfileShard,
    shard_filename,
    shard_id_from_filename,
)
from deskpilot.profile.sharding import (
    ShardedProfileStore,
    ShardRetriever,
    default_splitter,
    estimate_tokens,
    migrate_to_shards,
    tokenize_intent,
)
from deskpilot.profile.store import SoftwareProfileStore


def _big_profile(app_name="Photoshop"):
    """PS 量级模拟：图层/滤镜两域 + 顶级菜单 + 全局快捷键"""
    return SoftwareProfile(
        app_name=app_name,
        process_name="photoshop.exe",
        completeness=0.82,
        menu_structure=[
            MenuPath(path=["图层", "新建图层"], shortcut="Ctrl+Shift+N"),
            MenuPath(path=["图层", "图层排序"], shortcut="Ctrl+["),
            MenuPath(path=["滤镜", "模糊", "高斯模糊"]),
        ],
        known_shortcuts=[Shortcut(key="Ctrl+S", action="保存")],
        interactive_elements=[
            UIAElement(name="图层", control_type="ListItem", automation_id="lyr_item",
                       semantic_tag="layers/图层面板"),
            UIAElement(name="混合模式", control_type="ComboBox", automation_id="blend",
                       semantic_tag="layers/图层面板"),
            UIAElement(name="高斯模糊", control_type="MenuItem", automation_id="gauss",
                       semantic_tag="filters/滤镜"),
        ],
        drag_descriptors=[DragDescriptor(name="图层下移一层", intent="图层排序")],
    )


@pytest.fixture
def legacy_store(tmp_path):
    return SoftwareProfileStore(cache_dir=str(tmp_path), ttl_seconds=3600)


@pytest.fixture
def sharded_store(tmp_path):
    return ShardedProfileStore(cache_dir=str(tmp_path), ttl_seconds=3600)


# ── 模型层 ──────────────────────────────────────────────────────────


def test_shard_filename_mapping():
    assert shard_filename("layers") == "shard_layers.json"
    assert shard_id_from_filename("shard_layers.json") == "layers"
    assert shard_id_from_filename("core.json") is None


def test_shard_entry_count_and_experience():
    shard = ProfileShard(shard_id="x", known_shortcuts=[
        Shortcut(key="Ctrl+F", action="查找", source="learned")])
    assert shard.entry_count == 1
    assert shard.has_experience_entries
    assert not ProfileShard(shard_id="y").has_experience_entries


def test_has_experience_entries_includes_learned_drag():
    # docs/14 审查 M3-2：DragDescriptor.learned 也触发 TTL 豁免
    p = SoftwareProfile(app_name="X",
                        drag_descriptors=[DragDescriptor(name="d", source="learned")])
    assert p.has_experience_entries


# ── 分词与 token 估算 ──────────────────────────────────────────────


def test_tokenize_cjk_2gram():
    tokens = tokenize_intent("帮我把这个图层往下挪一层")
    assert "图层" in tokens  # 2-gram 命中（审查 S3-1）


def test_tokenize_ascii_and_mixed():
    tokens = tokenize_intent("save layer 2")
    assert "save" in tokens and "layer" in tokens


def test_estimate_tokens_cjk_not_halved():
    # CJK 1 字≈1 token，不再折半低估（审查 S3-2）
    assert estimate_tokens("图层面板") == 4
    assert estimate_tokens("abcd") == 1


# ── 拆分器 ─────────────────────────────────────────────────────────


def test_default_splitter_domains_and_core():
    core, shards = default_splitter(_big_profile())
    ids = {s.shard_id for s in shards}
    assert "layers" in ids and "filters" in ids
    # core：completeness 原值保留、菜单仅顶级骨架、域清单回填（审查 S1）
    assert core.completeness == 0.82
    assert all(len(mp.path) == 1 for mp in core.menu_structure)
    assert core.interactive_elements == []
    assert set(core.shard_domains) == ids
    # 全局快捷键留 core
    assert core.known_shortcuts[0].key == "Ctrl+S"
    # 元素按 semantic_tag 前缀归域
    layers = next(s for s in shards if s.shard_id == "layers")
    assert {el.automation_id for el in layers.interactive_elements} == {"lyr_item", "blend"}


# ── 迁移与存储 ──────────────────────────────────────────────────────


async def test_migrate_roundtrip_and_legacy_routing(legacy_store, sharded_store):
    await legacy_store.save(_big_profile())
    index = await migrate_to_shards("Photoshop", legacy_store=legacy_store,
                                    sharded_store=sharded_store)
    assert index is not None and len(index.shards) >= 2
    # 旧单文件改 .v1.bak（不静默删除）
    assert not legacy_store._path_for("Photoshop").exists()
    assert any(p.name.endswith(".v1.bak") for p in legacy_store.cache_dir.iterdir())
    # v1.x store 读路径路由到分片 core（docs/14 §7.1）
    fresh = SoftwareProfileStore(cache_dir=str(legacy_store.cache_dir), ttl_seconds=3600)
    core = await fresh.get_by_app_name("Photoshop")
    assert core is not None and core.completeness == 0.82


async def test_migrate_visible_in_list_all(legacy_store, sharded_store):
    await legacy_store.save(_big_profile())
    await legacy_store.save(SoftwareProfile(app_name="Notepad"))
    await migrate_to_shards("Photoshop", legacy_store=legacy_store,
                            sharded_store=sharded_store)
    fresh = SoftwareProfileStore(cache_dir=str(legacy_store.cache_dir), ttl_seconds=3600)
    apps = {p.app_name for p in await fresh.list_all()}
    assert apps == {"Photoshop", "Notepad"}  # 分片应用不丢、不重复


async def test_incomplete_migration_cleanup(tmp_path, sharded_store):
    # 目录存在但缺 core.json → 清理目录降级（docs/14 §8）
    d = sharded_store.dir_for("Broken")
    d.mkdir(parents=True)
    (d / "shard_x.json").write_text("{}", encoding="utf-8")
    assert await sharded_store.get_core("Broken") is None
    assert not d.exists()


async def test_index_self_heal(tmp_path, sharded_store):
    await legacy_save_and_migrate(tmp_path, sharded_store)
    (sharded_store.dir_for("Photoshop") / INDEX_FILE).unlink()
    index = await sharded_store.get_index("Photoshop")
    assert index is not None and len(index.shards) >= 2  # 从分片文件重建


async def test_save_routes_to_core_when_sharded(legacy_store, sharded_store):
    await legacy_store.save(_big_profile())
    await migrate_to_shards("Photoshop", legacy_store=legacy_store,
                            sharded_store=sharded_store)
    # 经 v1.x store 写回 → 落 core.json 而非单文件（审查 M1）
    core = await legacy_store.get_by_app_name("Photoshop")
    core.title_pattern = "* - Photoshop"
    await legacy_store.save(core)
    assert not legacy_store._path_for("Photoshop").exists()
    # 新实例验证（L1 缓存为实例级，与 v1.x store 口径一致）
    fresh = ShardedProfileStore(cache_dir=str(legacy_store.cache_dir), ttl_seconds=3600)
    reloaded = await fresh.get_core("Photoshop")
    assert reloaded is not None and reloaded.title_pattern == "* - Photoshop"


async def test_aggregated_ttl_exemption(tmp_path, sharded_store):
    # 任一分片含 learned → 整体豁免 TTL（docs/14 §7.3）
    stale = datetime.now() - timedelta(hours=24)
    profile = _big_profile()
    profile.inspected_at = stale
    profile.known_shortcuts[0].source = "learned"  # 会随拆分进分片或 core
    store = SoftwareProfileStore(cache_dir=str(tmp_path), ttl_seconds=60)
    sharded = ShardedProfileStore(cache_dir=str(tmp_path), ttl_seconds=60)
    await store.save(profile)
    await migrate_to_shards("Photoshop", legacy_store=store, sharded_store=sharded)
    assert await sharded.get_core("Photoshop") is not None


# ── 检索 ────────────────────────────────────────────────────────────


async def _migrated(tmp_path, sharded_store):
    store = SoftwareProfileStore(cache_dir=str(tmp_path), ttl_seconds=3600)
    await store.save(_big_profile())
    await migrate_to_shards("Photoshop", legacy_store=store, sharded_store=sharded_store)
    return sharded_store


async def test_retrieve_hits_layers_shard(tmp_path, sharded_store):
    store = await _migrated(tmp_path, sharded_store)
    result = await ShardRetriever(store).retrieve("Photoshop", "图层排序", 2000)
    assert not result.retrieval_miss
    assert "layers" in result.shard_ids
    assert result.budget_used <= 2000


async def test_retrieve_long_sentence_intent(tmp_path, sharded_store):
    # 验收标准 4：含噪声词的长句意图命中（审查 S3-1 用例）
    store = await _migrated(tmp_path, sharded_store)
    result = await ShardRetriever(store).retrieve(
        "Photoshop", "帮我把这个图层往下挪一层", 2000)
    assert "layers" in result.shard_ids


async def test_retrieve_zero_hit_miss(tmp_path, sharded_store):
    store = await _migrated(tmp_path, sharded_store)
    result = await ShardRetriever(store).retrieve("Photoshop", "完全无关的意图xyz", 2000)
    assert result.retrieval_miss
    assert result.digest  # L0 摘要仍注入（交接契约，§6.4）
    assert result.operations == []


async def test_retrieve_budget_truncation(tmp_path, sharded_store):
    store = await _migrated(tmp_path, sharded_store)
    # 极小预算：至少保底注入 top-1 分片（截断到 top-20 元素）
    result = await ShardRetriever(store).retrieve("Photoshop", "图层 滤镜", 10)
    assert len(result.shard_ids) >= 1


async def test_build_llm_context_shape(tmp_path, sharded_store):
    store = await _migrated(tmp_path, sharded_store)
    ctx = await store.build_llm_context("Photoshop", "图层排序", 2000)
    assert {"digest", "operations", "budget_used", "retrieval_miss", "shard_ids"} <= ctx.keys()
    assert ctx["operations"]


async def test_build_execution_view_finds_domain_element(tmp_path, sharded_store):
    # L2 钻取：执行视图合成后四策略可命中域内元素（docs/14 §6.3）
    store = await _migrated(tmp_path, sharded_store)
    view = await store.build_execution_view("Photoshop", "混合模式")
    assert view is not None
    assert any(el.automation_id == "blend" for el in view.interactive_elements)


async def test_v1_single_file_behavior_unchanged(legacy_store):
    # v1.x 单文件：无目录则行为零变化
    await legacy_store.save(SoftwareProfile(app_name="Notepad"))
    loaded = await legacy_store.get_by_app_name("Notepad")
    assert loaded is not None and loaded.schema_version == "1.3"
    assert len(await legacy_store.list_all()) == 1


async def legacy_save_and_migrate(tmp_path, sharded_store):
    store = SoftwareProfileStore(cache_dir=str(tmp_path), ttl_seconds=3600)
    await store.save(_big_profile())
    await migrate_to_shards("Photoshop", legacy_store=store, sharded_store=sharded_store)
