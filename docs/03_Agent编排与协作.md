# DeskPilot Agent 编排与协作设计文档

> **模块定位**：多 Agent 协作层，负责任务分解、执行调度、软件探查、结果验证，映射到 AgentTeams 框架的 Manager-TeamLeader-Worker 架构。  
> **上游**：用户请求（MCP Server / CLI / SDK）  
> **下游**：感知层（→[01_感知层设计](./01_感知层设计.md)）、SoftwareProfile 接入层（→[02_SoftwareProfile接入与推理机制](./02_SoftwareProfile接入与推理机制.md)）、安全与审计（→[04_安全与审计](./04_安全与审计.md)）  
> **版本**：v1.5 | 2026-08-08（同步代码实现）

---

## 1. 模块职责与边界

### 1.1 职责

| 职责 | Agent | 说明 |
|------|-------|------|
| 全局任务分解与调度 | ManagerAgent | 接收用户任务 → 分解为子任务 DAG → 分配 → 监控 → 汇总 |
| 操作执行（感知-决策-执行-验证闭环） | OperatorAgent | 内部封装 L0-L3 渐进感知 + LLM 决策 + 动作执行 |
| 陌生软件探查 | InspectorAgent | 运行时 UIA 探查 → 生成 SoftwareProfile |
| 操作结果验证 | VerifierAgent | 多信号综合判定（像素变化 + UIA 状态 + 预期元素 + 错误对话框） |
| AgentTeams 框架集成 | 全部 Agent | 映射到 Manager-TeamLeader-Worker 三层架构 |

### 1.2 边界

- ❌ 感知引擎内部实现（属于 [01_感知层设计](./01_感知层设计.md)）
- ❌ SoftwareProfile 的消费与推理（属于 [02_SoftwareProfile接入与推理机制](./02_SoftwareProfile接入与推理机制.md)）
- ❌ 安全风险评估与审计（属于 [04_安全与审计](./04_安全与审计.md)）

---

## 2. Agent 角色定义（AgentTeams / HiClaw 集成）

> **框架事实核实（2026-08 更新）**：AgentTeams 由 Hiclaw 提供（阿里云开源，代号 HiClaw，官网 hiclaw.io，仓库 github.com/alibaba/hiclaw）。它是一个**协作编排治理平面（Collaboration Orchestration Plane）**，不替代 Agent 运行时，核心事实如下：
> - **组织结构**：Manager（平台层 AI Agent）→ TeamAdmin（业务方）→ TeamLeader → Workers，1+N 团队模型（1 Leader + N Workers）
> - **声明式资源**：K8s 风格 CRD，`apiVersion: hiclaw.io/v1beta1`，核心 Kind：`Manager` / `Team` / `Worker` / `Human`
> - **通信底座**：基于 Matrix IM 协议（Tuwunel homeserver），双层 Room 设计：Leader Room（Manager+Leader）与 Team Room（Leader+Workers）；通信严格层级化（Manager 只与 Leader 通信，绝不直接 @ Worker）
> - **任务分发方式**：Leader 通过 `copaw channels send` CLI 向 Worker 分派任务（声明式 CLI，不直接操作 Matrix API）
> - **团队创建 CLI**：`hiclaw create team --name <TEAM> --leader-name <LEADER> --leader-model <MODEL> --workers <w1>,<w2>`
> - **技能体系**：Worker 按需加载 SKILL.md 格式技能，可从 skills.sh 市场拉取（80,000+ 社区技能）；Worker 内置 5 个基础技能（file-sync / find-skills / mcporter / project-participation / task-progress）
> - **安全模型**：零信任架构，Worker 不持有真实 API Key，仅持 Higress AI Gateway 颁发的临时 Consumer Token；LLM 调用统一经 Gateway 路由（支持 Qwen/Claude/OpenAI/本地模型）
> - **部署形态**：Docker 一键部署（`bash <(curl -sSL https://higress.ai/hiclaw/install.sh)`），需 2 CPU 核 + 4GB 内存；Web 控制台 `http://127.0.0.1:18088`

### 2.1 三层架构映射（与 HiClaw 实际概念对齐）

