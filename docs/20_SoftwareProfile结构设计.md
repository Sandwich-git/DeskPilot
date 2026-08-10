# DeskPilot SoftwareProfile 结构设计

> **文档定位**：SoftwareProfile 的完整结构参考，与代码 `profile/models.py` 同步维护。  
> **上游**：感知层（→[01_感知层设计](./01_感知层设计.md)）、Agent 编排（→[03_Agent编排与协作](./03_Agent编排与协作.md)）  
> **下游**：推理引擎（→[02_SoftwareProfile接入与推理机制](./02_SoftwareProfile接入与推理机制.md)）、分片存储（→[14_SoftwareProfile_v2分片存储与语义检索设计](./14_SoftwareProfile_v2分片存储与语义检索设计.md)）  
> **当前版本**：Schema v1.8 | 2026-08-10  
> **维护原则**：每次 `models.py` 结构变更时同步更新本文档

---

## 1. 设计哲学

### 1.1 核心理念

SoftwareProfile 是 DeskPilot 对任意桌面软件的**运行时画像**——一次全面体检报告。

| 原则 | 实现手段 |
|------|---------|
| **渐进式积累** | 每次探查/标定/执行都往同一 Profile 追加信息，不推倒重来 |
| **向后兼容** | 所有新字段均为 Optional + 默认值，旧文件加载零报错（C07 策略） |
| **经验可沉淀** | Shortcut/TaskPath/DragDescriptor 统一"成功/失败计数+置信度"口径 |
| **跨环境适应** | 三层坐标换算（anchor_ref → offset_from → ratio_rect → bounding_rect 兜底） |
| **质量可审计** | completeness_breakdown 五维度分解 + coverage_weakness 短板清单 |

### 1.2 兼容策略（C07）

```
minor 差异（1.x → 1.y）：缺失字段取默认值，容忍加载
major 差异（1.x → 2.0）：标记失效，触发重新探查
```

- `migrate_legacy` 模型验证器：空 `schema_version` 归一化为 `"1.0"`
- `is_schema_compatible`：major 版本一致即兼容
- 分片存储使用独立的 `layout_version`，不触发 schema major bump

### 1.3 数据来源与生命周期

```
探查（InspectorAgent）
  │  UIA 扫描 + 视觉补全 → interactive_elements / menu_structure / shortcuts
  │  密度判定 → render_tier / content_density / completeness_breakdown
  │  参照预选 → ref_anchor_names / is_ref_anchor / ref_stability
  ▼
标定（宿主 Agent + ExperienceLearner）
  │  截图 AI 识图 → bbox + anchor_signature
  │  坐标归一化 → ratio_rect / offset_from
  │  交叉校验 → region_has_content 拒绝全背景色 bbox
  ▼
执行（Executor + Operator）
  │  成功路径 → task_paths（TaskPathRecorder）
  │  快捷键验证 → known_shortcuts.source="learned"
  │  锚点漂移 → relocator 修正 + confidence 升降
  ▼
沉淀（ExperienceLearner.flush）
     经验条目入库 → has_experience_entries → TTL 豁免
```

---

## 2. Schema 版本演进

| 版本 | 主题 | 新增内容 |
|------|------|---------|
| **v1.0** | 基础探查 | UIA 元素 + 菜单 + 快捷键 + 功能区 + 容器 |
| **v1.1** | 经验沉淀层 | Shortcut 扩展（source/success_count/fail_count/risk_level）+ vision_calibrated/stale |
| **v1.2** | 动作域补全 | DragDescriptor / ScrollDescriptor / ValueCapability / semantic_tag 预埋 |
| **v1.3** | PTrade 整改 | completeness_breakdown / anchor_signature / page_context / TaskPath / action_preconditions |
| **v1.5** | 坐标换算 | render_tier / state_fingerprints / ratio_rect / offset_from |
| **v1.5.2** | 参照锚点预选 | is_ref_anchor / ref_stability / ref_anchor_names |
| **v1.6** | 增强探查 | context_menus / state_variants / dialog_elements / 探查标记位 |
| **v1.7** | 实操落地 | ContextMenuItem.source/ocr_confidence/menu_bbox + 自动语义标注 + 内容感知触发 |
| **v1.8** | 跨机器可移植性 | UIA 元素探查期归一化（ratio_rect/offset_from）+ DPI 感知 relocate + structural_sig 结构拓扑签名 |

---

## 3. 模型类全景

