# DeskPilot SoftwareProfile 社区共建实施方案

> **模块定位**：基于已落地的 L3 最小闭环（docs/15，LocalDirRegistry 本地目录模拟注册表），
> 规划从「单机自用」演进到「全网共建」的分阶段路径——覆盖注册表服务化、Profile 贡献审核、
> 隐私脱敏增强、安全治理加固、信誉激励、版本兼容、运营生态七大维度。
> **上游**：网络共享最小闭环（→[15_SoftwareProfile网络共享设计](./15_SoftwareProfile网络共享设计.md)）、
> 分片存储与语义检索（→[14_SoftwareProfile_v2分片存储与语义检索设计](./14_SoftwareProfile_v2分片存储与语义检索设计.md)）
> **下游**：安全与审计（→[04_安全与审计](./04_安全与审计.md)）、经验沉淀层（→[12_经验沉淀层设计](./12_经验沉淀层设计.md)）
> **版本**：v1.0 | 2026-08-08 | 状态：**M0-M7 全部已实现**（716 单测 + 26 集成测试全绿）

---

## 1. 现状评估与演进总纲

### 1.1 已具备能力（最小闭环）

| 能力 | 实现位置 | 成熟度 |
|------|----------|--------|
| 发布（脱敏 → sha256 → revision 递增 → manifest 登记） | `registry.py` `LocalDirRegistry.publish()` | ✅ 已实现 + 12 单测 |
| 检索（process_name 主键 + completeness 排序） | `registry.py` `LocalDirRegistry.search()` | ✅ 已实现 |
| 下载（sha256 完整性校验） | `registry.py` `LocalDirRegistry.download()` | ✅ 已实现 |
| 安全处置（来源降权 + 经验清零 + 高危语义禁用） | `registry.py` `secure_remote_profile()` | ✅ 已实现 |
| 隐私脱敏（绝对路径 + 经验不外流） | `registry.py` `sanitize_for_publish()` | ✅ 已实现 |
| 三层缓存 L3 路由 | `store.py` `_fetch_remote()` | ✅ 已实现 |
| CLI / MCP 发布入口 | `cli.py` / `mcp_server.py` | ✅ 已实现 |
| 分片存储与语义检索 | `sharding.py` `ShardedProfileStore` | ✅ 已实现 |
| 重探合并（经验嫁接） | `merger.py` `merge_profiles()` | ✅ 已实现 |

### 1.2 缺失能力（社区共建所需）

| 维度 | 缺失项 | 紧迫度 |
|------|--------|--------|
| 注册表 | 真实 HTTP 服务 + 对象存储 | P1（开源后社区需求驱动） |
| 审核 | 自动化 CI 校验 + 人工 Review 流水线 | P0（开源首日即需） |
| 脱敏 | 窗口标题/用户名/公司名等敏感信息 | P0（发布前必须） |
| 安全 | 恶意快捷键注入防护、签名验证 | P1（社区规模扩大前） |
| 信誉 | 贡献者积分/成功率反馈/排序权重 | P2（规模化后） |
| 版本 | schema 升级的社区注册表前后兼容 | P1 |
| 运营 | 官方认证 Profile、skills.sh 生态打通 | P2 |

### 1.3 演进路线总览

```
Phase 0（开源首发，Day 0）
  └─ 本地目录模拟注册表 + 贡献指南 + 基本脱敏（已就绪）

Phase 1（开源后 1-3 月）
  ├─ 增强脱敏（窗口标题/用户名/公司名）
  ├─ GitHub-based Registry（GitHub Releases + manifest 索引）
  ├─ CI 自动化校验流水线（schema 合规 + 安全扫描 + 冒烟测试）
  └─ 反馈上报机制（复用成功率本地统计 + 手动上报）

Phase 2（3-6 月）
  ├─ 独立 HTTP Registry 服务（FastAPI + S3/R2 对象存储）
  ├─ ed25519 发布者签名 + 官方认证体系
  ├─ 信誉分闭环（success_rate 参与检索排序）
  └─ 分片 Bundle（.dpp）打包分发

Phase 3（6-12 月）
  ├─ 嵌入向量检索（语义匹配替代关键词打分）
  ├─ skills.sh / AgentTeams Worker 技能分发打通
  └─ 多版本 Profile 共存 + 自动适配
```

---

## 2. 社区注册表的真实落地路径

### 2.1 Phase 0 → Phase 1：GitHub-based Registry（零运维起步）

**核心思路**：利用 GitHub 仓库本身作为"注册表服务"——manifest 索引以 JSON 文件存储在仓库中，
Profile 文件以 GitHub Releases 附件形式托管。零服务器成本、天然 CDN、自带版本历史。

```
github.com/<org>/deskpilot-profiles/     # 独立仓库（与主仓库分离）
├── manifest.json                        # 全局索引（CI 自动生成）
├── profiles/
│   ├── notepad/
│   │   └── notepad_3.json              # process_name + revision
│   ├── photoshop/
│   │   └── photoshop_1.json
│   └── ptrade/
│       └── ptrade_2.json
├── contributors.json                    # 贡献者注册表
└── .github/workflows/
    ├── validate.yml                     # PR 提交时自动校验
    └── publish.yml                      # 合并到 main 时自动更新 manifest
```

**接口不变原则**：新增 `GitHubRegistry` 类实现与 `LocalDirRegistry` 完全相同的接口
（`publish` / `search` / `download`），`store._fetch_remote` 通过配置切换实现：

