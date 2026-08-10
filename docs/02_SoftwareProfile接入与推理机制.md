# DeskPilot SoftwareProfile 接入与推理机制设计

> **模块定位**：将 SoftwareProfile 的结构化信息转化为 Agent 可理解的操作空间，实现操作路径推理、操作方式推理、预期结果验证。  
> **上游**：感知层（→[01_感知层设计](./01_感知层设计.md)）、InspectorAgent（→[03_Agent编排与协作](./03_Agent编排与协作.md)）  
> **下游**：Agent 编排层（→[03_Agent编排与协作](./03_Agent编排与协作.md)）、安全与审计（→[04_安全与审计](./04_安全与审计.md)）  
> **关联演进**：schema v1.2 与探测修复批次（→[16_探测修复批次与v1.2演进](./16_探测修复批次与v1.2演进.md)）、分片存储与语义检索（→[14_SoftwareProfile_v2分片存储与语义检索设计](./14_SoftwareProfile_v2分片存储与语义检索设计.md)）、网络共享 L3 层（→[15_SoftwareProfile网络共享设计](./15_SoftwareProfile网络共享设计.md)）  
> **版本**：v1.3 | 2026-08-08（同步代码实现）

---

## 1. SoftwareProfile 到 Agent 推理的接入机制设计

### 1.1 核心设计原则

1. **延迟加载（Lazy Loading）**：SoftwareProfile 在任务规划前加载元数据摘要，执行时按需加载完整元素信息
2. **操作空间抽象（Action Space Abstraction）**：将 SoftwareProfile 的结构化数据转化为 Agent 可理解的操作空间描述
3. **缓存分层（Tiered Caching）**：内存缓存热数据（当前任务相关元素），磁盘缓存冷数据（完整 Profile）

### 1.2 数据流与接口定义

#### 1.2.1 ProfileConsumer：Profile 消费者接口

```python
class ProfileConsumer:
    """
    SoftwareProfile 消费者 - 将结构化 Profile 转化为 Agent 可理解的操作空间
    
    设计原则:
    - 不直接暴露 UIA 元素细节，而是提供语义化操作空间
    - 支持按需加载（lazy loading），避免一次性加载全部元素
    - 提供操作约束和前置条件检查
    """
    
    def __init__(self, profile: SoftwareProfile):
        self.profile = profile
        self._element_cache = {}  # 内存缓存已加载的元素
        self._action_space_cache = None  # 操作空间缓存
    
    def get_action_space_summary(self) -> ActionSpaceSummary:
        """
        获取操作空间摘要 - 用于任务规划阶段
        
        返回:
            ActionSpaceSummary: 包含可用操作类别、导航路径、交互约束
        """
        if self._action_space_cache:
            return self._action_space_cache
        
        summary = ActionSpaceSummary(
            app_name=self.profile.app_name,
            available_operations=self._extract_available_operations(),
            navigation_paths=self._build_navigation_paths(),
            interaction_constraints=self._extract_constraints(),
            element_count=len(self.profile.interactive_elements),
            menu_depth=self._calculate_menu_depth(),
            shortcut_coverage=self._calculate_shortcut_coverage()
        )
        
        self._action_space_cache = summary
        return summary
    
    def get_element_for_action(self, action_intent: str) -> Optional[UIAElement]:
        """
        根据操作意图获取目标元素 - 用于执行阶段
        
        参数:
            action_intent: 操作意图（如 "打开文件", "保存", "搜索"）
        
        返回:
            UIAElement: 匹配的元素，或 None（未找到）
        """
        # 策略 1: 通过菜单路径查找
        menu_match = self._find_element_by_menu(action_intent)
        if menu_match:
            return menu_match
        
        # 策略 2: 通过快捷键查找
        shortcut_match = self._find_element_by_shortcut(action_intent)
        if shortcut_match:
            return shortcut_match
        
        # 策略 3: 通过元素名称模糊匹配
        name_match = self._find_element_by_name(action_intent)
        if name_match:
            return name_match
        
        # 策略 4: 通过元素类型和位置推断
        return self._find_element_by_type_and_position(action_intent)
    
    def _extract_available_operations(self) -> list[Operation]:
        """从 Profile 提取可用操作列表"""
        operations = []
        
        # 从菜单结构提取
        for menu_path in self.profile.menu_structure:
            operations.append(Operation(
                name="→".join(menu_path.path),
                intent=self._infer_intent_from_menu(menu_path.path),
                access_method="menu",
                path=menu_path.path,
                shortcut=menu_path.shortcut,
                confidence=menu_path.confidence
            ))
        
        # 从工具栏/按钮提取
        for element in self.profile.interactive_elements:
            if element.control_type in ["Button", "MenuItem"] and element.name:
                operations.append(Operation(
                    name=element.name,
                    intent=self._infer_intent_from_name(element.name),
                    access_method="direct_click",
                    element_id=element.automation_id,
                    confidence=0.9 if element.is_enabled else 0.5
                ))
        
        return operations
    
    def _build_navigation_paths(self) -> list[NavigationPath]:
        """构建从当前状态到目标状态的导航路径"""
        paths = []
        
        # 基于菜单层次的导航路径
        for menu_path in self.profile.menu_structure:
            paths.append(NavigationPath(
                target_intent=self._infer_intent_from_menu(menu_path.path),
                steps=self._menu_path_to_steps(menu_path),
                alternative_paths=self._find_alternative_paths(menu_path)
            ))
        
        return paths
    
    def _extract_constraints(self) -> list[Constraint]:
        """提取交互约束（如前置条件、互斥操作）"""
        constraints = []
        
        # 检查元素的 enabled 状态
        for element in self.profile.interactive_elements:
            if not element.is_enabled:
                constraints.append(Constraint(
                    element_id=element.automation_id,
                    type="disabled",
                    message=f"元素 '{element.name}' 当前不可用",
                    resolution="需要先完成前置操作"
                ))
        
        # 检查菜单项的可用性（通过快捷键推断）
        for shortcut in self.profile.known_shortcuts:
            if not shortcut.is_available:
                constraints.append(Constraint(
                    shortcut=shortcut.key,
                    type="shortcut_unavailable",
                    message=f"快捷键 {shortcut.key} 当前不可用",
                    resolution="可能需要先聚焦到特定窗口或控件"
                ))
        
        return constraints
```

#### 1.2.2 ActionSpaceSummary：操作空间摘要