```
SoftwareProfile（主模型）
├── LaunchMethod              应用拉起方式
├── CalibrationInfo           坐标标定信息（窗口尺寸 + DPI）
├── UIAElement[]              交互元素（核心资产）
│   └── ValueCapability?      设值能力（Slider/Spin 域）
├── MenuPath[]                菜单路径
├── Shortcut[]                快捷键（含经验沉淀字段）
├── Region{}                  功能区划分（toolbar/content/statusbar...）
├── ContainerInfo[]           虚拟化容器（只记容器不枚举子项）
├── DragDescriptor[]          拖拽操作描述
│   └── DragEndpoint×2        拖拽起终点
├── ScrollDescriptor[]        可滚动容器描述
├── TaskPath[]                经验路径（成功任务序列）
├── ContextMenuItem[]         右键菜单项（含 OCR 来源标记）
├── StateVariant[]            多状态页面变体
└── DialogElement[]           对话框元素
```

---

## 4. 各模型类字段详解

### 4.1 SoftwareProfile

#### 身份标识层

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `schema_version` | str | "1.8" | 1.0 | 前向兼容判定依据 |
| `app_name` | str | **必填** | 1.0 | 应用名称 |
| `process_name` | str | "" | 1.0 | 主键（进程名优先，C06） |
| `window_class` | str | "" | 1.0 | 窗口类名 |
| `title_pattern` | str | "" | 1.0 | 动态段通配，如 `"* - 记事本"` |
| `launch_method` | LaunchMethod | {} | 1.0 | 应用拉起方式 |
| `app_family` | str | "" | 1.0 | 应用族（editor/browser/chat...），常识快捷键兜底 |

#### 交互元素层

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `interactive_elements` | list[UIAElement] | [] | 1.0 | 交互元素清单（核心资产） |
| `functional_regions` | dict[str, Region] | {} | 1.0 | 功能区划分 |
| `virtualized_containers` | list[ContainerInfo] | [] | 1.0 | 虚拟化容器（C03） |

#### 操作通道层

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `menu_structure` | list[MenuPath] | [] | 1.0 | 菜单路径（含 Alt 助记符） |
| `known_shortcuts` | list[Shortcut] | [] | 1.0 | 快捷键（含经验沉淀字段） |
| `drag_descriptors` | list[DragDescriptor] | [] | 1.2 | 拖拽操作描述 |
| `scroll_descriptors` | list[ScrollDescriptor] | [] | 1.2 | 可滚动容器描述 |
| `context_menus` | list[ContextMenuItem] | [] | 1.6 | 右键菜单探查结果 |
| `dialog_elements` | list[DialogElement] | [] | 1.6 | 对话框元素探查 |

#### 经验沉淀层

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `task_paths` | list[TaskPath] | [] | 1.3 | 经验路径（成功任务序列） |
| `action_preconditions` | dict[str, list[str]] | {} | 1.3 | 动作前置条件库 |

#### 探查质量层

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `completeness` | float | 0.0 | 1.0 | 全局覆盖度评分（C08） |
| `completeness_breakdown` | dict[str, float] | {} | 1.3 | 维度分解（menu/shortcut/density/content/vision） |
| `coverage_weakness` | list[str] | [] | 1.3 | 弱项清单 |
| `content_density` | float | 0.0 | 1.3 | 内容区元素密度 |
| `anonymous_tabs` | list[dict] | [] | 1.3 | 匿名标签页提报 |
| `coverage` | str | "full" | 1.0 | "full" \| "partial" |
| `uia_coverage` | str | "high" | 1.0 | "high" \| "low"（C02 自绘标记） |
| `inspection_hint` | str | "" | 修复批次 | 探查后行动指引 |

#### 坐标与感知层

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `calibration_info` | CalibrationInfo | {} | 1.0 | 窗口尺寸 + DPI |
| `render_tier` | str | "" | 1.5 | "uia_rich" \| "hybrid" \| "self_drawn" |
| `state_fingerprints` | dict[str, dict] | {} | 1.5 | 基线指纹缓存（dHash 快筛） |
| `ref_anchor_names` | list[str] | [] | 1.5.2 | 预选参照锚点清单 |
| `vision_calibrated` | bool | False | 1.1 | 是否完成过视觉标定 |
| `vision_stale` | bool | False | 1.1 | 标定是否失效 |
| `vision_fallback_used` | bool | False | 修复批次 | 本次探查是否做了视觉补全 |