```python
# registry.py 新增
class GitHubRegistry:
    """GitHub-based 社区注册表（Phase 1）

    读取：raw.githubusercontent.com/<org>/deskpilot-profiles/main/manifest.json
    下载：github.com/<org>/deskpilot-profiles/releases/download/<tag>/<filename>
    发布：通过 PR 提交（CLI 自动生成 PR 链接）
    """
    def __init__(self, repo: str = "Sandwich-git/DeskPilot-profiles",
                 manifest_url: str = "", download_base: str = ""):
        ...

    async def search(self, name: str) -> Optional[ManifestEntry]:
        # 拉取远程 manifest.json，缓存到本地（TTL 1h）
        ...

    def download(self, entry: ManifestEntry) -> Optional[str]:
        # 从 GitHub Releases 下载，sha256 校验
        ...
```

**配置切换**：

```python
# config.py 新增
registry_backend: str = "local"            # local / github / http（未来）
registry_github_repo: str = "Sandwich-git/DeskPilot-profiles"
```

```python
# store.py _fetch_remote 改造
async def _fetch_remote(self, app_name: str) -> Optional[SoftwareProfile]:
    ...
    backend = settings.registry_backend
    if backend == "github":
        from deskpilot.profile.registry import GitHubRegistry
        registry = GitHubRegistry(repo=settings.registry_github_repo)
    elif backend == "http":
        from deskpilot.profile.registry import HTTPRegistry  # Phase 2
        registry = HTTPRegistry(endpoint=settings.registry_endpoint)
    else:
        registry = LocalDirRegistry()
    ...
```

### 2.2 Phase 2：独立 HTTP Registry 服务

当社区规模增长到 manifest.json 超过数千条目（或需要实时搜索/账号体系）时，
迁移到独立服务。**关键约束**：接口签名不变，仅替换实现。

```
┌────────────────────────────────────────────────────┐
│                   HTTP Registry API                  │
├────────────────────────────────────────────────────┤
│  GET  /api/v1/search?q={name}                       │
│       → ManifestEntry（最优匹配）                    │
│  GET  /api/v1/download/{process_name}/{revision}    │
│       → Profile JSON（sha256 校验）                  │
│  POST /api/v1/publish                               │
│       → 上传 Profile（需认证，触发 CI 校验）         │
│  GET  /api/v1/manifest                              │
│       → 全量 manifest（分页）                        │
│  POST /api/v1/feedback                              │
│       → 复用成功/失败反馈上报                        │
└────────────────────────────────────────────────────┘
         │                    │
    ┌────┴────┐         ┌────┴────┐
    │  PostgreSQL│         │ S3 / R2 │
    │ manifest  │         │ Profile │
    │ + 信誉分  │         │  存储   │
    └─────────┘         └─────────┘
```

**技术选型建议**：

| 组件 | 选型 | 理由 |
|------|------|------|
| Web 框架 | FastAPI | 异步原生，与 DeskPilot 技术栈一致 |
| 对象存储 | Cloudflare R2 / 阿里云 OSS | R2 免出站流量费（Profile 下载密集）；国内受众选 OSS |
| 数据库 | PostgreSQL + SQLite 降级 | 小规模可用 SQLite 单文件 |
| 搜索索引 | 内存全文索引 → Meilisearch | 初期 manifest 全量加载内存足够；规模化后引入 Meilisearch |
| 认证 | GitHub OAuth | 贡献者已有 GitHub 账号，零额外注册 |
| 部署 | Docker + Fly.io / Railway | 低运维成本，自动 HTTPS |

### 2.3 接口不变契约

三个阶段的 Registry 实现必须遵守同一接口契约：

```python
class RegistryBackend(Protocol):
    """注册表后端接口契约（所有实现必须遵守）"""

    async def publish(self, profile: SoftwareProfile) -> ManifestEntry: ...
    def search(self, name: str) -> Optional[ManifestEntry]: ...
    def download(self, entry: ManifestEntry) -> Optional[str]: ...
```

`store._fetch_remote` 仅依赖此 Protocol，不关心具体实现。
单元测试使用 `LocalDirRegistry`，集成测试可指向测试环境 `HTTPRegistry`。

---

## 3. Profile 贡献与审核机制

### 3.1 贡献入口（三通道）

| 通道 | 入口 | 流程 | 适用场景 |
|------|------|------|----------|
| **CLI 直接发布** | `deskpilot publish <app>` | 本地脱敏 → 生成 PR 链接 → 浏览器打开 GitHub PR | 个人贡献者 |
| **MCP Server 发布** | `deskpilot_publish_profile(app)` | 同上，宿主 Agent 代触发 | AI 助手场景 |
| **SDK 编程式** | `LocalDirRegistry().publish(profile)` | 返回 ManifestEntry，调用方自行上传 | 自动化流水线 |

**CLI 发布增强（Phase 1）**：

```powershell
# 当前：仅发布到本地注册表
deskpilot publish Notepad

# 增强：发布到社区注册表（GitHub PR 流程）
deskpilot publish Notepad --community
# 输出：
# ✓ 隐私脱敏完成（移除 2 条绝对路径，清除 3 条本地经验）
# ✓ Schema 校验通过（schema_version=1.3, layout_version=1.0）
# ✓ 安全扫描通过（无高危快捷键）
# ✓ 已生成 PR: https://github.com/Sandwich-git/DeskPilot-profiles/pull/42
#   等待 CI 校验 + 社区 Review 后合并
```

### 3.2 自动化 CI 校验（开源首日即需）

在 `deskpilot-profiles` 仓库配置 GitHub Actions：