```python
class ActionSpaceSummary(BaseModel):
    """操作空间摘要 - Agent 任务规划的依据"""
    app_name: str
    available_operations: list[Operation]        # 可用操作列表
    navigation_paths: list[NavigationPath]       # 导航路径
    interaction_constraints: list[Constraint]    # 交互约束
    element_count: int                           # 可交互元素总数
    menu_depth: int                              # 菜单最大深度
    shortcut_coverage: float                     # 快捷键覆盖率（0-1）

class Operation(BaseModel):
    """可用操作"""
    name: str                    # 操作名称（如 "文件→打开"）
    intent: str                  # 操作意图（如 "open_file"）
    access_method: str           # 访问方式: "menu", "direct_click", "shortcut"
    path: Optional[list[str]]    # 菜单路径（如 ["文件", "打开"]）
    shortcut: Optional[str]      # 快捷键（如 "Ctrl+O"）
    element_id: Optional[str]    # 元素 AutomationId
    confidence: float = 1.0      # 置信度

class NavigationPath(BaseModel):
    """导航路径"""
    target_intent: str                    # 目标意图
    steps: list[NavigationStep]           # 步骤序列
    alternative_paths: list[NavigationPath]  # 备选路径

class NavigationStep(BaseModel):
    """导航步骤"""
    action: str          # 动作类型: "click_menu", "click_button", "press_shortcut"
    target: str          # 目标元素描述
    expected_result: str # 预期结果（如 "打开对话框"）

class Constraint(BaseModel):
    """交互约束"""
    element_id: Optional[str]
    shortcut: Optional[str]
    type: str            # "disabled", "shortcut_unavailable", "requires_focus"
    message: str
    resolution: str      # 解决方案
```

### 1.3 加载时机与缓存策略

#### 1.3.1 加载时机

```python
class ProfileLoader:
    """
    Profile 加载器 - 控制加载时机和缓存
    
    加载策略:
    - 任务规划前: 加载 ActionSpaceSummary（轻量，<10ms）
    - 执行时: 按需加载具体元素信息（重量，50-200ms）
    """
    
    def __init__(self, profile_store: SoftwareProfileStore):
        self.profile_store = profile_store
        self._summary_cache = {}  # app_name -> ActionSpaceSummary
        self._profile_cache = {}  # app_name -> SoftwareProfile
    
    async def load_for_planning(self, app_name: str) -> ActionSpaceSummary:
        """任务规划前加载操作空间摘要"""
        if app_name in self._summary_cache:
            return self._summary_cache[app_name]
        
        profile = await self.profile_store.get_by_app_name(app_name)
        if not profile:
            # 陌生软件，触发 InspectorAgent
            raise ProfileNotFoundException(f"未找到 {app_name} 的 SoftwareProfile")
        
        consumer = ProfileConsumer(profile)
        summary = consumer.get_action_space_summary()
        
        self._summary_cache[app_name] = summary
        self._profile_cache[app_name] = profile
        
        return summary
    
    async def load_for_execution(self, app_name: str, action_intent: str) -> UIAElement:
        """执行时按需加载具体元素"""
        if app_name not in self._profile_cache:
            await self.load_for_planning(app_name)
        
        profile = self._profile_cache[app_name]
        consumer = ProfileConsumer(profile)
        
        return consumer.get_element_for_action(action_intent)
```

#### 1.3.2 缓存策略

```python
class ProfileCache:
    """
    Profile 缓存 - 分层缓存策略
    
    层级:
    - L1 内存缓存: 当前任务的 Profile 和摘要（<10ms）
    - L2 磁盘缓存: 已探查的 Profile（JSON 文件，50-100ms）
    - L3 远程缓存: 社区共享的 Profile（网络请求，200-500ms）
    """
    
    def __init__(self, cache_dir: str = "~/.deskpilot/profiles"):
        self.cache_dir = Path(cache_dir).expanduser()
        self.memory_cache = {}  # L1
        self.ttl = 3600  # 1 小时过期
    
    async def get(self, app_name: str) -> Optional[SoftwareProfile]:
        """分层获取 Profile"""
        # L1: 内存缓存
        if app_name in self.memory_cache:
            entry = self.memory_cache[app_name]
            if not entry.is_expired(self.ttl):
                return entry.profile
        
        # L2: 磁盘缓存
        disk_path = self.cache_dir / f"{app_name}.json"
        if disk_path.exists():
            profile = await self._load_from_disk(disk_path)
            self.memory_cache[app_name] = CacheEntry(profile)
            return profile
        
        # L3: 远程缓存（社区共享）
        # TODO: 实现远程 Profile 仓库
        return None
    
    async def save(self, profile: SoftwareProfile):
        """保存到 L1 和 L2"""
        self.memory_cache[profile.app_name] = CacheEntry(profile)
        await self._save_to_disk(profile, self.cache_dir / f"{profile.app_name}.json")
```

### 1.4 多模态调用时机判定表（Profile 驱动场景）

> **设计结论（2026-08 新增，统一口径）**：有 Profile 时多模态（截图/VLM）**仍需要但调用频次大幅下降**。Profile 的价值正是让多数步骤走纯结构化快路径，多模态退居兑底与决策角色。

| 操作场景 | 是否需多模态 | 依据 |
|---------|--------------|------|
| 快捷键路径（press_shortcut） | 否 | 纯键盘事件，零视觉零 LLM |
| 菜单路径 / UIA Pattern 直点 | 否 | Invoke/Value/ExpandCollapse Pattern 直接操作 |
| 任务首次 L3 语义理解与规划 | 是（VLM） | 确认当前状态 + 生成步骤序列，任务级 1 次 |
| 验证信号矛盾 / 信号缺失兑底 | 是（VLM） | ResultVerifier 仅异常时调用（见 C11 归一化规则） |
| vision 来源元素（source=vision） | 是 | 无 UIA 句柄，只能按截图坐标点击 |
| Profile 降级档（completeness <0.5） | 是 | 纯视觉模式全量依赖 |
| 动态 UI 失效重新探查 | 部分 | 以 UIA 重扫为主，自绘软件触发 OmniParser |

**量化预期**：Profile 完整（completeness ≥0.8）时，典型任务多模态调用从“每步截图+VLM”降为**任务级 1-2 次**（首次语义理解 + 终验/异常兑底），这是 A/B 实验 A 组“平均时延降低 30%+”的来源，也是评测需实测回填的指标（见 [06 §4](./06_评测方案与实施计划.md)）。

---

## 2. 基于 SoftwareProfile 的操作路径推理机制

### 2.1 操作路径推理器设计

