"""SoftwareProfileStore：Profile 存储与三层缓存（docs/02 §9 / docs/05 §3）。

统一口径（docs/02 §9）：JSON 文件 ~/.deskpilot/profiles/<app_name>.json，
pydantic v2 序列化，原子写（tmp→rename）+ .bak 回退。
L1 内存 <10ms / L2 磁盘 ~50ms / L3 远程（14 天内不实现，返回 None）。

schema_version 兼容策略（C07）：
- minor 差异（1.0→1.1）：pydantic extra=ignore 容忍加载
- major 差异（1.x→2.0）：is_schema_compatible=False → 视为失效返回 None（触发重探）
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from deskpilot.config import get_settings
from deskpilot.exceptions import ProfileNotFoundException
from deskpilot.profile.models import SoftwareProfile

logger = logging.getLogger(__name__)


def _sanitize_name(app_name: str) -> str:
    """文件名安全化（docs/02 §9 约定：<app_name 小写安全化>.json）"""
    return re.sub(r"[^a-z0-9_\u4e00-\u9fff-]", "_", app_name.strip().lower()) or "unknown"


class SoftwareProfileStore:
    """SoftwareProfile 存储（签名依据 docs/05 §3.1）"""

    def __init__(self, cache_dir: Optional[str] = None, ttl_seconds: Optional[int] = None):
        settings = get_settings()
        self.cache_dir = Path(cache_dir or settings.profile_cache_dir).expanduser()
        self.ttl_seconds = ttl_seconds if ttl_seconds is not None else settings.profile_ttl_seconds
        self.memory_cache: dict[str, SoftwareProfile] = {}
        # v2.0 缺口 3：list_all 的 L1 列表缓存（避免每次磁盘枚举）
        self._list_cache: Optional[list[SoftwareProfile]] = None

    # ── 分层读取 ─────────────────────────────────────────────────────

    async def get_by_app_name(self, app_name: str) -> Optional[SoftwareProfile]:
        """按应用名分层获取 Profile（L1→L2→L3）；失效/未命中返回 None

        v2.0 分片路由（docs/14 §7.1）：发现同名分片目录 → 委托
        ShardedProfileStore 读 core（目录优先，同名单文件视为迁移残留）。
        """
        key = app_name.strip()

        # L1 内存
        cached = self.memory_cache.get(key)
        if cached is not None and self._is_fresh(cached):
            return cached

        # 分片目录形态探测（docs/14 R1：布局与 schema 解耦）
        if (self.cache_dir / _sanitize_name(key)).is_dir():
            from deskpilot.profile.sharding import ShardedProfileStore
            sharded = ShardedProfileStore(cache_dir=str(self.cache_dir),
                                          ttl_seconds=self.ttl_seconds)
            core = await sharded.get_core(key)
            if core is not None:
                self.memory_cache[key] = core
            return core

        # L2 磁盘
        path = self._path_for(key)
        if path.exists():
            profile = self._load_from_disk(path)
            if profile is not None:
                self.memory_cache[key] = profile
                return profile

        # L3 远程（社区共享，14 天内不实现）
        return await self._fetch_remote(key)

    async def save(self, profile: SoftwareProfile) -> None:
        """保存 Profile：L1 内存 + L2 磁盘（原子写 tmp→rename，旧版 .bak 回退）

        分片路由（docs/14 §7.1 审查 M1）：同名分片目录存在时写 core，
        不允许写回单文件造成双份数据发散。
        v1.7 增强：保存前执行去重守卫。
        """
        # ── v1.7 去重守卫 ─
        from deskpilot.profile.merger import _dedup_elements
        _dedup_elements(profile)

        if (self.cache_dir / _sanitize_name(profile.app_name.strip())).is_dir():
            from deskpilot.profile.sharding import ShardedProfileStore
            sharded = ShardedProfileStore(cache_dir=str(self.cache_dir),
                                          ttl_seconds=self.ttl_seconds)
            await sharded.save_core(profile)
            self.memory_cache[profile.app_name.strip()] = profile
            self._list_cache = None  # v2.0 缺口 3：分片路径也失效列表缓存
            return

        # v2.0 缺口 3：save 时失效列表缓存
        self._list_cache = None
        self.memory_cache[profile.app_name.strip()] = profile
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._path_for(profile.app_name)
        tmp = path.with_suffix(".json.tmp")
        payload = profile.model_dump_json(indent=2)
        tmp.write_text(payload, encoding="utf-8")
        if path.exists():
            bak = path.with_suffix(".json.bak")
            try:
                os.replace(path, bak)
            except OSError as e:
                logger.warning("备份旧 Profile 失败: %s", e)
        os.replace(tmp, path)  # 原子替换，中途失败不留坏文件
        logger.info("Profile 已保存: %s", path)

    async def list_all(self) -> list[SoftwareProfile]:
        """列出磁盘上所有 Profile（解析失败的跳过）

        v2.0 缺口 3：L1 列表缓存快路径——首次读磁盘后缓存，save 时失效。
        分片聚合（docs/14 §7.1 审查 M1）：目录形态以 core.json 代表该应用，
        保证 manager 应用发现 / CLI list / MCP 列表不丢应用。
        """
        # L1 列表缓存快路径
        if self._list_cache is not None:
            return self._list_cache
        if not self.cache_dir.exists():
            return []
        profiles: list[SoftwareProfile] = []
        sharded_apps: set[str] = set()
        # 目录形态（layout 2.0）
        for d in sorted(self.cache_dir.iterdir()):
            if d.is_dir() and (d / "core.json").exists():
                from deskpilot.profile.sharding import ShardedProfileStore
                sharded = ShardedProfileStore(cache_dir=str(self.cache_dir),
                                              ttl_seconds=self.ttl_seconds)
                core = await sharded.get_core(d.name)
                if core is not None:
                    profiles.append(core)
                    sharded_apps.add(_sanitize_name(core.app_name))
        # 单文件形态（跳过已被分片目录覆盖的同名应用）
        for path in sorted(self.cache_dir.glob("*.json")):
            if path.stem in sharded_apps:
                continue
            profile = self._load_from_disk(path)
            if profile is not None:
                profiles.append(profile)
        # 回填 L1 列表缓存
        self._list_cache = profiles
        return profiles

    async def export(self, profile: SoftwareProfile, output_path: str) -> None:
        """导出 Profile 为 JSON 文件（社区共享）"""
        out = Path(output_path).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(profile.model_dump_json(indent=2), encoding="utf-8")

    async def import_from_file(self, file_path: str) -> SoftwareProfile:
        """从 JSON 文件导入 Profile 并入库"""
        path = Path(file_path).expanduser()
        profile = SoftwareProfile.model_validate_json(path.read_text(encoding="utf-8"))
        await self.save(profile)
        return profile

    # ── 内部 ─────────────────────────────────────────────────────────

    def _path_for(self, app_name: str) -> Path:
        return self.cache_dir / f"{_sanitize_name(app_name)}.json"

    def _load_from_disk(self, path: Path) -> Optional[SoftwareProfile]:
        try:
            profile = SoftwareProfile.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("Profile 解析失败（跳过）: %s: %s", path.name, e)
            return None
        if not profile.is_schema_compatible:
            logger.warning("Profile schema 不兼容（major 差异，视为失效）: %s", path.name)
            return None
        if not self._is_fresh(profile):
            logger.info("Profile TTL 过期（视为失效，将触发重探）: %s", path.name)
            return None
        return profile

    def _is_fresh(self, profile: SoftwareProfile) -> bool:
        """TTL 新鲜度检查（inspected_at + ttl > now）

        经验沉淀豁免（docs/12 §5.4）：含 learned/candidate 条目的 Profile
        不受 TTL 整体淘汰——学习行为不应被探查时间戳连坐淘汰。
        """
        if profile.has_experience_entries:
            return True
        if self.ttl_seconds <= 0:
            return True
        inspected = profile.inspected_at
        if inspected.tzinfo is not None:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            inspected = inspected.replace(tzinfo=None)
        else:
            now = datetime.now()
        return (now - inspected).total_seconds() < self.ttl_seconds

    async def _fetch_remote(self, app_name: str) -> Optional[SoftwareProfile]:
        """L3 远程社区共享（docs/15 + docs/18 多后端路由）。

        按 registry_backend 配置分发到 LocalDirRegistry / GitHubRegistry。
        链路：检索 manifest → sha256 完整性校验 → ed25519 验签（M4）→
        schema 兼容判定 → 安全处置（来源降权 + 动作白名单 + 元素上限）→ 落盘 L2。
        任何失败均静默返回 None，回退本地探查链路。
        """
        settings = get_settings()
        if not settings.registry_enabled:
            return None
        try:
            from deskpilot.profile.registry import (
                get_registry_backend,
                secure_remote_profile,
            )
            from deskpilot.profile.signing import verify_or_reject

            registry = get_registry_backend()
            entry = registry.search(app_name)
            if entry is None:
                return None
            payload = registry.download(entry)
            if payload is None:
                return None  # sha256 校验失败/文件缺失，视为未命中
            # M4 验签：require_signature=True 时未签名/验签失败拒绝加载
            if not verify_or_reject(payload, entry.signature or None):
                logger.warning("L3 远程 Profile 验签失败，拒绝加载: %s", app_name)
                return None
            profile = SoftwareProfile.model_validate_json(payload)
            if not profile.is_schema_compatible:
                logger.warning("L3 远程 Profile schema 不兼容（%s），回退本地探查: %s",
                               profile.schema_version, app_name)
                return None
            profile = secure_remote_profile(profile)
            profile.inspected_at = datetime.now()  # 下载时刻为 TTL 基准
            await self.save(profile)  # 落盘 L1/L2，后续访问直接命中
            logger.info("L3 命中：已下载社区 Profile %s rev=%d（backend=%s, signed=%s）",
                        profile.app_name, entry.profile_revision,
                        type(registry).__name__, bool(entry.signature))
            return profile
        except Exception as e:
            logger.warning("L3 拉取失败（回退本地探查）: %s", e)
            return None


class ProfileLoader:
    """Profile 加载器：控制加载时机（docs/02 §1.3.1）"""

    def __init__(self, profile_store: SoftwareProfileStore):
        self.profile_store = profile_store

    async def load_for_planning(self, app_name: str):
        """任务规划前加载 ActionSpaceSummary；未命中抛 ProfileNotFoundException"""
        from deskpilot.profile.consumer import ProfileConsumer

        profile = await self.profile_store.get_by_app_name(app_name)
        if profile is None:
            raise ProfileNotFoundException(f"未找到 {app_name} 的 SoftwareProfile",
                                           context={"app_name": app_name})
        return ProfileConsumer(profile).get_action_space_summary()

    async def load_for_execution(self, app_name: str, action_intent: str):
        """执行时按需加载目标元素；Profile/元素缺失返回 None（调用方降级）

        分片分支（docs/14 §6.3）：目录形态应用按意图先检索命中分片，
        在 core+命中分片合成视图上做四策略查找。
        """
        from deskpilot.profile.consumer import ProfileConsumer

        if (self.profile_store.cache_dir / _sanitize_name(app_name.strip())).is_dir():
            from deskpilot.profile.sharding import ShardedProfileStore
            sharded = ShardedProfileStore(cache_dir=str(self.profile_store.cache_dir),
                                          ttl_seconds=self.profile_store.ttl_seconds)
            view = await sharded.build_execution_view(app_name, action_intent)
            if view is None:
                return None
            return ProfileConsumer(view).get_element_for_action(action_intent)

        profile = await self.profile_store.get_by_app_name(app_name)
        if profile is None:
            return None
        return ProfileConsumer(profile).get_element_for_action(action_intent)