```yaml
# .github/workflows/validate.yml（profiles 仓库）
name: Profile Validation
on: [pull_request]

jobs:
  validate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Install DeskPilot
        run: pip install deskpilot

      - name: Schema Validation
        # 每个新增/修改的 JSON 文件必须通过 pydantic 模型校验
        run: |
          for f in $(git diff --name-only origin/main | grep 'profiles/.*\.json$'); do
            python -c "from deskpilot.profile.models import SoftwareProfile; SoftwareProfile.model_validate_json(open('$f').read())" || exit 1
          done

      - name: Privacy Scan
        # 检查是否包含绝对路径、用户名等敏感信息
        run: python scripts/privacy_scan.py profiles/

      - name: Security Scan
        # 检查是否包含高危快捷键（无审批保护的删除/格式化操作）
        run: python scripts/security_scan.py profiles/

      - name: Smoke Test
        # 基础完整性检查（completeness > 0, 至少含 1 个可用快捷键或元素）
        run: python scripts/smoke_test.py profiles/

      - name: Duplicate Check
        # 检查是否与已有 Profile 高度重复（process_name 相同 + completeness 差异 < 5%）
        run: python scripts/duplicate_check.py profiles/ manifest.json
```

### 3.3 人工 Review 流程

```
PR 提交
  │
  ▼
┌──────────────────────────────────────┐
│ CI 自动校验（必须全部通过）           │
│ • Schema 合规                        │
│ • 隐私扫描（无绝对路径/用户名）      │
│ • 安全扫描（无未审批高危操作）        │
│ • 冒烟测试（completeness > 0）       │
│ • 重复检测                           │
├──────────────────────────────────────┤
│ 人工 Review（至少 1 名 Maintainer）  │
│ • Profile 质量评估（元素覆盖率）      │
│ • 目标应用验证（是否真实可用）        │
│ • 贡献者沟通（如有问题反馈修改）      │
├──────────────────────────────────────┤
│ 合并 → 自动更新 manifest.json        │
│ → 触发 Release（附件托管 Profile）   │
└──────────────────────────────────────┘
```

### 3.4 重复提交与冲突处理

| 场景 | 处理策略 |
|------|----------|
| **同 process_name 重复提交** | `profile_revision` 递增（已实现），CI 检查新 submission 的 `completeness` 必须 ≥ 已有版本 |
| **冲突 Profile**（两人对同一软件提交不同 Profile） | Maintainer 人工判定：选择 `completeness` 更高 + 应用版本更新的版本；另一份标记为 `superseded` |
| **低质量 Profile**（completeness < 0.3 或元素 < 3） | CI 自动拒绝，提示贡献者先运行 `deskpilot inspect --deep <app>` 提升覆盖度 |
| **恶意 Profile**（注入危险快捷键） | 安全扫描拦截 + Maintainer 封禁 + 已下载方通过 manifest 更新自动失效 |

---

## 4. 隐私脱敏与安全治理增强

### 4.1 脱敏维度扩展（当前 → 增强）

当前 `sanitize_for_publish` 仅处理两个维度。以下是需要补充的完整脱敏矩阵：

| # | 脱敏维度 | 当前状态 | 增强方案 | 优先级 |
|---|----------|----------|----------|--------|
| 1 | 绝对路径（`launch_method.command`） | ✅ 已实现（仅保留文件名） | — | — |
| 2 | 本地经验条目（learned/candidate → inspection） | ✅ 已实现 | — | — |
| 3 | **窗口标题中的敏感信息** | ❌ 缺失 | `title_pattern` 替换为正则模式（如 `"PTrade - 用户张三"` → `"PTrade - .*"`） | **P0** |
| 4 | **用户名/公司名** | ❌ 缺失 | 正则匹配 Windows 用户名模式（`C:\Users\<name>` 残留）+ UIAElement.name 中的个人信息 | **P0** |
| 5 | **UIAElement.name 中的文件路径** | ❌ 缺失 | 对 `name` 字段复用 `_PATH_RE` 正则消毒 | P1 |
| 6 | **help_text 中的敏感内容** | ❌ 缺失 | 清空所有 `help_text`（通常含应用内部路径） | P1 |
| 7 | **page_snapshots 中的页面内容** | ❌ 缺失 | 清除 `page_snapshots`（可能含用户数据截图引用） | P1 |
| 8 | **state_fingerprints** | ❌ 缺失 | 清除（指纹与本机环境绑定，无迁移性） | P1 |
| 9 | **anchor_signature** | ❌ 缺失 | 清除（像素签名与本机分辨率/DPI 绑定） | P1 |

**增强实现**：

```python
def sanitize_for_publish(profile: SoftwareProfile) -> SoftwareProfile:
    """发布前全面脱敏（Phase 1 增强版）"""
    clean = profile.model_copy(deep=True)

    # ── 已有：路径脱敏 ──
    if clean.launch_method.command:
        m = _PATH_RE.search(clean.launch_method.command)
        if m:
            clean.launch_method.command = Path(m.group(0)).name

    # ── 已有：经验不外流 ──
    for sc in clean.known_shortcuts:
        if sc.source in ("learned", "candidate"):
            sc.source = "inspection"
            sc.success_count = 0
            sc.fail_count = 0
            sc.last_used_at = None

    # ── 新增：窗口标题脱敏 ──
    if clean.window_title_pattern:
        # 保留应用名关键词，替换动态部分
        clean.window_title_pattern = _sanitize_title(clean.window_title_pattern)

    # ── 新增：UIA 元素脱敏 ──
    for el in clean.interactive_elements:
        # 元素名中的路径脱敏
        if el.name and _PATH_RE.search(el.name):
            el.name = Path(_PATH_RE.search(el.name).group(0)).name
        # 清除 help_text（可能含内部路径）
        el.help_text = ""
        # 清除锚点签名（本机环境绑定）
        el.anchor_signature = None
        el.is_ref_anchor = False
        el.ref_stability = ""

    # ── 新增：清除本机环境绑定数据 ──
    clean.state_fingerprints = {}
    clean.page_snapshots = []
    clean.vision_calibrated = False
    clean.vision_stale = False

    clean.source = "community_published"
    return clean


# 窗口标题脱敏正则
_USER_PATTERNS = [
    re.compile(r"[-–—]\s*\S+@\S+"),            # user@host
    re.compile(r"[-–—]\s*(管理员|Administrator|User\d*)"),  # 用户名
    re.compile(r"C:\\Users\\\w+", re.I),        # 用户目录
]

def _sanitize_title(title: str) -> str:
    """窗口标题脱敏：保留应用名，替换用户/机器相关动态部分"""
    result = title
    for pattern in _USER_PATTERNS:
        result = pattern.sub(".*", result)
    return result
```

