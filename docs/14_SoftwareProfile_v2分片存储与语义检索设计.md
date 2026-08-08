# DeskPilot SoftwareProfile v2.0 分片存储与语义检索设计

> **模块定位**：解决大型软件（PS/Office 级，2000+ 菜单项、多面板、状态相关 UI）下
> "单文件超大 Profile 无法全量喂给 LLM"的问题。将 Profile 从"一张大快照"演进为
> "core 常驻 + 域分片按需检索"，由语义检索层决定每次给 LLM 注入什么。
> **上游**：SoftwareProfile v1.2 schema（→[02_SoftwareProfile接入与推理机制](./02_SoftwareProfile接入与推理机制.md)）、经验沉淀层（→[12_经验沉淀层设计](./12_经验沉淀层设计.md)）
> **下游**：OperatorAgent 规划注入（→[03_Agent编排与协作](./03_Agent编排与协作.md)）、MCP/CLI 接口（→[05_产品形态与接口设计](./05_产品形态与接口设计.md)）
> **版本**：v1.1 | 2026-08-06 | 状态：**设计稿（已按 CodeReview 子代理审查意见修订）**
> （实现落点：profile/shard_models.py、profile/sharding.py）

---

## 1. 背景与问题

v1.x 的 Profile 是**单文件全量快照**（`~/.deskpilot/profiles/<app>.json`）。对记事本量级
（几十个元素）完全够用；但对 PS 量级软件会出现三个递进的失效：

| 阶段 | 现象 | 根因 |
|------|------|------|
| 存储膨胀 | 全量探查后单 JSON 达 MB 级 | 菜单树/面板元素全枚举 |
| 加载变慢 | L2 磁盘读 + pydantic 解析 >100ms | 与"任务只需要 1% 信息"不匹配 |
| **上下文爆炸（核心）** | 完整 Profile 无法塞进 LLM 提示词，塞下也稀释注意力 | 缺少"任务意图 → 相关子集"的检索层 |

**关键判断**：磁盘不是瓶颈，**LLM 上下文预算**才是。因此 v2.0 的核心不是"压缩存储"，
而是"按意图分片 + 按需注入"。

---

## 2. 设计目标与非目标

### 2.1 目标

1. **G1 分片存储**：core 常驻（身份/窗口/全局快捷键/顶级菜单骨架，<10KB）+ 域分片惰性加载
2. **G2 语义检索**：给定任务意图文本，检索出相关分片与元素，**零外部依赖**（默认关键词/模糊匹配，预留嵌入打分钩子）
3. **G3 三级渐进注入**：L0 摘要永远给 → L1 域分片按意图检索 → L2 元素钻取执行时取，总注入受 token 预算约束
4. **G4 向后兼容**：v1.x 单文件路径**行为不变**；分片布局按需迁移（lazy），不强制

### 2.2 非目标（明确边界）

| 事项 | 归属 |
|------|------|
| 分片内容的探查生成 | InspectorAgent（分片是存储/检索形态，不改变探查逻辑） |
| 嵌入模型本身 | 可选外部能力（钩子接口），默认不引入依赖 |
| 跨进程分片并发写 | 沿用现有"原子写 tmp→rename"口径，单写者假设不变 |
| 语义标注（semantic_tag）的生成 | 探查端 LLM 批量标注 / manual 导入（v1.2 字段已就位） |

---

## 3. 版本口径决策：布局版本与 schema 版本解耦

**审查前的原始设想**：sharding 直接走 `schema_version "2.0"`（major），全量重探。

**问题**：major bump 会使 `is_schema_compatible=False`，现存全部 v1.x Profile 被判失效
触发重探——对记事本等已验证软件是纯损失；且分片本质是**存储布局**变更，
SoftwareProfile 内部字段（v1.2）并无破坏性变化。

**决策（R1）**：引入独立的**布局版本** `layout_version`，与 `schema_version` 正交：