```
HiClaw 实际概念                          DeskPilot 映射方式
───────────────────────────────────────────────────────────────
Manager (平台层 AI Agent)         →   不重新实现；DeskPilot 的 ManagerAgent 逻辑
                                       以「技能 + Worker 容器」形式接入，由平台 Manager 调度
Team (CRD: Team)                 →   创建 "deskpilot" Team（hiclaw create team）
TeamLeader                       →   deskpilot-leader：加载 team-leader-agent 技能 +
                                       DeskPilot 任务分解技能（对应 ManagerAgent 职责）
Worker (容器化 Agent)            →   3 个 Worker 容器：
                                       ├── deskpilot-operator：加载 deskpilot skill（OperatorAgent 闭环）
                                       ├── deskpilot-inspector：加载 inspect 技能（InspectorAgent）
                                       └── deskpilot-verifier：加载 verify 技能（VerifierAgent）
Human (CRD: Human)               →   用户通过 Element/钉钉 进入 Matrix Room 监督（对应安全确认交互）
```

**关键设计原则（保持不变）**：紧耦合的感知-决策-执行保留在单个 Worker 内部（deskpilot-operator），只在跨应用协作时才通过 TeamLeader 协调。Worker 是容器级隔离，DeskPilot 核心代码打包为 Worker 镜像 + SKILL.md 技能包。

### 2.2 Agent 间通信（基于 Matrix Room，层级严格）

| 通信模式 | HiClaw 机制 | DeskPilot 场景 |
|---------|------------|---------------|
| 用户 → Manager/Leader | Matrix Room 自然语言 @mention | 用户下达桌面自动化任务 |
| Leader → Worker | `copaw channels send` CLI（Team Room 内） | 分派 OPERATE / INSPECT / VERIFY 任务 |
| Worker → Leader | 内置 task-progress 技能回报 + Matrix 消息 | 步骤进度、失败上报 |
| Leader → Manager | Leader Room 消息（对 Worker 不可见） | 汇总结果上报 |
| 大文件共享 | MinIO 共享文件系统（file-sync 技能） | 截图、审计日志、SoftwareProfile JSON 传递 |
| LLM 调用 | Higress AI Gateway（Consumer Token） | Worker 不持真实 API Key（见 [05_产品形态与接口](./05_产品形态与接口设计.md) §6 LLM 调用层） |
| DeskPilot 内部动态重规划 | LangGraph StateGraph 条件边（Worker 进程内） | OperatorAgent 内部状态机，不经 Matrix |

**边界澄清**：LangGraph 仅用于 **Worker 进程内部**的感知-决策-执行-验证状态机与断点续跑；Matrix/Hiclaw 负责 **Worker 之间**的任务分派与进度通信。两者不在同一层竞争，不存在双编排冲突。

### 2.3 集成拓扑

```mermaid
graph TB
    U[用户 Element/钉钉] -->|Matrix Room| M[平台 Manager Agent]
    M -->|Leader Room @mention| L[deskpilot-leader TeamLeader]
    L -->|copaw channels send| W1[deskpilot-operator Worker]
    L -->|copaw channels send| W2[deskpilot-inspector Worker]
    L -->|copaw channels send| W3[deskpilot-verifier Worker]
    W1 -->|task-progress| L
    W2 -->|task-progress| L
    W1 -.->|MinIO file-sync| FS[(共享文件: 截图/Profile/审计)]
    W2 -.->|写入 SoftwareProfile| FS
    W1 -->|Consumer Token| GW[Higress AI Gateway]
    W2 -->|Consumer Token| GW
    GW --> LLM[LLM 提供商 Qwen/Claude/OpenAI]
```

### 2.4 OrchestrationBackend 抽象与降级路径

为规避对 HiClaw 运行时环境的硬依赖（本地开发/无 Docker 环境/框架不可用），DeskPilot 核心代码通过抽象接口与编排层解耦：