#### 增强探查标记层

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `state_variants` | list[StateVariant] | [] | 1.6 | 多状态页面变体 |
| `page_snapshots` | list[dict] | [] | 1.3 | deep 探查页快照摘要 |
| `scroll_explored` | bool | False | 1.6 | 是否已执行滚动探查 |
| `context_menu_explored` | bool | False | 1.6 | 是否已执行右键菜单探查 |
| `dialog_explored` | bool | False | 1.6 | 是否已执行对话框探查 |
| `auxiliary_inspected` | bool | False | 1.6 | 是否已执行辅助窗口探查 |
| `auxiliary_windows` | list[dict] | [] | 修复批次 | 同进程辅助窗口元数据 |

#### 分片存储预埋层

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `semantic_tags` | list[str] | [] | 1.2 | Profile 级语义标签（分片检索预埋） |
| `shard_domains` | list[str] | [] | docs/14 | 分片域清单 |

#### 元数据

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `inspected_at` | datetime | now | 1.0 | 最近探查时间 |
| `source` | str | "runtime_inspection" | 1.0 | 数据来源 |

---

### 4.2 UIAElement

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `name` | Optional[str] | None | 1.0 | 元素名称 |
| `control_type` | str | "" | 1.0 | 控件类型（Button/Edit/ComboBox...） |
| `automation_id` | Optional[str] | None | 1.0 | 稳定标识（C10 重定位用） |
| `class_name` | Optional[str] | None | 1.0 | 窗口类名 |
| `bounding_rect` | tuple[int,int,int,int] | (0,0,0,0) | 1.0 | (x, y, w, h) 客户区坐标 |
| `is_enabled` | bool | True | 1.0 | 是否可用 |
| `supported_patterns` | list[str] | [] | 1.0 | UIA Pattern 列表 |
| `accelerator_key` | Optional[str] | None | 1.0 | 快捷键（如 "Ctrl+S"） |
| `help_text` | Optional[str] | None | 1.0 | 帮助文本 |
| `source` | str | "uia" | 1.0 | "uia" \| "vision" \| "fused" |
| `confidence` | float | 1.0 | 1.0 | 检测置信度 |
| `semantic_tag` | str | "" | 1.2 | 语义标注（"顶栏/Tab"、"内容区/按钮"） |
| `value_capability` | Optional[ValueCapability] | None | 1.2 | 设值域 |
| `anchor_signature` | Optional[list[float]] | None | 1.3 | 11 维像素特征签名（relocate 用） |
| `page_context` | str | "" | 1.3 | 多页标定页上下文（跨页误点防护） |
| `ratio_rect` | Optional[list[float]] | None | 1.5 | 归一化比例 bbox [rx, ry, rw, rh] |
| `offset_from` | Optional[dict] | None | 1.5 | X/Y 轴分离锚点偏移 |
| `is_ref_anchor` | bool | False | 1.5.2 | 探查预选为参照锚点 |
| `ref_stability` | str | "" | 1.5.2 | "S1"（结构固定）\| "S2"（半稳定）\| "" |
| `structural_sig` | Optional[dict] | None | 1.8 | 结构拓扑签名（方位角+距离比+类型编码，DPI 不变辅助匹配） |

---

### 4.3 MenuPath

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `path` | list[str] | **必填** | 菜单路径（如 ["文件", "打开"]） |
| `shortcut` | Optional[str] | None | 关联快捷键（如 "Ctrl+O"） |
| `uia_auto_id` | Optional[str] | None | UIA AutomationId |
| `mnemonics` | Optional[list[str]] | None | Alt 助记符链（如 ["F", "O"]） |
| `confidence` | float | 1.0 | 置信度 |

---

### 4.4 Shortcut

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `key` | str | **必填** | 1.0 | 快捷键（如 "Ctrl+S"） |
| `action` | str | **必填** | 1.0 | 动作描述（如 "保存"） |
| `uia_auto_id` | Optional[str] | None | 1.0 | UIA AutomationId |
| `is_available` | bool | True | 1.0 | 是否可用 |
| `source` | str | "inspection" | 1.1 | inspection \| learned \| candidate \| manual |
| `success_count` | int | 0 | 1.1 | 验证通过次数 |
| `fail_count` | int | 0 | 1.1 | 验证失败次数 |
| `last_used_at` | Optional[datetime] | None | 1.1 | 最近使用时间 |
| `risk_level` | str | "LOW" | 1.1 | 静态风险分级（审计展示用） |

**派生属性**：`experience_confidence = (success+1)/(success+fail+2)`（拉普拉斯平滑）

---