| 维度 | 含义 | 当前值 | 兼容判定 |
|------|------|--------|---------|
| `schema_version` | SoftwareProfile 字段契约 | "1.2"（不变） | 沿用 C07（major 一致即兼容） |
| `layout_version` | 存储布局（单文件 vs 分片目录） | "1.0" 单文件 / "2.0" 分片 | 双布局共存，按目录结构自动识别 |

- v1.x 单文件继续由 `SoftwareProfileStore` 处理，路径与行为零变化
- v2.0 分片目录由新 `ShardedProfileStore` 处理
- 迁移工具 `migrate_to_shards()` 显式调用（消费端不隐式迁移），迁移后写 `layout_version="2.0"`

**配套修正（审查 S6-2）**：`profile/models.py` 中 `_NEXT_MAJOR_SCHEMA_VERSION`
注释同步修正为“分片存储走 layout_version，不触发 schema major bump”，
避免后续实现者误将分片做成 schema 2.0 导致全量重探。

---

## 4. 存储布局

```
~/.deskpilot/profiles/
├── notepad.json                    # v1.x 单文件（原样保留，小软件不分片）
└── photoshop/                      # v2.0 分片目录（目录存在即 layout 2.0）
    ├── core.json                   # 常驻核心（SoftwareProfile 子集语义，见 §5.1）
    ├── index.json                  # 分片索引（检索入口，见 §5.2）
    ├── shard_layers.json           # 域分片：图层面板
    ├── shard_filters.json          # 域分片：滤镜菜单
    └── shard_adjust.json           # 域分片：调色（Slider 密集区）
```

**规则**：
- 目录命名沿用 `_sanitize_name(app_name)`，目录 vs 文件同名共存属异常态（见 §8）
- 每个文件独立原子写（tmp→rename + .bak），与现有 store 口径一致
- 分片上限软约束：单分片 ≤ 200 条目，超限拆分即新 shard_id（如 `layers_2`），
  index 中为独立 entry（审查 S7：shard_id 与文件保持 1:1，不引入多文件映射）

---

## 5. Schema 设计（profile/shard_models.py）

### 5.1 core.json —— 复用 SoftwareProfile，不新增模型

core 就是一个**精简填充的 SoftwareProfile**（schema 1.2）：

| 填充 | 不填充（移入分片） |
|------|-------------------|
| 身份（app_name/process_name/window_class/title_pattern）、launch_method | 域内 interactive_elements |
| 顶级菜单骨架（menu_structure 仅一级路径，无叶子） | 域内菜单叶子路径 |
| 全局快捷键（known_shortcuts 中 source≠domain 的通用项） | 域内快捷键/拖拽/滚动描述 |
| **全局 functional_regions**（DragEndpoint.region_name 的引用键，
  拖拽描述移入分片后 region 引用不悬空，审查 M2-1） | |
| calibration_info、app_family、vision 标记、
  **completeness / coverage 迁移时原值保留**（全局口径，纯搬运不重算；
  JIT 回填新分片后由 Inspector 按全局口径重算回写，审查 S1） | |
| **新增可选字段** `shard_domains: list[str]`（分片域清单，minor 兼容） | |

> 契约变更说明：`SoftwareProfile` 仅新增 `shard_domains` 一个可选字段（默认空列表），
> 属 minor 兼容变更；`layout_version` 不落字段，由目录结构表达（决策 R1）。

### 5.2 index.json —— 分片索引（检索入口）

```python
class ShardIndexEntry(BaseModel):
    shard_id: str                      # "layers"（与文件名 shard_<id>.json 1:1 对应）
    title: str                         # "图层面板"
    keywords: list[str]                # ["图层", "混合模式", "图层排序", "蒙版"]
    semantic_tags: list[str]           # 与元素 semantic_tag 同源
    entry_count: int = 0               # 条目总数（规模估计）
    has_learned: bool = False          # 该分片含 learned/candidate 经验条目（TTL 聚合豁免用）
    updated_at: datetime               # 分片更新时间的唯一事实源（审查 M2-2）

class ShardIndex(BaseModel):
    layout_version: str = "2.0"
    app_name: str
    shards: list[ShardIndexEntry]
```