```python
class OrchestrationBackend(ABC):
    """编排后端抽象 - AgentTeams(HiClaw) 与自研实现各做一个 adapter"""
    
    @abstractmethod
    async def assign_task(self, worker: str, task: Task) -> str:
        """分派任务，返回 task_id"""
    
    @abstractmethod
    async def report_progress(self, task_id: str, progress: ProgressUpdate):
        """上报进度"""
    
    @abstractmethod
    async def request_replan(self, task_id: str, reason: str):
        """请求重规划"""
    
    @abstractmethod
    async def fetch_result(self, task_id: str) -> TaskResult:
        """获取任务结果"""

class HiClawBackend(OrchestrationBackend):
    """HiClaw adapter: 通过 copaw channels send CLI + Matrix Room 实现"""
    async def assign_task(self, worker: str, task: Task) -> str:
        # subprocess 调用: copaw channels send --room <team_room> --to <worker> --message <task_json>
        ...

class LocalBackend(OrchestrationBackend):
    """自研 adapter: 单进程 asyncio 直调，用于本地开发/评测/框架不可用降级"""
    async def assign_task(self, worker: str, task: Task) -> str:
        # 直接调用对应 Agent 实例的 execute_task()
        ...
```

**落地顺序**：Day 1-9 全程使用 `LocalBackend` 开发调试 → Day 10 实现 `HiClawBackend` 并打包 Worker 镜像 → Day 11 端到端验证。若 HiClaw 集成受阻，演示可退化为 LocalBackend + CLI/MCP 入口，不影响核心能力展示。

---

## 3. 核心类/接口定义

### 3.1 ManagerAgent

```python
class ManagerAgent:
    """
    全局管理者 - 对应 AgentTeams 的 Manager 角色
    职责：接收用户任务 → 分解 → 检查知识库 → 分配 → 监控 → 汇总
    """
    
    def __init__(self, config: ManagerConfig = None):
        self.llm = LLMClient(config.model if config else None)
        self.task_graph = TaskDAG()
        self.agent_registry = AgentRegistry()
        self.monitor = ProgressMonitor()
        self.profile_loader = ProfileLoader(SoftwareProfileStore())
        self.backend: OrchestrationBackend = LocalBackend()  # 或 HiClawBackend()（见 §2.4）
    
    async def handle_task(self, user_request: str) -> TaskResult:
        """主入口：处理用户请求"""
        # 1. 任务分解
        plan = await self.decompose_task(user_request)
        
        # 2. 检查 Profile（陌生软件触发 InspectorAgent）
        for task_node in plan.nodes:
            try:
                summary = await self.profile_loader.load_for_planning(task_node.target_app)
                task_node.use_profile = True
                task_node.action_space = summary
            except ProfileNotFoundException:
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
    
    # 经验回写职责（经验沉淀层，→[12 §4](./12_经验沉淀层设计.md)）：
    # 任务级成功（aggregate 前）触发 ExperienceLearner.flush，
    # 将本次任务累积的 learned/candidate 经验批量写入 Profile（失败仅告警不阻塞）
    
    async def decompose_task(self, user_request: str) -> TaskDAG:
        """任务分解：自然语言 → 子任务 DAG"""
        ...
    
    def assign_tasks(self, plan: TaskDAG) -> list[TaskAssignment]:
        """分配任务到 Agent"""
        ...
    
    async def replan(self, blocked_tasks: list[Task]):
        """动态重规划"""
        ...
```

### 3.2 OperatorAgent

> **弹窗处理分支**：execute_task 循环在 execute 前后增加「baseline→execute→detect→handle」弹窗处理（PopupDetector/DialogParser），PopupEvent 注入 StepRecord.popup_events；失败携带弹窗时上报 ManagerAgent 触发重规划。详见 →[10_弹窗检测与错误回传设计](./10_弹窗检测与错误回传设计.md)。
> **经验回写分支**（经验沉淀层，→[12_经验沉淀层设计](./12_经验沉淀层设计.md)）：重试切换备选方法且验证 `passed=True` 时调 `ExperienceLearner.record_success(intent, key, method)`；复用 learned/candidate 条目验证失败时调 `record_failure`；缓冲纯内存累积，不在步骤内写盘。