```python
class PathPlanner:
    """
    操作路径推理器 - 利用 menu_structure 和 known_shortcuts 推理最优路径
    
    推理策略:
    1. 优先使用快捷键（最快，1 步；含经验沉淀的 learned 条目）
    2. 已验证 vision 锚点（自绘软件标定坐标，CLICK_XY，见 §B.5）
    3. 其次使用菜单路径（可靠，多步）/ Alt 助记符链
    4. 最后使用直接点击（依赖元素可见性）
    5. 信息不完整时降级到视觉方案
    同分候选按经验置信度（success_count 平滑值）二级排序
    """
    
    def __init__(self, profile_consumer: ProfileConsumer):
        self.consumer = profile_consumer
    
    async def plan_path(self, target_intent: str, current_state: Observation) -> OperationPath:
        """
        推理从当前状态到目标状态的操作路径
        
        参数:
            target_intent: 目标意图（如 "打开文件"）
            current_state: 当前观察状态（包含当前窗口、焦点元素等）
        
        返回:
            OperationPath: 操作路径（步骤序列 + 备选路径）
        """
        # 策略 1: 查找快捷键
        shortcut = self._find_shortcut(target_intent)
        if shortcut and self._is_shortcut_available(shortcut, current_state):
            return OperationPath(
                primary=NavigationStep(
                    action="press_shortcut",
                    target=shortcut.key,
                    expected_result=f"触发 {target_intent}"
                ),
                confidence=0.95,
                estimated_steps=1
            )
        
        # 策略 2: 查找菜单路径
        menu_path = self._find_menu_path(target_intent)
        if menu_path:
            steps = self._menu_path_to_steps(menu_path, current_state)
            return OperationPath(
                primary=steps[0] if len(steps) == 1 else self._build_compound_step(steps),
                alternatives=self._build_alternative_paths(menu_path, target_intent),
                confidence=0.85,
                estimated_steps=len(steps)
            )
        
        # 策略 3: 查找直接可点击元素
        element = self.consumer.get_element_for_action(target_intent)
        if element and self._is_element_visible(element, current_state):
            return OperationPath(
                primary=NavigationStep(
                    action="click_element",
                    target=element.name or element.automation_id,
                    expected_result=f"执行 {target_intent}"
                ),
                confidence=0.75,
                estimated_steps=1
            )
        
        # 策略 4: 信息不完整，降级到视觉方案
        return OperationPath(
            primary=NavigationStep(
                action="visual_search",
                target=target_intent,
                expected_result=f"通过视觉定位 {target_intent}"
            ),
            confidence=0.5,
            estimated_steps=3,
            fallback_to_vision=True
        )
    
    def _find_shortcut(self, target_intent: str) -> Optional[Shortcut]:
        """查找匹配的快捷键"""
        for shortcut in self.consumer.profile.known_shortcuts:
            if self._intent_matches_shortcut(target_intent, shortcut):
                return shortcut
        return None
    
    def _find_menu_path(self, target_intent: str) -> Optional[MenuPath]:
        """查找匹配的菜单路径"""
        for menu_path in self.consumer.profile.menu_structure:
            if self._intent_matches_menu(target_intent, menu_path):
                return menu_path
        return None
    
    def _menu_path_to_steps(self, menu_path: MenuPath, current_state: Observation) -> list[NavigationStep]:
        """将菜单路径转化为执行步骤"""
        steps = []
        
        # 步骤 1: 打开菜单（如果未打开）
        if not self._is_menu_open(menu_path.path[0], current_state):
            steps.append(NavigationStep(
                action="click_menu",
                target=menu_path.path[0],
                expected_result=f"打开 {menu_path.path[0]} 菜单"
            ))
        
        # 步骤 2-N: 逐级点击菜单项
        for i, menu_item in enumerate(menu_path.path[1:], 1):
            steps.append(NavigationStep(
                action="click_menu_item",
                target=menu_item,
                expected_result=f"选择 {menu_item}" + ("，打开子菜单" if i < len(menu_path.path) - 1 else "，执行操作")
            ))
        
        return steps
    
    def _build_alternative_paths(self, primary_menu: MenuPath, target_intent: str) -> list[NavigationPath]:
        """构建备选路径"""
        alternatives = []
        
        # 备选 1: 如果有快捷键，作为备选
        shortcut = self._find_shortcut(target_intent)
        if shortcut:
            alternatives.append(NavigationPath(
                target_intent=target_intent,
                steps=[NavigationStep(
                    action="press_shortcut",
                    target=shortcut.key,
                    expected_result=f"触发 {target_intent}"
                )],
                alternative_paths=[]
            ))
        
        # 备选 2: 查找其他菜单路径（如右键菜单、工具栏按钮）
        # TODO: 实现更复杂的备选路径搜索
        
        return alternatives
```

### 2.2 操作路径表达格式

```python
class OperationPath(BaseModel):
    """操作路径 - 推理结果"""
    primary: NavigationStep              # 主路径（推荐执行）
    alternatives: list[NavigationPath] = []  # 备选路径（主路径失败时切换）
    confidence: float                    # 置信度（0-1）
    estimated_steps: int                 # 预估步骤数
    fallback_to_vision: bool = False     # 是否需要降级到视觉方案

class NavigationStep(BaseModel):
    """导航步骤"""
    action: str          # 动作类型
    target: str          # 目标元素描述
    expected_result: str # 预期结果
    timeout_ms: int = 5000  # 超时时间
    retry_count: int = 2    # 重试次数
```

### 2.3 信息不完整时的降级策略

```python
class DegradationStrategy:
    """
    降级策略 - 当 SoftwareProfile 信息不完整时的应对
    
    降级层级:
    1. Profile 完整 → 直接使用
    2. Profile 部分缺失 → 补充实时 UIA 扫描
    3. Profile 严重缺失 → 降级到纯视觉方案（注：G12 后纯视觉之前已插入语义键鼠兜底链，见 §B.4）
    """
    
    def __init__(self, profile_consumer: ProfileConsumer):
        self.consumer = profile_consumer
    
    async def handle_incomplete_profile(self, target_intent: str, current_state: Observation) -> OperationPath:
        """处理不完整的 Profile"""
        # 检查 Profile 完整性
        completeness = self._check_profile_completeness(target_intent)
        
        if completeness >= 0.8:
            # Profile 基本完整，直接使用
            planner = PathPlanner(self.consumer)
            return await planner.plan_path(target_intent, current_state)
        
        elif completeness >= 0.5:
            # Profile 部分缺失，补充实时 UIA 扫描
            return await self._supplement_with_realtime_uia(target_intent, current_state)
        
        else:
            # Profile 严重缺失，降级到纯视觉方案
            return await self._fallback_to_vision(target_intent, current_state)
    
    def _check_profile_completeness(self, target_intent: str) -> float:
        """检查 Profile 对目标操作的覆盖度"""
        # 检查是否有匹配的菜单路径
        has_menu = any(self._intent_matches_menu(target_intent, m) 
                       for m in self.consumer.profile.menu_structure)
        
        # 检查是否有匹配的快捷键
        has_shortcut = any(self._intent_matches_shortcut(target_intent, s) 
                          for s in self.consumer.profile.known_shortcuts)
        
        # 检查是否有匹配的元素
        has_element = self.consumer.get_element_for_action(target_intent) is not None
        
        # 计算覆盖度
        score = 0.0
        if has_menu: score += 0.5
        if has_shortcut: score += 0.3
        if has_element: score += 0.2
        
        return score
    
    async def _supplement_with_realtime_uia(self, target_intent: str, current_state: Observation) -> OperationPath:
        """补充实时 UIA 扫描"""
        # TODO: 实现实时 UIA 扫描，补充 Profile 缺失的信息
        # 临时方案：降级到视觉
        return await self._fallback_to_vision(target_intent, current_state)
    
    async def _fallback_to_vision(self, target_intent: str, current_state: Observation) -> OperationPath:
        """降级到纯视觉方案"""
        return OperationPath(
            primary=NavigationStep(
                action="visual_search",
                target=target_intent,
                expected_result=f"通过视觉定位 {target_intent}"
            ),
            confidence=0.5,
            estimated_steps=3,
            fallback_to_vision=True
        )
```