索引与分片**同源生成、原子替换**，避免检索读到悬空引用；分片文件存在但索引缺失时
按"分片损坏"处理（跳过该分片，日志告警，触发该域重探）。

### 5.3 shard_\<id\>.json —— 域分片

```python
class ProfileShard(BaseModel):
    schema_version: str = SCHEMA_VERSION     # 与 SoftwareProfile 同步（1.2）
    shard_id: str                            # "layers"
    domain_title: str                        # "图层面板"（LLM 可读标题）
    keywords: list[str] = []                 # 检索关键词（与 index 冗余存储，分片自描述）
    # ── 复用 v1.2 既有模型，域内子集 ──
    interactive_elements: list[UIAElement] = []
    menu_structure: list[MenuPath] = []
    known_shortcuts: list[Shortcut] = []
    drag_descriptors: list[DragDescriptor] = []
    scroll_descriptors: list[ScrollDescriptor] = []
    virtualized_containers: list[ContainerInfo] = []
    # ── 经验沉淀计数（域级汇总，展示用）──
    learned_count: int = 0
```

**设计要点**：
- 分片内条目类型与 v1.2 完全一致，`ProfileConsumer` 的既有消费逻辑
  （四策略查找、ActionSpaceSummary）可无缝作用于"core + 检索命中的分片"合成视图
- `functional_regions` 统一归 core（全局坐标系语义），分片不重复存储；
  域级局部失效不连坐其他域（updated_at 以 index 为唯一事实源，审查 M2-2）
- 条目唯一键：`automation_id`（回退 `UIAElement.fallback_id`），迁移/JIT 回填时
  校验去重，重复条目保留经验计数高者（审查 S2-2）

---

## 6. 检索接口设计（profile/sharding.py）

### 6.1 默认检索器：关键词打分（零依赖）

```python
class ShardRetriever:
    def __init__(self, store: ShardedProfileStore,
                 scorer: Optional[Callable[[str, ShardIndexEntry], float]] = None):
        """scorer 为嵌入打分钩子（G2）；缺省用内置关键词打分"""

    async def retrieve(self, app_name: str, intent: str,
                       budget_tokens: int = 2000) -> RetrievalResult:
        """按意图检索分片与元素，打包到 token 预算内"""
```

**默认打分规则**（`_keyword_score`，审查 S3-1 修订）：
- 意图分词：空白/标点切分 token；连续 CJK 段额外做**字符 2-gram 切分**
  （零依赖，避免整串 token 与 keywords 无法对齐导致召回崩塌）
- 命中 `keywords`/`semantic_tags`：每命中 +2.0；命中 `title`：+3.0
- 复用 `fuzzy_match` 双向子串兜底，权重提升为 **+1.5**（原 1.0 系统性压低子串命中）
- 得分 0 的分片不注入

**预算打包**（贪心）：分片按得分降序，逐分片估算 token，累计超预算即停；
至少保证注入 1 个分片（哪怕截断到其 top-N 元素）。

**token 估算口径**（审查 S3-2 修订，废弃统一折半）：
`tokens ≈ CJK字符数 × 1 + ASCII长度 ÷ 4`，中文密集分片不再低估。

### 6.2 三级渐进注入（G3）

| 级别 | 内容 | 触发时机 | 预算占比 |
|------|------|---------|---------|
| **L0 摘要** | 域目录（各分片 title + keywords 一句话）+ 全局快捷键 top-10 | 规划阶段永远注入 | ≤10% |
| **L1 域分片** | `retrieve()` 命中的分片（ActionSpaceSummary 形态） | 规划阶段按意图检索 | ≤80% |
| **L2 元素钻取** | 单个目标元素完整详情（含 value_capability/automation_id） | 执行阶段 `load_for_execution` | 按需 |

