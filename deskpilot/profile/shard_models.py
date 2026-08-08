"""SoftwareProfile v2.0 分片数据模型（docs/14 §5）。

布局版本与 schema 版本解耦（docs/14 §3 R1）：
- schema_version 仍随 profile/models.py 契约（1.2），字段兼容判定口径不变
- layout_version 描述存储布局：1.0 单文件 / 2.0 分片目录（core+shards+index）

分片内条目类型全部复用 v1.2 既有模型，ProfileConsumer 的既有消费逻辑
可无缝作用于"core + 检索命中的分片"合成视图。
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from deskpilot.profile.models import (
    SCHEMA_VERSION,
    ContainerInfo,
    DragDescriptor,
    MenuPath,
    ScrollDescriptor,
    Shortcut,
    UIAElement,
)

LAYOUT_VERSION = "2.0"      # 分片目录布局版本（与 SCHEMA_VERSION 正交）
MAX_SHARD_ENTRIES = 200     # 单分片条目软上限（超限拆分即新 shard_id，docs/14 §4）
CORE_FILE = "core.json"
INDEX_FILE = "index.json"
SHARD_PREFIX = "shard_"


class ShardIndexEntry(BaseModel):
    """分片索引条目（docs/14 §5.2；检索入口）"""
    model_config = ConfigDict(extra="ignore")

    shard_id: str                                  # "layers"（与 shard_layers.json 1:1）
    title: str = ""                                # 域标题（"图层面板"，LLM 可读）
    keywords: list[str] = Field(default_factory=list)
    semantic_tags: list[str] = Field(default_factory=list)
    entry_count: int = 0                           # 条目总数（规模估计）
    has_learned: bool = False                      # 含 learned/candidate 经验条目（TTL 聚合豁免用）
    updated_at: datetime = Field(default_factory=datetime.now)  # 分片更新时间唯一事实源


class ShardIndex(BaseModel):
    """分片索引（docs/14 §5.2；与分片同源生成、原子替换）"""
    model_config = ConfigDict(extra="ignore")

    layout_version: str = LAYOUT_VERSION
    app_name: str
    shards: list[ShardIndexEntry] = Field(default_factory=list)

    @property
    def has_experience_entries(self) -> bool:
        """聚合豁免口径（docs/14 §7.3）：任一分片含经验条目 → 整体豁免 TTL"""
        return any(e.has_learned for e in self.shards)


class ProfileShard(BaseModel):
    """域分片（docs/14 §5.3）：某功能域内的元素/菜单/快捷键/拖拽/滚动子集"""
    model_config = ConfigDict(extra="ignore")

    schema_version: str = SCHEMA_VERSION           # 与 SoftwareProfile 契约同步
    shard_id: str                                  # "layers"
    domain_title: str = ""                         # 域标题（与 index.title 一致）
    keywords: list[str] = Field(default_factory=list)  # 检索关键词（分片自描述，与 index 冗余）
    # ── 域内条目（全部复用 v1.2 既有模型）──
    interactive_elements: list[UIAElement] = Field(default_factory=list)
    menu_structure: list[MenuPath] = Field(default_factory=list)
    known_shortcuts: list[Shortcut] = Field(default_factory=list)
    drag_descriptors: list[DragDescriptor] = Field(default_factory=list)
    scroll_descriptors: list[ScrollDescriptor] = Field(default_factory=list)
    virtualized_containers: list[ContainerInfo] = Field(default_factory=list)
    # ── 经验沉淀计数（域级汇总，展示用）──
    learned_count: int = 0
    updated_at: datetime = Field(default_factory=datetime.now)

    @property
    def entry_count(self) -> int:
        return (len(self.interactive_elements) + len(self.menu_structure)
                + len(self.known_shortcuts) + len(self.drag_descriptors)
                + len(self.scroll_descriptors) + len(self.virtualized_containers))

    @property
    def has_experience_entries(self) -> bool:
        """分片级经验判定（learned/candidate，docs/12 §3.2 口径）"""
        exp = ("learned", "candidate")
        return (any(sc.source in exp for sc in self.known_shortcuts)
                or any(dd.source in exp for dd in self.drag_descriptors))

    def element_keys(self) -> set[str]:
        """元素唯一键集合（automation_id 回退 fallback_id，去重用，docs/14 §5.3）"""
        return {el.automation_id or el.fallback_id for el in self.interactive_elements}


def shard_filename(shard_id: str) -> str:
    """shard_id → 文件名（1:1 对应，docs/14 §4）"""
    return f"{SHARD_PREFIX}{shard_id}.json"


def shard_id_from_filename(filename: str) -> Optional[str]:
    """文件名 → shard_id；非分片文件返回 None"""
    if filename.startswith(SHARD_PREFIX) and filename.endswith(".json"):
        return filename[len(SHARD_PREFIX):-len(".json")]
    return None