---

## 3. 操作方式与预期结果的推理

### 3.1 操作方式推理器

```python
class ActionMethodResolver:
    """
    操作方式推理器 - 根据元素属性推理具体操作方式
    
    推理规则:
    - Button/MenuItem → click
    - Edit/ComboBox → click + type_text
    - CheckBox/RadioButton → click (toggle)
    - Slider → drag or set_value (如果有 ValuePattern)
    - DataGrid → select_row + get_value
    """
    
    def resolve(self, element: UIAElement) -> ActionMethod:
        """推理操作方式"""
        control_type = element.control_type
        patterns = element.supported_patterns
        
        # 规则 1: 优先使用 Pattern（最可靠）
        if "ValuePattern" in patterns:
            return ActionMethod(
                type="set_value",
                pattern="ValuePattern",
                parameters={"value": "{{target_value}}"},
                description=f"通过 ValuePattern 设置值"
            )
        
        if "SelectionItemPattern" in patterns:
            return ActionMethod(
                type="select",
                pattern="SelectionItemPattern",
                parameters={},
                description=f"通过 SelectionItemPattern 选择"
            )
        
        if "InvokePattern" in patterns:
            return ActionMethod(
                type="invoke",
                pattern="InvokePattern",
                parameters={},
                description=f"通过 InvokePattern 触发"
            )
        
        # 规则 2: 根据控件类型推断
        if control_type in ["Button", "MenuItem", "Hyperlink"]:
            return ActionMethod(
                type="click",
                pattern=None,
                parameters={"x": element.bounding_rect[0] + element.bounding_rect[2] // 2,
                           "y": element.bounding_rect[1] + element.bounding_rect[3] // 2},
                description=f"点击 {element.name}"
            )
        
        if control_type in ["Edit", "ComboBox"]:
            return ActionMethod(
                type="click_and_type",
                pattern=None,
                parameters={
                    "click_x": element.bounding_rect[0] + element.bounding_rect[2] // 2,
                    "click_y": element.bounding_rect[1] + element.bounding_rect[3] // 2,
                    "text": "{{target_text}}"
                },
                description=f"点击并输入文本"
            )
        
        if control_type in ["CheckBox", "RadioButton", "ToggleButton"]:
            return ActionMethod(
                type="click",
                pattern=None,
                parameters={"x": element.bounding_rect[0] + element.bounding_rect[2] // 2,
                           "y": element.bounding_rect[1] + element.bounding_rect[3] // 2},
                description=f"切换 {element.name} 状态"
            )
        
        # 默认: 坐标点击
        return ActionMethod(
            type="click_xy",
            pattern=None,
            parameters={"x": element.bounding_rect[0] + element.bounding_rect[2] // 2,
                       "y": element.bounding_rect[1] + element.bounding_rect[3] // 2},
            description=f"点击坐标"
        )

class ActionMethod(BaseModel):
    """操作方式"""
    type: str                    # "click", "click_and_type", "set_value", "select", "invoke"
    pattern: Optional[str]       # UIA Pattern 名称
    parameters: dict             # 操作参数
    description: str             # 操作描述
```

### 3.2 预期结果验证器

```python
class ResultVerifier:
    """
    预期结果验证器 - 验证操作是否成功
    
    验证信号:
    1. UIA 树变化（新元素出现、旧元素消失）
    2. 像素级变化（截图对比）
    3. 预期元素检测（目标元素是否出现）
    4. 错误对话框检测（是否弹出错误提示）
    """
    
    async def verify(self, action: Action, before: Observation, after: Observation) -> VerificationResult:
        """验证操作结果"""
        checks = []
        
        # 检查 1: 像素级变化
        pixel_changed = self._pixel_diff(before.screenshot, after.screenshot)
        checks.append(Check("pixel_changed", pixel_changed > 0.01, weight=0.2))
        
        # 检查 2: UIA 树变化
        uia_diff = self._uia_diff(before.uia_elements, after.uia_elements)
        checks.append(Check("uia_changed", len(uia_diff) > 0, weight=0.3))
        
        # 检查 3: 预期元素检测
        if action.expected_element:
            found = self._find_element(after.uia_elements, action.expected_element)
            checks.append(Check("expected_element", found, weight=0.4))
        
        # 检查 4: 错误对话框检测
        errors = self._detect_error_dialogs(after.uia_elements)
        checks.append(Check("no_error_dialog", len(errors) == 0, weight=0.1))
        
        # 综合判定
        confidence = sum(c.weight for c in checks if c.passed)
        passed = confidence >= 0.6
        
        return VerificationResult(
            passed=passed,
            confidence=confidence,
            checks=checks,
            failure_reason=None if passed else self._infer_failure_reason(checks)
        )
    
    def _pixel_diff(self, img1, img2) -> float:
        """计算像素差异比例"""
        # TODO: 实现图像对比（SSIM 或像素差异）
        return 0.0
    
    def _uia_diff(self, elements1: list[UIAElement], elements2: list[UIAElement]) -> list[dict]:
        """计算 UIA 树差异"""
        diff = []
        
        # 新增元素
        ids1 = {e.automation_id for e in elements1}
        for e in elements2:
            if e.automation_id not in ids1:
                diff.append({"type": "added", "element": e})
        
        # 消失元素
        ids2 = {e.automation_id for e in elements2}
        for e in elements1:
            if e.automation_id not in ids2:
                diff.append({"type": "removed", "element": e})
        
        return diff
    
    def _find_element(self, elements: list[UIAElement], target: str) -> bool:
        """查找目标元素"""
        return any(self._fuzzy_match(e, target) for e in elements)
    
    def _detect_error_dialogs(self, elements: list[UIAElement]) -> list[UIAElement]:
        """检测错误对话框"""
        error_keywords = ["错误", "失败", "Error", "Failed", "异常"]
        return [e for e in elements 
                if e.control_type == "Window" 
                and any(kw in (e.name or "") for kw in error_keywords)]
    
    def _infer_failure_reason(self, checks: list[Check]) -> str:
        """推断失败原因"""
        if not any(c.passed for c in checks):
            return "操作未产生任何可见变化"
        
        error_check = next((c for c in checks if c.name == "no_error_dialog" and not c.passed), None)
        if error_check:
            return "操作触发了错误对话框"
        
        return "操作结果不符合预期"

class Check(BaseModel):
    """验证检查项"""
    name: str
    passed: bool
    weight: float = 1.0

class VerificationResult(BaseModel):
    """验证结果（docs/02 ResultVerifier 输出；信号缺失归一化见 C11）"""
    passed: Optional[bool]                       # None = 信号全缺失，待复核
    confidence: float = 0.0
    checks: list[dict[str, Any]] = Field(default_factory=list)
    failure_reason: Optional[str] = None
```