```python
class OperatorAgent:
    """
    操作执行 Agent - 内部封装完整 L0-L3 渐进式感知闭环
    
    设计原则:
    - 感知-决策-执行-验证在单个 Worker 内闭环
    - 不拆分为 Perceiver/Decider/Executor 三个 Worker
    - 避免 AgentTeams 跨 Worker 通信开销
    """
    
    def __init__(self, config: OperatorConfig = None):
        self.perception = PerceptionEngine()
        self.executor = ActionExecutor()
        self.checkpoint = CheckpointManager()
        self.safety = SafetyGuard()
        self.profile_loader = ProfileLoader(SoftwareProfileStore())
        self.path_planner = None       # 延迟初始化
        self.action_resolver = None    # 延迟初始化
        self.result_verifier = ResultVerifier()
        self.history: list[StepRecord] = []
    
    async def execute_task(self, task: Task) -> StepResult:
        """执行单个任务，内部闭环"""
        max_steps = task.max_steps or 50
        
        for step_count in range(max_steps):
            # ── 加载 Profile（延迟加载）──
            if not self.path_planner:
                try:
                    profile = await self.profile_loader.load_for_execution(
                        task.target_app, task.current_goal
                    )
                    consumer = ProfileConsumer(profile)
                    self.path_planner = PathPlanner(consumer)
                    self.action_resolver = ActionMethodResolver()
                except ProfileNotFoundException:
                    self.path_planner = None  # 降级到实时扫描/语义键鼠兜底链（G12）
            
            # ── 渐进感知（L0→L3 自适应）──
            observation = await self.perception.observe(
                hwnd=task.target_window,
                target_hint=task.current_goal
            )
            
            # ── 操作路径推理（有 Profile 时）──
            if self.path_planner:
                operation_path = await self.path_planner.plan_path(
                    target_intent=task.current_goal,
                    current_state=observation
                )
                element = await self.profile_loader.load_for_execution(
                    task.target_app, task.current_goal
                )
                if element:
                    action_method = self.action_resolver.resolve(element)
                    action = self._build_action(operation_path, action_method)
                else:
                    action = await self._build_visual_action(operation_path, observation)
            else:
                # 无 Profile，直接 LLM 决策
                action = await self.perception.decide(observation, task, self.history[-5:])
            
            if isinstance(action, TaskComplete):
                break
            if isinstance(action, TaskFailed):
                return StepResult.failed(action.reason)
            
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
                retry_action = await RetryStrategy().handle_failure(
                    action, operation_path if self.path_planner else None,
                    verification, new_obs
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

### 3.3 InspectorAgent

```python
class InspectorAgent:
    """
    软件探查 Agent - 最大差异化亮点
    
    设计原则:
    - 从软件自身运行时提取元数据（UIA 结构/菜单/快捷键/交互模式）
    - 不依赖网络文档，完全离线
    - 生成结构化 SoftwareProfile，一次探查多次复用
    """
    
    def __init__(self, config: InspectorConfig = None):
        self.uia_reader = UIATreeReader()
        self.menu_detector = MenuDetector()
        self.shortcut_extractor = ShortcutExtractor()
        self.profile_store = SoftwareProfileStore()
    
    async def inspect(self, hwnd: int) -> SoftwareProfile:
        """
        探查一个陌生软件窗口，生成 SoftwareProfile
        
        流程（全部离线）:
        1. 获取窗口元数据（类名、进程名、标题模式）
        2. 聚焦扫描 UIA 树（仅可交互元素，深度≤5，元素≤300）
        3. 检测菜单结构（MenuBar → MenuItem 层次）
        4. 提取快捷键（AcceleratorKey 属性）
        5. 按功能区聚类（工具栏区/内容区/状态栏/对话框）
        6. 生成 SoftwareProfile
        """
        ...
    
    def _scan_interactive_elements(self, hwnd: int) -> list[UIAElement]:
        """快速聚焦扫描：只扫可交互元素"""
        ...
    
    def _simplify(self, element) -> UIAElement:
        """简化 UIA 元素为 Agent 可直接使用的格式"""
        ...
```

### 3.4 VerifierAgent

```python
class VerifierAgent:
    """
    结果验证 Agent
    多信号综合判定：屏幕变化 + UIA状态 + 预期元素 + 错误对话框 + VLM综合判断
    """
    
    async def verify(self, task: Task, before: Observation,
                     after: Observation, action: Action,
                     popup_events: Optional[list[dict]] = None) -> VerificationResult:
        ...
