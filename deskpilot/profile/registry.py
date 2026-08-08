"""SoftwareProfile 网络共享：本地目录模拟远程注册表（docs/15，最小闭环）。

L3 远程层的替身实现——以本地目录模拟"社区注册表 + 对象存储"，
接口按未来真实 HTTP Registry 设计，后续换实现不动调用方：

- publish：本地 Profile → 隐私脱敏 → sha256 摘要 → revision 递增 → manifest 登记
- search：按 process_name（主键，C06 口径）/ app_name 检索最优条目
- download：sha256 完整性校验 → 返回原始 JSON

下载侧安全口径（docs/15 §4）在 store._fetch_remote 消费：schema 兼容判定、
经验条目降权（learned→candidate 且清零）、高危语义扫描、source="community_remote"。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from deskpilot.config import get_settings
from deskpilot.profile.models import SoftwareProfile

logger = logging.getLogger(__name__)

MANIFEST_FILE = "manifest.json"
LAYOUT_SINGLE = "1.0"       # 最小闭环仅支持单文件布局；分片 Bundle（.dpp）为后续迭代


class ManifestEntry(BaseModel):
    """注册表清单条目（docs/15 §3）"""
    model_config = ConfigDict(extra="ignore")

    process_name: str                          # 主键（C06：进程名优先）
    app_name: str
    schema_version: str
    layout_version: str = LAYOUT_SINGLE
    profile_revision: int = 1                  # 内容版本（同进程名递增）
    sha256: str
    size: int = 0
    completeness: float = 0.0
    uia_coverage: str = "high"
    filename: str = ""
    uploaded_at: datetime = Field(default_factory=datetime.now)
    download_count: int = 0


class LocalDirRegistry:
    """本地目录模拟远程注册表（docs/15 §2 模拟远程约定）

    目录结构：
        <registry_dir>/
        ├── manifest.json                      # 清单索引
        └── profiles/<process>_<rev>.json      # Profile 存储
    """

    def __init__(self, registry_dir: Optional[str] = None):
        settings = get_settings()
        self.registry_dir = Path(registry_dir or settings.registry_dir).expanduser()
        self.profiles_dir = self.registry_dir / "profiles"

    # ── 发布 ─────────────────────────────────────────────────────────

    async def publish(self, profile: SoftwareProfile) -> ManifestEntry:
        """发布 Profile 到模拟注册表：脱敏 → 摘要 → revision 递增 → 登记"""
        sanitized = sanitize_for_publish(profile)
        payload = sanitized.model_dump_json(indent=2)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()

        existing = self._load_manifest()
        key = _key_of(sanitized.process_name)
        revision = max((e.profile_revision for e in existing
                        if _key_of(e.process_name) == key), default=0) + 1
        filename = f"{key or 'unknown'}_{revision}.json"

        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self._atomic_write(self.profiles_dir / filename, payload)

        entry = ManifestEntry(
            process_name=sanitized.process_name,
            app_name=sanitized.app_name,
            schema_version=sanitized.schema_version,
            profile_revision=revision,
            sha256=digest,
            size=len(payload.encode("utf-8")),
            completeness=sanitized.completeness,
            uia_coverage=sanitized.uia_coverage,
            filename=filename,
        )
        # 同进程名旧版本保留文件（可回退），清单只留最新
        existing = [e for e in existing if _key_of(e.process_name) != key]
        existing.append(entry)
        self._atomic_write(self.registry_dir / MANIFEST_FILE,
                           json.dumps([e.model_dump(mode="json") for e in existing],
                                      indent=2, ensure_ascii=False))
        logger.info("Profile 已发布到模拟注册表: %s rev=%d sha256=%s...",
                    sanitized.app_name, revision, digest[:12])
        return entry

    # ── 检索 ─────────────────────────────────────────────────────────

    def search(self, name: str) -> Optional[ManifestEntry]:
        """按 process_name（主键）或 app_name 检索；多候选按
        completeness + download_count 排序取最优（docs/15 §3）"""
        if not name:
            return None
        needle = name.strip().lower()
        needle_proc = needle if needle.endswith(".exe") else f"{needle}.exe"
        candidates = []
        for e in self._load_manifest():
            proc_key = _key_of(e.process_name)
            if proc_key in (needle, needle_proc) or e.app_name.lower() == needle:
                candidates.append(e)
        if not candidates:
            return None
        candidates.sort(key=lambda e: (-e.completeness, -e.download_count,
                                       -e.profile_revision))
        return candidates[0]

    # ── 下载 ─────────────────────────────────────────────────────────

    def download(self, entry: ManifestEntry) -> Optional[str]:
        """下载 Profile 原文；sha256 完整性校验失败返回 None（docs/15 §4）"""
        path = self.profiles_dir / entry.filename
        if not path.exists():
            logger.warning("注册表文件缺失: %s", entry.filename)
            return None
        payload = path.read_text(encoding="utf-8")
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        if digest != entry.sha256:
            logger.warning("sha256 校验失败（文件可能被篡改）: %s", entry.filename)
            return None
        self._bump_download_count(entry)
        return payload

    # ── 内部 ─────────────────────────────────────────────────────────

    def _load_manifest(self) -> list[ManifestEntry]:
        path = self.registry_dir / MANIFEST_FILE
        if not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return [ManifestEntry.model_validate(item) for item in raw]
        except Exception as e:
            logger.warning("manifest 解析失败（视为空注册表）: %s", e)
            return []

    def _bump_download_count(self, entry: ManifestEntry) -> None:
        try:
            entries = self._load_manifest()
            for e in entries:
                if e.filename == entry.filename:
                    e.download_count += 1
            self._atomic_write(self.registry_dir / MANIFEST_FILE,
                               json.dumps([e.model_dump(mode="json") for e in entries],
                                          indent=2, ensure_ascii=False))
        except Exception as e:
            logger.debug("download_count 更新失败（不阻塞）: %s", e)

    @staticmethod
    def _atomic_write(path: Path, payload: str) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        if path.exists():
            try:
                os.replace(path, path.with_suffix(path.suffix + ".bak"))
            except OSError:
                pass
        os.replace(tmp, path)


def _key_of(process_name: str) -> str:
    """进程名归一化键（小写，与 store._sanitize_name 同口径简化）"""
    return unicodedata.normalize("NFC", (process_name or "").strip().lower())


# ── 发布侧隐私脱敏（docs/15 §4.4）───────────────────────────────────

_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"]+|\\\\[^\s\"]+")


def sanitize_for_publish(profile: SoftwareProfile) -> SoftwareProfile:
    """发布前脱敏：绝对路径仅保留文件名，避免泄露本机目录结构；
    本地经验资产不随发布外流（learned/candidate 回退为 inspection 口径，
    社区信誉应由下载方使用反馈重建）。
    """
    clean = profile.model_copy(deep=True)
    if clean.launch_method.command:
        m = _PATH_RE.search(clean.launch_method.command)
        if m:
            clean.launch_method.command = Path(m.group(0)).name
    for sc in clean.known_shortcuts:
        if sc.source in ("learned", "candidate"):
            sc.source = "inspection"
            sc.success_count = 0
            sc.fail_count = 0
            sc.last_used_at = None
    clean.source = "community_published"
    return clean


# ── 下载侧安全处置（docs/15 §4；由 store._fetch_remote 调用）────────

_HIGH_RISK_KEYWORDS = ("删除", "格式化", "清空", "永久", "drop", "format", "purge")


def secure_remote_profile(profile: SoftwareProfile) -> SoftwareProfile:
    """远程 Profile 安全处置：来源标记 + 经验降权 + 高危语义扫描

    - source="community_remote"：全链路可审计来源
    - learned/candidate → candidate 且计数清零：社区经验不继承本地信任，
      复用一次验证一次（经验沉淀层置信度机制自动接管）
    - 高危关键词命中的快捷键置 is_available=False（只禁自动复用，不删条目）
    - 视觉标定状态不跨机继承（窗口环境不同，标定坐标无迁移性）
    """
    secured = profile.model_copy(deep=True)
    secured.source = "community_remote"
    secured.vision_calibrated = False
    secured.vision_stale = False
    for sc in secured.known_shortcuts:
        if sc.source in ("learned", "candidate"):
            sc.source = "candidate"
            sc.success_count = 0
            sc.fail_count = 0
            sc.last_used_at = None
        if any(kw in (sc.action or "").lower() for kw in _HIGH_RISK_KEYWORDS):
            sc.is_available = False
            logger.warning("远程 Profile 高危语义命中，禁用自动复用: %s → %s",
                           sc.key, sc.action)
    for dd in secured.drag_descriptors:
        if dd.source in ("learned", "candidate"):
            dd.source = "candidate"
            dd.success_count = 0
            dd.fail_count = 0
    return secured