### 4.2 下载侧安全增强

当前 `secure_remote_profile` 已实现来源降权 + 高危语义扫描。需补充：

| # | 增强项 | 说明 | 优先级 |
|---|--------|------|--------|
| 1 | **快捷键动作白名单** | 远程 Profile 的 `sc.action` 仅允许预定义安全动作模式（键入、点击、快捷键），拒绝 `execute_command`/`delete_file` 等危险类型 | **P0** |
| 2 | **元素数量合理性** | 远程 Profile 元素数 > 10000 时告警（可能是恶意膨胀攻击 LLM 上下文） | P1 |
| 3 | **ed25519 签名验证** | Phase 2 引入，manifest 条目含 `signature` 字段，下载后验签 | P2 |
| 4 | **沙箱执行标记** | 远程 Profile 的所有快捷键默认标记 `require_approval=True`，首次执行需用户确认 | P1 |

**快捷键动作白名单实现**：

```python
# 远程 Profile 允许的快捷键动作模式（白名单）
_REMOTE_ACTION_WHITELIST = [
    r"^Ctrl\+[A-Za-z0-9]$",           # 标准快捷键
    r"^Alt\+[A-Za-z0-9]$",            # Alt 快捷键
    r"^F[1-9]|F1[0-2]$",              # 功能键
    r"^type:.{0,500}$",                # 键入（限 500 字符）
    r"^click$",                        # 点击
    r"^scroll_(up|down)$",            # 滚动
]

def _is_safe_remote_action(shortcut: Shortcut) -> bool:
    """远程 Profile 快捷键动作安全检查"""
    action = shortcut.action or ""
    key = shortcut.key or ""
    # 纯快捷键（Ctrl+S 等）始终允许
    if not action or action == "keyboard_shortcut":
        return True
    # 有动作内容的：白名单检查
    return any(re.match(p, action, re.I) for p in _REMOTE_ACTION_WHITELIST)
```

### 4.3 隐私扫描工具（CI 集成）

独立脚本 `scripts/privacy_scan.py`，供 CI 和发布前自检使用：

```python
"""Profile 隐私扫描工具（CI 集成 + 发布前自检）

扫描维度：
1. 绝对路径（Windows / UNC）
2. Windows 用户名模式（C:\Users\xxx）
3. 常见敏感信息（邮箱、手机号、IP 地址）
4. 未清除的经验数据（learned/candidate 计数）
5. 本机绑定数据（anchor_signature、state_fingerprints）
"""
```

---

## 5. 社区激励与信誉体系

### 5.1 Phase 1：轻量反馈机制（本地统计）

**复用成功率本地统计**：在 `store._fetch_remote` 下载 Profile 后，跟踪其使用结果：

```python
# store.py 新增反馈跟踪
class ProfileFeedbackTracker:
    """本地跟踪远程 Profile 的复用成功/失败（Phase 1 轻量方案）"""

    def __init__(self, feedback_dir: str = "~/.deskpilot/feedback"):
        self.feedback_dir = Path(feedback_dir).expanduser()

    def record_success(self, process_name: str, revision: int) -> None:
        """记录一次成功复用"""
        ...

    def record_failure(self, process_name: str, revision: int,
                       reason: str) -> None:
        """记录一次失败（含原因分类：element_miss / action_failed / timeout）"""
        ...

    def get_stats(self, process_name: str) -> dict:
        """返回 {success: int, failure: int, success_rate: float}"""
        ...
```

**手动上报**（Phase 1）：

```powershell
# 上报本地反馈到社区（生成 Issue 模板）
deskpilot feedback --app Notepad --success
deskpilot feedback --app Photoshop --failure --reason "element_miss"
```

### 5.2 Phase 2：信誉分闭环

当 Registry 服务化后，反馈数据可上报到服务端，形成信誉分：

```
ManifestEntry 新增字段：
├── success_count: int = 0        # 全局成功复用次数
├── failure_count: int = 0        # 全局失败次数
├── success_rate: float = 0.0     # 成功率（success / (success + failure)）
├── contributor_id: str = ""      # 贡献者标识
├── contributor_reputation: float = 0.0  # 贡献者信誉分
└── verified: bool = False        # 是否经官方验证
```

**信誉分计算**：

```python
def calculate_reputation(contributor: Contributor) -> float:
    """贡献者信誉分（0-100）

    计算维度：
    - 提交 Profile 数量（每个有效 Profile +5，上限 30）
    - 被下载次数（每次 +1，上限 20）
    - 全局成功率（success_rate × 30，权重最高）
    - 社区 Review 贡献（Review 他人 PR +3/次，上限 10）
    - 惩罚项（恶意 Profile -50/次，低质量被拒 -5/次）
    """
    score = 0.0
    score += min(contributor.profile_count * 5, 30)
    score += min(contributor.total_downloads, 20)
    score += contributor.avg_success_rate * 30
    score += min(contributor.review_count * 3, 10)
    score -= contributor.penalty_score
    return max(0, min(100, score))
```

**检索排序融入**：

```python
# registry.py search 方法增强
candidates.sort(key=lambda e: (
    -e.completeness * 0.4,           # 覆盖度（权重最高）
    -e.success_rate * 0.3,           # 成功率（信誉信号）
    -e.download_count * 0.15,        # 下载量（流行度）
    -e.profile_revision * 0.1,       # 版本新旧
    -e.contributor_reputation * 0.05 # 贡献者信誉（弱信号）
))
```

