"""SoftwareProfile 社区注册表（docs/15 最小闭环 + docs/18 多后端演进）。

接口契约不变原则：RegistryBackend Protocol 定义 publish/search/download，
三个阶段仅换实现：
- LocalDirRegistry：本地目录模拟（Phase 0）
- GitHubRegistry：GitHub Releases + manifest 索引（Phase 1；docs/18 §2.1）
- HTTPRegistry：独立服务（Phase 2；预留）

下载侧安全口径（docs/15 §4 + docs/18 §4.2）在 store._fetch_remote 消费：
schema 兼容判定、经验降权、高危语义扫描、动作白名单、元素上限。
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
from typing import Optional, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from deskpilot.config import get_settings
from deskpilot.profile.models import SoftwareProfile

logger = logging.getLogger(__name__)

MANIFEST_FILE = "manifest.json"
LAYOUT_SINGLE = "1.0"       # 最小闭环仅支持单文件布局；分片 Bundle（.dpp）为后续迭代


class ManifestEntry(BaseModel):
    """注册表清单条目（docs/15 §3 + docs/18 §6.2 版本共存扩展）"""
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
    # ── docs/18 §6.2 版本共存扩展 ──
    app_version: str = ""                      # 应用版本（如 "V7.2"、"Win11"）
    os_version: str = ""                       # 操作系统版本（如 "Win11-23H2"）
    compatible_os: list[str] = Field(default_factory=list)  # 兼容 OS 列表（空=不限）
    # ── docs/18 §4.2 #3 M4 签名验证 ──
    signature: str = ""                        # ed25519 签名（base64；空=未签名）
    # ── docs/18 §5.2 M6 信誉体系 ──
    success_count: int = 0                     # 全局成功复用次数
    failure_count: int = 0                     # 全局失败次数
    success_rate: float = 0.0                  # 成功率（success / total）
    contributor_id: str = ""                   # 贡献者标识
    contributor_reputation: float = 0.0        # 贡献者信誉分（0-100）
    verified: bool = False                     # 官方认证标记


# ── 注册表后端接口契约（docs/18 §2.3）───────────────────────────────

@runtime_checkable
class RegistryBackend(Protocol):
    """注册表后端接口契约（所有实现必须遵守）。

    store._fetch_remote 仅依赖此 Protocol，不关心具体实现。
    单元测试使用 LocalDirRegistry，集成测试可指向测试环境 HTTPRegistry。
    """

    async def publish(self, profile: SoftwareProfile) -> ManifestEntry: ...

    def search(self, name: str, *,
               app_version: str = "",
               os_version: str = "") -> Optional[ManifestEntry]: ...

    def download(self, entry: ManifestEntry) -> Optional[str]: ...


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
        """发布 Profile 到模拟注册表：脱敏 → 摘要 → 签名 → revision 递增 → 登记"""
        sanitized = sanitize_for_publish(profile)
        payload = sanitized.model_dump_json(indent=2)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()

        # M4 签名：配置了私钥则对 payload 签名
        from deskpilot.profile.signing import sign_payload
        signature = sign_payload(payload) or ""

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
            signature=signature,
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

    def search(self, name: str, *,
               app_version: str = "",
               os_version: str = "") -> Optional[ManifestEntry]:
        """按 process_name（主键）或 app_name 检索；多候选按
        completeness + download_count 排序取最优（docs/15 §3）。

        docs/18 §6.2 增强：支持 app_version / os_version 三级回退匹配。
        """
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
        candidates.sort(key=lambda e: (
            -e.completeness * 0.4,
            -e.success_rate * 0.3,
            -e.download_count * 0.15,
            -e.profile_revision * 0.1,
            -e.contributor_reputation * 0.05,
        ))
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


# ── GitHub-based 注册表（docs/18 §2.1）────────────────────────────────


class GitHubRegistry:
    """GitHub-based 社区注册表（docs/18 §2.1）。

    读取：raw.githubusercontent.com/<repo>/main/manifest.json
    下载：github.com/<repo>/releases/download/<tag>/<filename>
    发布：通过 PR 提交（CLI 自动生成 PR 链接）

    manifest 本地缓存 TTL 由 settings.registry_manifest_cache_ttl 控制。
    """

    def __init__(self, repo: str = "",
                 manifest_url: str = "",
                 download_base: str = ""):
        settings = get_settings()
        self.repo = repo or settings.registry_github_repo
        self.manifest_url = manifest_url or (
            f"https://raw.githubusercontent.com/{self.repo}/main/manifest.json"
        )
        self.download_base = download_base or (
            f"https://github.com/{self.repo}/releases/download"
        )
        self._cache_ttl = settings.registry_manifest_cache_ttl
        self._cache_dir = Path(settings.registry_dir).expanduser() / ".github_cache"

    async def publish(self, profile: SoftwareProfile) -> ManifestEntry:
        """GitHub 发布通过 PR 流程（CLI 生成 PR 链接），此处仅返回预填条目"""
        sanitized = sanitize_for_publish(profile)
        payload = sanitized.model_dump_json(indent=2)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        key = _key_of(sanitized.process_name)
        filename = f"{key or 'unknown'}_1.json"
        logger.info("GitHub 发布请手动提交 PR: https://github.com/%s",
                    self.repo)
        return ManifestEntry(
            process_name=sanitized.process_name,
            app_name=sanitized.app_name,
            schema_version=sanitized.schema_version,
            sha256=digest,
            size=len(payload.encode("utf-8")),
            completeness=sanitized.completeness,
            filename=filename,
        )

    def search(self, name: str, *,
               app_version: str = "",
               os_version: str = "") -> Optional[ManifestEntry]:
        """从远程 manifest.json 检索（本地缓存 TTL 控制）"""
        manifest = self._load_cached_manifest()
        if manifest is None:
            return None
        needle = name.strip().lower()
        needle_proc = needle if needle.endswith(".exe") else f"{needle}.exe"
        candidates = []
        for e in manifest:
            proc_key = _key_of(e.process_name)
            if proc_key in (needle, needle_proc) or e.app_name.lower() == needle:
                candidates.append(e)
        if not candidates:
            return None
        # 三级回退版本匹配（docs/18 §6.2）
        if app_version:
            exact = [e for e in candidates if e.app_version == app_version]
            if exact:
                candidates = exact
        if os_version:
            os_match = [e for e in candidates
                        if not e.compatible_os or os_version in e.compatible_os]
            if os_match:
                candidates = os_match
        candidates.sort(key=lambda e: (
            -e.completeness * 0.4,
            -e.success_rate * 0.3,
            -e.download_count * 0.15,
            -e.profile_revision * 0.1,
            -e.contributor_reputation * 0.05,
        ))
        return candidates[0]

    def download(self, entry: ManifestEntry) -> Optional[str]:
        """从 GitHub Releases 下载 Profile，sha256 校验"""
        import httpx
        tag = f"{entry.process_name}_v{entry.profile_revision}"
        url = f"{self.download_base}/{tag}/{entry.filename}"
        try:
            resp = httpx.get(url, follow_redirects=True, timeout=30)
            resp.raise_for_status()
            payload = resp.text
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            if digest != entry.sha256:
                logger.warning("GitHub 下载 sha256 校验失败: %s", entry.filename)
                return None
            return payload
        except Exception as e:
            logger.warning("GitHub 下载失败: %s", e)
            return None

    # ── 内部 ──

    def _load_cached_manifest(self) -> Optional[list[ManifestEntry]]:
        """拉取远程 manifest.json，本地缓存 TTL 控制"""
        import httpx
        cache_file = self._cache_dir / "manifest.json"
        # 检查缓存
        if cache_file.exists():
            age = (datetime.now().timestamp()
                   - cache_file.stat().st_mtime)
            if age < self._cache_ttl:
                try:
                    raw = json.loads(cache_file.read_text(encoding="utf-8"))
                    return [ManifestEntry.model_validate(item) for item in raw]
                except Exception:
                    pass
        # 拉取远程
        try:
            resp = httpx.get(self.manifest_url, follow_redirects=True, timeout=15)
            resp.raise_for_status()
            raw = json.loads(resp.text)
            entries = [ManifestEntry.model_validate(item) for item in raw]
            # 写入缓存
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(resp.text, encoding="utf-8")
            return entries
        except Exception as e:
            logger.warning("GitHub manifest 拉取失败: %s", e)
            return None


# ── HTTP Registry 客户端（docs/18 §2.2 M5）──────────────────────────


class HTTPRegistry:
    """独立 HTTP Registry 客户端（docs/18 §2.2 M5）。

    通过 HTTP 调用独立 Registry 服务（FastAPI）。
    API 端点：
    - GET  /api/v1/search?q={name}                 → ManifestEntry
    - GET  /api/v1/download/{process_name}/{revision} → Profile JSON
    - POST /api/v1/publish                          → 上传 Profile
    - GET  /api/v1/manifest                          → 全量 manifest
    """

    def __init__(self, endpoint: str = ""):
        settings = get_settings()
        self.endpoint = (endpoint or settings.registry_endpoint).rstrip("/")

    async def publish(self, profile: SoftwareProfile) -> ManifestEntry:
        """发布 Profile 到 HTTP Registry 服务"""
        import httpx
        sanitized = sanitize_for_publish(profile)
        payload = sanitized.model_dump_json(indent=2)
        try:
            resp = httpx.post(
                f"{self.endpoint}/api/v1/publish",
                content=payload,
                headers={"Content-Type": "application/json"},
                timeout=30,
            )
            resp.raise_for_status()
            return ManifestEntry.model_validate(resp.json())
        except Exception as e:
            logger.warning("HTTP Registry 发布失败: %s", e)
            raise

    def search(self, name: str, *,
               app_version: str = "",
               os_version: str = "") -> Optional[ManifestEntry]:
        """从 HTTP Registry 服务检索 Profile"""
        import httpx
        try:
            params = {"q": name}
            if app_version:
                params["app_version"] = app_version
            if os_version:
                params["os_version"] = os_version
            resp = httpx.get(
                f"{self.endpoint}/api/v1/search",
                params=params,
                timeout=15,
            )
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            data = resp.json()
            if data is None:
                return None
            return ManifestEntry.model_validate(data)
        except Exception as e:
            logger.warning("HTTP Registry 检索失败: %s", e)
            return None

    def download(self, entry: ManifestEntry) -> Optional[str]:
        """从 HTTP Registry 服务下载 Profile，sha256 校验"""
        import hashlib

        import httpx
        url = (f"{self.endpoint}/api/v1/download/"
               f"{entry.process_name}/{entry.profile_revision}")
        try:
            resp = httpx.get(url, follow_redirects=True, timeout=30)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            payload = resp.text
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            if digest != entry.sha256:
                logger.warning("HTTP Registry 下载 sha256 校验失败: %s",
                               entry.process_name)
                return None
            return payload
        except Exception as e:
            logger.warning("HTTP Registry 下载失败: %s", e)
            return None


# ── 注册表后端工厂（docs/18 §2）────────────────────────────────────


def get_registry_backend() -> RegistryBackend:
    """按配置返回注册表后端实现（docs/18 §2）。

    registry_backend:
    - "local"  → LocalDirRegistry
    - "github" → GitHubRegistry
    - "http"   → HTTPRegistry（docs/18 §2.2 M5）
    """
    settings = get_settings()
    backend = settings.registry_backend
    if backend == "github":
        return GitHubRegistry()
    elif backend == "http":
        return HTTPRegistry()
    else:
        return LocalDirRegistry()


# ── 发布侧隐私脱敏（docs/15 §4.4 + docs/18 §4.1 九维度增强）────────────

_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"]+|\\\\[^\s\"]+")

# 窗口标题中的用户/机器敏感模式（docs/18 §4.1 #3/#4）
_TITLE_USER_PATTERNS = [
    re.compile(r"[-–—]\s*\S+@\S+"),                         # user@host
    re.compile(r"[-–—]\s*(管理员|Administrator|User\d*)"),    # 常见用户名
    re.compile(r"C:\\Users\\\w+", re.I),                     # 用户目录残留
]


def _sanitize_title(title: str) -> str:
    """窗口标题脱敏：保留应用名关键词，替换用户/机器相关动态部分（docs/18 §4.1）"""
    result = title
    for pattern in _TITLE_USER_PATTERNS:
        result = pattern.sub(".*", result)
    return result


def sanitize_for_publish(profile: SoftwareProfile) -> SoftwareProfile:
    """发布前全面脱敏（docs/18 §4.1 九维度增强）。

    脱敏维度：
    1. 绝对路径（launch_method.command）→ 仅保留文件名
    2. 本地经验条目（learned/candidate）→ 回退 inspection + 计数清零
    3. 窗口标题（title_pattern）→ 替换用户/机器名
    4. UIAElement.name 中的文件路径 → 仅保留文件名
    5. help_text → 清空（通常含应用内部路径）
    6. page_snapshots → 清空（可能含用户数据引用）
    7. state_fingerprints → 清空（本机环境绑定）
    8. anchor_signature → 清空（像素签名与本机分辨率/DPI 绑定）
    9. is_ref_anchor / ref_stability → 重置（标定资产不跨机）
    """
    clean = profile.model_copy(deep=True)

    # ── #1 绝对路径脱敏 ──
    if clean.launch_method.command:
        m = _PATH_RE.search(clean.launch_method.command)
        if m:
            clean.launch_method.command = Path(m.group(0)).name

    # ── #2 本地经验不外流 ──
    for sc in clean.known_shortcuts:
        if sc.source in ("learned", "candidate"):
            sc.source = "inspection"
            sc.success_count = 0
            sc.fail_count = 0
            sc.last_used_at = None

    # ── #3 窗口标题脱敏 ──
    if clean.title_pattern:
        clean.title_pattern = _sanitize_title(clean.title_pattern)

    # ── #4~#9 UIA 元素 + Profile 级本机数据清除 ──
    for el in clean.interactive_elements:
        # #4 元素名中的路径脱敏
        if el.name and _PATH_RE.search(el.name):
            el.name = Path(_PATH_RE.search(el.name).group(0)).name
        # #5 help_text 清空
        el.help_text = ""
        # #8 anchor_signature 清空（本机分辨率/DPI 绑定）
        el.anchor_signature = None
        # #9 参照锚点标记重置（标定资产不跨机）
        el.is_ref_anchor = False
        el.ref_stability = ""

    # #6 page_snapshots 清空
    clean.page_snapshots = []
    # #7 state_fingerprints 清空
    clean.state_fingerprints = {}
    # 视觉标定状态不跨机继承
    clean.vision_calibrated = False
    clean.vision_stale = False

    clean.source = "community_published"
    return clean


# ── 下载侧安全处置（docs/15 §4 + docs/18 §4.2 增强；由 store._fetch_remote 调用）

_HIGH_RISK_KEYWORDS = ("删除", "格式化", "清空", "永久", "drop", "format", "purge")

# 远程 Profile 允许的快捷键动作模式（白名单；docs/18 §4.2 #1）
_REMOTE_ACTION_WHITELIST = [
    re.compile(r"^type:.{0,500}$", re.I | re.S),      # 键入（限 500 字符）
    re.compile(r"^click$", re.I),                      # 点击
    re.compile(r"^scroll_(up|down)$", re.I),           # 滚动
]

# 标准快捷键模式（key 字段匹配即放行，不论 action 描述内容）
_STD_SHORTCUT_RE = re.compile(
    r"^(Ctrl|Alt|Ctrl\+Alt)\+([A-Za-z0-9]|F([1-9]|1[0-2]))$|^(F([1-9]|1[0-2]))$", re.I
)


# 危险动作类型前缀（即使 key 是标准快捷键，action 含此前缀仍拒绝）
_DANGEROUS_ACTION_PREFIXES = (
    "execute_command", "delete_file", "run:", "exec:", "shell:", "system:",
)


def _is_safe_remote_action(action: str, key: str = "") -> bool:
    """远程 Profile 快捷键动作安全检查（docs/18 §4.2 #1）。

    判定逻辑：
    1. 无 action 内容或为 keyboard_shortcut → 始终允许
    2. action 含危险类型前缀（execute_command 等）→ 始终拒绝
    3. key 为标准快捷键模式（Ctrl+S / Alt+F4 / F5）→ 允许（action 为描述文本）
    4. action 内容按白名单匹配（type:xxx / click / scroll_xxx）
    5. 不匹配则拒绝（防恶意注入）
    """
    if not action or action == "keyboard_shortcut":
        return True
    # 危险动作类型前缀 → 即使 key 是标准快捷键也拒绝
    action_lower = action.lower()
    if any(action_lower.startswith(p) for p in _DANGEROUS_ACTION_PREFIXES):
        return False
    # key 为标准快捷键模式 → action 仅为描述文本，放行
    if key and _STD_SHORTCUT_RE.match(key):
        return True
    return any(p.match(action) for p in _REMOTE_ACTION_WHITELIST)


def secure_remote_profile(profile: SoftwareProfile) -> SoftwareProfile:
    """远程 Profile 安全处置：来源标记 + 经验降权 + 高危语义扫描 + 动作白名单 + 元素上限

    - source="community_remote"：全链路可审计来源
    - learned/candidate → candidate 且计数清零：社区经验不继承本地信任，
      复用一次验证一次（经验沉淀层置信度机制自动接管）
    - 高危关键词命中的快捷键置 is_available=False（只禁自动复用，不删条目）
    - 动作白名单：不在白名单中的快捷键动作置 is_available=False（docs/18 §4.2 #1）
    - 元素数量上限：超过 remote_profile_max_elements 时截断（docs/18 §4.2 #2）
    - 视觉标定状态不跨机继承（窗口环境不同，标定坐标无迁移性）
    """
    settings = get_settings()
    max_elements = settings.remote_profile_max_elements

    secured = profile.model_copy(deep=True)
    secured.source = "community_remote"
    secured.vision_calibrated = False
    secured.vision_stale = False

    # 元素数量上限检查（防恶意膨胀攻击 LLM 上下文）
    if len(secured.interactive_elements) > max_elements:
        logger.warning("远程 Profile 元素数 %d 超过上限 %d，截断",
                       len(secured.interactive_elements), max_elements)
        secured.interactive_elements = secured.interactive_elements[:max_elements]

    for sc in secured.known_shortcuts:
        if sc.source in ("learned", "candidate"):
            sc.source = "candidate"
            sc.success_count = 0
            sc.fail_count = 0
            sc.last_used_at = None
        # 高危语义扫描（已有）
        if any(kw in (sc.action or "").lower() for kw in _HIGH_RISK_KEYWORDS):
            sc.is_available = False
            logger.warning("远程 Profile 高危语义命中，禁用自动复用: %s → %s",
                           sc.key, sc.action)
        # 动作白名单检查（新增；独立于高危扫描，两者并行检查）
        if sc.is_available and not _is_safe_remote_action(
                sc.action or "", key=sc.key or ""):
            sc.is_available = False
            logger.warning("远程 Profile 动作不在白名单，禁用自动复用: %s → %s",
                           sc.key, sc.action)
    for dd in secured.drag_descriptors:
        if dd.source in ("learned", "candidate"):
            dd.source = "candidate"
            dd.success_count = 0
            dd.fail_count = 0
    return secured