对外消费接口（审查 S5 修订：**不挂在单 Profile 的 ProfileConsumer 上**，
而是 `ShardedProfileStore` 的独立方法，因其需要 store/retriever 访问权）：

```python
# ShardedProfileStore
async def build_llm_context(self, app_name: str, intent: str,
                            budget_tokens: int = 2000) -> dict:
    """返回 {"digest": str, "operations": [...], "budget_used": int, "retrieval_miss": bool}
    供 Operator/Planner 组装提示词；分片型走检索路径"""
```

单文件 Profile 的规划注入保持现状（`ProfileLoader.load_for_planning` →
`get_action_space_summary`），行为不变。

### 6.3 执行路径（L2 钻取）的分片适配（审查 S5 修订）

`ProfileLoader.load_for_execution` 增加分片分支：目录形态应用按意图先经
`ShardRetriever` 检索命中分片，再在"core + 命中分片"合成视图上做四策略查找；
避免返回 core-only 视图导致域内元素必 miss，也避免全量合成击穿惰性加载目标。

### 6.4 零命中 → JIT 回填的交接契约（审查 S4 修订）

- `retrieve()` 零命中时返回 `retrieval_miss=True` + miss 线索（意图文本、
  L0 摘要已注入的事实）
- **当次任务不等回填**：只享受 L0 摘要 + 运行时实时扫描
- 任务结束后由经验沉淀回写链路（docs/12 flush 时机）携带 miss 线索，
  触发 Inspector 对该域补探，新分片写入后**原子刷新 index**，下次任务受益
- 补探失败不影响任务结果（miss 线索仅记录，不阻塞）

### 6.5 嵌入钩子（预留，不默认启用）

`scorer` 参数接受 `(intent, ShardIndexEntry) -> float` 的任意实现（如宿主侧嵌入服务、
sentence-transformers）。本实现不引入任何向量库依赖；文档注明接入位置仅此一处。

---

## 7. 兼容与迁移

### 7.1 共存矩阵

| 存储形态 | 读 | 写 | 检索 |
|---------|----|----|------|
| v1.x 单文件（layout 1.0） | SoftwareProfileStore（不变） | 同左（不变） | 规划注入保持 get_action_space_summary |
| v2.0 分片目录（layout 2.0） | ShardedProfileStore | ShardedProfileStore | ShardRetriever 三级注入 |

**既有入口适配（审查 M1 补充，全部闭环）**：
- `list_all()`：聚合目录形态（以 core.json 代表该应用，标注 layout 2.0），
  保证 manager 应用发现、CLI profile list、MCP 列表三条调用方不丢应用
- `save()` / `import_from_file()`：检测同名分片目录存在时路由到
  ShardedProfileStore 写 core（不允许写回单文件造成双份数据发散）
- `ProfileLoader.load_for_execution()`：分片分支见 §6.3

### 7.2 迁移（显式触发，不隐式）

```python
async def migrate_to_shards(store, app_name, splitter=default_splitter) -> ShardIndex
```

- **default_splitter**：按元素 `semantic_tag` 前缀 / 菜单顶级路径聚类成域；
  无法聚类的条目归入 `shard_misc`；两规则交叉时 semantic_tag 优先（避免重复）
- 迁移为纯数据搬运（不改任何条目内容，completeness/coverage 原值保留），
  迁移后 core.json `shard_domains` 回填
- **迁移原子性**：先写全部分片与 index 到临时命名，全部成功后统一 rename，
  最后才将旧单文件重命名为 `<app>.json.v1.bak`（不静默删除）；
  中断时目录不完整 → 按 §8 清理降级
- 首期以代码级 API 提供迁移；CLI `deskpilot profile migrate` 待分片存储稳定后补