### 5.3 激励手段

| 激励方式 | 实现 | 效果 |
|----------|------|------|
| **贡献者排行榜** | Registry 网站 / README 展示 Top 贡献者 | 社区认可 |
| **Profile 使用报告** | 定期邮件/通知「你的 Notepad Profile 被 127 人复用」 | 正反馈循环 |
| **官方认证徽章** | 高信誉贡献者的 Profile 标记 `verified: true` | 信任传递 |
| **早期访问权限** | 高信誉贡献者优先体验新功能（如分片 Bundle） | 特权激励 |

---

## 6. 版本管理与兼容性

### 6.1 Schema 升级的社区兼容策略

当前 `is_schema_compatible` 判定：major 版本一致即兼容（`schema_version` 首字符相同）。

社区注册表场景需要更精细的策略：

```python
def is_community_compatible(entry: ManifestEntry,
                            client_schema: str = SCHEMA_VERSION) -> bool:
    """社区 Profile 兼容性判定（增强版）

    规则：
    1. major 不一致 → 拒绝（已有）
    2. major 一致 + minor 更高 → 容忍加载（pydantic extra=ignore，缺失字段取默认值）
    3. major 一致 + minor 更低 → 容忍加载（多余字段被忽略）
    4. layout_version 不匹配 → 标记需要本地迁移（分片 ↔ 单文件）
    """
    entry_major = entry.schema_version.split(".")[0]
    client_major = client_schema.split(".")[0]
    return entry_major == client_major
```

### 6.2 同一软件多版本 Profile 共存

**问题**：PTrade V6 和 V7 的 Profile 可能不同；Notepad（Win10）和 Notepad（Win11）的 UIA 树不同。

**Phase 1 方案**（manifest 扩展）：

```python
class ManifestEntry(BaseModel):
    # ... 已有字段 ...
    app_version: str = ""              # 应用版本（如 "V7.2"、"Win11"）
    os_version: str = ""               # 操作系统版本（如 "Win11-23H2"）
    compatible_os: list[str] = []      # 兼容的 OS 列表（空 = 不限）
```

**检索增强**：

```python
def search(self, name: str,
           app_version: str = "",
           os_version: str = "") -> Optional[ManifestEntry]:
    """增强检索：优先精确匹配版本，回退到不限版本的最优条目"""
    # 1. 精确匹配（process_name + app_version + os_version）
    # 2. 模糊匹配（process_name + app_version，os 不限）
    # 3. 通用匹配（process_name，版本不限）
    ...
```

**Phase 2 方案**：引入 `version_range` 字段（如 `">=7.0,<8.0"`），支持范围匹配。

### 6.3 向后兼容保证

| 场景 | 处理方式 |
|------|----------|
| 客户端 schema 1.3，注册表 Profile schema 1.2 | ✅ 兼容加载（缺失字段取默认值） |
| 客户端 schema 1.3，注册表 Profile schema 1.5 | ✅ 兼容加载（多余字段 extra=ignore） |
| 客户端 schema 1.3，注册表 Profile schema 2.0 | ❌ 不兼容（major 差异，回退本地探查） |
| 客户端 layout 1.0，注册表 Profile layout 2.0 | ⚠️ 下载后本地迁移为分片（`migrate_to_shards`） |

---

## 7. 运营与生态

### 7.1 官方认证 Profile 机制

**认证标准**：

| 条件 | 说明 |
|------|------|
| `completeness >= 0.7` | 高覆盖度 |
| `success_rate >= 0.9` | 全局复用成功率 ≥ 90%（至少 50 次反馈） |
| 通过安全扫描 | 无高危快捷键、无敏感信息 |
| Maintainer 人工审核 | 在真实环境验证核心任务链路 |
| 贡献者信誉分 ≥ 60 | 可靠的贡献者 |

**认证标识**：

```python
class ManifestEntry(BaseModel):
    ...
    verified: bool = False             # 官方认证标记
    verified_at: Optional[datetime] = None  # 认证时间
    verified_by: str = ""              # 认证人
```

认证 Profile 在检索排序中获得额外权重加成，CLI 输出中标记 `✓ verified`。

### 7.2 与 skills.sh / AgentTeams 生态打通

**思路**：DeskPilot 的 SoftwareProfile 可以作为一种特殊的 AgentTeams Worker 技能分发。

```
skills.sh 生态                    DeskPilot 生态
┌──────────────┐                 ┌──────────────────┐
│ SKILL.md     │ ── 映射 ──→    │ SoftwareProfile  │
│ (通用技能)    │                 │ (软件操作知识)    │
├──────────────┤                 ├──────────────────┤
│ skills.sh    │ ── 映射 ──→    │ Registry          │
│ (技能市场)    │                 │ (Profile 注册表)  │
├──────────────┤                 ├──────────────────┤
│ Worker 加载  │ ── 映射 ──→    │ deskpilot run     │
│ SKILL.md     │                 │ (Profile 驱动执行) │
└──────────────┘                 └──────────────────┘
```

**具体打通方式**：

1. **Profile → SKILL.md 转换器**：将 SoftwareProfile 的关键信息（快捷键、菜单路径）
   导出为 SKILL.md 格式，使 AgentTeams Worker 可直接消费
2. **Registry 双向同步**：skills.sh 上的 DeskPilot 类型技能自动同步到 Profile Registry
3. **MCP 桥接**：AgentTeams Worker 通过 MCP 协议调用 `deskpilot_observe` / `deskpilot_act`，
   自动利用社区 Profile