### 4.5 ValueCapability

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `pattern` | str | "RangeValue" | "RangeValue" \| "Value" |
| `min_value` | Optional[float] | None | 下限 |
| `max_value` | Optional[float] | None | 上限 |
| `current_value` | Optional[float] | None | 探查快照值（会过期） |
| `small_change` | Optional[float] | None | 单步增量 |
| `is_read_only` | bool | False | 只读标记 |
| `value_format` | str | "" | 格式约束（如 "HH:mm:ss"） |

---

### 4.6 DragDescriptor + DragEndpoint

**DragEndpoint**（三选一引用）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `kind` | str | "element" \| "xy" \| "region" |
| `element_name` | Optional[str] | kind=element 时按名称 |
| `automation_id` | Optional[str] | kind=element 时稳定标识 |
| `xy` | Optional[tuple[int,int]] | kind=xy 时客户区坐标 |
| `region_name` | Optional[str] | kind=region 时功能区键 |

**DragDescriptor**：

| 字段 | 类型 | 说明 |
|------|------|------|
| `name` | str | 语义意图名（如 "图层下移一层"） |
| `intent` | str | 意图同义词描述 |
| `start` | DragEndpoint | 起点 |
| `end` | DragEndpoint | 终点 |
| `modifier_key` | Optional[str] | 拖拽修饰键（如 "Alt"） |
| `source` / `success_count` / `fail_count` / ... | | 经验沉淀字段（同 Shortcut 口径） |

---

### 4.7 ScrollDescriptor

| 字段 | 类型 | 说明 |
|------|------|------|
| `container_name` | Optional[str] | 容器名称 |
| `automation_id` | Optional[str] | 稳定标识 |
| `control_type` | str | DataGrid / List / Pane / Document... |
| `directions` | list[str] | ["vertical"] \| ["horizontal"] \| 两者 |
| `method` | str | "uia_pattern" \| "wheel" \| "scrollbar" |
| `content_kind` | str | 内容语义（"画布"/"图层列表"） |
| `has_virtualization` | bool | 是否虚拟化（需运行时探查子项） |

---

### 4.8 TaskPath

| 字段 | 类型 | 说明 |
|------|------|------|
| `intent` | str | 任务意图（模糊匹配键） |
| `steps` | list[dict] | 动作序列（Action 的 dict 序列化） |
| `source` | str | "learned" \| "manual" |
| `success_count` / `fail_count` / `last_used_at` | | 经验沉淀字段 |

**派生属性**：`experience_confidence`（同 Shortcut 口径）

---

### 4.9 ContextMenuItem

| 字段 | 类型 | 默认值 | 版本 | 说明 |
|------|------|--------|------|------|
| `label` | str | **必填** | 1.6 | 菜单项文本 |
| `shortcut` | Optional[str] | None | 1.6 | 关联快捷键 |
| `path` | list[str] | [] | 1.6 | 完整路径 |
| `trigger_element` | str | "" | 1.6 | 触发右键的元素名/区域名 |
| `source` | str | "uia" | 1.7 | "uia" \| "ocr" \| "manual" |
| `ocr_confidence` | float | 0.0 | 1.7 | OCR 置信度（0~1） |
| `menu_bbox` | Optional[tuple] | None | 1.7 | 菜单弹出区域 bbox |

---

### 4.10 StateVariant

| 字段 | 类型 | 说明 |
|------|------|------|
| `state_name` | str | 状态名（如 "研究页-编辑器打开"） |
| `page_context` | str | 所属页面上下文 |
| `new_element_names` | list[str] | 该状态新增的元素名 |
| `element_count` | int | 该状态可见元素总数 |

---

### 4.11 DialogElement

| 字段 | 类型 | 说明 |
|------|------|------|
| `dialog_title` | str | 对话框标题 |
| `element_name` | str | 元素名 |
| `control_type` | str | 控件类型 |
| `bounding_rect` | tuple[int,int,int,int] | 位置 |
| `trigger_button` | str | 触发该对话框的按钮名 |

---

### 4.12 辅助模型

**LaunchMethod**：`command` / `window_class` / `title_pattern`

**CalibrationInfo**：`window_size` (tuple[int,int]) / `dpi` (int) / `coord_mapper_version` (str)

**ContainerInfo**：`control_type` / `automation_id` / `name` / `bounding_rect` / `has_scroll`

**Region**：`name` / `bounding_rect` / `elements` (list[str])

---

## 5. 三层坐标定位体系

执行时坐标计算的降级链路：