```

### 3.5 SoftwareProfileStore

```python
class SoftwareProfileStore:
    """
    SoftwareProfile 存储 - 分层缓存
    
    L1: 内存缓存（<10ms）
    L2: 磁盘缓存 JSON（50-100ms）
    L3: 远程缓存（社区共享，200-500ms）- 14天内不实现
    """
    
    def __init__(self, cache_dir: str = "~/.deskpilot/profiles"):
        self.cache_dir = Path(cache_dir).expanduser()
        self.memory_cache: dict[str, SoftwareProfile] = {}
    
    async def get_by_app_name(self, app_name: str) -> Optional[SoftwareProfile]:
        """获取 Profile"""
        ...
    
    async def save(self, profile: SoftwareProfile):
        """保存 Profile"""
        ...
    
    async def delete(self, app_name: str):
        """删除 Profile"""
        ...
```

### 3.6 TaskDAG 与相关模型

```python
class TaskDAG(BaseModel):
    """任务有向无环图"""
    nodes: list[TaskNode]
    edges: list[tuple[str, str]]  # (from_id, to_id)
    
    def is_complete(self) -> bool: ...
    def insert_before(self, target: TaskNode, new_node: TaskNode): ...

class TaskNode(BaseModel):
    """任务节点"""
    id: str
    type: str                    # "INSPECT" | "OPERATE" | "VERIFY"
    target_app: str
    current_goal: str
    target_window: Optional[int] = None
    max_steps: int = 50
    use_profile: bool = False
    action_space: Optional[dict[str, Any]] = None    # ActionSpaceSummary 摘要（profile 包外不引类型）
    status: str = "pending"      # "pending" | "running" | "completed" | "failed"

class TaskResult(BaseModel):
    """任务结果"""
    success: bool
    total_steps: int
    failed_steps: int
    duration_ms: int
    history: list[StepRecord]
    error: Optional[str] = None

class StepRecord(BaseModel):
    """步骤记录"""
    step: int
    action: dict
    observation: dict
    success: bool
    error: Optional[str] = None
```

---

## 4. 关键流程

### 4.1 ManagerAgent 任务处理流程

```mermaid
graph TB
    A[用户请求] --> B[ManagerAgent.decompose_task]
    B --> C[生成 TaskDAG]
    C --> D{遍历每个 TaskNode}
    D --> E{Profile 存在?}
    E -->|是| F[设置 use_profile=True]
    E -->|否| G[插入 INSPECT 任务]
    G --> H[InspectorAgent 探查]
    H --> I[生成 SoftwareProfile]
    I --> F
    F --> J[分配任务到 OperatorAgent]
    J --> K[OperatorAgent 执行]
    K --> L{任务完成?}
    L -->|是| M[VerifierAgent 验证]
    L -->|否| N[动态重规划]
    N --> J
    M --> O[汇总结果]
    O --> P[返回 TaskResult]
```

### 4.2 OperatorAgent 执行循环流程

```mermaid
graph TB
    A[execute_task 入口] --> B{Profile 已加载?}
    B -->|否| C[ProfileLoader 加载]
    C --> D{Profile 存在?}
    D -->|是| E[初始化 PathPlanner]
    D -->|否| F[降级：实时扫描+语义键鼠兜底链 G12]
    B -->|是| E
    E --> G[PerceptionEngine.observe]
    F --> G
    G --> H{有 PathPlanner?}
    H -->|是| I[PathPlanner.plan_path]
    I --> J[ActionMethodResolver.resolve]
    J --> K[构建 Action]
    H -->|否| L[PerceptionEngine.decide LLM决策]
    L --> K
    K --> M[SafetyGuard.approve]
    M -->|拒绝| G
    M -->|通过| N[CheckpointManager.save]
    N --> O[ActionExecutor.execute]
    O --> P[ResultVerifier.verify]
    P -->|通过| Q[记录 StepRecord]
    Q --> G
    P -->|失败| R[RetryStrategy]
    R -->|可重试| G
    R -->|不可重试| S[返回 StepResult.failed]
```

### 4.3 InspectorAgent 探查流程

```mermaid
graph TB
    A[inspect 入口] --> B[获取窗口元数据]
    B --> C[聚焦扫描 UIA 树]
    C --> D[检测菜单结构]
    D --> E[提取快捷键]
    E --> F[功能区聚类]
    F --> G[生成 SoftwareProfile]
    G --> H[保存到 ProfileStore]
    H --> I[返回 SoftwareProfile]
