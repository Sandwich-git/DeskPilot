"""SoftwareProfile v2.0 分片存储与语义检索（docs/14 §4/§6/§7）。

核心口径：
- 布局与 schema 解耦（R1）：分片目录由本模块处理，v1.x 单文件行为不变
- 零外部依赖检索：CJK 2-gram 分词 + 关键词打分（docs/14 §6.1），scorer 钩子预留嵌入
- token 预算：CJK×1 + ASCII÷4（docs/14 §6.1 审查修订口径）
- 聚合 TTL 豁免：任一 index entry has_learned → 整体豁免（docs/14 §7.3）
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from deskpilot.config import get_settings
from deskpilot.profile.models import MenuPath, SoftwareProfile, UIAElement
from deskpilot.profile.shard_models import (
    CORE_FILE,
    INDEX_FILE,
    MAX_SHARD_ENTRIES,
    ProfileShard,
    ShardIndex,
    ShardIndexEntry,
    shard_filename,
    shard_id_from_filename,
)

logger = logging.getLogger(__name__)

# 嵌入打分钩子类型：(intent, entry) -> score（docs/14 §6.5，默认不启用）
Scorer = Callable[[str, ShardIndexEntry], float]

_TOKEN_SPLIT = re.compile(r"[^\w\u4e00-\u9fff]+")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")


@dataclass
class RetrievalResult:
    """检索结果（docs/14 §6.2 三级注入的 L0+L1 载荷）"""
    digest: str = ""                        # L0 摘要（域目录 + 全局快捷键 top-10）
    operations: list[dict] = field(default_factory=list)  # L1 命中分片的可用操作
    budget_used: int = 0                    # 已用 token（估算）
    retrieval_miss: bool = False            # 零命中标记（JIT 回填交接契约，§6.4）
    shard_ids: list[str] = field(default_factory=list)


# ── token 估算与分词（docs/14 §6.1）─────────────────────────────────


def estimate_tokens(text: str) -> int:
    """token 估算：CJK 字符×1 + ASCII 长度÷4（审查 S3-2 口径）"""
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    ascii_len = len(text) - cjk
    return cjk + ascii_len // 4


def tokenize_intent(intent: str) -> list[str]:
    """意图分词：空白/标点切分 + 连续 CJK 段字符 2-gram（审查 S3-1）"""
    tokens: list[str] = []
    for part in _TOKEN_SPLIT.split(intent or ""):
        if not part:
            continue
        if _CJK_RUN.fullmatch(part):
            # 纯 CJK 段：整段保留 + 2-gram
            if len(part) >= 2:
                tokens.extend(part[i:i + 2] for i in range(len(part) - 1))
            else:
                tokens.append(part)
        else:
            tokens.append(part)
            # 混合段内的 CJK 子串也做 2-gram
            for run in _CJK_RUN.findall(part):
                if len(run) >= 2:
                    tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


def _keyword_score(tokens: list[str], intent: str, entry: ShardIndexEntry) -> float:
    """关键词打分（docs/14 §6.1）：keyword/tag +2.0、title +3.0、子串兜底 +1.5"""
    from deskpilot.profile.consumer import fuzzy_match

    score = 0.0
    pool = {k.lower() for k in entry.keywords} | {t.lower() for t in entry.semantic_tags}
    for tok in tokens:
        if tok.lower() in pool:
            score += 2.0
    title = entry.title or ""
    for tok in tokens:
        if len(tok) >= 2 and tok.lower() in title.lower():
            score += 3.0
            break
    if fuzzy_match(intent, title) or any(fuzzy_match(intent, k) for k in entry.keywords):
        score += 1.5
    return score


# ── 分片存储 ────────────────────────────────────────────────────────


def _sanitize_name(app_name: str) -> str:
    """与 store.py 同名同口径（文件名安全化）"""
    return re.sub(r"[^a-z0-9_\u4e00-\u9fff-]", "_", app_name.strip().lower()) or "unknown"


class ShardedProfileStore:
    """v2.0 分片目录存储（docs/14 §4）：<dir>/core.json + index.json + shard_*.json"""

    def __init__(self, cache_dir: Optional[str] = None, ttl_seconds: Optional[int] = None):
        settings = get_settings()
        self.cache_dir = Path(cache_dir or settings.profile_cache_dir).expanduser()
        self.ttl_seconds = ttl_seconds if ttl_seconds is not None else settings.profile_ttl_seconds
        self.memory_cache: dict[str, SoftwareProfile] = {}

    def dir_for(self, app_name: str) -> Path:
        return self.cache_dir / _sanitize_name(app_name.strip())

    def is_sharded(self, app_name: str) -> bool:
        """目录形态探测（store.py 路由依据）"""
        return self.dir_for(app_name).is_dir()

    # ── 读取 ─────────────────────────────────────────────────────────

    async def get_core(self, app_name: str) -> Optional[SoftwareProfile]:
        """加载 core.json；不完整迁移（无 core）按 §8 清理降级"""
        key = app_name.strip()
        cached = self.memory_cache.get(key)
        if cached is not None and self._is_fresh(cached, app_name):
            return cached

        d = self.dir_for(key)
        core_path = d / CORE_FILE
        if not core_path.exists():
            if d.is_dir():
                logger.warning("不完整迁移（缺 core.json），清理目录降级: %s", d.name)
                shutil.rmtree(d, ignore_errors=True)
            return None
        try:
            profile = SoftwareProfile.model_validate_json(core_path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("core.json 解析失败: %s: %s", d.name, e)
            return None
        if not profile.is_schema_compatible:
            logger.warning("core.json schema 不兼容（major 差异）: %s", d.name)
            return None
        if not self._is_fresh(profile, app_name):
            return None
        self.memory_cache[key] = profile
        return profile

    async def get_index(self, app_name: str) -> Optional[ShardIndex]:
        """加载 index.json；缺失时从 shard_*.json 重建（自愈，docs/14 §8）"""
        d = self.dir_for(app_name.strip())
        index_path = d / INDEX_FILE
        if index_path.exists():
            try:
                return ShardIndex.model_validate_json(index_path.read_text(encoding="utf-8"))
            except Exception as e:
                logger.warning("index.json 解析失败，尝试重建: %s: %s", d.name, e)
        # 自愈重建
        entries: list[ShardIndexEntry] = []
        for path in sorted(d.glob("shard_*.json")):
            shard = self._read_shard_file(path)
            if shard is not None:
                entries.append(_index_entry_from_shard(shard))
        if not entries and not index_path.exists():
            return None
        index = ShardIndex(app_name=app_name.strip(), shards=entries)
        self._atomic_write(index_path, index.model_dump_json(indent=2))
        logger.info("index.json 已自愈重建: %s（%d 分片）", d.name, len(entries))
        return index

    async def get_shard(self, app_name: str, shard_id: str) -> Optional[ProfileShard]:
        shard = self._read_shard_file(self.dir_for(app_name.strip()) / shard_filename(shard_id))
        if shard is None:
            logger.warning("分片缺失或损坏（跳过，触发该域重探）: %s/%s", app_name, shard_id)
        return shard

    def _read_shard_file(self, path: Path) -> Optional[ProfileShard]:
        if not path.exists():
            return None
        try:
            return ProfileShard.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("分片解析失败: %s: %s", path.name, e)
            return None

    # ── 写入 ─────────────────────────────────────────────────────────

    async def save_core(self, core: SoftwareProfile) -> None:
        """core 原子写（tmp→rename + .bak，与既有 store 口径一致）"""
        d = self.dir_for(core.app_name)
        d.mkdir(parents=True, exist_ok=True)
        self._atomic_write(d / CORE_FILE, core.model_dump_json(indent=2))
        self.memory_cache[core.app_name.strip()] = core

    async def save_sharded(self, core: SoftwareProfile, shards: list[ProfileShard]) -> ShardIndex:
        """全量写：先分片、再 index、最后 core（core 落盘即迁移完成标记）"""
        d = self.dir_for(core.app_name)
        d.mkdir(parents=True, exist_ok=True)
        # 悬空分片清理（index 为准，docs/14 §8）
        valid_ids = {s.shard_id for s in shards}
        for path in d.glob("shard_*.json"):
            sid = shard_id_from_filename(path.name)
            if sid and sid not in valid_ids:
                path.unlink(missing_ok=True)
        for shard in shards:
            self._atomic_write(d / shard_filename(shard.shard_id),
                               shard.model_dump_json(indent=2))
        index = ShardIndex(app_name=core.app_name,
                           shards=[_index_entry_from_shard(s) for s in shards])
        self._atomic_write(d / INDEX_FILE, index.model_dump_json(indent=2))
        await self.save_core(core)
        return index

    def _atomic_write(self, path: Path, payload: str) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        if path.exists():
            try:
                os.replace(path, path.with_suffix(path.suffix + ".bak"))
            except OSError as e:
                logger.warning("备份旧文件失败: %s", e)
        os.replace(tmp, path)

    # ── TTL（聚合豁免，docs/14 §7.3）────────────────────────────────

    def _is_fresh(self, core: SoftwareProfile, app_name: str) -> bool:
        if self.ttl_seconds <= 0:
            return True
        if core.has_experience_entries:
            return True
        # 聚合豁免：任一分片含 learned → 整体豁免
        index_path = self.dir_for(app_name.strip()) / INDEX_FILE
        if index_path.exists():
            try:
                index = ShardIndex.model_validate_json(index_path.read_text(encoding="utf-8"))
                if index.has_experience_entries:
                    return True
            except Exception:
                pass
        inspected = core.inspected_at
        if inspected.tzinfo is not None:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            inspected = inspected.replace(tzinfo=None)
        else:
            now = datetime.now()
        return (now - inspected).total_seconds() < self.ttl_seconds

    # ── LLM 上下文注入（docs/14 §6.2/§6.3）─────────────────────────

    async def apply_annotations(self, app_name: str,
                                annotations: dict[str, str]) -> int:
        """分片型 Profile 的标注回写（deskpilot_annotate 分片分支）：
        逐分片应用 semantic_tag，命中即回写分片并重建 index"""
        from deskpilot.profile.merger import apply_annotations as _apply

        index = await self.get_index(app_name)
        if index is None:
            return 0
        total = 0
        updated: list[ProfileShard] = []
        for entry in index.shards:
            shard = await self.get_shard(app_name, entry.shard_id)
            if shard is None:
                continue
            hit = _apply(shard, annotations)
            if hit:
                shard.updated_at = datetime.now()
                self._atomic_write(self.dir_for(app_name) / shard_filename(shard.shard_id),
                                   shard.model_dump_json(indent=2))
                total += hit
            updated.append(shard)
        if total and updated:
            new_index = ShardIndex(app_name=app_name,
                                   shards=[_index_entry_from_shard(s) for s in updated])
            self._atomic_write(self.dir_for(app_name) / INDEX_FILE,
                               new_index.model_dump_json(indent=2))
        return total

    async def build_llm_context(self, app_name: str, intent: str,
                                budget_tokens: int = 2000) -> dict:
        """三级注入入口：返回 digest/operations/budget_used/retrieval_miss"""
        result = await ShardRetriever(self).retrieve(app_name, intent, budget_tokens)
        return {
            "digest": result.digest,
            "operations": result.operations,
            "budget_used": result.budget_used,
            "retrieval_miss": result.retrieval_miss,
            "shard_ids": result.shard_ids,
        }

    async def build_execution_view(self, app_name: str, intent: str) -> Optional[SoftwareProfile]:
        """执行路径合成视图（docs/14 §6.3）：core + 意图命中分片，供四策略查找"""
        core = await self.get_core(app_name)
        if core is None:
            return None
        result = await ShardRetriever(self).retrieve(app_name, intent, budget_tokens=1 << 30)
        view = core.model_copy(deep=True)
        seen = {el.automation_id or el.fallback_id for el in view.interactive_elements}
        for sid in result.shard_ids:
            shard = await self.get_shard(app_name, sid)
            if shard is None:
                continue
            for el in shard.interactive_elements:
                key = el.automation_id or el.fallback_id
                if key not in seen:
                    view.interactive_elements.append(el)
                    seen.add(key)
            view.menu_structure.extend(shard.menu_structure)
            view.known_shortcuts.extend(shard.known_shortcuts)
            view.drag_descriptors.extend(shard.drag_descriptors)
            view.scroll_descriptors.extend(shard.scroll_descriptors)
        return view


# ── 检索器 ──────────────────────────────────────────────────────────


class ShardRetriever:
    """按意图检索分片并打包到 token 预算（docs/14 §6.1）"""

    def __init__(self, store: ShardedProfileStore, scorer: Optional[Scorer] = None):
        self.store = store
        self.scorer = scorer  # 嵌入打分钩子；缺省用关键词打分

    async def retrieve(self, app_name: str, intent: str,
                       budget_tokens: int = 2000) -> RetrievalResult:
        core = await self.store.get_core(app_name)
        index = await self.store.get_index(app_name)
        if core is None or index is None:
            return RetrievalResult(retrieval_miss=True)

        digest = self._build_digest(core, index)
        used = estimate_tokens(digest)

        # 打分排序
        tokens = tokenize_intent(intent)
        scored: list[tuple[float, ShardIndexEntry]] = []
        for entry in index.shards:
            score = (self.scorer(intent, entry) if self.scorer
                     else _keyword_score(tokens, intent, entry))
            if score > 0:
                scored.append((score, entry))
        scored.sort(key=lambda x: -x[0])

        result = RetrievalResult(digest=digest, budget_used=used,
                                 retrieval_miss=not scored)
        if not scored:
            return result

        # 贪心打包：超预算跳过后续分片；top-1 分片强制保底（截断到 top-20 元素，
        # 哪怕超预算，docs/14 §8）
        for rank, (_, entry) in enumerate(scored):
            shard = await self.store.get_shard(app_name, entry.shard_id)
            if shard is None:
                continue
            ops = _summarize_shard_operations(shard)
            ops_tokens = estimate_tokens(json.dumps(ops, ensure_ascii=False))
            if used + ops_tokens > budget_tokens:
                if rank > 0:
                    continue
                ops = ops[:20]  # 保底截断
                ops_tokens = estimate_tokens(json.dumps(ops, ensure_ascii=False))
                result.operations.extend(ops)
                result.shard_ids.append(entry.shard_id)
                used += ops_tokens
                result.budget_used = used
                break
            result.operations.extend(ops)
            result.shard_ids.append(entry.shard_id)
            used += ops_tokens
            result.budget_used = used
            if used >= budget_tokens:
                break
        return result

    @staticmethod
    def _build_digest(core: SoftwareProfile, index: ShardIndex) -> str:
        """L0 摘要：域目录 + 全局快捷键 top-10（docs/14 §6.2）"""
        lines = [f"应用: {core.app_name}（功能域: {len(index.shards)} 个）"]
        for e in index.shards:
            kw = "、".join(e.keywords[:5])
            lines.append(f"- {e.title}（{e.shard_id}）: {kw}（{e.entry_count} 条目）")
        for sc in core.known_shortcuts[:10]:
            lines.append(f"快捷键: {sc.key} → {sc.action}")
        return "\n".join(lines)


def _index_entry_from_shard(shard: ProfileShard) -> ShardIndexEntry:
    return ShardIndexEntry(
        shard_id=shard.shard_id,
        title=shard.domain_title or shard.shard_id,
        keywords=shard.keywords,
        semantic_tags=sorted({el.semantic_tag for el in shard.interactive_elements
                              if el.semantic_tag}),
        entry_count=shard.entry_count,
        has_learned=shard.has_experience_entries,
        updated_at=shard.updated_at,
    )


def _summarize_shard_operations(shard: ProfileShard) -> list[dict]:
    """分片 → 可用操作清单（形态对齐 ProfileConsumer.get_action_space_summary）"""
    ops: list[dict] = []
    for mp in shard.menu_structure:
        ops.append({
            "name": "→".join(mp.path),
            "intent": mp.path[-1] if mp.path else "",
            "access_method": "shortcut" if mp.shortcut else "menu",
            "path": mp.path,
            "shortcut": mp.shortcut,
            "confidence": mp.confidence,
        })
    for sc in shard.known_shortcuts:
        ops.append({
            "name": sc.action, "intent": sc.action,
            "access_method": "shortcut", "shortcut": sc.key,
            "confidence": 1.0 if sc.is_available else 0.5,
        })
    for el in shard.interactive_elements:
        if el.control_type in ("Button", "ToggleButton") and el.name:
            ops.append({
                "name": el.name, "intent": el.name,
                "access_method": "direct_click",
                "element_id": el.automation_id,
                "confidence": 0.9 if el.is_enabled else 0.5,
            })
    for dd in shard.drag_descriptors:
        ops.append({
            "name": dd.name, "intent": dd.intent or dd.name,
            "access_method": "drag", "confidence": dd.confidence,
        })
    return ops


# ── 拆分与迁移（docs/14 §7.2）───────────────────────────────────────

_MISC_DOMAIN = "misc"


def _domain_of_element(el: UIAElement) -> str:
    """元素归域：semantic_tag 前缀优先（审查 S2-2：与菜单规则交叉时 semantic_tag 优先）"""
    if el.semantic_tag:
        return re.sub(r"[^\w\u4e00-\u9fff-]", "_",
                      el.semantic_tag.split("/")[0].strip()) or _MISC_DOMAIN
    return _MISC_DOMAIN


def default_splitter(profile: SoftwareProfile) -> tuple[SoftwareProfile, list[ProfileShard]]:
    """默认拆分器：元素按 semantic_tag 前缀、菜单按顶级路径聚类（docs/14 §7.2）

    core 保留：身份/launch/全局快捷键/顶级菜单骨架/functional_regions（全局引用键）/
    calibration；completeness、coverage 原值保留（全局口径，审查 S1）。
    """
    domains: dict[str, dict] = {}

    def bucket(domain: str) -> dict:
        if domain not in domains:
            domains[domain] = {"elements": [], "menus": [], "seen": set()}
        return domains[domain]

    # 元素归域（唯一键去重）
    seen_keys: set[str] = set()
    for el in profile.interactive_elements:
        key = el.automation_id or el.fallback_id
        if key in seen_keys:
            continue
        seen_keys.add(key)
        b = bucket(_domain_of_element(el))
        b["elements"].append(el)
        b["seen"].add(key)

    # 菜单归域（顶级路径；叶子元素已在对应域则跟随元素域）
    top_menus: set[str] = set()
    for mp in profile.menu_structure:
        if not mp.path:
            continue
        top = re.sub(r"[^\w\u4e00-\u9fff-]", "_", mp.path[0].strip()) or _MISC_DOMAIN
        top_menus.add(top)
        b = bucket(top)
        b["menus"].append(mp)

    # 拖拽/滚动描述归 misc（域归属由 JIT/人工细化）
    if profile.drag_descriptors or profile.scroll_descriptors:
        b = bucket(_MISC_DOMAIN)
        b["drag"] = list(profile.drag_descriptors)
        b["scroll"] = list(profile.scroll_descriptors)

    # 组装分片（超 MAX_SHARD_ENTRIES 拆分即新 shard_id）
    shards: list[ProfileShard] = []
    for domain in sorted(domains):
        b = domains[domain]
        elements: list[UIAElement] = b["elements"]
        menus: list[MenuPath] = b["menus"]
        if not elements and not menus:
            continue
        chunks = [elements[i:i + MAX_SHARD_ENTRIES]
                  for i in range(0, max(len(elements), 1), MAX_SHARD_ENTRIES)]
        for idx, chunk in enumerate(chunks):
            shard_id = domain if idx == 0 else f"{domain}_{idx + 1}"
            shards.append(ProfileShard(
                shard_id=shard_id,
                domain_title=domain,
                keywords=sorted({el.name for el in chunk if el.name})[:10],
                interactive_elements=chunk,
                menu_structure=menus if idx == 0 else [],
                drag_descriptors=b.get("drag", []) if idx == 0 else [],
                scroll_descriptors=b.get("scroll", []) if idx == 0 else [],
            ))

    # core：精简填充（completeness/coverage 原值保留）
    core = profile.model_copy(deep=True)
    core.menu_structure = [MenuPath(path=[t]) for t in sorted(top_menus)]
    core.interactive_elements = []
    core.drag_descriptors = []
    core.scroll_descriptors = []
    core.virtualized_containers = []
    core.shard_domains = [s.shard_id for s in shards]
    return core, shards


async def migrate_to_shards(app_name: str,
                            legacy_store=None,
                            sharded_store: Optional[ShardedProfileStore] = None,
                            splitter=default_splitter) -> Optional[ShardIndex]:
    """v1.x 单文件 → v2.0 分片目录（显式触发，docs/14 §7.2）

    顺序：写分片 → 写 index → 写 core（core 落盘即完成标记）→ 旧单文件改 .v1.bak。
    中断时目录缺 core，读取端按不完整迁移清理降级（docs/14 §8）。
    """
    if legacy_store is None:
        from deskpilot.profile.store import SoftwareProfileStore
        legacy_store = SoftwareProfileStore()
    sharded_store = sharded_store or ShardedProfileStore(
        cache_dir=str(legacy_store.cache_dir), ttl_seconds=legacy_store.ttl_seconds)

    profile = await legacy_store.get_by_app_name(app_name)
    if profile is None:
        logger.warning("迁移失败：未找到 %s 的 v1.x Profile", app_name)
        return None
    if sharded_store.dir_for(app_name).exists():
        logger.warning("迁移跳过：%s 已存在分片目录", app_name)
        return await sharded_store.get_index(app_name)

    core, shards = splitter(profile)
    index = await sharded_store.save_sharded(core, shards)

    # 旧单文件改 .v1.bak（不静默删除，可回退）
    legacy_path = legacy_store._path_for(app_name)
    if legacy_path.exists():
        bak = legacy_path.with_suffix(".json.v1.bak")
        try:
            os.replace(legacy_path, bak)
        except OSError as e:
            logger.warning("旧单文件改名失败（保留原样，读路径目录优先不受影响）: %s", e)
    legacy_store.memory_cache.pop(app_name.strip(), None)
    logger.info("迁移完成: %s → %d 个分片", app_name, len(shards))
    return index