```
优先级 1: offset_from（锚点偏移）
  → relocate 参照锚点 → 取中心 + dx/dy
  → X/Y 轴可独立参照不同锚点

优先级 2: ratio_rect（归一化比例）
  → ratio × current_window_size = 绝对坐标
  → 等比缩放场景精确

优先级 3: anchor_signature + relocate（像素匹配）
  → 截图 → ROI 搜索 → 粗搜+细搜 → 修正 bbox
  → 搜索范围 ±50% bbox，位移过大拒绝

优先级 4: bounding_rect（绝对坐标兜底）
  → 直接使用原始坐标
  → 窗口移动/缩放后可能失效
```

### 5.1 跨环境可移植性分析

| 字段类别 | 跨分辨率 | 跨 DPI | 跨主题 | 说明 |
|---------|---------|--------|--------|------|
| 语义级（菜单/快捷键/任务路径） | ✅ | ✅ | ✅ | 与像素无关 |
| UIA 身份（name/control_type/automation_id） | ✅ | ✅ | ⚠️ | UIA API 重查即可 |
| ratio_rect | ✅ | ✅ | ✅ | 等比缩放精确 |
| offset_from | ✅ | ✅ | ⚠️ | 依赖参照锚点可 relocate |
| anchor_signature | ⚠️ | ❌ | ❌ | 像素特征绑定具体渲染 |
| bounding_rect | ❌ | ❌ | ❌ | 绝对坐标，环境绑定 |
| state_fingerprints | ❌ | ❌ | ❌ | dHash 绑定具体渲染 |

---

## 6. 经验沉淀统一口径

Shortcut、DragDescriptor、TaskPath 三类经验字段使用同一套沉淀口径：

```python
source: str              # inspection | learned | candidate | manual
success_count: int       # 验证通过次数
fail_count: int          # 验证失败次数
last_used_at: datetime   # 最近使用时间
confidence → (success + 1) / (success + fail + 2)   # 拉普拉斯平滑
```

**生命周期**：
- `inspection` → 探查发现（初始）
- `candidate` → 宿主代答待验证
- `learned` → 执行验证通过晋升
- 连续 2 败 → `is_available=False`（learned 不回退 source）
- `has_experience_entries` 为 True 时 TTL 豁免（不被清理）

---

## 7. 探查质量评估体系

### 7.1 completeness 评分（C08）

```
completeness = 0.4 × menu_score + 0.3 × shortcut_score + 0.3 × density_score
```

`completeness_breakdown` 五维度分解：
- `menu`：菜单覆盖率
- `shortcut`：快捷键覆盖率
- `density`：内容区元素密度
- `content`：内容区覆盖度
- `vision`：视觉标定覆盖度

### 7.2 探查标记位

| 标记 | 含义 | 设置时机 |
|------|------|---------|
| `scroll_explored` | 已执行滚动探查 | 滚动探查完成后 |
| `context_menu_explored` | 已执行右键菜单探查 | 右键菜单探查完成后 |
| `dialog_explored` | 已执行对话框探查 | 对话框探查完成后 |
| `auxiliary_inspected` | 已执行辅助窗口探查 | 辅助窗口增量探查后 |
| `vision_calibrated` | 完成过视觉标定 | 宿主 commit_calibration 后 |
| `vision_stale` | 标定已失效 | 缩放点击验证失败后 |

---

## 8. 代码与文档对照表

| 模型类 | 代码位置 | 文档章节 |
|--------|---------|---------|
| SoftwareProfile | `profile/models.py` L272 | §4.1 |
| UIAElement | `profile/models.py` L57 | §4.2 |
| MenuPath | `profile/models.py` L93 | §4.3 |
| Shortcut | `profile/models.py` L104 | §4.4 |
| ValueCapability | `profile/models.py` L124 | §4.5 |
| DragEndpoint | `profile/models.py` L141 | §4.6 |
| DragDescriptor | `profile/models.py` L152 | §4.6 |
| ScrollDescriptor | `profile/models.py` L173 | §4.7 |
| TaskPath | `profile/models.py` L188 | §4.8 |
| ContextMenuItem | `profile/models.py` L216 | §4.9 |
| StateVariant | `profile/models.py` L228 | §4.10 |
| DialogElement | `profile/models.py` L240 | §4.11 |
| LaunchMethod | `profile/models.py` L249 | §4.12 |
| CalibrationInfo | `profile/models.py` L256 | §4.12 |
| ContainerInfo | `profile/models.py` L263 | §4.12 |
| Region | `profile/models.py` L209 | §4.12 |

---

## 9. 跨机器可移植性改进方案