```

---

## 5. 与上下游模块的集成

### 5.1 上游：用户请求入口

| 入口 | 说明 | 来源 |
|------|------|------|
| MCP Server | AI 助手调用 | [05_产品形态与接口](./05_产品形态与接口.md) |
| CLI | 命令行工具 | [05_产品形态与接口](./05_产品形态与接口.md) |
| SDK | Python 包 | [05_产品形态与接口](./05_产品形态与接口.md) |
| AgentTeams Skill | 技能调用 | [05_产品形态与接口](./05_产品形态与接口.md) |

### 5.2 下游：感知层

```python
# OperatorAgent 调用感知层
observation = await self.perception.observe(hwnd, target_hint)
action = await self.perception.decide(observation, task, history)
```

### 5.3 下游：SoftwareProfile 接入层

```python
# ManagerAgent 调用 Profile 加载器
summary = await self.profile_loader.load_for_planning(app_name)

# OperatorAgent 调用 Profile 推理
element = await self.profile_loader.load_for_execution(app_name, goal)
```

### 5.4 下游：安全与审计

```python
# OperatorAgent 调用安全护栏
if not await self.safety.approve(action):
    continue
```

### 5.5 LangGraph StateGraph 集成

```python
from langgraph.graph import StateGraph, START, END

class DesktopAgentState(TypedDict):
    task: str
    current_step: int
    steps: list
    screen_state: dict
    uia_tree: dict
    active_window: str
    context: dict
    error_count: int
    last_action: str
    last_result: str
    messages: Annotated[list, operator.add]

def build_operator_graph():
    graph = StateGraph(DesktopAgentState)
    graph.add_node("perceive", perceive_screen)
    graph.add_node("plan", generate_plan)
    graph.add_node("execute", execute_action)
    graph.add_node("verify", verify_result)
    graph.add_node("handle_error", handle_error)
    graph.add_node("complete", mark_complete)
    
    graph.add_edge(START, "perceive")
    graph.add_edge("perceive", "plan")
    graph.add_conditional_edges("plan", should_continue, {
        "execute": "execute", "complete": "complete", "error": "handle_error"
    })
    graph.add_edge("execute", "verify")
    graph.add_conditional_edges("verify", check_verification, {
        "success": "perceive", "failure": "handle_error", "complete": "complete"
    })
    graph.add_conditional_edges("handle_error", check_recovery_possible, {
        "retry": "perceive", "replan": "plan", "escalate": END
    })
    graph.add_edge("complete", END)
    
    return graph.compile(checkpointer=MemorySaver())