### 3.3 失败重试与备选路径切换

> **弹窗驱动恢复**：失败若携带弹窗事件（popup_events），应先走 PopupRecoveryPlanner 恢复规划（文件名消毒/换目录/确认应答），产出修正动作后再回落到本节四级策略。`handle_failure` 建议增加 `popup_context: Optional[list[dict]]` 可选参数。详见 →[10_弹窗检测与错误回传设计](./10_弹窗检测与错误回传设计.md) §4.4。

```python
class RetryStrategy:
    """
    重试策略 - 操作失败后的应对
    
    策略:
    1. 相同操作重试（最多 2 次）
    2. 切换备选路径
    3. 降级到视觉方案
    4. 上报失败
    """
    
    async def handle_failure(self, action: Action, path: OperationPath, 
                            verification: VerificationResult, 
                            current_state: Observation) -> Optional[Action]:
        """处理操作失败"""
        # 策略 1: 相同操作重试
        if action.retry_count < 2:
            action.retry_count += 1
            return action
        
        # 策略 2: 切换备选路径
        if path.alternatives:
            next_path = path.alternatives.pop(0)
            return self._build_action_from_path(next_path)
        
        # 策略 3: 降级到视觉方案
        if not path.fallback_to_vision:
            return self._build_visual_search_action(action.target)
        
        # 策略 4: 上报失败
        return None
```

---

## 4. 与现有 Agent 的集成

### 4.1 OperatorAgent 集成

```python
class OperatorAgent:
    """操作执行 Agent - 集成 Profile 推理机制"""
    
    def __init__(self, config: OperatorConfig):
        self.perception = PerceptionEngine()
        self.executor = ActionExecutor()
        self.checkpoint = CheckpointManager()
        self.safety = SafetyGuard()
        self.profile_loader = ProfileLoader(config.profile_store)  # 新增
        self.path_planner = None  # 延迟初始化
        self.action_resolver = None  # 延迟初始化
        self.result_verifier = ResultVerifier()  # 新增
    
    async def execute_task(self, task: Task) -> StepResult:
        """执行单个任务，集成 Profile 推理"""
        max_steps = task.max_steps or 50
        
        for step_count in range(max_steps):
            # ── 加载 Profile（延迟加载）──
            if not self.path_planner:
                summary = await self.profile_loader.load_for_planning(task.target_app)
                profile = await self.profile_loader.load_for_execution(task.target_app, task.current_goal)
                consumer = ProfileConsumer(profile)
                self.path_planner = PathPlanner(consumer)
                self.action_resolver = ActionMethodResolver()
            
            # ── 渐进感知 ──
            observation = await self.perception.observe(
                hwnd=task.target_window,
                target_hint=task.current_goal
            )
            
            # ── 操作路径推理 ──
            operation_path = await self.path_planner.plan_path(
                target_intent=task.current_goal,
                current_state=observation
            )
            
            # ── 操作方式推理 ──
            element = await self.profile_loader.load_for_execution(
                task.target_app, task.current_goal
            )
            if element:
                action_method = self.action_resolver.resolve(element)
                action = self._build_action(operation_path, action_method)
            else:
                # 降级到视觉方案
                action = await self._build_visual_action(operation_path, observation)
            
            # ── 安全检查 ──
            if not await self.safety.approve(action):
                continue
            
            # ── 保存检查点 ──
            pre_state = await self.checkpoint.save(
                step=step_count, observation=observation, action=action
            )
            
            # ── 执行 ──
            result = await self.executor.execute(action)
            
            # ── 验证 ──
            new_obs = await self.perception.quick_observe(task.target_window)
            verification = await self.result_verifier.verify(action, pre_state, new_obs)
            
            if not verification.passed:
                # 重试或切换备选路径
                retry_action = await RetryStrategy().handle_failure(
                    action, operation_path, verification, new_obs
                )
                if retry_action:
                    action = retry_action
                    continue
                else:
                    return StepResult.failed(verification.failure_reason)
            
            self.history.append(StepRecord(
                step=step_count, action=action, observation=observation, success=True
            ))
        
        return StepResult.completed(self.history)
```

### 4.2 ManagerAgent 集成

```python
class ManagerAgent:
    """全局管理者 - 集成 Profile 加载"""
    
    async def handle_task(self, user_request: str) -> TaskResult:
        # 1. 任务分解
        plan = await self.decompose_task(user_request)
        
        # 2. 检查 Profile（新增）
        for task_node in plan.nodes:
            try:
                summary = await self.profile_loader.load_for_planning(task_node.target_app)
                # Profile 存在，可以使用结构化推理
                task_node.use_profile = True
                task_node.action_space = summary
            except ProfileNotFoundException:
                # Profile 不存在，触发 InspectorAgent
                inspect_task = Task(type="INSPECT", target_app=task_node.target_app)
                plan.insert_before(task_node, inspect_task)
                task_node.use_profile = False
        
        # 3. 分配并执行
        assignments = self.assign_tasks(plan)
        
        # 4. 监控 + 动态重规划
        while not plan.is_complete():
            status = await self.monitor.check_progress()
            if status.has_failure:
                await self.handle_failure(status.failed_tasks)
            if status.has_blocker:
                await self.replan(status.blocked_tasks)
        
        return self.aggregate_results(plan)
```

---

## 5. 性能约束

### 5.1 延迟预算

| 阶段 | 操作 | 目标延迟 | 说明 |
|------|------|---------|------|
| 任务规划 | 加载 ActionSpaceSummary | <10ms | 内存缓存命中 |
| 执行准备 | 加载具体元素 | 50-200ms | 按需加载 |
| 路径推理 | plan_path | <50ms | 纯逻辑推理 |
| 操作方式推理 | resolve | <10ms | 规则匹配 |
| 结果验证 | verify | 100-300ms | 图像对比 + UIA 差异 |

### 5.2 内存占用

| 数据结构 | 大小 | 说明 |
|---------|------|------|
| SoftwareProfile | 1-10MB | 取决于元素数量 |
| ActionSpaceSummary | 10-100KB | 压缩后的操作空间 |
| 内存缓存（10 个 Profile） | 10-100MB | 可接受 |

### 5.3 优化策略

1. **延迟加载**：仅在需要时加载完整 Profile
2. **摘要缓存**：ActionSpaceSummary 常驻内存
3. **按需扫描**：仅扫描当前任务相关的 UIA 子树
4. **增量更新**：Profile 仅更新变化的部分