> **背景**：§5.1 分析表明，语义级字段和 ratio_rect 可跨机器，但 anchor_signature 和 bounding_rect 绑定具体渲染环境。以下方案逐步补齐短板。

### 9.1 短板分析

| # | 短板 | 根因 | 影响 |
|---|------|------|------|
| S1 | 探查阶段不产出坐标换算数据 | `ratio_rect` / `offset_from` 仅在标定阶段（learning.py）为 vision 元素计算，UIA 元素无此字段 | UIA 元素跨分辨率只能靠 UIA API 重查；自绘 UI 无降级路径 |
| S2 | anchor_signature 对 DPI/主题敏感 | 11 维签名中亮度均值、边缘密度随 DPI 缩放和主题色变化；relocator 搜索 ROI 按固定像素 bbox 外扩 | 跨 DPI 机器 relocate 失败率高 |

### 9.2 改进方案总览

```
改进 A（P0）✅ 已实现：探查阶段为 UIA 元素补算 ratio_rect + offset_from
改进 B（P1）✅ 已实现：DPI 感知 relocate（运行时自适应搜索参数）
改进 C（P2）✅ 已实现：结构拓扑签名（DPI 不变的辅助匹配通道）
```

---

### 9.3 改进 A：探查阶段 UIA 元素坐标归一化（P0）

**目标**：让 UIA 元素在探查产出时就具备跨分辨率换算能力。

**原理**：探查时已知 `calibration_info.window_size`（客户区尺寸），且已预选 `ref_anchor_names`（参照锚点），计算 `ratio_rect` 和 `offset_from` 是纯算术操作，不依赖截图。

**改动点**：

```
inspector.py  inspect() 方法
  │  在 profile 构建后（L238 之后）插入新步骤：
  │  ① 遍历 interactive_elements，为每个 UIA 元素计算 ratio_rect
  │  ② 利用 ref_anchors 为每个 UIA 元素计算 offset_from
  ▼
新增方法：_normalize_uia_coordinates(elements, window_size, ref_anchors)
```

**核心逻辑**：

```python
@staticmethod
def _normalize_uia_coordinates(
    elements: list[UIAElement],
    window_size: tuple[int, int],
    ref_anchors: list[UIAElement],
) -> None:
    """为 UIA 元素补算 ratio_rect 和 offset_from（探查阶段，无需截图）。

    与标定阶段的 learning.py 计算口径一致，但：
    - 不需要截图（无 anchor_signature 采集）
    - 参照锚点来自 UIA 预选结果（is_ref_anchor=True）
    - 仅处理 source="uia" 的元素（vision 元素已在标定阶段计算）
    """
    if not window_size or window_size == (0, 0):
        return
    from deskpilot.perception.coord_mapper import rect_to_ratio

    # 构造参照锚点池（供 offset_from 选择）
    ref_pool = [
        {"name": e.name, "bbox": e.bounding_rect}
        for e in ref_anchors if e.name and e.is_ref_anchor
    ]
    # 补充所有 UIA 元素作为候选参照（扩大选择范围）
    all_pool = ref_pool + [
        {"name": e.name, "bbox": e.bounding_rect}
        for e in elements if e.name and e.source == "uia"
    ]

    for el in elements:
        if el.source != "uia" or not el.name:
            continue
        if el.bounding_rect == (0, 0, 0, 0):
            continue
        # ratio_rect：归一化比例 bbox
        el.ratio_rect = list(rect_to_ratio(el.bounding_rect, window_size))
        # offset_from：X/Y 轴分离偏移（复用 learning.py 同款算法）
        el.offset_from = _compute_offset_from_static(
            el.bounding_rect, window_size,
            all_elements=all_pool, self_name=el.name
        )
```

**收益评估**：

| 场景 | 改进前 | 改进后 |
|------|--------|--------|
| 同机器同窗口 | ✅ bounding_rect 直接命中 | ✅ 不变（仍走 bounding_rect） |
| 同机器不同窗口大小 | ❌ bounding_rect 漂移 | ✅ ratio_rect 等比换算 |
| 不同机器同分辨率 | ❌ bounding_rect 可能漂移 | ✅ ratio_rect 换算 |
| 不同机器不同 DPI | ❌ 完全失效 | ⚠️ ratio_rect 部分有效（等比假设） |

**成本**：~50 行新增代码，0 个新字段（复用已有 `ratio_rect` / `offset_from`），探查耗时增加 < 1ms（纯算术）。

---

### 9.4 改进 B：DPI 感知 relocate（P1）