```python
# 实际实现：Profile → SKILL.md 导出（deskpilot/profile/skill_export.py）
def profile_to_skill_md(profile: SoftwareProfile) -> str:
    """将 SoftwareProfile 导出为 SKILL.md 格式（AgentTeams 兼容）"""
    available_shortcuts = [sc for sc in profile.known_shortcuts if sc.is_available]
    shortcuts_md = "\n".join(
        f"- `{sc.key}`: {sc.action}"      # Shortcut 无 description 字段
        for sc in available_shortcuts
    )
    top_menus = profile.menu_structure[:5]  # list[MenuPath]，需遍历 .path
    menus_md = "\n".join(
        f"- {' → '.join(m.path)}" for m in top_menus
    )
    # 任务路径使用 tp.intent（非 task_description），steps 为 list[dict]
    tasks_md = "\n".join(
        f"- **{tp.intent}**: {len(tp.steps)} 步"
        f"  （置信度 {tp.experience_confidence:.0%}）"
        for tp in profile.task_paths[:5]
    )
    return f"""---
name: deskpilot-{profile.process_name.replace('.exe', '')}
version: 1.0.0
author: DeskPilot Community
description: {profile.app_name} 桌面操作技能
tags: [desktop, windows, automation]
completeness: {profile.completeness:.2f}
---

# {profile.app_name}

## 快捷键
{shortcuts_md}

## 菜单路径
{menus_md}

## 窗口信息
- process_name: `{profile.process_name}`
- window_class: `{profile.window_class}`
"""
```

### 7.3 社区 Profile 质量飞轮

```
贡献者探查软件
      │
      ▼
发布 Profile 到社区 ──→ CI 自动校验 ──→ Maintainer Review ──→ 合并
      │                                                        │
      ▼                                                        ▼
获得信誉分 ←── 被其他用户下载 ←── 检索排序靠前 ←── 高成功率
      │
      ▼
激励贡献更多 / 更高质量的 Profile
```

---

## 8. 端到端协作流程全景（已实现）

> M0-M7 全部落地后的完整协作流程，覆盖**贡献者发布 → 注册表存储 → 消费者复用 → 反馈闭环 → 生态分发**五个阶段。