---

## 6. 关键流程（Mermaid 流程图）

### 6.1 Profile 加载与操作空间构建流程

```mermaid
graph TB
    A[ManagerAgent 任务分解] --> B{Profile 存在?}
    B -->|是| C[ProfileLoader.load_for_planning]
    B -->|否| D[触发 InspectorAgent 探查]
    D --> E[生成 SoftwareProfile]
    E --> C
    C --> F[ProfileConsumer.get_action_space_summary]
    F --> G[返回 ActionSpaceSummary]
    G --> H[任务规划使用操作空间]
    H --> I[执行时: load_for_execution]
    I --> J[ProfileConsumer.get_element_for_action]
    J --> K[返回 UIAElement]
```

### 6.2 操作路径推理流程

```mermaid
graph TB
    A[PathPlanner.plan_path] --> B{查找快捷键}
    B -->|命中| C[OperationPath confidence=0.95]
    B -->|未命中| D{查找菜单路径}
    D -->|命中| E[菜单路径转步骤序列]
    E --> F[构建备选路径]
    F --> G[OperationPath confidence=0.85]
    D -->|未命中| H{查找直接可点击元素}
    H -->|命中| I[OperationPath confidence=0.75]
    H -->|未命中| J[降级到视觉方案]
    J --> K[OperationPath confidence=0.5]
```

### 6.3 操作方式推理流程

```mermaid
graph TB
    A[ActionMethodResolver.resolve] --> B{支持 ValuePattern?}
    B -->|是| C[set_value]
    B -->|否| D{支持 SelectionItemPattern?}
    D -->|是| E[select]
    D -->|否| F{支持 InvokePattern?}
    F -->|是| G[invoke]
    F -->|否| H{控件类型判断}
    H -->|Button/MenuItem| I[click]
    H -->|Edit/ComboBox| J[click_and_type]
    H -->|CheckBox/Toggle| K[click toggle]
    H -->|其他| L[click_xy 坐标点击]
```

### 6.4 失败重试与备选路径切换流程

```mermaid
graph TB
    A[操作失败] --> B{重试次数 < 2?}
    B -->|是| C[相同操作重试]
    B -->|否| D{有备选路径?}
    D -->|是| E[切换备选路径]
    D -->|否| F{已降级到视觉?}
    F -->|否| G[降级到视觉方案]
    F -->|是| H[上报失败]
```

---

## 7. 已知阻塞点及解决方案

| # | 阻塞点 | 风险等级 | 解决方案 | 降级方案 |
|---|--------|---------|---------|----------|
| B1 | **Profile 信息不完整**：菜单未展开、快捷键缺失 | 高 | ① DegradationStrategy 分层降级 ② 实时 UIA 补充扫描 | 语义键鼠兜底链（G12）→ 空路径交规则/宿主/视觉 |
| B2 | **意图匹配不准确**：用户意图与菜单/快捷键名称不匹配 | 中 | ① 模糊匹配（编辑距离） ② LLM 语义映射 | 降级到视觉搜索 |
| B3 | **动态 UI 失效**：缓存的 Profile 与实际 UI 不匹配 | 高 | ① 每次使用前快速校验关键元素 ② Profile 版本控制 + TTL | 触发重新探查 |
| B4 | **操作结果验证不确定**：像素/UIA 信号矛盾 | 中 | ① 多信号加权（像素0.2+UIA0.3+元素0.4+错误0.1） ② 信号矛盾时调用 VLM | 接受不确定性，标记为“待确认” |
| B5 | **LLM 决策延迟**：L3 语义理解或语义风险判定慢 | 中 | ① 控制 LLM 调用频次（仅歧义动作） ② 使用更快的模型 | 跳过 L3，使用规则判定 |

---

## 8. 依赖的外部组件/库

| 组件 | 版本 | 用途 | 来源 | 协议兼容性（vs Apache 2.0） |
|------|------|------|------|---------------------------|
| `pydantic` | 2.x | 数据模型定义与 JSON 序列化 | 外部 | MIT ✅ 兼容 |
| `Levenshtein` | latest | 模糊匹配（编辑距离） | 外部 | MIT ✅ 兼容 |
| LLM API | - | 语义判定（歧义动作） | 云端/本地 | — |
| 感知层 | - | 提供 UIAElement、Observation | [01_感知层设计](./01_感知层设计.md) | 见该文档 §8 |
| SoftwareProfileStore | - | Profile 存储与加载（JSON，见 §9） | [03_Agent编排与协作](./03_Agent编排与协作.md) | — |

---

## 9. 存储实现与完整案例（记事本）

> **统一口径（2026-08 新增）**：14 天内 SoftwareProfile 持久化统一采用 **JSON 文件**（`~/.deskpilot/profiles/<app_name>.json`），pydantic v2 序列化；不引入 SQLite。各子文档对存储格式的描述以本节为准。LangGraph 状态检查点用 SqliteSaver（langgraph-checkpoint-sqlite），与 Profile 存储分离。

### 9.1 真实案例：记事本（Windows 11 Notepad）的完整 SoftwareProfile JSON

由 InspectorAgent 对 `notepad.exe` 运行时探查后生成的实际结构（截选，完整版约 40 个元素）：