**目标**：让 relocator 在跨 DPI 场景下仍能匹配。

**问题量化**：

| 标定时 DPI | 运行时 DPI | DPI 比 | bbox 像素缩放 | 搜索 ROI 偏移 |
|-----------|-----------|--------|-------------|-------------|
| 96 (100%) | 144 (150%) | 1.5× | 1.5× | 元素位置整体 ×1.5 |
| 144 (150%) | 96 (100%) | 0.67× | 0.67× | 元素位置整体 ×0.67 |
| 96 (100%) | 192 (200%) | 2.0× | 2.0× | 超出 ±50% ROI |

**当前 relocator 的局限**：
- `DEFAULT_MARGIN = 0.20`（每边外扩 20% bbox）→ DPI 比 > 1.4 时 ROI 不够
- `MAX_DISPLACEMENT_RATIO = 1.5` → DPI 比 > 1.5 时拒绝
- 签名中的边缘密度 `edge_density` 对 DPI 敏感（梯度阈值 24 是固定像素值）

**改动方案**：

```
方案 B1（推荐）：运行时 DPI 缩放适配
  - executor 已知 cal_dpi（Profile）和 current_dpi（运行时）
  - 计算 dpi_ratio = current_dpi / cal_dpi
  - 将 bbox 缩放为 (x*dpi_ratio, y*dpi_ratio, w*dpi_ratio, h*dpi_ratio)
  - 搜索 ROI 的 margin 按 dpi_ratio 动态调整
  - 签名比较时降低阈值（DPI 差异越大，阈值越宽松）

方案 B2（进阶）：多尺度模板匹配
  - 在 ROI 搜索时尝试 2~3 个缩放比例（0.75×, 1.0×, 1.5×）
  - 每个比例下分别计算签名并打分
  - 取最优匹配（成本 2~3× 搜索时间）
```

**B1 核心逻辑**：

```python
def relocate_anchor_dpi_aware(
    img, bbox, signature,
    cal_dpi: int = 96,       # 标定 DPI（来自 Profile.calibration_info.dpi）
    current_dpi: int = 96,   # 运行时 DPI（executor 传入）
    margin: float = DEFAULT_MARGIN,
    threshold: float = DEFAULT_THRESHOLD,
) -> Optional[tuple[int, int, int, int]]:
    """DPI 感知锚点重定位"""
    dpi_ratio = current_dpi / cal_dpi if cal_dpi > 0 else 1.0
    if abs(dpi_ratio - 1.0) < 0.05:
        # DPI 几乎没变，走标准路径
        return relocate_anchor(img, bbox, signature, margin, threshold)

    # 缩放 bbox 到当前 DPI 预期位置
    x, y, w, h = bbox
    sx, sy, sw, sh = (
        int(round(x * dpi_ratio)),
        int(round(y * dpi_ratio)),
        int(round(w * dpi_ratio)),
        int(round(h * dpi_ratio)),
    )
    # 动态调整搜索参数
    adjusted_margin = max(margin, abs(dpi_ratio - 1.0) + 0.1)
    adjusted_threshold = threshold * (1.0 - abs(dpi_ratio - 1.0) * 0.2)
    # 在缩放后的位置附近搜索
    result = relocate_anchor(img, (sx, sy, sw, sh), signature,
                             margin=adjusted_margin,
                             threshold=max(0.35, adjusted_threshold))
    return result
```

**收益评估**：

| DPI 差异 | 改进前 | 改进 B1 后 |
|---------|--------|----------|
| ±25%（100%↔125%） | ⚠️ 部分命中 | ✅ 高命中 |
| ±50%（100%↔150%） | ❌ 大多失败 | ✅ 较好命中 |
| ±100%（100%↔200%） | ❌ 完全失败 | ⚠️ 需 B2 多尺度 |

---

### 9.5 改进 C：结构拓扑签名（P2）

**目标**：提供一种 DPI 不变的辅助匹配信号，作为像素签名的补充。

**思路**：不依赖像素颜色/亮度，而是利用元素间的空间拓扑关系——这些关系在 DPI 缩放后保持不变。

**拓扑特征设计**：

```python
def compute_structural_signature(
    element: UIAElement,
    all_elements: list[UIAElement],
    k: int = 5,
) -> Optional[dict]:
    """结构拓扑签名（DPI 不变）。

    提取目标元素与最近邻 k 个元素的空间关系：
    - 方位角（atan2(dy, dx)）→ 归一化为 8 方向
    - 距离比（dist / max_dist）→ 归一化到 [0, 1]
    - 类型编码（control_type → 整数 ID）

    返回: {
        "neighbors": [(direction_8, dist_ratio, type_id), ...],
        "neighborhood_density": float,  # 邻域元素密度
    }
    """
```

