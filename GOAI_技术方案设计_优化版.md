# DeskPilot 技术方案设计（总纲 v3.0）

> Windows 全软件智能控制 Agent 框架 — 架构总纲
> 
> 版本：v3.0 | 日期：2026-08-03 | 面向 GOAI Agent Infra 赛道
> 
> 本文档为总纲，保留架构总览、模块关系、数据流和关键接口定义。各模块的详细设计请跳转至对应子设计文档。

---

## 目录

1. [项目概述](#1-项目概述)
2. [系统架构](#2-系统架构)
3. [子设计文档导航](#3-子设计文档导航)
4. [多智能体设计概览](#4-多智能体设计概览)
5. [数据模型](#5-数据模型)
6. [产品形态与接口概览](#6-产品形态与接口概览)
7. [技术栈](#7-技术栈)
8. [实施计划与评测方案](#8-实施计划与评测方案)
9. [阻塞点与解决方案清单](#9-阻塞点与解决方案清单)
10. [附录](#10-附录)

---

## 1. 项目概述

### 1.1 项目名称

**DeskPilot** — Desktop Pilot，桌面领航员

> 寓意：像飞行员驾驶飞机一样，AI Agent 驾驭 Windows 上的每一款软件。

### 1.2 核心定位

一个开源的 Windows 桌面智能体框架，使 AI Agent 能够：
- 通过「渐进式并行感知」在 100ms~2s 内理解任意 Windows 窗口，零配置即开即用
- 从软件自身运行时提取元数据（UIA结构/菜单/快捷键/交互模式），而非依赖网络文档
- 将用户的自然语言需求拆解为可执行的多步骤操作计划
- 在全过程中自主执行、检测错误、自动恢复，并提供金融级安全护栏
- 沿「通道阶梯」选择操作方式（2026-08 P0 通道化改造）：UIA 结构化 > 快捷键/Alt 助记符链
  > 剪贴板交换，UIA 不足时自动降级到语义键鼠兜底链；L0 程序级通道（CLI/文件/协议/CDP）
  适配器为后续增强，本轮仅预留设计位

### 1.3 四大差异化能力

| # | 能力 | 竞品现状 | DeskPilot 方案 |
|---|------|----------|----------------|
| 1 | **渐进式并行感知** | 单一方案（纯视觉或纯API） | UIA + OmniParser 并行融合，L0→L3 渐进分层：窗口快照(30ms) → UIA聚焦扫描(50ms) → 视觉盲区补全(200ms) → LLM单次决策(2s) |
| 2 | **运行时软件探查** | UFO³ 需手动配置 app.yaml | 从软件自身提取元数据（UIA树/菜单层次/快捷键/交互模式），零配置生成 SoftwareProfile |
| 3 | **生产级安全护栏** | 几乎无项目支持 | dry_run 只读模式 + need_confirm 用户确认 + 完整审计日志（经 PTrade 金融交易场景实战验证） |
| 4 | **Checkpoint 容错** | 部分项目支持 | 每步保存状态快照（截图+UIA摘要+剪贴板+窗口列表）；GUI 操作无事务语义，采用「状态记录 + 有限撤销 + 智能重试」策略 |

### 1.4 产品形态

三层组合架构（详见 →[05_产品形态与接口设计](./docs/05_产品形态与接口设计.md)）：

| 层 | 组件 | 面向用户 |
|----|------|---------|
| 核心能力层 | AgentTeams Skill | AgentTeams 框架 / 其他 Skill 调用方 |
| 对外接口层 | MCP Server | Claude / GPT 等 AI 助手 |
| 基础能力层 | CLI 工具 + Python SDK | 终端用户 / 开发者 |

---

## 2. 系统架构

### 2.1 总体架构图

```
┌─────────────────────────────────────────────────────────────────────┐
│                         用户交互层                                    │
│                                                                     │
│   ┌───────────┐   ┌──────────────┐   ┌────────────┐               │
│   │  CLI 终端  │   │ MCP Server   │   │ Python SDK │               │
│   │ (实时交互) │   │ (AI助手调用)  │   │ (程序调用)  │               │
│   └─────┬─────┘   └──────┬───────┘   └─────┬──────┘               │
│         └────────────────┼──────────────────┘                       │
│                          │                                          │
├──────────────────────────┼──────────────────────────────────────────┤
│               AgentTeams Skill (核心能力层)                          │
│                          │                                          │
│   ┌──────────────────────▼──────────────────────────────────┐      │
│   │                  ManagerAgent (编排器)                    │      │
│   │  ┌─────────────┐ ┌──────────┐ ┌────────────────────┐  │      │
│   │  │ Task Planner│ │ Scheduler│ │ Checkpoint Manager │  │      │
│   │  └─────────────┘ └──────────┘ └────────────────────┘  │      │
│   │  ┌─────────────┐ ┌──────────┐ ┌────────────────────┐  │      │
│   │  │ Error       │ │ Safety   │ │ Audit Logger       │  │      │
│   │  │ Recovery    │ │ Guard    │ │                    │  │      │
│   │  └─────────────┘ └──────────┘ └────────────────────┘  │      │
│   └─────────────────────────────────────────────────────────┘      │
│                                                                     │
├─────────────────────────────────────────────────────────────────────┤
│                     多智能体协作层 (AgentTeams)                       │
│                                                                     │
│   ┌──────────────────────────────────────────────────────────┐     │
│   │                   ManagerAgent                            │     │
│   └───────────┬──────────────┬───────────────┬───────────────┘     │
│               │              │               │                      │
│   ┌───────────▼───┐ ┌───────▼───────┐ ┌─────▼─────────────┐      │
│   │ OperatorAgent │ │ Inspector     │ │ VerifierAgent     │      │
│   │ (操作执行)     │ │ Agent(探查)   │ │ (结果验证)         │      │
│   │ ┌───────────┐ │ │ ┌───────────┐ │ │ ┌───────────────┐ │      │
│   │ │ L0-L3     │ │ │ │UIA 结构   │ │ │ │ Screen Diff   │ │      │
│   │ │ 渐进感知  │ │ │ │菜单/快捷键│ │ │ │ Element Check │ │      │
│   │ │ +Profile  │ │ │ │Profile生成│ │ │ │ VLM 综合判断  │ │      │
│   │ │ 推理执行  │ │ │ └───────────┘ │ │ └───────────────┘ │      │
│   │ └───────────┘ │ └───────────────┘ └────────────────────┘      │
│   └───────────────┘                                                 │
│                                                                     │
├─────────────────────────────────────────────────────────────────────┤
│                     操作执行层（并行融合引擎）                         │
│                                                                     │
│   ┌──────────────────────────────────────────────────────────┐     │
│   │              PerceptionEngine (感知融合引擎)               │     │
│   │  ┌──────────────┐ ┌──────────────┐ ┌──────────────┐     │     │
│   │  │ UIA Scanner  │ │ Vision Parser│ │ ElementFusion│     │     │
│   │  │ (聚焦扫描)    │ │ (OmniParser  │ │ (IoU 去重)   │     │     │
│   │  │              │ │  盲区补全)    │ │              │     │     │
│   │  └──────┬───────┘ └──────┬───────┘ └──────┬───────┘     │     │
│   │         └────────────────┼────────────────┘              │     │
│   │                          ▼                               │     │
│   │              融合后元素列表 → LLM 单次决策                 │     │
│   └──────────────────────────────────────────────────────────┘     │
│   ┌──────────────┐ ┌──────────────┐ ┌──────────────────────────┐  │
│   │ Input Ctrl   │ │Screen Capture│ │ Safety Guard             │  │
│   │ (键鼠控制)    │ │(mss/PrintWnd)│ │ (dry_run/confirm/audit)  │  │
│   └──────────────┘ └──────────────┘ └──────────────────────────┘  │
│                                                                     │
├─────────────────────────────────────────────────────────────────────┤
│                     知识管理层                                       │
│   ┌────────────────┐ ┌────────────────┐ ┌────────────────────┐    │
│   │ Software       │ │ Operation      │ │ Experience Learning│    │
│   │ Profile Store  │ │ Knowledge Graph│ │ Layer (经验沉淀层) │    │
│   │ (软件画像库)    │ │ (操作知识图谱)  │ │ 快捷键+视觉锚点经验 │    │
│   └────────────────┘ └────────────────┘ └────────────────────┘    │
├─────────────────────────────────────────────────────────────────────┤
│                     基础设施层                                       │
│   ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────────────┐    │
│   │Screenshot│ │ Window   │ │ Process  │ │ CoordMapper      │    │
│   │ Capture  │ │ Manager  │ │ Manager  │ │ (DPI坐标锚定)     │    │
│   │ (mss)    │ │          │ │          │ │ 基准2584x1416    │    │
│   └──────────┘ └──────────┘ └──────────┘ └──────────────────┘    │
└─────────────────────────────────────────────────────────────────────┘
```

> **通道阶梯说明（2026-08 G12 通道化改造）**：AgentTeams Skill 层内的路径推理已扩展为通道阶梯：
> UIA 结构化（Pattern/菜单）> 快捷键 > Alt 助记符链 > 元素直点 > 应用族常识快捷键
> （profile/app_families.py 常识知识库）> 剪贴板交换（CLIPBOARD_WRITE）；视觉 grounding 为阶梯
> 末端兜底（依赖 OmniParser sidecar，待接入）；L0 程序级通道（CLI/文件/协议/CDP）适配器为
> 后续增强，详见 →[02_SoftwareProfile接入 §B.4](./docs/02_SoftwareProfile接入与推理机制.md)。
>
> **经验沉淀层（2026-08-05 已实现，profile/learning.py）**：执行成功的兜底路径（快捷键/键盘直输）与宿主
> 视觉标定锚点统一沉淀回 Profile（known_shortcuts 扩展字段 + vision 元素），复用阶梯调整为：
> 快捷键（含 learned）> 已验证 vision 锚点 > 菜单/助记符 > 直点 > 常识推断，
> 详见 →[12_经验沉淀层设计](./docs/12_经验沉淀层设计.md)。

### 2.2 数据流（感知-决策-执行闭环）

```
用户输入: "帮我把桌面上的 sales.xlsx 中的数据整理到 SAP 系统里"
    │
    ▼
┌──────────────────────────────────────────────────────────────┐
│ 1. ManagerAgent 接收任务                                      │
│    → 分解为子任务 DAG:                                        │
│      T1: 打开 Excel 读取 sales.xlsx                           │
│      T2: 解析数据结构                                         │
│      T3: 探查 SAP 系统（触发 InspectorAgent）                  │
│      T4: 在 SAP 中录入数据                                    │
│      T5: VerifierAgent 验证录入结果                            │
└──────────────────┬───────────────────────────────────────────┘
                   │
    ▼──────────────▼──────────────────────────────────────────┐
│ 2. OperatorAgent 执行 T1（渐进式感知 + Profile 推理）           │
│                                                              │
│   L0: 窗口快照(30ms)                                         │
│     → 桌面可见，找到 Excel 图标 → 直接执行，不深入            │
│                                                              │
│   L1: UIA聚焦扫描 + 截图并行(150ms)                           │
│     → Excel 窗口打开，目标元素命中、可交互密度达标             │
│     → 加载 SoftwareProfile，PathPlanner 推理最优路径          │
│                                                              │
│   L2: 不需要（目标已命中，无需视觉补盲）                       │
│   L3: LLM 单次决策(2s)                                       │
│     → 输入: 融合后的元素列表 + 截图 + 任务描述                │
│     → 输出: 完整操作计划（打开文件→定位Sheet→读取数据）        │
│                                                              │
│   安全检查 → 执行 → 验证 → 保存 Checkpoint                    │
└──────────────────────────────────────────────────────────────┘
```

---

## 3. 子设计文档导航

本文档为架构总纲，各模块的详细设计（接口定义、伪代码、流程图、性能约束、阻塞点）拆分至以下子设计文档：

| # | 子文档 | 职责 | 核心组件 |
|---|--------|------|---------|
| 01 | [感知层设计](./docs/01_感知层设计.md) | 渐进式并行感知（L0-L3）、UIA 探查、OmniParser 视觉补全、坐标锚定 | PerceptionEngine, UIAFocusScanner, VisionBlindFiller, ElementFusion, CoordMapper |
| 02 | [SoftwareProfile 接入与推理机制](./docs/02_SoftwareProfile接入与推理机制.md) | Profile 消费、操作路径推理、操作方式推理、结果验证、分层降级、经验沉淀层 Profile 扩展字段与消费优先级 | ProfileConsumer, PathPlanner, ActionMethodResolver, ResultVerifier, DegradationStrategy, ExperienceLearner |
| 03 | [Agent 编排与协作](./docs/03_Agent编排与协作.md) | 任务分解、执行循环、软件探查、结果验证、AgentTeams 框架映射、任务成功后的经验回写职责与触发条件 | ManagerAgent, OperatorAgent, InspectorAgent, VerifierAgent |
| 04 | [安全与审计](./docs/04_安全与审计.md) | 两级风险判定、语义风险识别、操作审批、审计日志、Checkpoint 管理 | SafetyGuard, SemanticRiskAnalyzer, CheckpointManager, AuditLogger |
| 05 | [产品形态与接口设计](./docs/05_产品形态与接口设计.md) | MCP Server、AgentTeams Skill 封装、CLI 工具、SDK、Profile 缓存/共享 | DeskPilotSkill, DeskPilotMCPServer, CLI, SoftwareProfileStore |
| 06 | [评测方案与实施计划](./docs/06_评测方案与实施计划.md) | 分层评测指标、DeskPilot-Bench Mini、A/B 对比实验、14 天开发排期 | BenchmarkRunner, AutoJudge, ExperimentReport |
| 07 | [开发实施规划](./docs/07_开发实施规划.md) | 代码架构（文件级）、依赖 DAG、并行开发编排、测试验收、环境搭建 | 包目录树、甘特排期、IT/E2E 用例 |
| 08 | [最小黄金链路开发方案](./docs/08_最小黄金链路开发方案.md) | 代码实现阶段执行方案：MVP 范围、Qoder 辅助工作流、Day 0-7 任务拆解、需求追踪矩阵 | 功能点 a-i 追踪表、M1/M2 验收清单 |
| 09 | [Qoder 并行开发执行计划](./docs/09_Qoder并行开发执行计划.md) | 多 SubAgent 并行开发：拆分方案、协调机制、指令模板、CP1-CP3 检查点 | SubAgent 分配表、时序甘特图、契约冻结流程 |
| 10 | [弹窗检测与错误回传设计](./docs/10_弹窗检测与错误回传设计.md) | 模态对话框检测、错误信息提取、结构化回传与重规划 | PopupDetector, DialogParser, PopupRecoveryPlanner |
| 11 | [使用手册](./docs/11_使用手册.md) | MVP 全产品形态使用指南：CLI/SDK/MCP Server/Skill、安装与环境、评测入口 | — |
| 12 | [经验沉淀层设计](./docs/12_经验沉淀层设计.md) | 成功经验跨任务沉淀：快捷键/键盘直输路径与视觉标定锚点统一入库、触发时机、更新策略、复用优先级与退化 | ExperienceLearner, Shortcut 扩展字段, vision 标定元数据 |
| 13 | [ComputerUse 对比测试方案](./docs/13_ComputerUse对比测试方案.md) | DeskPilot vs 市场成熟 Computer-Use 量化对比：token 成本/时长拆解/多轮编排指标体系、公平性控制、评分卡与执行预算 | AgentAdapter, N 臂对比报告, 宿主代理计量层 |

### 3.1 模块关系图

```mermaid
graph TB
    subgraph 产品层
        MCP[MCP Server]
        CLI[CLI 工具]
        SDK[Python SDK]
        SKILL[AgentTeams Skill]
    end
    
    subgraph Agent层
        MGR[ManagerAgent]
        OP[OperatorAgent]
        INS[InspectorAgent]
        VER[VerifierAgent]
    end
    
    subgraph 能力层
        PE[PerceptionEngine]
        PP[PathPlanner]
        AMR[ActionMethodResolver]
        SG[SafetyGuard]
        CM[CheckpointManager]
    end
    
    subgraph 知识层
        PS[SoftwareProfileStore]
        SP[SoftwareProfile]
        AF[app_families 常识知识库 G12]
        EL[ExperienceLearner 经验沉淀层]
    end
    
    MCP --> SKILL
    CLI --> SKILL
    SDK --> SKILL
    SKILL --> MGR
    MGR --> OP
    MGR --> INS
    MGR --> VER
    OP --> PE
    OP --> PP
    OP --> AMR
    OP --> SG
    OP --> CM
    INS --> SP
    SP --> PS
    PS --> PP
    AF --> PP
    INS --> AF
    PE --> OP
    OP --> EL
    MCP --> EL
    EL --> SP
```

---

## 4. 多智能体设计概览

> 详细设计 → [03_Agent编排与协作](./docs/03_Agent编排与协作.md)

### 4.1 Agent 角色与 AgentTeams 映射

**设计原则：紧耦合的感知-决策-执行保留在单个 Agent 内部，只在跨应用协作时才拆分为独立 Agent。**

> AgentTeams 由 Hiclaw 提供（hiclaw.io，阿里云开源 HiClaw），是基于 Matrix 协议的协作编排治理平面（Manager/Team/Worker/Human CRD）。DeskPilot 以「技能 + Worker 容器」形式接入，编排后端通过 OrchestrationBackend 抽象解耦（HiClawBackend / LocalBackend 降级）。详见 →[03_Agent编排与协作](./docs/03_Agent编排与协作.md) §2。

```
AgentTeams 框架                    DeskPilot 实现
─────────────────────────────────────────────────────
Manager Agent                  →   ManagerAgent (全局管理者)
├── TeamLeader: OperatorTL     →   OperatorTL (操作团队)
│   └── Worker: OperatorAgent  →   OperatorAgent (内部封装 L0-L3 闭环)
├── TeamLeader: InspectorTL    →   InspectorTL (探查团队)
│   └── Worker: InspectorAgent →   InspectorAgent (陌生软件时触发)
└── TeamLeader: VerifierTL     →   VerifierTL (验证团队)
    └── Worker: VerifierAgent  →   VerifierAgent (结果验证与审计)
```

### 4.2 核心交互流程

1. **ManagerAgent** 接收用户任务 → LLM 分解为子任务 DAG
2. 检查 **SoftwareProfileStore**：目标软件有 Profile？
   - 无 → 触发 **InspectorAgent** 运行时 UIA 探查 → 生成 SoftwareProfile
   - 有 → 加载 **ProfileConsumer** 获取操作空间摘要
3. 分配给 **OperatorAgent**：渐进感知 → Profile 推理 → 安全检查 → 执行 → 验证
4. **VerifierAgent** 验证最终结果

### 4.3 关键接口签名

```python
class ManagerAgent:
    async def handle_task(self, user_request: str) -> TaskResult: ...
    async def decompose_task(self, user_request: str) -> TaskDAG: ...
    async def replan(self, blocked_tasks: list[Task]): ...

class OperatorAgent:
    async def execute_task(self, task: Task) -> StepResult: ...
    # 内部闭环: 感知 → Profile推理 → 安全检查 → 执行 → 验证 → Checkpoint

class InspectorAgent:
    async def inspect(self, hwnd: int) -> SoftwareProfile: ...
    # 运行时 UIA 探查 → 菜单/快捷键/功能区提取 → 生成 SoftwareProfile

class VerifierAgent:
    async def verify(self, task, before, after, action) -> VerificationResult: ...
    # 多信号加权: 像素0.2 + UIA变化0.3 + 预期元素0.4 + 错误对话框0.1
```

---

## 5. 数据模型

### 5.1 SoftwareProfile（软件画像）

```python
class SoftwareProfile(BaseModel):
    """软件运行时画像 - 由 InspectorAgent 自动生成"""
    app_name: str
    window_class: str
    title_pattern: str
    launch_method: LaunchMethod
    interactive_elements: list[UIAElement]      # 所有可交互元素
    menu_structure: list[MenuPath]               # 菜单层次路径
    known_shortcuts: list[Shortcut]              # 已知快捷键
    functional_regions: dict[str, Region]        # 功能区划分
    calibration_info: CalibrationInfo            # 坐标锚定信息
    inspected_at: datetime
    source: str = "runtime_inspection"           # 标记为运行时探查生成

class MenuPath(BaseModel):
    """菜单路径"""
    path: list[str]          # ["文件", "打开"]
    shortcut: Optional[str]  # "Ctrl+O"
    uia_auto_id: Optional[str]
    confidence: float = 1.0

class CalibrationInfo(BaseModel):
    """坐标标定信息"""
    window_size: tuple[int, int]  # 标定时窗口尺寸
    dpi: int                       # 标定时 DPI
    coord_mapper_version: str
```

### 5.2 SafetyGuard 相关模型

```python
class RiskLevel(Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

class DryRunResult(BaseModel):
    would_execute: bool
    action_summary: str
    risk_level: str
    parameters: dict

class AuditEntry(BaseModel):
    timestamp: datetime
    agent_id: str
    task_id: Optional[str]
    action: dict
    result: Optional[dict]
    screenshot_before: Optional[str]
    screenshot_after: Optional[str]
    risk_level: str
    approved_by: str
```

> 完整数据模型（UIAElement、Observation、Action、TaskResult 等）详见各子设计文档。

---

## 6. 产品形态与接口概览

> 详细设计 → [05_产品形态与接口设计](./docs/05_产品形态与接口设计.md)

### 6.1 三层产品架构

```
外部调用方（Claude / GPT / 终端用户 / 开发者）
    │
    ├── MCP Server ──────── 对外接口层（标准 MCP 协议）
    ├── CLI 工具 ──────── 演示工具（typer + rich）
    ├── Python SDK ────── 基础能力层（编程接口）
    │
    └── AgentTeams Skill ── 核心能力层（全部能力封装）
```

### 6.2 MCP Server Tool 汇总

| Tool 名称 | 参数 | 说明 |
|-----------|------|------|
| `deskpilot_execute` | task, target_app?, mode?, max_steps? | 执行桌面自动化任务 |
| `deskpilot_inspect` | app_name | 探查陌生软件 |
| `deskpilot_dry_run` | task, target_app? | 只读预览模式 |
| `deskpilot_export_profile` | app_name, output_path? | 导出 Profile |
| `deskpilot_import_profile` | file_path | 导入 Profile |
| `deskpilot_observe` | task, target_app? | 宿主代答：返回结构化 Observation（docs/05 §6.3） |
| `deskpilot_act` | action_json, target_app? | 宿主代答：执行宿主决策的 Action（经安全检查） |

### 6.3 SDK 快速上手

```python
from deskpilot import DeskPilot, RunConfig

# 基础用法
agent = DeskPilot()
result = await agent.run("打开记事本并输入 Hello")

# 安全模式（金融场景）
agent = DeskPilot(config=RunConfig(dry_run=True))
result = await agent.run("确认转账 1000 元")

# 探查陌生软件
profile = await agent.inspect("SAP GUI")
```

---

## 7. 技术栈

| 模块 | 技术选型 | 版本 | 许可 | 说明 |
|------|----------|------|------|------|
| **主语言** | Python | 3.11（OmniParser sidecar 环境 3.12） | PSF | 生态全 Python-first |
| **UIA 操作** | uiautomation (yinkaisheng) + comtypes/pywin32 兑底 | latest | Apache-2.0 / MIT / PSF | 替代 pywinauto（减少跨线程 COM 调用 50%+） |
| **视觉解析** | OmniParser V2 | v2.0.1（锁定，含 CVE 修复） | 代码 MIT；**icon_detect 权重 AGPL-3.0**（见 §7.1） | 本地 GPU sidecar，仅盲区补全 |
| **VLM（语义理解）** | qwen-vl-plus / GPT-4o | - | API 服务 | 仅用于 L3 语义理解，不用于元素定位 |
| **任务编排** | LangGraph | **1.0.x（锁定，勿用 0.2）** | MIT | Worker 内部状态机、检查点、条件边 |
| **多 Agent 治理** | AgentTeams (HiClaw) | hiclaw.io/v1beta1 | 开源框架（运行环境） | Manager/Team/Worker/Human CRD + Matrix 通信（→[03_Agent编排与协作](./docs/03_Agent编排与协作.md) §2） |
| **LLM 调用** | LLMClient 抽象 | ≥1.30 | Apache-2.0 | 默认 host_reuse（不配 Key，推理由宿主 Agent 提供）；self_managed 为评测显式选项（→[05_产品形态与接口](./docs/05_产品形态与接口设计.md) §6） |
| **MCP** | mcp (PyPI) | **≥1.27,<2.0（勿用 beta）** | MIT | Model Context Protocol 服务端，stdio 优先 |
| **CLI** | typer + rich | ≥0.12 / ≥13 | MIT | 命令行交互 |
| **存储** | JSON 文件（Profile）+ SqliteSaver（LangGraph 检查点） | - | - | 统一口径见 [02_Profile接入](./docs/02_SoftwareProfile接入与推理机制.md) §9 |
| **截图** | mss + PrintWindow | 9+ | MIT | 高性能截图 + 后台截取 |
| **键鼠** | pyautogui | 0.9+ | BSD-3 | 坐标操作（UIA Pattern 的补充） |

### 7.1 开源协议合规与许可策略（2026-08 新增）

本项目拟以开源项目立项，**推荐采用 Apache 2.0** 作为项目主协议。理由：
1. **依赖全部兼容**：全部代码依赖为 MIT / BSD / Apache-2.0 / PSF / HPND，均与 Apache 2.0 单向兼容（宽松→宽松），无传染性风险
2. **专利保护**：相比 MIT，Apache 2.0 含明示专利授权与报复条款，更适合企业级 Agent 基础设施的长期发展
3. **生态对齐**：LangGraph、openai SDK、OmniParser 代码本体均为 MIT/Apache 系，合规链清晰

**唯一例外：OmniParser V2 的 icon_detect 权重（YOLOv8 微调，AGPL-3.0）**。处理策略：

| 策略 | 说明 |
|------|------|
| 权重与代码分离 | DeskPilot 仓库不包含任何模型权重；用户通过独立脚本从 Hugging Face（microsoft/OmniParser-v2.0）自行下载 |
| 独立进程隔离 | OmniParser 作为独立 sidecar 进程（HTTP 接口），不与主程序链接，限缩 AGPL 传染范围 |
| 明示声明 | README 与 LICENSE 附文件声明：模型权重受 AGPL-3.0 约束，使用即接受该协议 |
| 可选替换 | 若需完全规避 AGPL，可换用 MIT 权重的检测模型（如自训 YOLO）或纯 UIA 模式（跳过 L2） |

各依赖的完整「协议兼容性」列见各子文档依赖表（[01 §8](./docs/01_感知层设计.md)、[03 §8](./docs/03_Agent编排与协作.md)、[05 §10](./docs/05_产品形态与接口设计.md)）。

### 7.2 硬件约束声明（2026-08 新增）

| 项目 | 基准配置 | 影响 |
|------|---------|------|
| GPU | **RTX 3060 12GB**（测评机） | OmniParser V2 fp16 全帧推理约 1.0-1.5s，盲区裁剪后 300-600ms；**L2 目标为 ≤800ms，而非 200ms**（→[01 §6.2](./docs/01_感知层设计.md)） |
| 显存 | 12GB | OmniParser 权重（~3-4GB）驻留充足，无需量化 |
| 内存 | 16GB | 主程序 + OmniParser sidecar + HiClaw Docker（2 核 4GB）共存余量有限，评测时建议关闭无关进程 |
| CPU | 普通台式机 | 无 GPU 时 L2 降级为 CPU 模式（2-5s）或云端 VLM |

> 对外口径统一为：“简单场景百毫秒级（L0/L1），视觉补全场景亚秒级（L2 GPU）”。不再宣称 L2 ≤200ms。

### 7.3 隐私与部署模式

| 模式 | 视觉感知层 | 决策层（LLM） | 适用场景 |
|------|-----------|-------------|----------|
| 云端混合模式（默认） | 本地 OmniParser（截图不出机器） | 云端 LLM API（仅传输语义摘要） | 普通用户 |
| 全本地模式 | 本地 OmniParser / UI-TARS-1.5-7B | 本地部署 LLM | 金融/政企 |
| 云端全功能模式 | 云端 VLM 盲区补全 | 云端 LLM | 无 GPU 环境 |

> 统一口径：感知层全本地 + 决策层可本地化。不宣称"完全离线运行"。

---

## 8. 实施计划与评测方案

> 详细设计 → [06_评测方案与实施计划](./docs/06_评测方案与实施计划.md)

### 8.1 三阶段排期概览

| 阶段 | 时间 | 目标 | 交付物 |
|------|------|------|--------|
| **Phase 1** | Day 1-5 | 核心感知闭环 | 能自动感知并操作任意单个窗口的 CLI 工具 |
| **Phase 2** | Day 6-11 | 差异化功能 | 完整功能闭环（探查→Profile→操作→安全→多Agent→MCP） |
| **Phase 3** | Day 12-14 | 打磨参赛 | 评测报告 + Demo 视频 + 提交材料 |

### 8.2 关键里程碑

| 日 | 里程碑 | 验收标准 | 实际达成（2026-08-04） |
|----|--------|---------|---------|
| Day 5 | Phase 1 Demo | 对任意窗口说出目标→自动定位→执行 | ✅ M1 达成（记事本输入 Hello DeskPilot 闭环） |
| Day 7 | InspectorAgent Demo | 探查陌生软件→生成 SoftwareProfile→操作 | ✅ M2 达成（inspect 记事本 33 菜单/23 快捷键/completeness 0.93 + Profile 驱动 Ctrl+S） |
| Day 11 | 端到端闭环 | 跨应用任务「Excel 读取→陌生软件录入」跑通；MCP Server 可被 Claude Desktop 调用（可降级为 CLI） | 部分达成：MCP Server/Skill 已实现+单测；跨应用搬运用例未做（降级口径：画图陌生软件适配已验证） |
| Day 12 | 评测实测 | DeskPilot-Bench Mini 20 任务 + A/B 实验 | 部分达成：Bench Mini 15 任务双臂实测 15/15（100%）+ 有/无 Profile A/B 完成（见 docs/06 §13） |
| Day 14 | 初赛提交 | 方案 PPT + Demo + 开源合规 | 未开始（G11） |

### 8.3 评测方案概要

- **分层指标**：感知层（元素定位准确率、延迟）、决策层（动作有效率）、端到端（任务成功率）、安全（拦截率）
- **测试集**：DeskPilot-Bench Mini，三档 20 任务（T1 Win32 / T2 WPF+Electron / T3 陌生软件）
- **A/B 实验**：有/无 Profile、渐进/单级感知、融合/纯视觉、安全开/关
- **对齐基准**：ScreenSpot Pro（感知层）+ WindowsAgentArena（端到端）

---

## 9. 阻塞点与解决方案清单

> 汇总自全部 6 个子设计文档，确保每个技术风险都有对应的解决方案或降级路径。

| 编号 | 所属模块 | 阻塞点描述 | 风险等级 | 解决方案 | 降级方案 | 状态 |
|------|---------|-----------|---------|---------|---------|------|
| P01 | 01_感知层 | UIA 树遍历慢：复杂软件 UIA 树深度>10，遍历>1s | 高 | ① 限制深度≤5 ② CacheRequest 批量获取 ③ 仅遍历可交互类型 | 减少深度至 3；跳过子窗口 | 待验证 |
| P02 | 01_感知层 | 菜单完整性：菜单只有打开后才在 UIA 树中 | 高 | InspectorAgent 主动展开菜单（逐个点击 MenuBar 项） | 仅记录静态可见菜单项 | 待验证 |
| P03 | 01_感知层 | 快捷键覆盖率低：Electron 应用 AcceleratorKey 常为空 | 中 | ① UIA+视觉融合（OmniParser 检测菜单旁快捷键文本） | 标记 known_shortcuts 为部分 | 待验证 |
| P04 | 01_感知层 | OmniParser 小元素漏检 | 高 | L1 UIA 优先覆盖 85% 场景；盲区才用 OmniParser | 接受漏检，不影响主流场景 | 待验证 |
| P05 | 01_感知层 | DPI 坐标漂移：多 DPI 环境下坐标不准 | 中 | ① SetProcessDpiAwareness(2) ② CoordMapper 锚定模型 | 使用 UIA Pattern 直接操作（不依赖坐标） | 待验证 |
| P06 | 01_感知层 | PrintWindow 黑屏：DirectX/OpenGL 窗口返回黑屏 | 低 | 回退到 mss 全屏截取 + 客户区裁剪 | 标记为"截图不可用"，仅使用 UIA | 待验证 |
| P07 | 01_感知层 | UIPI 权限隔离：目标应用以管理员运行时无法操作 | 中 | 启动时检测并请求管理员权限 | 日志记录 + 提示用户以管理员运行 | 待验证 |
| P08 | 01_感知层 | OmniParser GPU 依赖：无 GPU 环境无法运行 | 中 | ① 提供 CPU 模式（延迟 2s） ② 云端 VLM 模式 | 跳过 L2，直接从 L1 进入 L3 | 待验证 |
| P09 | 02_Profile接入 | Profile 信息不完整：菜单未展开、快捷键缺失 | 高 | ① DegradationStrategy 分层降级 ② 实时 UIA 补充扫描 ③ 语义键鼠兜底链（G12） | 语义兜底未命中 → 空路径交规则/宿主/视觉 | 已实现（三档降级+语义兜底链，单测覆盖；视觉 grounding 待 sidecar） |
| P10 | 02_Profile接入 | 意图匹配不准确：用户意图与菜单/快捷键名称不匹配 | 中 | ① 模糊匹配（编辑距离） ② LLM 语义映射 | 降级到视觉搜索 | 待验证 |
| P11 | 02_Profile接入 | 动态 UI 失效：缓存的 Profile 与实际 UI 不匹配 | 高 | ① 每次使用前快速校验关键元素 ② Profile 版本控制+TTL | 触发重新探查 | 待验证 |
| P12 | 02_Profile接入 | 操作结果验证不确定：像素/UIA 信号矛盾 | 中 | ① 多信号加权 ② 信号矛盾时调用 VLM | 接受不确定性，标记为"待确认" | 待验证 |
| P13 | 02_Profile接入 | LLM 决策延迟：L3 语义理解或语义风险判定慢 | 中 | ① 控制 LLM 调用频次（仅歧义动作） ② 使用更快的模型 | 跳过 L3，使用规则判定 | 待验证 |
| P14 | 03_Agent编排 | AgentTeams 框架学习成本 | 中 | 先自研 Manager 层，AgentTeams 作为包装适配层 | 仅使用 AgentTeams 的 Agent 注册和消息传递 | 待验证 |
| P15 | 03_Agent编排 | 任务分解不准确 | 中 | ① LLM 分解 + 规则验证 ② 用户确认机制 | 简单任务不分解，直接执行 | 待验证 |
| P16 | 03_Agent编排 | 跨应用焦点切换 | 高 | ① WindowManager.ensure_focus ② Alt 键技巧 | 等待用户手动切换焦点 | 待验证 |
| P17 | 03_Agent编排 | InspectorAgent 探查慢 | 中 | ① 限制深度≤5 ② 异步探查，不阻塞主流程 | 跳过探查，直接用视觉方案 | 待验证 |
| P18 | 03_Agent编排 | LangGraph 状态膨胀 | 低 | ① 限制 history 长度（最近 5 步） ② 定期清理 | 不使用 LangGraph，自研状态管理 | 待验证 |
| P19 | 04_安全审计 | LLM 语义判定延迟 | 中 | 仅歧义动作调用，控制调用频次 | 跳过 LLM，使用规则判定 | 待验证 |
| P20 | 04_安全审计 | 用户确认超时 | 中 | 超时默认拒绝（120s） | 自动拒绝 | 待验证 |
| P21 | 04_安全审计 | 审计日志存储膨胀 | 低 | ① 截图压缩存储 ② 定期归档 | 仅保留最近 N 条 | 待验证 |
| P22 | 04_安全审计 | CoordMapper 标定依赖 | 低 | 默认标定基准 2584x1416 | 使用通用比例映射 | 待验证 |
| P23 | 05_产品形态 | MCP Python SDK 稳定性 | 中 | 使用官方 `mcp` PyPI 包；stdio 传输最简单可靠 | 降级为 CLI subprocess 调用 | 待验证 |
| P24 | 05_产品形态 | AgentTeams Skill 注册规范不明确 | 中 | 参考 GOAI 官方 Skill 模板；提前与组委会确认 | 先实现 MCP Server + CLI，Skill 作为适配层 | 待验证 |
| P25 | 05_产品形态 | OmniParser 模型加载慢（首次 30s+） | 高 | 启动时预加载模型到 GPU 显存；MCP Server 长驻进程 | CLI 模式下延迟加载，提示用户 | 待验证 |
| P26 | 05_产品形态 | 社区 Profile 共享机制 | 低 | Phase 1 不实现，仅预留接口；后续用 GitHub Repo | 本地文件导入/导出即可满足演示 | 待验证 |
| P27 | 05_产品形态 | 多进程/多线程 UIA 兼容性 | 中 | UIA 调用集中在单线程（asyncio + 线程池隔离） | pywin32 直接调用 Win32 API | 待验证 |
| P28 | 06_评测方案 | T3 陌生软件选取：需确保从未适配过 | 中 | 维护候选列表（5-8 款），评测当天随机抽取 | 固定 2-3 款冷门工具，声明未专门适配 | 待验证 |
| P29 | 06_评测方案 | 机器判定覆盖不全：部分任务难以自动判定 | 中 | 优先选择可机器判定的任务；辅以像素 diff + 人工复核 | 部分任务改为人工判定（录像留档） | 待验证 |
| P30 | 06_评测方案 | 14 天时间不足：Phase 2-3 任务密集 | 高 | Phase 1 为最低保障（5 天出核心）；Phase 2 可裁剪 | 初赛仅提交方案+PPT+Demo 视频 | 待验证 |
| C01 | 探查环节 | 菜单展开副作用：展开后未关闭遮挡扫描，个别菜单项触发性强 | 高 | 展开后立即 Esc 关闭+焦点校验；SafetyGuard 白名单；200ms 稳定等待 | 仅采集静态可见菜单项，标记 coverage=partial | 已实测验证（inspector ExpandCollapse 程序化展开；bench T3-1/T3-5 实测菜单 33 条/快捷键 23 条，completeness 0.93-1.00） |
| C02 | 探查环节 | 自绘软件探查空转：UIA 树仅一个 Pane，生成近空 Profile | 高 | 元素<10 个时切 OmniParser 全屏检测填充（source=vision）；宿主视觉标定通道（G13）：deskpilot_calibrate 截图回传宿主枚举元素 → commit_calibration 入库 source=vision，无需 OmniParser | Profile 标记 uia_coverage=low，消费端纯视觉 | 已实现（2026-08-05，经验沉淀层宿主标定通道：标定入库 + planner vision 锚点档 + 尺寸守卫，test_learning 15 用例；探查端 OmniParser 自动填充仍待 sidecar） |
| C03 | 探查环节 | 虚拟化容器不完整：DataGrid/ListView 仅可见项在 UIA 树 | 中 | 识别虚拟化容器只记容器元数据不枚举子项 | 文档化约定：虚拟化列表不入 Profile 元素清单 | 已实现（uia_scanner 识别虚拟化容器并记录元数据，bench 实测日志可见） |
| C04 | 探查环节 | 探查中意外弹窗打断扫描循环导致卡死 | 中 | 检测新 Window 顶层元素→记录 dialogs→Esc 后继续；3 次中断终止 | 返回部分 Profile | 已实现（inspector 弹窗检测计数+继续扫描，bench 实测日志可见 C04 计数；降级分支单测覆盖） |
| C05 | 探查环节 | Electron 元素名缺失：aria-label 未设置时 Name 为空 | 中 | AutomationId+ClassName+bbox 备选标识；视觉 caption 补名 | 空名元素仅支持 click_xy，不进语义匹配池 | 部分实现（备选标识已有；视觉补名依赖 L2） |
| C06 | Profile 生成 | title_pattern 生成规则未定义：动态标题正则化策略缺失 | 中 | 静态前后缀提取，动态段（数字/路径/URL）替换为 *；进程名作主键 | 退化为 window_class+process_name 双键匹配 | 已实现（inspector 生成 title_pattern；store 三键匹配实测命中） |
| C07 | Profile 生成 | schema_version 兼容策略不完整：未定义迁移行为 | 低 | minor 差异容忍加载（缺失字段填默认）；major 差异标记失效重探 | 加载失败一律视为失效→重新探查 | 部分覆盖（[02 §9](./docs/02_SoftwareProfile接入与推理机制.md) 有检查概念，行为细则待补） |
| C08 | Profile 消费 | completeness 评分口径未定义（探查端全局分） | 中 | 公式：0.4×菜单完整度+0.3×快捷键覆盖率+0.3×元素密度，探查结束写入 Profile | 无评分默认 0.6（走 UIA 补充扫描档） | 部分覆盖（[02 DegradationStrategy](./docs/02_SoftwareProfile接入与推理机制.md) 有意图级判定，全局分已补：inspector 写入 completeness，实测记事本 0.93/画图 0.96） |
| C09 | 执行环节 | 屏幕外元素死路：元素不在可视区直接点击会点错 | 高 | 执行前可见性检查→ScrollIntoView/滚动条→复查后执行 | 无 Scroll Pattern 时滚轮试探+重扫定位 | 部分实现（executor 可见性检查+滚轮试探 executor_scroll_probe_max；实测用例待补） |
| C10 | 执行环节 | 过期元素引用：UI 刷新后旧句柄失效（COM 异常） | 中 | 捕获异常→automation_id+name 重新定位一次→再执行 | 二次失败切视觉路径 click_xy | 已实现（executor stale 重定位恰好一次 executor_relocate_max=1，单测覆盖） |
| C11 | 验证环节 | 信号缺失未归一化：纯 UIA 不可用时固定权重失真 | 中 | 按可用信号重归一化；仅剩像素时 VLM 提升为默认启用 | 全缺失→passed=None 交 VerifierAgent 复核 | 已实现（verifier 四信号+缺失归一化，单测覆盖） |
| C12 | Profile 消费 | UIA 不足时无非视觉兜底通道：自绘/陌生软件探查空转后只能交 LLM/视觉 | 高 | 通道阶梯 P0 改造：软件族识别+常识快捷键库（app_families）、Alt 助记符链（MenuPath.mnemonics）、语义键鼠兜底链接入 degradation | L0 程序级通道（CLI/文件/协议/CDP）适配器为后续增强；视觉 grounding 待 OmniParser sidecar | 已实现（2026-08-05，P0-2/P0-4 + 阶段 C 最小版，单测 373 绿；L0 适配器未实现） |
| C13 | 执行环节 | 剪贴板为全局共享资源：写入会污染用户数据 | 中 | CLIPBOARD_WRITE 动作内置写前备份/操作后恢复；静态风险分级 MEDIUM；恢复可配置关闭（clipboard_restore） | 恢复失败仅告警不阻断主操作 | 已实现（executor 剪贴板通道+备份恢复，单测覆盖） |
| C14 | 探查环节 | 中文菜单助记符缺失：UIA AccessKey 常为空，助记符链无数据源 | 中 | _mnemonic_of 双路提取（AccessKey → 菜单名 & 标记）；缺失时 mnemonics=None，planner 自动跳过该路径 | Alt KeyTips OCR 探查（Ribbon 类软件）为 P1 增强，依赖 OCR 组件（未实现） | 部分实现（双路提取已完成；OCR 探查未实现） |

### 风险分布统计

| 风险等级 | 数量 | 占比 |
|---------|------|------|
| 高 | 13 | 30% |
| 中 | 26 | 59% |
| 低 | 5 | 11% |
| **合计** | **44** | 100% |

### 覆盖度审查结论（2026-08，C 系列；状态列已按代码与测试实际状态回填）

| 覆盖状态 | 阻塞点 | 说明 |
|---------|--------|------|
| 已实现/已验证（9 条） | C01/C02/C03/C04/C06/C10/C11/C12/C13 | 代码已实现且有单测或 bench 实测证据（C01 为实测验证；C12/C13 为 2026-08-05 通道化改造；C02 经宿主视觉标定通道（G13 经验沉淀层）解决，OmniParser 自动填充仍待 sidecar） |
| 部分实现（5 条） | C05/C07/C08/C09/C14 | 有核心机制，缺视觉依赖分支/行为细则/实测用例（C14 双路提取完成，OCR 探查未实现） |
| 未覆盖 | 无 | 原 4 条未覆盖项（C03/C04/C06/C09）均已至少部分实现 |

> 验证测试用例见 →[06_评测方案与实施计划 §12 阻塞点验证测试用例](./docs/06_评测方案与实施计划.md)。

---

## 10. 附录

### 附录 A: 竞品对比矩阵

| 能力维度 | UFO³ | Agent-S2 | Cua | UI-TARS | **DeskPilot v3.0** |
|----------|------|----------|-----|---------|---------------------|
| UIA 结构化操作 | ✅✅✅ | ✅✅ | ❌ | ❌ | ✅✅✅ |
| 非 UIA 兜底通道（语义键鼠/剪贴板，G12） | ✅（帮助文档 RAG 知识注入） | ❌ | ❌ | ❌ | ✅✅（应用族常识库+Alt 助记符链+剪贴板通道；L0 程序级通道为后续增强） |
| 视觉盲区补全 | ✅✅ | ✅✅✅ | ✅✅ | ✅✅✅ | ✅✅✅ (OmniParser 盲区补) |
| 并行感知融合 | ❌ | ❌ | ❌ | ❌ | ✅✅✅ (UIA+Vision并行) |
| 结构化软件画像（运行时探查） | ❌(需app.yaml) | ❌ | ❌ | ❌ | ✅✅✅ (InspectorAgent) |
| DPI 坐标锚定 | ❌ | ❌ | ❌ | ❌ | ✅✅✅ (CoordMapper) |
| 安全护栏 | ❌ | ❌ | ❌ | ❌ | ✅✅✅ (dry_run/confirm/audit) |
| Checkpoint 状态记录与重试 | ✅ | ✅ | ❌ | ❌ | ✅✅✅ (状态记录+有限撤销) |
| 多 Agent 协作 | ✅✅✅ | ✅✅ | ❌ | ❌ | ✅✅ (AgentTeams) |
| 离线/可本地化 | ❌ | ❌ | ❌ | ✅(需GPU) | ✅ 感知层全本地 / 决策层可选本地 LLM |

> 表述口径说明：纯视觉方案（UI-TARS 等）本身即可零配置操作陌生软件，DeskPilot 不宣称"唯一能操作陌生软件的方案"，其差异化在于**结构化、可复用、可审计的 SoftwareProfile**，详见 →[陌生软件操作_成熟方案调研](./docs/archive/陌生软件操作_成熟方案调研.md)。

### 附录 B: v2.1 → v3.0 核心变更摘要

| 变更项 | v2.1 | v3.0 | 变更原因 |
|--------|------|------|----------|
| 文档结构 | 单文档 1300+ 行 | 总纲 + 6 个子设计文档 | 模块化、可维护、可并行编写 |
| 产品形态 | 未明确 | MCP Server + AgentTeams Skill + CLI/SDK 三层 | 对齐赛道"技能工程"评审维度 |
| 评测方案 | 主文档内嵌 | 独立子文档，含 Bench Mini 20 任务详细定义 | 更完整的评测设计 |
| 阻塞点管理 | 分散在各节 | 统一 30 条阻塞点清单 | 确保每个风险有解决路径 |
| 开发排期 | 概要 3 阶段 | 每日任务分解 + 交付物 + 验收标准 | 可执行性更强 |

### 附录 C: GOAI Agent Infra 赛道对齐

| 评审维度 | 权重 | DeskPilot v3.0 对应设计 |
|----------|------|------------------------|
| 场景价值与行业可复制性 | 25% | Windows 全软件控制 + 零配置陌生软件适配 + 金融/办公/ERP 多行业适用 |
| 多智能体协作与自主闭环 | 25% | Manager-Operator-Inspector-Verifier 四 Agent 闭环 + 自主感知-决策-执行-验证 |
| 技能工程体系与生态可复用 | 25% | SoftwareProfile 社区共享 + AgentTeams Skill 封装 + MCP Server 互操作 |
| 工程实现与安全审计 | 20% | L0-L3 渐进感知 + CoordMapper DPI 适配 + dry_run/confirm/audit 安全护栏 |
| 开放性与开源贡献 | 5% | Apache 2.0 + 完整文档 + 社区 Profile 共享计划 |

### 附录 D: 参考文档索引

| 文档 | 说明 |
|------|------|
| [GOAI_技术方案设计_优化版.md](./GOAI_技术方案设计_优化版.md) | 本文档（总纲 v3.0） |
| [技术方案设计.md（v1.0）](./docs/archive/技术方案设计.md) | 早期完整方案，已被总纲+子文档取代（OperationRecorder 已合并至 [06 §6.4](./docs/06_评测方案与实施计划.md)） |
| [SoftwareProfile接入与推理机制深化设计.md](./docs/archive/SoftwareProfile接入与推理机制深化设计.md) | Profile 接入设计初版（已被 docs/02 完整继承） |
| [陌生软件操作_成熟方案调研.md](./docs/archive/陌生软件操作_成熟方案调研.md) | 竞品调研与差异化定位 |
| [技术路径深度补充调研.md](./docs/archive/技术路径深度补充调研.md) | 技术路径评估（UIA vs 视觉 vs 混合） |
| [task_orchestration_research.md](./docs/archive/task_orchestration_research.md) | 任务编排调研（HTN/LangGraph/AgentTeams） |
| [windows_uia_research.md](./docs/archive/windows_uia_research.md) | Windows UIA 技术调研 |