### 8.1 流程总览

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        贡献者侧（发布流程）                              │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  ① 探查软件                                                             │
│     deskpilot inspect <app>                                             │
│     → 生成 SoftwareProfile（快捷键 / 菜单 / 元素 / 任务路径）             │
│                                                                         │
│  ② 发布到本地注册表                                                       │
│     deskpilot publish <app>                                             │
│       ├─ sanitize_for_publish()  → 9 维度隐私脱敏                        │
│       ├─ sha256(payload)         → 内容摘要                              │
│       ├─ sign_payload()          → ed25519 签名（如配置了私钥）            │
│       └─ registry.publish()      → manifest 登记 + 文件存储               │
│                                                                         │
│  ③ 发布到社区注册表（可选，--community）                                   │
│       ├─ backend=github → GitHubRegistry → 生成 PR 链接                  │
│       └─ backend=http   → HTTPRegistry → POST /api/v1/publish            │
│                                                                         │
│  ④ 导出为 SKILL.md（可选）                                               │
│     deskpilot export-skill <app>                                        │
│     → profile_to_skill_md() → ~/.deskpilot/skills/<app>/SKILL.md        │
│     → AgentTeams Worker 可直接消费                                       │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                     注册表服务端（存储与索引）                              │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  三种后端（配置切换 DESKPILOT_REGISTRY_BACKEND，接口不变）：                │
│                                                                         │
│  ┌──────────────────┬───────────────────┬──────────────────┐             │
│  │ LocalDirRegistry │ GitHubRegistry    │ HTTPRegistry     │             │
│  │ （本地目录）      │ （GitHub Releases）│ （FastAPI 服务）  │             │
│  ├──────────────────┼───────────────────┼──────────────────┤             │
│  │ manifest.json    │ manifest.json     │ PostgreSQL/SQLite│             │
│  │ profiles/*.json  │ + Release 附件     │ + S3/R2 存储     │             │
│  └──────────────────┴───────────────────┴──────────────────┘             │
│                                                                         │
│  HTTP Registry API（8 端点）：                                            │
│  ├─ GET  /health                              健康检查                   │
│  ├─ GET  /api/v1/search?q=&app_version=&os_version=  5 维排序检索        │
│  ├─ GET  /api/v1/download/{name}/{rev}        下载（sha256 校验）        │
│  ├─ POST /api/v1/publish                      发布（脱敏+签名+登记）      │
│  ├─ GET  /api/v1/manifest                     全量 manifest              │
│  ├─ POST /api/v1/feedback                     反馈上报（实时更新信誉）     │
│  ├─ GET  /api/v1/reputation/{contributor_id}  贡献者信誉查询              │
│  └─ GET  /api/v1/leaderboard?top=N            贡献者排行榜                │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                        消费者侧（复用流程）                               │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  ⑤ 获取 Profile                                                        │
│     get_by_app_name(app)                                                │
│       ├─ L1 内存 → L2 磁盘 → L3 注册表                                  │
│       └─ L3 按 registry_backend 路由：                                   │
│           ├─ local:  LocalDirRegistry.search / download                 │
│           ├─ github: GitHubRegistry.search / download                   │
│           └─ http:   HTTPRegistry.search / download                     │
│                                                                         │
│  ⑥ 安全处置（下载侧）                                                    │
│     secure_remote_profile()                                             │
│       ├─ source = "community_remote"（全链路可审计来源）                   │
│       ├─ 经验降权：learned/candidate → candidate + 计数清零               │
│       ├─ 高危语义扫描：删除/格式化/清空 → is_available=False              │
│       ├─ 动作白名单：非安全模式 → is_available=False                      │
│       ├─ 元素上限：>10000 截断（防恶意膨胀攻击 LLM 上下文）                │
│       └─ 视觉标定状态清除（坐标不跨机）                                   │
│                                                                         │
│  ⑦ 签名验证（如配置 require_signature）                                   │
│     verify_or_reject(payload, signature)                                │
│       ├─ require=False + 无签名 → 放行                                   │
│       ├─ require=False + 有签名 → 尝试验签，失败仅警告                     │
│       ├─ require=True  + 无签名 → 拒绝                                   │
│       └─ require=True  + 有签名 → 必须验签通过                            │
│                                                                         │
│  ⑧ 反馈记录                                                             │
│     deskpilot feedback --app <app> --success / --failure --reason xxx   │
│     → ProfileFeedbackTracker → ~/.deskpilot/feedback/<app>.jsonl        │
│                                                                         │
│  ⑨ 信誉闭环                                                             │
│     deskpilot reputation --sync                                         │
│     → apply_reputation_to_manifest()                                    │
│     → 反馈数据批量同步到 manifest 信誉字段                                 │
│     → 下次 search 自动按 5 维加权排序：                                    │
│        completeness×0.4 + success_rate×0.3 + download×0.15              │
│        + revision×0.1 + contributor_reputation×0.05                     │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 8.2 检索排序 5 维加权公式

```python
# registry.py — LocalDirRegistry / GitHubRegistry / HTTPRegistry 三端统一
candidates.sort(key=lambda e: (
    -e.completeness * 0.4,            # 覆盖度（权重最高）
    -e.success_rate * 0.3,            # 成功率（信誉信号）
    -e.download_count * 0.15,         # 下载量（流行度）
    -e.profile_revision * 0.1,        # 版本新旧
    -e.contributor_reputation * 0.05, # 贡献者信誉（弱信号）
))
```

### 8.3 信誉分 5 维计算公式

```python
# reputation.py — calculate_reputation()
score = 0.0
score += min(profile_count * 5, 30)       # 提交 Profile 数量（上限 30）
score += min(total_downloads, 20)          # 被下载次数（上限 20）
score += avg_success_rate * 30             # 全局成功率（权重最高，上限 30）
score += min(review_count * 3, 10)         # Review 贡献（上限 10）
score -= penalty_score                     # 惩罚项（恶意 -50/次，低质量 -5/次）
return max(0, min(100, score))             # clamp [0, 100]
# 注：无惩罚时最大理论分 = 30+20+30+10 = 90
```

### 8.4 发布侧 9 维度脱敏清单

| # | 脱敏维度 | 处理方式 | 代码位置 |
|---|----------|----------|----------|
| 1 | 绝对路径（`launch_method.command`） | 仅保留文件名 | `registry.py` `sanitize_for_publish` |
| 2 | 本地经验条目（learned/candidate） | 回退 inspection + 计数清零 | 同上 |
| 3 | 窗口标题（`title_pattern`） | 替换 user@host / 用户名 / 用户目录 | 同上 `_sanitize_title()` |
| 4 | UIAElement.name 中的路径 | 仅保留文件名 | 同上 |
| 5 | `help_text` | 清空（含应用内部路径） | 同上 |
| 6 | `page_snapshots` | 清空（可能含用户数据引用） | 同上 |
| 7 | `state_fingerprints` | 清空（本机环境绑定） | 同上 |
| 8 | `anchor_signature` | 清空（像素签名与本机 DPI 绑定） | 同上 |
| 9 | `is_ref_anchor` / `ref_stability` | 重置（标定资产不跨机） | 同上 |

附加：`vision_calibrated` / `vision_stale` 重置为 False；`source` 标记为 `"community_published"`。

### 8.5 下载侧安全校验分层

```
secure_remote_profile(profile)
  │
  ├─ 1. source = "community_remote"（来源标记）
  ├─ 2. 经验降权：learned/candidate → candidate + 计数清零
  ├─ 3. 元素上限检查：>remote_profile_max_elements(10000) 截断
  │
  ├─ 4. 逐快捷键并行双重检查：
  │     ├─ [A] 高危语义扫描：action 含 删除/格式化/清空/drop/format/purge
  │     │     → is_available=False
  │     └─ [B] 动作白名单分层判定：
  │           ├─ 危险前缀检测（execute_command/delete_file/run:）→ 拒绝
  │           ├─ 标准快捷键 key（Ctrl+X / Alt+F4 / F5）→ 放行
  │           └─ 白名单内容（type:xxx / click / scroll_xxx）→ 放行
  │           └─ 不匹配 → is_available=False
  │
  └─ 5. 视觉标定状态清除（vision_calibrated/stale = False）
```

### 8.6 配置项完整对照

| 环境变量 | 默认值 | 用途 | 引入里程碑 |
|----------|--------|------|------------|
| `DESKPILOT_REGISTRY_BACKEND` | `local` | 注册表后端（local/github/http） | M2 |
| `DESKPILOT_REGISTRY_GITHUB_REPO` | `Sandwich-git/DeskPilot-profiles` | GitHub 仓库地址 | M2 |
| `DESKPILOT_REGISTRY_MANIFEST_CACHE_TTL` | `3600` | manifest 缓存 TTL（秒） | M2 |
| `DESKPILOT_REGISTRY_ENDPOINT` | `http://localhost:8900` | HTTP Registry 服务地址 | M5 |
| `DESKPILOT_REGISTRY_SERVER_PORT` | `8900` | Registry 服务监听端口 | M5 |
| `DESKPILOT_FEEDBACK_DIR` | `~/.deskpilot/feedback` | 反馈数据目录 | M3 |
| `DESKPILOT_REQUIRE_SIGNATURE` | `False` | 强制要求远程 Profile 签名 | M4 |
| `DESKPILOT_SIGNING_KEY_PATH` | `""` | 发布者私钥 PEM 路径 | M4 |
| `DESKPILOT_TRUSTED_KEYS_DIR` | `~/.deskpilot/trusted_keys` | 受信公钥目录 | M4 |
| `DESKPILOT_REMOTE_PROFILE_MAX_ELEMENTS` | `10000` | 远程 Profile 元素上限 | M1 |

### 8.7 CLI 命令与 MCP 工具速查

**CLI 命令（M3-M7 新增）**：

| 命令 | 用途 | 关键参数 |
|------|------|----------|
| `deskpilot feedback` | 上报复用反馈 | `--app` / `--success` / `--failure --reason` |
| `deskpilot signing-keygen` | 生成 ed25519 密钥对 | `--dir`（默认 ~/.deskpilot/keys） |
| `deskpilot registry-serve` | 启动 HTTP Registry 服务 | `--port` / `--host` / `--data-dir` |
| `deskpilot reputation` | 信誉体系管理 | `--sync`（同步反馈到 manifest）/ `--show`（查看贡献者） |
| `deskpilot export-skill` | 导出 Profile 为 SKILL.md | `<软件名>` / `--output` |

**MCP 工具（M7 新增）**：

| 工具 | 用途 |
|------|------|
| `deskpilot_skill_export` | 按 app_name 导出 Profile 为 SKILL.md |
| `deskpilot_skill_list` | 列出所有可导出的 Profile 摘要 |

---

## 9. 里程碑节点与技术选型汇总

### 9.1 里程碑

| 里程碑 | 时间 | 交付物 | 验收标准 |
|--------|------|--------|----------|
| **M0 开源首发** | Day 0 | 本地注册表 + 基本脱敏 + 贡献指南 | `deskpilot publish` 可用；12 单测绿 |
| **M1 增强脱敏** | +2 周 | `sanitize_for_publish` 增强版 + privacy_scan.py | 覆盖 9 个脱敏维度；CI 集成 |
| **M2 GitHub Registry** | +1 月 | `deskpilot-profiles` 仓库 + GitHub Actions CI + `GitHubRegistry` 实现 | PR 提交 → CI 校验 → 合并 → manifest 自动更新 |
| **M3 反馈机制** | +2 月 | `ProfileFeedbackTracker` + `deskpilot feedback` CLI | 本地成功率统计可用 |
| **M4 签名验证** | +3 月 | ed25519 签名 + `require_signature` 配置 | 签名校验单测覆盖 |
| **M5 HTTP Registry** | +4 月 | HTTPRegistry 客户端 + FastAPI 服务端 + CLI registry-serve | search/download/publish/manifest API 可用 |
| **M6 信誉体系** | +6 月 | ManifestEntry 信誉字段 + search 排序融入 + 反馈闭环同步 + 贡献者排行榜 + CLI reputation | 检索排序融入信誉分 |
| **M7 生态打通** | +9 月 | profile_to_skill_md 转换器 + MCP skill_export/skill_list + CLI export-skill | AgentTeams Worker 可消费 Profile |

### 9.2 技术选型汇总

| 维度 | Phase 1 选型 | Phase 2 选型 | 理由 |
|------|-------------|-------------|------|
| 注册表托管 | GitHub Releases | FastAPI + R2 | 零运维起步 → 规模化独立服务 |
| 索引格式 | manifest.json（单文件） | PostgreSQL + 内存索引 | 千级条目 JSON 够用 → 万级需数据库 |
| 搜索 | 关键词匹配（已有） | Meilisearch / 嵌入向量 | 零依赖 → 语义精度提升 |
| 认证 | GitHub 账号（PR 流程） | GitHub OAuth | 零额外注册 |
| 签名 | 无（CI 校验足够） | ed25519 | 按需引入 |
| 分片分发 | 单文件 JSON | .dpp Bundle（zip） | 大型软件需要分片 |
| 反馈收集 | 本地 JSONL + 手动上报 | HTTP API 自动上报 | 渐进式 |

### 9.3 风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|----------|
| 恶意 Profile 注入 | 用户执行危险操作 | 多层防御：CI 扫描 + 安全白名单 + 下载侧降权 + SafetyGuard 兜底 |
| 低质量 Profile 泛滥 | 检索体验下降 | completeness 门槛 + 信誉分排序 + 官方认证 |
| Schema 升级导致大面积不兼容 | 社区 Profile 失效 | 严格遵循 C07 兼容策略；major bump 前提供迁移工具 |
| 隐私泄露（脱敏不全） | 法律/信誉风险 | 9 维度脱敏 + CI 隐私扫描 + 发布前自检工具 |
| GitHub 托管性能瓶颈 | 下载变慢 | manifest CDN 缓存 + 迁移到独立服务（Phase 2） |

---

## 10. 接口清单（全阶段）

| 阶段 | 新增/变更 | 说明 |
|------|----------|------|
| M0 | `LocalDirRegistry`（已有） | 本地目录模拟 |
| M1 | `sanitize_for_publish` 增强 + `privacy_scan.py` | 9 维度脱敏 |
| M2 | `GitHubRegistry` + CI validate.yml | GitHub-based 注册表 |
| M3 | `ProfileFeedbackTracker` + `deskpilot feedback` | 反馈机制 |
| M4 | `ed25519` 签名/验签 + `require_signature` 配置 | 签名验证 |
| M5 | `HTTPRegistry` + FastAPI 服务 + CLI registry-serve | 独立注册表服务 |
| M6 | `ManifestEntry` 信誉字段 + 排序增强 + `reputation.py` + CLI reputation | 信誉体系 |
| M7 | `profile_to_skill_md` + MCP skill_export/skill_list + CLI export-skill | 生态打通 |