**特性**：

| 特性 | 像素签名 (11维) | 结构签名 | 融合 |
|------|---------------|---------|------|
| DPI 不变性 | ❌ | ✅ | 互补 |
| 主题不变性 | ❌ | ✅ | 互补 |
| 唯一性 | 高（像素级） | 中（拓扑级） | 融合提升 |
| 计算成本 | ~0.5ms | ~0.1ms | 并行 |
| 适用场景 | 同 DPI 微调 | 跨 DPI 粗匹配 | 全场景 |

**融合策略**：

```python
def fused_match_score(pixel_sig, structural_sig, candidate_pixel_sig, candidate_structural_sig,
                      dpi_ratio=1.0):
    """融合匹配：像素签名 + 结构签名，按 DPI 差异动态调权"""
    pixel_sim = signature_similarity(pixel_sig, candidate_pixel_sig)
    struct_sim = structural_similarity(structural_sig, candidate_structural_sig)

    # DPI 差异越大，越依赖结构签名
    if abs(dpi_ratio - 1.0) < 0.1:
        return 0.7 * pixel_sim + 0.3 * struct_sim  # 同 DPI：像素为主
    elif abs(dpi_ratio - 1.0) < 0.5:
        return 0.4 * pixel_sim + 0.6 * struct_sim  # 中 DPI 差：结构为主
    else:
        return 0.2 * pixel_sim + 0.8 * struct_sim  # 大 DPI 差：几乎纯结构
```

---

### 9.6 改进优先级与依赖关系

```
改进 A（探查归一化）─── 无依赖，立即可做 ─── P0
    │
    ▼
改进 B（DPI relocate）─── 依赖 A 的 ratio_rect 作为降级通道 ─── P1
    │
    ▼
改进 C（结构签名）─── 依赖 B 的 DPI 感知框架 ─── P2
```

| 改进 | 优先级 | 新增代码 | 新字段 | 预期效果 |
|------|--------|---------|--------|--------|
| A | P0 | ~50 行 | 0（复用现有） | UIA 元素跨分辨率可换算 |
| B | P1 | ~80 行 | 0（复用现有） | 跨 DPI relocate 成功率提升 |
| C | P2 | ~150 行 | 1（structural_sig） | 跨 DPI/主题鲁棒匹配 |

### 9.7 跨机器 Profile 共享完整链路（改进后）

```
机器 A（1920×1080, 100% DPI）探查+标定
  │
  │  产出 Profile：
  │  - UIA 元素：name + automation_id + ratio_rect + offset_from  ← 改进 A
  │  - Vision 元素：bbox + anchor_signature + ratio_rect + offset_from
  │  - 结构签名：structural_sig（可选）                            ← 改进 C
  │  - calibration_info：window_size + dpi
  │
  ▼  发布到社区 Registry（脱敏后）
  │
机器 B（2560×1440, 150% DPI）下载并使用
  │
  │  执行链路：
  │  1. UIA 元素 → UIA API 重查 bounding_rect（✅ 直接可用）
  │  2. Vision 元素 →
  │     a. ratio_rect × current_window_size → 估算坐标（✅ 等比换算）
  │     b. offset_from → relocate 参照锚点 + 偏移（✅ DPI 感知 relocate）  ← 改进 B
  │     c. anchor_signature → DPI 缩放后搜索（⚠️ 需改进 B）              ← 改进 B
  │     d. structural_sig → 拓扑匹配（✅ DPI 不变）                       ← 改进 C
  │     e. 降级链路：a → b → c → d → bounding_rect 兜底
  │
  ▼
  首次执行后 sync_profile 更新 bounding_rect 为实测值
```

---

## 10. 维护记录

| 日期 | 版本 | 变更内容 |
|------|------|--------|
| 2026-08-10 | v1.7 | 初始创建，完整覆盖 v1.0~v1.7 全部模型与字段 |
| 2026-08-10 | v1.7 | 新增 §9 跨机器可移植性改进方案（A/B/C 三级改进） |
| 2026-08-10 | v1.8 | 改进 A/B/C 全部落地实现：UIA 元素探查期归一化、DPI 感知 relocate、结构拓扑签名 |
| 2026-08-10 | v1.8 | UIAElement 新增 structural_sig 字段；SCHEMA_VERSION 升级至 1.8 |