### 7.3 经验沉淀与 TTL 适配（审查 M3 修订）

- learned/candidate 条目写入**其所属分片**（快捷键归属域由 splitter 判定；
  全局常识快捷键留 core）
- **聚合豁免口径**：ShardedProfileStore 的 TTL 判定以 index 为准——
  任一 entry `has_learned=True` → 该软件整体豁免（docs/12 §5.4 口径不变），
  避免 core 无 learned 条目被单独淘汰导致整个分片 Profile 不可读
- **契约缺口同步修复**：`SoftwareProfile.has_experience_entries` 扩展为
  同时扫描 `known_shortcuts` 与 `drag_descriptors` 的 learned/candidate 条目
  （v1.2 DragDescriptor.source 引入后，原实现只扫快捷键与 docs/12 §5.4 不符）
- 域级局部失效不连坐其他域（updated_at 以 index 为准）

---

## 8. 失败模式与降级

| 失败 | 处理 |
|------|------|
| index.json 缺失/损坏 | 全量加载所有 shard_*.json 重建索引（自愈），仍失败则退化为"core-only + 运行时探查" |
| 检索零命中 | 注入 L0 摘要 + 标记 `retrieval_miss=True`，按 §6.4 交接契约异步补探回填 |
| 预算过小装不下任何分片 | 仅注入 top-1 分片的 top-20 元素（截断保底） |
| 分片写入中途崩溃 | tmp→rename 原子性保证旧分片完好；index 落后于分片时按 index 为准（悬空分片自愈清理） |
| **迁移中断**（core.json 缺失，审查 S2-1） | 视为不完整迁移：清理该目录，降级回单文件（.v1.bak 可恢复）或重探 |
| **同名单文件与分片目录共存**（审查 S2-3） | 目录优先；单文件视为迁移残留，save 时不再写它；list_all 只呈现目录形态 |
| **分片间条目重复**（审查 S2-2） | 以 automation_id（回退 fallback_id）为唯一键去重，保留经验计数高者 |

---

## 9. 集成点清单

| # | 集成点 | 改动 |
|---|--------|------|
| 1 | `profile/models.py` | SoftwareProfile 新增可选字段 `shard_domains`；`has_experience_entries`
扩展扫 drag_descriptors（契约缺口修复）；`_NEXT_MAJOR_SCHEMA_VERSION` 注释修正（minor） |
| 2 | `profile/shard_models.py` | 新增：ShardIndexEntry / ShardIndex / ProfileShard |
| 3 | `profile/sharding.py` | 新增：ShardedProfileStore（含 build_llm_context）/ ShardRetriever /
  migrate_to_shards / default_splitter |
| 4 | `profile/store.py` | get_by_app_name/list_all/save/import_from_file 目录形态探测与路由（§7.1）；
  ProfileLoader.load_for_execution 分片分支（§6.3） |
| 5 | CLI | `deskpilot profile migrate <app>` 推迟（首期代码级 API，审查可接受-3） |
| 6 | MCP | **暂不改动**：profile 列表/详情直接由 list_all 拼装不经 Consumer，
  不"自动受益"（审查 S6-1），列入后续迭代 |

---

## 10. 验收标准

1. 397 既有单测零回归；新增分片单测覆盖：目录读写往返、索引自愈、关键词打分排序、
   预算截断、零命中降级、v1.x 单文件行为不变、migrate 往返一致
2. PS 量级模拟（构造 2000 条目 Profile）：core.json < 10KB；`retrieve("图层排序")`
   命中 layers 分片且注入 ≤ 预算
3. 契约检查（check_contracts.py）刷新后零漂移告警
4. **审查补充用例**：迁移中断恢复（无 core 目录清理降级）、分片应用 list_all 可见性、
   意图长句（含噪声词，如"帮我把这个图层往下挪一层"）检索命中