```json
{
  "schema_version": "1.3",
  "app_name": "Notepad",
  "process_name": "notepad.exe",
  "window_class": "ApplicationFrameWindow",
  "title_pattern": "* - 记事本",
  "launch_method": {
    "command": "notepad.exe",
    "window_class": "ApplicationFrameWindow",
    "title_pattern": "* - 记事本"
  },
  "interactive_elements": [
    {
      "name": "文件",
      "control_type": "MenuItem",
      "automation_id": "AppTitle",
      "class_name": "Windows.UI.Core.CoreWindow",
      "bounding_rect": [8, 4, 40, 28],
      "is_enabled": true,
      "supported_patterns": ["ExpandCollapse", "Invoke"],
      "accelerator_key": null,
      "help_text": null,
      "source": "uia",
      "confidence": 1.0
    },
    {
      "name": "保存",
      "control_type": "MenuItem",
      "automation_id": null,
      "class_name": null,
      "bounding_rect": [12, 40, 180, 24],
      "is_enabled": true,
      "supported_patterns": ["Invoke"],
      "accelerator_key": "Ctrl+S",
      "help_text": null,
      "source": "uia",
      "confidence": 0.95
    },
    {
      "name": "文本编辑器",
      "control_type": "Edit",
      "automation_id": "15",
      "class_name": "RichEditD2DPT",
      "bounding_rect": [0, 36, 800, 560],
      "is_enabled": true,
      "supported_patterns": ["Value", "Text", "Scroll"],
      "accelerator_key": null,
      "help_text": null,
      "source": "uia",
      "confidence": 1.0
    }
  ],
  "menu_structure": [
    {"path": ["文件", "新建"], "shortcut": "Ctrl+N", "uia_auto_id": null, "confidence": 1.0},
    {"path": ["文件", "打开"], "shortcut": "Ctrl+O", "uia_auto_id": null, "confidence": 1.0},
    {"path": ["文件", "保存"], "shortcut": "Ctrl+S", "uia_auto_id": null, "confidence": 1.0},
    {"path": ["文件", "另存为"], "shortcut": "Ctrl+Shift+S", "uia_auto_id": null, "confidence": 1.0},
    {"path": ["编辑", "查找"], "shortcut": "Ctrl+F", "uia_auto_id": null, "confidence": 1.0},
    {"path": ["查看", "状态栏"], "shortcut": null, "uia_auto_id": null, "confidence": 0.9}
  ],
  "known_shortcuts": [
    {"key": "Ctrl+N", "action": "新建文件", "uia_auto_id": null, "is_available": true},
    {"key": "Ctrl+O", "action": "打开文件", "uia_auto_id": null, "is_available": true},
    {"key": "Ctrl+S", "action": "保存", "uia_auto_id": null, "is_available": true},
    {"key": "Ctrl+F", "action": "查找", "uia_auto_id": null, "is_available": true},
    {"key": "Ctrl+A", "action": "全选", "uia_auto_id": null, "is_available": true}
  ],
  "functional_regions": {
    "menubar": {"name": "menubar", "bounding_rect": [0, 0, 800, 32], "elements": ["文件", "编辑", "查看"]},
    "content": {"name": "content", "bounding_rect": [0, 36, 800, 560], "elements": ["15"]},
    "statusbar": {"name": "statusbar", "bounding_rect": [0, 596, 800, 24], "elements": []}
  },
  "calibration_info": {
    "window_size": [800, 620],
    "dpi": 144,
    "coord_mapper_version": "1.0"
  },
  "inspected_at": "2026-08-03T10:30:00",
  "source": "runtime_inspection"
}
```

> 说明：Win11 新版记事本为 XAML 宿主（ApplicationFrameWindow），UIA 支持良好；菜单项仅在展开后出现在 UIA 树，故 InspectorAgent 需主动展开“文件/编辑/查看”三个顶级菜单后采集（见 [01_感知层设计](./01_感知层设计.md) B2）。快捷键来自 AcceleratorKey 属性 + 菜单项名称后缀解析（如“保存(Ctrl+S)”）。

### 9.2 加载/缓存/更新调用流程

```python
# ── 完整调用链：任务“在记事本中输入 Hello 并保存” ──

store = SoftwareProfileStore(cache_dir="~/.deskpilot/profiles")

# ① 规划阶段（ManagerAgent）：轻量加载 ActionSpaceSummary（L1 内存命中 <10ms）
profile = await store.get_by_app_name("Notepad")   # L1 未命中 → L2 读 JSON 磁盘（~50ms）→ 写入 L1
consumer = ProfileConsumer(profile)
summary = consumer.get_action_space_summary()

# ② 执行阶段（OperatorAgent）：按意图取元素（内存缓存命中）
element = consumer.get_element_for_action("保存")
# → 命中 menu_structure ["文件","保存"] + shortcut Ctrl+S

# ③ PathPlanner 路径推理：快捷键可用 → press_shortcut("Ctrl+S") 优先于菜单路径
path = await PathPlanner(consumer).plan_path("保存", current_state=observation)

# ④ 探查后更新（InspectorAgent）：新版本覆写同一文件（保留 .bak 旧版）
new_profile = await InspectorAgent().inspect(hwnd)
await store.save(new_profile)   # 写 L1 内存 + L2 JSON（原子写：tmp → rename）
```

```mermaid
graph TB
    A[get_by_app_name Notepad] --> B{L1 内存缓存命中?}
    B -->|是 <10ms| C[返回 Profile]
    B -->|否| D{L2 JSON 文件存在?}
    D -->|是 ~50ms| E[pydantic 反序列化]
    E --> F{schema_version 兼容 + TTL 未过期?}
    F -->|是| G[写入 L1 并返回]
    F -->|否| H[标记失效 → 触发重新探查]
    D -->|否| H
    H --> I[InspectorAgent.inspect]
    I --> J[原子写 JSON: tmp → rename，旧版存 .bak]
    J --> G
```

**关键约定（各子文档统一遵守）**：
- 文件名：`<app_name 小写安全化>.json`，如 `notepad.json`、`vs_code.json`
- 序列化：`pydantic v2` 的 `model_dump_json(indent=2)`，含 `schema_version` 字段用于前向兼容
- 更新：原子写（临时文件 + rename）防写坏；旧版保留 `.bak` 供回退
- 失效检测：使用前抽查关键元素（菜单首项 + 内容区首元素）是否存在，不存在则标记失效（对应阻塞点 B3）

---

## 10. 总结

本设计文档明确了 SoftwareProfile 到 Agent 推理的完整接入机制：

1. **ProfileConsumer** 将结构化 Profile 转化为操作空间摘要
2. **PathPlanner** 基于 menu_structure 和 shortcuts 推理最优路径
3. **ActionMethodResolver** 根据元素属性推理具体操作方式
4. **ResultVerifier** 验证操作结果并处理失败
5. **ProfileLoader** 控制加载时机和缓存策略
6. **存储实现**：JSON 文件 + 三层缓存，以记事本完整案例为统一口径（§9）

与现有 OperatorAgent 和 ManagerAgent 的集成方案已明确，性能约束（Profile 加载延迟：L1 内存 <10ms / L2 磁盘 <100ms，内存占用 <100MB）可接受。

---

## 附录：实现架构说明（2026-08 同步，基于实际代码）

### B.1 实现状态总览

| 设计项 | 实现模块 | 状态 |
|--------|---------|------|
| SoftwareProfileStore 三层缓存 | `profile/store.py` | ✅ 已完成（L1 内存/L2 磁盘/L3 远程预留；原子写 tmp→rename+.bak；TTL；导入导出） |
| ProfileConsumer 四策略元素查找 | `profile/consumer.py` | ✅ 已完成（操作空间摘要 + 精确/子串/automation_id/语义候选四策略） |
| PathPlanner 路径推理 | `profile/planner.py` | ✅ 已完成（快捷键>菜单>助记符链>直点>常识兜底 优先级；match_score 评分制最具体匹配；plan_shortcut_sync 同步接口供 RuleDecider；plan_semantic_fallback 语义兜底链 G12） |
| ActionMethodResolver | `profile/resolver.py` | ✅ 已完成（ControlType→Pattern 映射 + click_xy 兑底） |
| DegradationStrategy 三档降级 | `profile/degradation.py` | ✅ 已完成（≥0.8/0.5-0.8/<0.5 三档，单测覆盖边界；实时扫描未命中接语义键鼠兜底链 G12） |
| RetryStrategy 备选路径 | `profile/retry.py` | ✅ 已完成（同动作重试→经 planner 切换 快捷键/菜单/直点 备选） |
| ResultVerifier 四信号 | `profile/verifier.py` | ✅ 已完成（像素/UIA 变化/预期元素/错误对话框，缺失信号归一化 C11，弹窗事件作错误信号） |
| completeness 全局分（C08） | `agents/inspector.py` | ✅ 探查端写入（实测记事本 0.93/画图 0.96） |
| schema_version 迁移细则（C07） | — | 部分实现（加载失败视为失效重探；minor 容忍细则待补） |
| ExperienceLearner 经验沉淀层（docs/12） | `profile/learning.py`（新） | ✅ 已实现（record_success/record_failure/commit_vision_elements/apply/flush；Shortcut 5 扩展字段 + vision_calibrated/vision_stale；schema 1.0→1.1 minor 兼容；operator T1 钩子 + manager T2 回写 + MCP calibrate/commit 两工具；TTL 豁免；test_learning 15 用例，全量 390 绿、契约 156 签名零漂移） |