```

---

## 6. 性能约束

| 指标 | 目标值 | 说明 |
|------|--------|------|
| 任务分解延迟 | <2s | LLM 单次调用 |
| Agent 间通信延迟 | <10ms | 同进程内部调用 |
| 单步执行延迟 | <5s | 感知(2s) + 决策(2s) + 执行(1s) |
| 内存占用（10 个 Agent） | <500MB | 含 Profile 缓存 |

---

## 7. 已知阻塞点及解决方案

| # | 阻塞点 | 风险等级 | 解决方案 | 降级方案 |
|---|--------|---------|---------|----------|
| B1 | **HiClaw 环境部署成本**：需 Docker（2 核 4GB）+ Matrix 服务器，Windows 宿主机上 Docker Desktop 与 UIA 访问需网络/文件桥接 | 中 | ① Worker 容器通过 MinIO file-sync 与宿主机交换截图/Profile ② 宿主机侧运行 DeskPilot sidecar 执行实际 UIA 操作，Worker 通过 HTTP 调用 sidecar | 使用 LocalBackend 降级（单进程直调），演示入口走 CLI/MCP |
| B1b | **copaw channels send CLI 接口稳定性**：CLI 参数格式随版本演进 | 中 | 封装 HiClawBackend 隔离 CLI 细节，版本锁定 + 冒烟测试 | 切换 LocalBackend |
| B2 | **任务分解不准确** | 中 | ① LLM 分解 + 规则验证 ② 用户确认机制 | 简单任务不分解，直接执行 |
| B3 | **跨应用焦点切换** | 高 | ① WindowManager.ensure_focus ② Alt 键技巧 | 等待用户手动切换焦点 |
| B4 | **InspectorAgent 探查慢** | 中 | ① 限制深度≤5 ② 异步探查，不阻塞主流程 | 跳过探查，直接用视觉方案 |
| B5 | **LangGraph 状态膨胀** | 低 | ① 限制 history 长度（最近 5 步） ② 定期清理 | 不使用 LangGraph，自研状态管理 |

---

## 8. 依赖的外部组件/库

| 组件 | 版本 | 用途 | 来源 | 协议兼容性 |
|------|------|------|------|-----------|
| `langgraph` | 1.0.x（锁定，勿用 0.2） | Worker 内部状态机、检查点、条件边 | 外部 | MIT ✅ 与 Apache 2.0 兼容 |
| AgentTeams (HiClaw) | hiclaw.io/v1beta1 CRD | 多 Agent 编排治理平面（Team/Worker/Human CRD + Matrix 通信） | Hiclaw 开源（github.com/alibaba/hiclaw） | 开源框架，作为运行环境而非代码依赖，无传染性风险 |
| LLM API | - | 任务分解、语义决策（经 Higress Gateway，Worker 持 Consumer Token） | 云端/本地 | — |
| 感知层 | - | PerceptionEngine | [01_感知层设计](./01_感知层设计.md) | 见该文档 §8 |
| SoftwareProfile 接入层 | - | ProfileConsumer、PathPlanner | [02_SoftwareProfile接入与推理机制](./02_SoftwareProfile接入与推理机制.md) | 见该文档 §8 |
| 安全与审计 | - | SafetyGuard、CheckpointManager | [04_安全与审计](./04_安全与审计.md) | 见该文档 §6 |

---

## 附录：实现架构说明（2026-08 同步，基于实际代码）

### C.1 实现状态总览

| 设计项 | 实现模块 | 状态 |
|--------|---------|------|
| ManagerAgent 任务调度 | `agents/manager.py` | ✅ 已完成（MVP 线性调度：目标识别三键+Profile 发现 → 窗口定位/拉起 → Profile 检查/自动探查 → 分派 → 任务级终验）；多任务 DAG 分解/动态重规划未实现（decompose_task 单任务、replan 占位） |
| OperatorAgent 单步闭环 | `agents/operator.py` | ✅ 已完成（规则决策→LLM 兜底→安全→执行→弹窗检测/恢复→验证→记录；计划执行 _execute_plan） |
| InspectorAgent 探查 | `agents/inspector.py` | ✅ 已完成（菜单 ExpandCollapse 程序化展开 C01、快捷键提取、title_pattern C06、completeness 评分 C08、探查中弹窗检测 C04；G12：app_family 应用族识别 + Alt 助记符双路采集） |
| VerifierAgent 任务级终验 | `agents/verifier_agent.py` | ✅ 已完成（四信号加权；错误弹窗信号可推翻成功） |
| ActionExecutor | `agents/executor.py` | ✅ 已完成（Pattern/快捷键/键盘直输/click_xy；可见性检查 C09、stale 重定位 C10 恰好一次；G12：keys_seq 助记符链 + CLIPBOARD_WRITE 剪贴板通道带备份恢复） |
| OrchestrationBackend | `agents/orchestration.py` | ✅ LocalBackend 已实现并接入 manager（异常降级直调）；HiClawBackend 签名桩（`integrations/hiclaw_backend.py` NotImplementedError） |
| 经验回写（经验沉淀层，docs/12 / §C.4） | `agents/operator.py` + `agents/manager.py` + `profile/learning.py` | ✅ 已实现：operator 装配 ExperienceLearner（每任务 reset；T1 备选快捷键切换验证通过记 learned，_learn_failure 上报复用失败）；manager 在终验后仅任务成功时 flush（失败不落脏数据，异常仅告警不阻塞）；test_learning 15 用例全绿 |
| LangGraph 状态机 | `agents/graph.py` | 🔌 占位（NotImplementedError；operator 用简单循环） |

### C.2 关键决策点与降级路径

1. **决策三级优先**：RuleDecider 规则命中（decided_by=rule/rule+profile，不依赖 LLM）→ 规则无解才走 perception.decide → host_reuse 默认下抛 LLMUnavailableError：宿主代答模式返回 `awaiting_host_decision`（含感知摘要，宿主经 MCP observe/act 闭环）；非 host_reuse 优雅失败
2. **编排降级**：backend.assign_task 异常 → 直调 operator.execute_task；自动探查异常 → 无 Profile 纯实时感知执行
3. **弹窗恢复预算**：_execute_plan 错误弹窗触发 PopupRecoveryPlanner（如文件名消毒重试），max_recoveries 防死循环（docs/10）
4. **终验推翻规则**：任务级终验仅「错误对话框」确定性信号可推翻成功，其余信号仅记录置信度
5. **通道阶梯兜底（G12/C12）**：planner 路径优先级 快捷键→菜单→Alt 助记符链→直点→常识快捷键；UIA 不足时 degradation 实时扫描未命中接语义键鼠兜底链（plan_semantic_fallback），不再只有视觉一条路；L0 程序级通道适配器为后续增强（docs/02 §B.4）

### C.3 Operator 决策闭环（规则→LLM 兜底→宿主代答）

```mermaid
flowchart TB
    A[execute_task 循环每一步] --> B[渐进感知 observe]
    B --> C[RuleDecider 规则决策 携带 planner 查 Profile]
    C -->|命中| D{安全检查 SafetyGuard}
    C -->|无解| E[perception.decide L3]
    E -->|self_managed+Key| F[LLM 返回 Action/TaskComplete/TaskFailed]
    E -->|host_reuse 默认| G{宿主代答判定}
    G --> H[返回 awaiting_host_decision + 感知摘要 宿主经 deskpilot_observe/act 闭环]
    F --> D
    D -->|拒绝| I[任务失败：安全护栏拒绝]
    D -->|通过| J[executor 执行 含重试循环]
    J --> K{验证 result_verifier}
    K -->|通过| L[StepRecord 记录 → 任务完成]
    K -->|失败| M[RetryStrategy 备选路径]
    M -->|有备选| J
    M -->|耗尽| N[优雅失败上报]
    J --> O[弹窗检测 popup_detector docs/10]
    O -->|错误弹窗| P[PopupRecoveryPlanner 恢复重试 预算内]
    P --> J
