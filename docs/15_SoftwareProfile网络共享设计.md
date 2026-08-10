# DeskPilot SoftwareProfile 网络共享设计（L3 社区注册表）

> **模块定位**：把"陌生软件适配一次"升级为"全网受益"——Agent 遇到新软件时先查社区注册表，命中即下载复用，未命中才本地探查，探查结果可反哺社区。
> **上游**：SoftwareProfile 存储（→[02_SoftwareProfile接入与推理机制](./02_SoftwareProfile接入与推理机制.md)）、分片与检索（→[14_SoftwareProfile_v2分片存储与语义检索设计](./14_SoftwareProfile_v2分片存储与语义检索设计.md)）
> **下游**：安全与审计（→[04_安全与审计](./04_安全与审计.md)）、经验沉淀层（→[12_经验沉淀层设计](./12_经验沉淀层设计.md)）
> **版本**：v1.0 | 2026-08-06 | 状态：**最小闭环已实现**（profile/registry.py；12 单测覆盖，本地目录模拟注册表）

---

## 1. 背景与目标

三层缓存（docs/02 §9）中 L3 远程层原为预留桩（`_fetch_remote` 返回 None）。本期按**最小闭环优先**落地：

1. **G1 复用链路**：本地 L1/L2 未命中 → 查注册表（`process_name` 主键，C06 口径）→ 版本/schema 兼容判定 → 下载 → 完整性与安全校验 → 落盘 L2
2. **G2 回退不变**：未命中/不兼容/校验失败 → 静默回退本地探查链路（inspect），既有行为零变化
3. **G3 发布通道**：本地探查产物可 publish 到注册表供其他实例复用
4. **G4 模拟远程**：暂不引入真实网络服务，用本地目录模拟注册表与存储；接口按未来 HTTP Registry 设计，换实现不动调用方

---

## 2. 模拟远程约定（当前实现形态）

```
~/.deskpilot/registry/              # settings.registry_dir（DESKPILOT_REGISTRY_DIR）
├── manifest.json                   # 清单索引（ManifestEntry 数组）
└── profiles/<process>_<rev>.json   # Profile 存储（rev 递增，旧版保留可回退）
```

- 同进程名重复发布：`profile_revision` 递增，manifest 只留最新条目，历史文件保留
- 原子写（tmp→rename + .bak）与既有 store 口径一致
- 未来演进：同一接口换 FastAPI Registry 服务（search/download/publish 语义不变），分片型 Profile 以 Bundle（.dpp zip）打包分发（当前最小闭环仅支持单文件布局）

---

## 3. 版本体系与检索

**三层版本**（各司其职）：

| 版本 | 载体 | 作用 |
|------|------|------|
| `schema_version`（1.2） | Profile 本体 | 字段契约兼容判定，复用 `is_schema_compatible`（major 一致即可用，C07） |
| `layout_version`（1.0/2.0） | manifest 条目 | 单文件 vs 分片；v1.x 下载后可本地 `migrate_to_shards` 升级（docs/14） |
| `profile_revision` | manifest 条目 | 内容版本（同进程名递增 + uploaded_at），判断"是否有更新" |

**ManifestEntry 字段**：`process_name / app_name / schema_version / layout_version /
profile_revision / sha256 / size / completeness / uia_coverage / filename /
uploaded_at / download_count`。

**检索规则**（`LocalDirRegistry.search`）：
- 主键匹配 `process_name`（自动补 `.exe`），次选 `app_name` 精确匹配
- 多候选排序：`completeness` 降序 → `download_count` 降序 → `revision` 降序，取最优

---

## 4. 安全设计（社区内容 = 不可信输入）

下载的 Profile 会直接参与动作生成，等价于"别人替你决定点哪里"，因此：

| # | 机制 | 实现 |
|---|------|------|
| 4.1 | **完整性** | 下载即比对 sha256，失败视为未命中回退探查；ed25519 发布者签名为后续增强 |
| 4.2 | **来源降权** | 远程 Profile 标记 `source="community_remote"`；其中 learned/candidate 经验条目强制降为 `candidate` 且计数清零——社区经验不继承本地信任，复用一次验证一次（经验沉淀层置信度机制自动接管，docs/12） |
| 4.3 | **执行不豁免** | SafetyGuard 照常实时判定风险（docs/04 口径）；高危语义命中（删除/格式化/清空/format/purge…）的快捷键置 `is_available=False`，只禁自动复用不删条目 |
| 4.4 | **隐私脱敏（发布侧）** | 绝对路径仅保留文件名（launch_method.command）；本地经验条目回退 inspection 口径不外流；标定状态不跨机继承（下载侧同时清 `vision_calibrated/vision_stale`） |
| 4.5 | **TTL 基准** | 下载时刻重置 `inspected_at`，本地 TTL 从下载起算；过期后重新走 L3 拉最新 revision |

---

## 5. 复用链路与回退策略

```
get_by_app_name(app)
  ├─ L1 内存命中 → 返回
  ├─ 分片目录探测（docs/14）→ ShardedProfileStore
  ├─ L2 磁盘命中（schema 兼容 + TTL）→ 返回
  └─ L3 _fetch_remote（本期实现）
       ├─ registry_enabled=false → None（回退探查）
       ├─ search 未命中 → None（回退探查）
       ├─ download sha256 失败 → None（回退探查）
       ├─ schema 不兼容（major≠1）→ None（回退探查，日志告警）
       └─ 通过 → secure_remote_profile → 落盘 L2 → 返回
```

**回退铁律**：L3 任何异常静默降级为 None，调用方（Manager/CLI/MCP）继续走 inspect 本地探查，行为与无网络共享时完全一致。

---

## 6. 接口清单（已实现）

| 入口 | 说明 |
|------|------|
| `SoftwareProfileStore._fetch_remote` | L3 拉取实现（store.py） |
| `LocalDirRegistry.publish/search/download` | 注册表客户端（profile/registry.py） |
| `sanitize_for_publish` / `secure_remote_profile` | 发布侧脱敏 / 下载侧安全处置 |
| CLI `deskpilot publish <app>` | 发布本地 Profile |
| MCP `deskpilot_publish_profile(app_name)` | 发布（宿主 Agent 可调） |
| `settings.registry_enabled / registry_dir` | 开关与目录（环境变量 DESKPILOT_REGISTRY_*） |

---

## 7. 后续演进（docs/18 社区共建实施方案）

| 阶段 | 状态 | 说明 |
|------|------|------|
| M1 增强脱敏（9 维度） | ✅ 已实现 | sanitize_for_publish + 动作白名单 + 元素上限 |
| M2 GitHub Registry | ✅ 已实现 | RegistryBackend Protocol + GitHubRegistry + 多后端路由 + CLI --community |
| M3 反馈机制 | ✅ 已实现 | ProfileFeedbackTracker + deskpilot feedback CLI + JSONL 本地统计 |
| M4 签名验证 | ✅ 已实现 | ed25519 签名/验签 + ManifestEntry.signature + require_signature + 下载侧验签 |
| M5 HTTP Registry | ✅ 已实现 | HTTPRegistry 客户端 + FastAPI 服务端 + CLI registry-serve + 5 API 端点 |
| M6 信誉体系 | ✅ 已实现 | ManifestEntry 信誉字段 + search 排序融入 + 反馈闭环同步 + 贡献者排行榜 + CLI reputation |
| M7 生态打通 | ✅ 已实现 | profile_to_skill_md 转换器 + MCP skill_export/skill_list + CLI export-skill |

详见 →[18_SoftwareProfile社区共建实施方案](./18_SoftwareProfile社区共建实施方案.md)（§8 端到端协作流程全景）