### B.2 关键决策点与降级路径

1. **加载决策**：manager.handle_task 先查 store.get_by_app_name → 未命中自动触发 InspectorAgent 探查并入库（异常则降级无 Profile 执行）；A/B 实验 B 臂可注入 NullProfileStore+NullInspector 禁用该链路
2. **路径优先级**：快捷键（实测最快，bench T2 档 2.0s）→ 菜单路径 → Alt 助记符链（G12）→ 直接点击 → 常识快捷键（G12，应用族启发式）→ 空路径交规则/宿主决策；经验沉淀层落地后（§B.5）调整为：快捷键（含 learned）→ 已验证 vision 锚点 → 菜单/助记符 → 直点 → 常识推断
3. **失败切换**：执行/验证失败 → RetryStrategy 先同动作重试，再排除已失败方法重规划（exclude 参数）
4. **降级三档**：completeness≥0.8 直接用 Profile；0.5-0.8 实时 UIA 补充扫描；<0.5 纯视觉（依赖 L2，当前降级为实时扫描 → 语义键鼠兜底链 G12）

### B.3 Profile 加载→规划→执行链路（实际实现）

```mermaid
flowchart TB
    A[manager.handle_task 任务] --> B{store.get_by_app_name 命中?}
    B -->|L1/L2 命中| C[operator.use_profile 注入]
    B -->|未命中| D[InspectorAgent.inspect 自动探查]
    D -->|成功| E[store.save 原子写入]
    E --> C
    D -->|异常| F[降级：无 Profile 纯实时感知]
    C --> G[RuleDecider 规则解析意图]
    G -->|另存为等| H[planner.plan_shortcut_sync 查 Profile 真实快捷键]
    G -->|输入/点击| I[生成 Action/计划]
    H --> I
    F --> J[通用约定兜底如 Ctrl+Shift+S]
    I --> K[executor 执行 resolver 选 Pattern/click_xy]
    J --> K
    K --> L{执行+验证}
    L -->|通过| M[任务完成 StepRecord decided_by=rule+profile]
    L -->|失败| N[RetryStrategy：同动作重试→排除已失败方法重规划]
    N --> K
```

### B.4 P0 通道化改造（2026-08-05，G12）

UIA 不足时的非视觉兜底通道已落地，均为向后兼容扩展（契约 156 签名零漂移）：

| 改造项 | 实现位置 | 状态与边界 |
|--------|---------|-----------|
| 软件族识别 + 常识快捷键库（P0-2） | `profile/app_families.py`（新）；inspector 探查时写入 `SoftwareProfile.app_family` | ✅ 已实现；常识条目为启发式，置信度低于 Profile 实测数据，仅最末档兜底 |
| Alt 助记符链（P0-4） | `MenuPath.mnemonics`（新可选字段）；inspector `_mnemonic_of` 双路提取（AccessKey → 菜单名 & 标记）；planner 输出 keys_seq 单动作 | ✅ 已实现；中文菜单无助记符时 mnemonics=None 自动跳过；KeyTips OCR 探查未实现 |
| 剪贴板通道（P0-3） | `ActionType.CLIPBOARD_WRITE`（新枚举）；executor 写前备份/操作后恢复；静态风险 MEDIUM | ✅ 已实现；恢复可配置关闭；恢复失败仅告警 |
| 语义键鼠兜底链（阶段 C 最小版） | `planner.plan_semantic_fallback` + `degradation._scan_fallback` 串联 | ✅ 已实现；实时扫描未命中 → 快捷键→助记符链→常识兜底 |
| L0 程序级通道（CLI/文件/协议/CDP） | — | 后续增强，本轮仅预留设计位（未实现） |

开关：`semantic_channels_enabled`（语义通道总开关，关闭后行为回退改造前）/ `clipboard_restore`（剪贴板恢复开关）。

### B.5 经验沉淀层（Experience Learning Layer，2026-08-05 已实现）

完整方案见 →[12_经验沉淀层设计](./12_经验沉淀层设计.md)，本节仅列与本文档相关的 Profile 口径：

**① Shortcut 扩展字段**（schema_version 1.0→1.1，minor 兼容，旧文件加载取默认值）：

| 新字段 | 类型/缺省 | 含义 |
|--------|----------|------|
| `source` | str / "inspection" | "inspection" 探查 \| "learned" 执行沉淀 \| "candidate" 宿主代答待验证 \| "manual" 人工导入 |
| `success_count` / `fail_count` | int / 0 | 复用后验证通过/失败计数 |
| `last_used_at` | datetime / None | 最近复用时间（审计用） |
| `risk_level` | str / "LOW" | 沉淀时静态分级（仅审计展示，执行时护栏照常实时判定） |

**② vision 标定元素与元数据**：复用 `UIAElement.source="vision"` + `bounding_rect`（客户区坐标）+ `confidence`；标定窗口尺寸记入现有 `calibration_info`；Profile 新增 `vision_calibrated` / `vision_stale` 两个 bool 守卫标记。执行时坐标经 executor `_client_to_screen` 运行时换算，窗口移动/后台免疫；尺寸不一致走 CoordMapper 等比换算，再失败置 `vision_stale=True` 回退宿主视觉慢路径。

**③ 消费优先级调整**（PathPlanner）：快捷键（含 learned）> 已验证 vision 锚点（confidence≥0.6，CLICK_XY）> 菜单/Alt 助记符链 > 直点 > 常识推断；同分候选按 `(match_score, confidence)` 二级排序。标准 UIA 应用 Profile 无 vision 元素，行为与现状一致。

**④ 失效规则**：learned 快捷键连续 2 次复用失败置 `is_available=False`（保留条目留审计）；candidate 复用失败直接移除；含 learned/candidate 条目的 Profile 豁免 TTL 整体淘汰；学习写盘不刷新 `inspected_at`。