```

### C.4 经验回写职责与触发条件（经验沉淀层，已实现）

统一方案见 →[12_经验沉淀层设计](./12_经验沉淀层设计.md)，本节定义 Agent 侧职责分工：

| Agent/入口 | 职责 | 触发条件 |
|-----------|------|---------|
| OperatorAgent | 记录步骤级成功/失败事件（record_success / record_failure） | T1：重试切换备选方法后验证 passed=True；复用 learned/candidate 条目验证失败 |
| ManagerAgent | 任务级批量落盘（ExperienceLearner.flush → Store 原子写） | T2：任务成功结束（StepResult.completed）；中途失败不落脏数据 |
| MCP deskpilot_act | 宿主决策动作执行成功记 candidate（低置信，待复用验证晋升） | T3：executor 返回 success（未经 ResultVerifier） |
| MCP deskpilot_calibrate / commit_calibration | 视觉标定元素写入 Profile（vision 锚点） | T4：宿主回传元素清单通过校验（bbox 在客户区内/名称非空/≤100 条） |

共同约束：被 SafetyGuard 拒绝的动作不沉淀；common_shortcut 常识来源不沉淀；写盘失败仅告警不阻塞任务；`semantic_channels_enabled` 关闭时新沉淀档位不参与规划（行为回退）。

```mermaid
flowchart TB
    A[执行闭环每一步] --> B{验证通过?}
    B -->|备选方法首次成功 T1| C[record_success 内存缓冲]
    B -->|复用 learned 失败| D[record_failure 计数]
    B -->|通过| E[继续任务]
    C --> E
    D --> E
    E --> F{任务成功结束?}
    F -->|是 T2| G[ManagerAgent 触发 flush]
    G --> H[合并去重 → Store 原子写 Profile]
    F -->|否| I[缓冲丢弃 不落脏数据]
```
