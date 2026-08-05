# Task Orchestration & Planning Patterns for Desktop AI Agents

> Research for GOAI Competition - Windows Agent Framework with Multi-Agent Collaboration

---

## Table of Contents

1. [Task Planning Approaches](#1-task-planning-approaches)
2. [Multi-Agent Architectures](#2-multi-agent-architectures)
3. [State Management](#3-state-management)
4. [Error Recovery](#4-error-recovery)
5. [Cross-Application Workflows](#5-cross-application-workflows)
6. [LangGraph for Stateful Agent Workflows](#6-langgraph-for-stateful-agent-workflows)
7. [Safety and Permission Control](#7-safety-and-permission-control)

---

## 1. Task Planning Approaches

### 1.1 How Existing Desktop Agents Break Down Complex Tasks

Modern desktop agents use a **hierarchical decomposition** strategy:

**Agent-S / Agent-S3 Approach: Experience-Augmented Hierarchical Planning**
- Uses an **Agent-Computer Interface (ACI)** as the abstraction layer between the agent and the OS
- Tasks are decomposed into a hierarchy: Goal -> Sub-goals -> Atomic Actions
- The agent maintains an **inner monologue** (chain-of-thought) that tracks reasoning across steps
- Online knowledge accumulation: the agent learns from each interaction and stores reusable patterns
- Key innovation: **behavioral optimal N-times strategy** - the agent tries multiple approaches and selects the best one

**UFO^3 Approach: TaskConstellation DAG**
- Uses a **ConstellationAgent** that creates a mutable **TaskConstellation** - a dynamic distributed DAG (Directed Acyclic Graph)
- Tasks are nodes in the DAG; dependencies are edges
- The DAG is *mutable* - it can be edited at runtime as new information becomes available
- Supports parallel task execution when sub-tasks are independent

**General Pattern - Perception-Understanding-Decision-Execution Loop:**
```
1. PERCEIVE: Capture screen state (screenshot, UIA tree, accessibility info)
2. UNDERSTAND: Interpret current state relative to the goal
3. DECIDE: Select next action (or replan if state is unexpected)
4. EXECUTE: Perform the action via API, UI automation, or script
5. VERIFY: Check if the action succeeded; loop back to PERCEIVE
```

### 1.2 Hierarchical Task Network (HTN) Planning for GUI Operations

HTN planning is particularly well-suited for GUI automation:

```
HTN Structure for Desktop Agent:
  
  Task: "Create a budget report from email data"
  ├── Sub-task: "Open email client"
  │   ├── Action: Find email icon in taskbar
  │   ├── Action: Click to open
  │   └── Action: Wait for window to load (verify with UIA)
  ├── Sub-task: "Extract attachment data"
  │   ├── Action: Navigate to relevant email
  │   ├── Action: Download attachment
  │   └── Action: Parse spreadsheet data
  ├── Sub-task: "Open spreadsheet application"
  │   ├── Action: Launch Excel/Numbers
  │   └── Action: Create new workbook
  ├── Sub-task: "Input data and create charts"
  │   ├── Action: Paste data into cells
  │   ├── Action: Create pivot table
  │   └── Action: Generate chart
  └── Sub-task: "Save and share report"
      ├── Action: Save file to designated location
      └── Action: Attach to reply email
```

**HTN Method Decomposition for GUI:**
- **Primitive tasks**: Single GUI actions (click, type, scroll, drag)
- **Compound tasks**: Multi-step operations (open file, search and replace, format document)
- **Methods**: Different ways to accomplish a compound task (e.g., "open file" via menu vs. keyboard shortcut vs. file association)
- **Preconditions**: State requirements (window must be focused, dialog must be closed)
- **Effects**: State changes after execution (file is saved, text is inserted)

**Adaptive Global-Local Guidance (HiPlan Pattern):**
- **Global level**: Milestone action guide - provides overall direction and constraints
- **Local level**: Step-wise hints - provides immediate next-action guidance
- The global plan is re-evaluated periodically; local plans are re-evaluated every step

### 1.3 LLM-Based Planning vs Rule-Based Planning

| Aspect | LLM-Based Planning | Rule-Based Planning | Hybrid (Recommended) |
|--------|-------------------|--------------------|--------------------|
| Flexibility | High - handles novel situations | Low - only handles predefined cases | High for novel, predictable for known |
| Reliability | Variable - may hallucinate steps | High - deterministic execution | Deterministic for known, LLM for edge cases |
| Speed | Slow (LLM inference per step) | Fast (pattern matching) | Fast for known paths, LLM only when needed |
| Cost | High (token usage) | Low | Moderate |
| Error handling | Creative but unpredictable | Strict but brittle | Graceful degradation |

**Recommended Hybrid Architecture:**
```python
class HybridPlanner:
    def plan(self, task, context):
        # 1. Check if task matches a known template (rule-based)
        template = self.template_matcher.match(task, context)
        if template and template.confidence > 0.9:
            return template.instantiate(context)
        
        # 2. For novel tasks, use LLM planning
        plan = self.llm_planner.generate_plan(task, context)
        
        # 3. Validate the plan against safety rules
        validated = self.safety_validator.validate(plan)
        
        # 4. Cache the plan as a new template for future use
        self.template_cache.add(task.signature, plan)
        
        return validated
```

**When to use each approach:**
- **Rule-based**: File open/save dialogs, standard menu operations, keyboard shortcuts, known application workflows
- **LLM-based**: Novel UI layouts, error recovery, ambiguous user requests, cross-application workflows
- **Hybrid**: Most real-world scenarios - use rules for the happy path, LLM for exceptions

### 1.4 Handling Conditional Branching

**Pattern 1: Pre-Condition Checking**
```python
class ConditionalStep:
    def execute(self, state):
        # Check conditions BEFORE acting
        if self.detect_dialog("Save changes?"):
            return self.handle_save_dialog(state)
        elif self.detect_dialog("Overwrite?"):
            return self.handle_overwrite_dialog(state)
        else:
            return self.default_action(state)
```

**Pattern 2: Observe-Orient-Decide (OOD Loop)**
```python
class AdaptiveExecutor:
    def execute_step(self, step, state):
        # Execute the action
        result = self.perform(step.action)
        
        # Observe the outcome
        new_state = self.capture_state()
        
        # Orient: compare expected vs actual
        delta = self.compare_states(step.expected_state, new_state)
        
        # Decide: continue, branch, or replan
        if delta.is_expected():
            return ContinuePlan()
        elif delta.is_recoverable():
            return self.replanner.adapt(step, delta)
        else:
            return EscalateToHuman(delta)
```

**Pattern 3: Event-Driven Branching (UFO^3 AIP Pattern)**
- Uses persistent bidirectional sessions (WebSocket-based)
- Events from the OS (dialog appearances, notifications, focus changes) trigger re-evaluation
- The agent maintains an event queue and processes events between steps

### 1.5 Handling Async Operations

**Polling with Timeout:**
```python
class AsyncWait:
    async def wait_for_completion(self, condition, timeout=30, poll_interval=0.5):
        start = time.time()
        while time.time() - start < timeout:
            if condition():
                return Success()
            await asyncio.sleep(poll_interval)
        return Timeout()
```

**Event-Based Waiting (Preferred for Windows):**
```python
class UIAEventWaiter:
    async def wait_for_element(self, automation_id, timeout=10):
        # Use UIA event handlers instead of polling
        future = asyncio.Future()
        
        handler = UIAEventHandler(
            event_id=UIA_ElementAddedEventId,
            scope=TreeScope_Subtree,
            callback=lambda e: future.set_result(e) if e.automation_id == automation_id else None
        )
        
        self.root_element.add_event_handler(handler)
        
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            return None
```

**Common Async Patterns in Desktop Automation:**
- **File operations**: Watch for file existence/size stabilization (file save completes when size stops changing)
- **Network requests**: Monitor HTTP completion via UIA progress bars or status text changes
- **Application launch**: Wait for main window to appear (not splash screen)
- **Dialog dismissal**: Wait for dialog to disappear from UIA tree
- **Clipboard operations**: Wait for clipboard content change notification

---

## 2. Multi-Agent Architectures

### 2.1 Manager-Worker Pattern for Desktop Automation

The simplest multi-agent pattern:

```
                    ┌─────────────┐
                    │   Manager   │
                    │  (Planner)  │
                    └──────┬──────┘
                           │
              ┌────────────┼────────────┐
              │            │            │
        ┌─────┴─────┐ ┌───┴────┐ ┌────┴─────┐
        │  Worker A  │ │Worker B│ │ Worker C  │
        │  (Excel)   │ │(Email) │ │(Browser) │
        └────────────┘ └────────┘ └──────────┘
```

**Manager responsibilities:**
- Receive high-level task from user
- Decompose into sub-tasks
- Assign sub-tasks to workers based on their specialization
- Monitor progress and handle failures
- Aggregate results

**Worker responsibilities:**
- Execute assigned sub-task within their domain
- Report progress and results back to manager
- Handle domain-specific errors
- Request clarification when stuck

**Limitations:** Manager becomes a bottleneck; span of control is limited; no intermediate coordination.

### 2.2 Agent-S3 Multi-Agent Architecture

Agent-S3 uses a **unified modular architecture** with four key modules:

```
┌─────────────────────────────────────────────┐
│                 Agent-S3                     │
├─────────────────────────────────────────────┤
│                                              │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  │
│  │  Worker   │  │ Grounding│  │  Memory   │  │
│  │  Module   │  │  Module  │  │  Module   │  │
│  └──────────┘  └──────────┘  └──────────┘  │
│                                              │
│  ┌──────────────────────────────────────┐   │
│  │           Manage Module               │   │
│  │  (Planning, Coordination, Control)    │   │
│  └──────────────────────────────────────┘   │
│                                              │
├─────────────────────────────────────────────┤
│        Agent-Computer Interface (ACI)        │
├─────────────────────────────────────────────┤
│              Operating System                │
└─────────────────────────────────────────────┘
```

**Key architectural decisions:**
- **Worker Module**: Executes atomic GUI actions; handles perception (screenshot + UIA tree)
- **Grounding Module**: Translates high-level intentions into precise GUI coordinates/elements
- **Memory Module**: Maintains short-term (current task) and long-term (learned patterns) memory
- **Manage Module**: Orchestrates planning, re-planning, and coordination
- **ACI Layer**: Standardized interface to the OS - abstracts away differences between applications

**Exploration-Evaluation Pattern:**
1. **Explore**: Try an action and observe the result
2. **Evaluate**: Score the outcome against the goal
3. **Iterate**: If score improves, continue; if not, try alternative approach
4. **N-times strategy**: Repeat best-performing approach N times to confirm reliability

### 2.3 UFO^3 Planning-Execution Split

UFO^3 (Unidentified Flying Object cubed) introduces a **galaxy of agents** with sophisticated coordination:

```
┌───────────────────────────────────────────────────────────┐
│                    ConstellationAgent                       │
│         (Global Planner - creates TaskConstellation DAG)    │
└───────────────────────────┬───────────────────────────────┘
                            │
              ┌─────────────┼─────────────┐
              │             │             │
    ┌─────────┴──────┐ ┌───┴──────┐ ┌───┴──────────┐
    │  Orchestrator   │ │   AIP    │ │    AIP       │
    │ (Async Sched.)  │ │ Session  │ │   Session    │
    └────────┬────────┘ └───┬──────┘ └───┬──────────┘
             │              │            │
    ┌────────┴────────┐ ┌──┴──────┐ ┌───┴──────────┐
    │ WindowsAgent     │ │LinuxAgent│ │ MobileAgent  │
    │ (GUI + FSM)      │ │ (CLI)    │ │              │
    │                  │ │          │ │              │
    │ ┌──────────────┐│ │          │ │              │
    │ │ State Layer  ││ │          │ │              │
    │ │ Strategy     ││ │          │ │              │
    │ │ Command      ││ │          │ │              │
    │ └──────────────┘│ │          │ │              │
    └─────────────────┘ └──────────┘ └──────────────┘
```

**Key innovations:**

1. **TaskConstellation DAG**: Mutable task graph managed by ConstellationAgent
   - Nodes = tasks, Edges = dependencies
   - Can be edited at runtime (add/remove/modify tasks)
   - Supports parallel execution of independent tasks

2. **Device Agent FSM (Finite State Machine)**:
   - **State Layer**: Current device/application state
   - **Strategy Layer**: Decision logic for next action
   - **Command Layer**: Actual GUI operations

3. **Orchestrator with Safe Assignment Locking**:
   - Prevents race conditions when multiple agents edit the TaskConstellation simultaneously
   - Uses batch editing with locks to ensure consistency
   - Asynchronous scheduling for non-blocking execution

4. **AIP (Adaptive Interaction Protocol)**:
   - Persistent bidirectional WebSocket sessions
   - Handles connection drops and reconnection
   - Enables real-time coordination between agents

5. **Dynamic Error Recovery via Graph Editing**:
   - When a task fails, the ConstellationAgent modifies the DAG
   - Can add recovery tasks, skip blocked tasks, or reassign to different agents

### 2.4 GOAI Competition: AgentTeams Framework

The GOAI competition requires using the **AgentTeams** framework (Alibaba Cloud) with a specific **Manager - TeamLeader - Worker** architecture:

```
┌──────────────────────────────────────────────────────────────┐
│                      Entry Point Layer                         │
│  (DingTalk / Lark / Enterprise WeChat / HTTP API / Client)    │
└──────────────────────────────┬───────────────────────────────┘
                               │
┌──────────────────────────────┴───────────────────────────────┐
│                   Agent Identity Layer                         │
│  (Zero Trust | Identity Federation | Attribution | AI Gateway)│
└──────────────────────────────┬───────────────────────────────┘
                               │
┌──────────────────────────────┴───────────────────────────────┐
│                   Agent Team Organization                      │
│                                                               │
│  ┌─────────────────────────────────────────────────────┐     │
│  │              Manager Agent (Top)                     │     │
│  │   Global supervision, strategic task decomposition   │     │
│  └──────────────────────────┬──────────────────────────┘     │
│                              │                                 │
│        ┌─────────────────────┼─────────────────────┐          │
│        │                     │                     │          │
│  ┌─────┴──────┐       ┌─────┴──────┐       ┌─────┴──────┐   │
│  │Team Leader │       │Team Leader │       │Team Leader │   │
│  │  (R&D)     │       │(Customer   │       │(Data       │   │
│  │            │       │  Service)  │       │ Analysis)  │   │
│  └─────┬──────┘       └─────┬──────┘       └─────┬──────┘   │
│        │                     │                     │          │
│   ┌────┴────┐          ┌────┴────┐          ┌────┴────┐      │
│   │W1│ │W2│          │W3│ │W4│          │W5│ │W6│      │
│   └──┘ └──┘          └──┘ └──┘          └──┘ └──┘      │
│                                                               │
│  Workers can be heterogeneous (different LLM engines)         │
└──────────────────────────────┬───────────────────────────────┘
                               │
┌──────────────────────────────┴───────────────────────────────┐
│                Unified AI Asset Management                     │
│  (Models | Skills | MCP Servers | Worker Templates | BYOC)    │
└──────────────────────────────────────────────────────────────┘
```

**AgentTeams Key Design Principles:**

1. **Three-Tier Role Structure:**
   - **Manager Agent**: Global supervision, high-level task decomposition, strategic oversight
   - **Team Leader (TL)**: Dynamic role; schedules tasks within functional teams; bridges Manager and Workers
   - **Worker Agent**: Executes specific tasks; can be heterogeneous (mixed engines)

2. **Engine Agnosticism (Hot-Pluggable):**
   - Within one team, Worker A can run on QwenPaw, Worker B on OpenClaw, Worker C on Claude Code
   - Similar to Kubernetes CRI (Container Runtime Interface)
   - Prevents vendor lock-in

3. **Collaboration Model:**
   - **Hybrid Teams**: Supports mix of Human and Agent members
   - **Communication**: Team group chats for coordination; private 1-on-1 for specialized tasks
   - **Human-in-the-Loop**: Humans can intervene, correct, or approve actions in real-time

4. **Security & Governance:**
   - **Zero Trust**: Agents hold no credentials; all secrets managed by AI Gateway
   - **Identity Federation**: Integrates with enterprise IdPs
   - **Attribution**: Every action is signed with user/agent identity

5. **Sandbox Isolation:**
   - Each Agent session runs in independent sandbox (compute, network, storage isolation)
   - Session-level scaling, team-level load balancing
   - Deep sleep mechanism for cost control

**GOAI Competition Requirements:**
- Minimum 3 Agents with different functional roles
- Required capabilities: task decomposition, context passing, tool invocation, result verification, execution evidence deposition, security auditing
- Skills must be encapsulated as reusable components (not one-time scripts)
- Evaluation weights:
  - Scenario Value & Industry Replicability: 25%
  - Multi-Agent Collaboration & Autonomous Closed-Loop: 25%
  - Skill Engineering System & Ecosystem Reuse: 25%
  - Engineering Landing, Operation Verification & Security Audit: 20%
  - Openness & Open Source Contribution: 5%

**Mapping to Desktop Agent Framework:**
```
Manager Agent     -> Task Planner / Orchestrator
Team Leader (1)   -> Application Controller (e.g., Office suite)
Team Leader (2)   -> System Controller (e.g., file management, settings)
Worker (1..N)     -> Specialized GUI operators per application
Worker (N+1)      -> Verification / QA agent
Worker (N+2)      -> Recovery / fallback agent
```

---

## 3. State Management

### 3.1 Tracking Current State of Multi-Step Operations

**State Schema Design:**
```python
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
from enum import Enum

class StepStatus(Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    ROLLED_BACK = "rolled_back"

class StepState(BaseModel):
    step_id: str
    description: str
    status: StepStatus = StepStatus.PENDING
    action_taken: Optional[str] = None
    expected_result: Optional[Dict] = None
    actual_result: Optional[Dict] = None
    retry_count: int = 0
    max_retries: int = 3
    error: Optional[str] = None
    timestamp: Optional[float] = None

class TaskState(BaseModel):
    task_id: str
    goal: str
    current_step: int = 0
    steps: List[StepState] = []
    context: Dict[str, Any] = {}  # Shared data between steps
    active_window: Optional[str] = None
    clipboard_content: Optional[str] = None
    error_history: List[str] = []
    plan_version: int = 1  # Incremented on each replan
```

**State Capture Strategy:**
```python
class StateCapture:
    def capture(self) -> Dict:
        return {
            "screen": self.capture_screen(),        # Screenshot
            "uia_tree": self.capture_uia_tree(),     # UIA accessibility tree
            "active_window": self.get_active_window(),
            "window_list": self.enumerate_windows(),
            "clipboard": self.get_clipboard(),
            "running_processes": self.get_processes(),
            "timestamp": time.time()
        }
    
    def compute_state_hash(self, state: Dict) -> str:
        """Create a hash of the state for quick comparison"""
        # Hash key elements (not full screenshots for speed)
        key = json.dumps({
            "active_window": state["active_window"],
            "window_list": sorted(state["window_list"]),
            "uia_tree_hash": self.hash_uia_tree(state["uia_tree"]),
        }, sort_keys=True)
        return hashlib.sha256(key.encode()).hexdigest()
```

### 3.2 Checkpoint/Rollback Mechanisms

**Checkpoint Architecture (Inspired by LangGraph):**
```python
class CheckpointManager:
    def __init__(self, storage: CheckpointStorage):
        self.storage = storage
    
    def save_checkpoint(self, thread_id: str, state: TaskState, step_id: str):
        """Save a checkpoint - like a 'game save'"""
        checkpoint = Checkpoint(
            thread_id=thread_id,
            step_id=step_id,
            state=state.model_dump(),
            screenshot=self.capture_screen(),
            timestamp=time.time()
        )
        self.storage.put(checkpoint)
    
    def rollback(self, thread_id: str, target_step: Optional[int] = None):
        """Rollback to a specific checkpoint"""
        if target_step is None:
            checkpoint = self.storage.get_latest(thread_id)
        else:
            checkpoint = self.storage.get(thread_id, target_step)
        
        state = TaskState.model_validate(checkpoint.state)
        
        # Restore system state
        self.restore_window_state(checkpoint)
        self.restore_clipboard(checkpoint)
        
        return state
    
    def replay_from(self, thread_id: str, step_id: str):
        """Resume execution from a checkpoint"""
        checkpoint = self.storage.get(thread_id, step_id)
        state = TaskState.model_validate(checkpoint.state)
        return state
```

**GUI-Specific Rollback Strategies:**

| Operation | Rollback Method |
|-----------|----------------|
| File created | Delete the file |
| File modified | Restore from backup / undo (Ctrl+Z) |
| Text entered | Select all + Delete |
| Settings changed | Record old value, restore it |
| Application opened | Close application |
| Dialog dismissed | Cannot rollback (log and continue) |
| Clipboard changed | Restore previous clipboard content |

**Practical Rollback Implementation:**
```python
class RollbackAction(BaseModel):
    action_type: str  # "undo_keyboard", "delete_file", "restore_setting", etc.
    parameters: Dict[str, Any]
    
    def execute(self):
        if self.action_type == "undo_keyboard":
            pyautogui.hotkey('ctrl', 'z')
        elif self.action_type == "delete_file":
            os.remove(self.parameters["path"])
        elif self.action_type == "restore_setting":
            # Use the recorded old value
            set_registry_key(self.parameters["key"], self.parameters["old_value"])

class StepWithRollback:
    def __init__(self, step, rollback_actions: List[RollbackAction]):
        self.step = step
        self.rollback_actions = rollback_actions
    
    async def execute_and_record(self, state):
        # Pre-capture state
        before = state_capture.capture()
        
        # Execute the step
        result = await self.step.execute(state)
        
        # Post-capture state
        after = state_capture.capture()
        
        # Compute diff and generate rollback actions
        diff = state_diff.compute(before, after)
        rollback = rollback_generator.generate(diff)
        
        # Save checkpoint with rollback info
        checkpoint_manager.save_checkpoint(
            state.task_id, state, self.step.step_id,
            rollback_actions=rollback
        )
        
        return result
```

### 3.3 Detecting Operation Success/Failure

**Multi-Signal Detection:**
```python
class OperationVerifier:
    def verify(self, step: StepState, before: Dict, after: Dict) -> VerifyResult:
        signals = []
        
        # Signal 1: Screen change detection
        screen_changed = self.screen_diff(before["screen"], after["screen"])
        signals.append(("screen_changed", screen_changed > 0.01))
        
        # Signal 2: UIA tree change
        uia_changed = self.uia_diff(before["uia_tree"], after["uia_tree"])
        signals.append(("uia_changed", len(uia_changed) > 0))
        
        # Signal 3: Expected element presence
        if step.expected_result:
            element_found = self.check_element_presence(
                after["uia_tree"], step.expected_result
            )
            signals.append(("expected_element", element_found))
        
        # Signal 4: Error dialog detection
        error_dialog = self.detect_error_dialog(after["uia_tree"])
        signals.append(("no_error_dialog", error_dialog is None))
        
        # Signal 5: Application state check
        app_responsive = self.check_app_responsive(after)
        signals.append(("app_responsive", app_responsive))
        
        # Aggregate signals
        confidence = sum(1 for _, v in signals if v) / len(signals)
        
        return VerifyResult(
            success=confidence > 0.6,
            confidence=confidence,
            signals=dict(signals),
            details=uia_changed
        )
```

### 3.4 Screen State Comparison

**Before/After Comparison Techniques:**

```python
class ScreenStateComparator:
    def compare(self, before_screenshot, after_screenshot, 
                before_uia, after_uia) -> StateDelta:
        
        # 1. Pixel-level diff (fast, detects any visual change)
        pixel_diff = self.pixel_difference(before_screenshot, after_screenshot)
        
        # 2. Structural diff (UIA tree comparison)
        structural_diff = self.uia_tree_diff(before_uia, after_uia)
        
        # 3. Semantic diff (what actually changed in meaning)
        semantic_diff = self.semantic_analysis(structural_diff)
        
        return StateDelta(
            pixel_changed=pixel_diff > THRESHOLD,
            elements_added=structural_diff.added,
            elements_removed=structural_diff.removed,
            elements_modified=structural_diff.modified,
            semantic_changes=semantic_diff
        )
    
    def uia_tree_diff(self, before, after):
        """Compare two UIA trees to find structural changes"""
        # Build element maps by automation_id
        before_map = {e.automation_id: e for e in before.flatten()}
        after_map = {e.automation_id: e for e in after.flatten()}
        
        return UIADiff(
            added=[e for id, e in after_map.items() if id not in before_map],
            removed=[e for id, e in before_map.items() if id not in after_map],
            modified=[
                (before_map[id], after_map[id]) 
                for id in set(before_map) & set(after_map)
                if before_map[id] != after_map[id]
            ]
        )
```

---

## 4. Error Recovery

### 4.1 Common Failure Modes in GUI Automation

| Failure Mode | Frequency | Description | Detection Method |
|-------------|-----------|-------------|-----------------|
| **Unexpected Dialog** | High | Save prompts, error messages, confirmation dialogs | UIA tree scan for dialog windows |
| **Application Crash** | Medium | App stops responding or closes | Process monitoring + responsiveness check |
| **Timing Issues** | High | Element not yet loaded, animation in progress | Retry with exponential backoff |
| **Focus Loss** | High | Another window steals focus | Active window check before each action |
| **UI Layout Change** | Medium | Different resolution, theme, or app version | Element not found at expected location |
| **Modal Blocker** | Medium | Modal dialog prevents interaction with main window | Check for modal state before acting |
| **Clipboard Conflict** | Medium | Another process modifies clipboard | Clipboard content verification after set |
| **Permission Denied** | Low | UAC prompt, file access denied | Error message detection |
| **Network Timeout** | Medium | Slow network causes operation timeout | Timeout detection + status check |
| **Cascading Failure** | Low | One failure triggers subsequent failures | State validation between steps |

### 4.2 Retry Strategies

**Exponential Backoff with Jitter:**
```python
class RetryStrategy:
    async def execute_with_retry(self, action, max_retries=3, 
                                  base_delay=1.0, max_delay=30.0):
        for attempt in range(max_retries + 1):
            try:
                result = await action()
                if self.verify_success(result):
                    return result
            except RecoverableError as e:
                if attempt == max_retries:
                    raise
                
                # Exponential backoff with jitter
                delay = min(base_delay * (2 ** attempt), max_delay)
                jitter = random.uniform(0, delay * 0.1)
                await asyncio.sleep(delay + jitter)
                
                # Pre-retry recovery action
                await self.pre_retry_recovery(e, attempt)
```

**Progressive Retry Strategy:**
```python
class ProgressiveRetry:
    """Try increasingly aggressive recovery strategies"""
    
    strategies = [
        "retry_same_action",           # Just try again
        "wait_and_retry",              # Wait longer, then retry
        "refind_element_and_retry",    # Re-locate the target element
        "restore_focus_and_retry",     # Bring window to front, then retry
        "dismiss_dialog_and_retry",    # Close any blocking dialogs
        "restart_application",         # Close and reopen the app
        "try_alternative_method",      # Use a different approach entirely
    ]
    
    async def execute(self, action, context):
        for i, strategy_name in enumerate(self.strategies):
            try:
                strategy = self.get_strategy(strategy_name)
                result = await strategy.execute(action, context)
                if self.verify_success(result):
                    return result
            except Exception as e:
                context.error_history.append(
                    f"Strategy '{strategy_name}' failed: {e}"
                )
        
        raise AllStrategiesFailed(context.error_history)
```

### 4.3 Fallback Approaches

**API-First, Visual-Fallback Pattern:**
```python
class FallbackExecutor:
    """
    Priority order:
    1. Direct API (COM, CLI, REST) - most reliable
    2. UIA automation (accessibility) - reliable but slower
    3. Visual automation (image recognition) - least reliable
    4. Human escalation - last resort
    """
    
    async def execute(self, task):
        # Level 1: Try API/COM automation
        try:
            return await self.api_executor.execute(task)
        except APIUnavailable:
            pass
        
        # Level 2: Try UIA automation
        try:
            return await self.uia_executor.execute(task)
        except ElementNotFound:
            pass
        
        # Level 3: Try visual automation (screenshot + OCR/CLIP)
        try:
            return await self.visual_executor.execute(task)
        except VisualMatchNotFound:
            pass
        
        # Level 4: Escalate to human
        return await self.human_escalation.request(task)
```

**Application-Specific Fallbacks:**
```python
class ExcelOperations:
    async def set_cell_value(self, cell, value):
        # Method 1: COM API (most reliable)
        try:
            excel = win32com.client.GetActiveObject("Excel.Application")
            excel.Range(cell).Value = value
            return
        except Exception:
            pass
        
        # Method 2: UIA automation
        try:
            self.navigate_to_cell(cell)
            self.type_text(value)
            self.press_key("Enter")
            return
        except Exception:
            pass
        
        # Method 3: Keyboard shortcut
        try:
            self.send_keys(f"Ctrl+G")  # Go To dialog
            self.type_text(cell)
            self.press_key("Enter")
            self.type_text(value)
            self.press_key("Enter")
        except Exception:
            raise OperationFailed("All methods failed for Excel cell edit")
```

### 4.4 Human-in-the-Loop Escalation

```python
class HumanEscalation:
    def __init__(self, notification_channels):
        self.channels = notification_channels  # DingTalk, email, etc.
    
    async def escalate(self, task, error_context, timeout=300):
        """Request human intervention"""
        
        # Package the context for the human
        package = EscalationPackage(
            task_description=task.description,
            current_state=self.capture_state(),
            error_details=error_context,
            screenshot=self.capture_screen(),
            suggested_actions=self.generate_suggestions(),
            task_state_snapshot=task.state  # For resumption
        )
        
        # Notify via configured channels
        ticket_id = await self.channels.notify(package)
        
        # Wait for human response (with timeout)
        response = await self.wait_for_human_response(ticket_id, timeout)
        
        if response.action == "provide_guidance":
            # Human gave instructions, agent continues
            return self.apply_guidance(response.guidance)
        elif response.action == "manual_override":
            # Human took over, agent observes and learns
            return self.observe_human_action()
        elif response.action == "skip_step":
            # Human says to skip this step
            return SkipStep()
        elif response.action == "abort":
            # Human says to abort the entire task
            raise TaskAborted("Human operator aborted the task")
```

---

## 5. Cross-Application Workflows

### 5.1 Orchestrating Tasks That Span Multiple Applications

**Application Context Manager:**
```python
class ApplicationContextManager:
    def __init__(self):
        self.active_context: Optional[AppContext] = None
        self.context_stack: List[AppContext] = []
    
    def switch_to(self, app_name: str) -> AppContext:
        """Switch focus to a different application"""
        # Save current context
        if self.active_context:
            self.active_context.snapshot = self.capture_current_state()
            self.context_stack.append(self.active_context)
        
        # Find and focus target application
        window = self.find_window(app_name)
        if window:
            self.bring_to_front(window)
            self.wait_for_ready(window)
        
        # Create new context
        self.active_context = AppContext(
            app_name=app_name,
            window=window,
            state=self.capture_current_state()
        )
        
        return self.active_context
    
    def restore_previous(self):
        """Switch back to the previous application"""
        if self.context_stack:
            prev = self.context_stack.pop()
            self.bring_to_front(prev.window)
            self.active_context = prev
```

**Cross-App Workflow Pattern:**
```python
class CrossAppWorkflow:
    """
    Example: "Get data from email, process in Excel, send results via Teams"
    """
    
    async def execute(self):
        # Phase 1: Extract from Email
        self.app_manager.switch_to("Outlook")
        email_data = await self.extract_email_attachment()
        
        # Phase 2: Process in Excel
        self.app_manager.switch_to("Excel")
        processed_data = await self.process_spreadsheet(email_data)
        
        # Phase 3: Share via Teams
        self.app_manager.switch_to("Teams")
        await self.send_results(processed_data)
        
        # Phase 4: Return to original app
        self.app_manager.restore_to_initial()
```

### 5.2 Data Passing Between Applications

**Shared Context Store (Recommended):**
```python
class SharedContext:
    """Central data store for cross-application data passing"""
    
    def __init__(self):
        self.data: Dict[str, Any] = {}
        self.artifacts: Dict[str, str] = {}  # file paths
    
    def put(self, key: str, value: Any):
        self.data[key] = value
    
    def get(self, key: str) -> Any:
        return self.data.get(key)
    
    def put_file(self, key: str, path: str):
        self.artifacts[key] = path
    
    def get_file(self, key: str) -> str:
        return self.artifacts.get(key)

# Usage in workflow:
context = SharedContext()
context.put("customer_name", "Acme Corp")
context.put("order_total", 15000.00)
context.put_file("report", "C:\\temp\\report.xlsx")
```

**Data Transfer Methods (Priority Order):**
1. **In-memory shared context** - fastest, no side effects
2. **Temporary files** - reliable, works across apps that don't share memory
3. **Clipboard** - quick for text/data, but fragile (other apps can overwrite)
4. **COM/OLE automation** - direct app-to-app data transfer
5. **Drag and drop simulation** - last resort, least reliable

### 5.3 Window/Focus Management

```python
class WindowManager:
    def __init__(self):
        self.original_foreground = None
        self.managed_windows: Dict[str, HWND] = {}
    
    def save_desktop_state(self):
        """Save the current window arrangement for restoration later"""
        self.original_foreground = self.get_foreground_window()
        self.window_positions = self.enumerate_all_windows()
    
    def restore_desktop_state(self):
        """Restore the original window arrangement"""
        if self.original_foreground:
            self.set_foreground_window(self.original_foreground)
    
    def ensure_focus(self, app_name: str) -> bool:
        """Ensure the target application has focus"""
        # Check if already focused
        current = self.get_foreground_window()
        if self.is_app_window(current, app_name):
            return True
        
        # Try to bring to front
        target = self.find_window(app_name)
        if not target:
            return False
        
        # Multiple strategies to get focus
        self.set_foreground_window(target)
        
        # Verify focus was obtained
        time.sleep(0.1)  # Brief wait for focus change
        if self.get_foreground_window() == target:
            return True
        
        # Fallback: Alt key trick (Windows requires this for SetForegroundWindow)
        pyautogui.press('alt')
        self.set_foreground_window(target)
        
        return self.get_foreground_window() == target
```

### 5.4 Clipboard Management

```python
class ClipboardManager:
    def __init__(self):
        self.backup: Optional[str] = None
        self.lock = asyncio.Lock()
    
    async def use_clipboard(self, content: str, action: Callable):
        """
        Safely use the clipboard: backup -> set -> act -> verify -> restore
        """
        async with self.lock:
            # Backup current clipboard
            self.backup = self.get_clipboard()
            
            try:
                # Set new content
                self.set_clipboard(content)
                
                # Verify it was set correctly
                if self.get_clipboard() != content:
                    raise ClipboardError("Failed to set clipboard")
                
                # Perform the action (paste, etc.)
                result = await action()
                
                # Brief wait for paste to complete
                await asyncio.sleep(0.1)
                
                return result
            finally:
                # Always restore original clipboard
                if self.backup is not None:
                    self.set_clipboard(self.backup)
    
    def set_clipboard(self, content: str):
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(content)
        finally:
            win32clipboard.CloseClipboard()
    
    def get_clipboard(self) -> str:
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            return win32clipboard.GetClipboardData()
        except TypeError:
            return ""
        finally:
            win32clipboard.CloseClipboard()
```

---

## 6. LangGraph for Stateful Agent Workflows

### 6.1 Core Concepts for GUI Automation

LangGraph provides a **StateGraph** abstraction that maps naturally to desktop agent workflows:

```python
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver
from typing import TypedDict, Annotated
import operator

# Define the state schema
class DesktopAgentState(TypedDict):
    task: str                           # The overall task description
    current_step: int                   # Current step index
    steps: list                         # Planned steps
    screen_state: dict                  # Current screen capture
    uia_tree: dict                      # Current UIA tree
    active_window: str                  # Currently focused window
    context: dict                       # Shared data between steps
    error_count: int                    # Consecutive errors
    last_action: str                    # Last action taken
    last_result: str                    # Result of last action
    messages: Annotated[list, operator.add]  # Conversation history

# Build the state graph
def build_desktop_agent_graph():
    graph = StateGraph(DesktopAgentState)
    
    # Add nodes (processing steps)
    graph.add_node("perceive", perceive_screen)
    graph.add_node("plan", generate_plan)
    graph.add_node("execute", execute_action)
    graph.add_node("verify", verify_result)
    graph.add_node("handle_error", handle_error)
    graph.add_node("complete", mark_complete)
    
    # Add edges (flow control)
    graph.add_edge(START, "perceive")
    graph.add_edge("perceive", "plan")
    
    # Conditional edge: after planning, either execute or complete
    graph.add_conditional_edges(
        "plan",
        should_continue,  # routing function
        {
            "execute": "execute",
            "complete": "complete",
            "error": "handle_error"
        }
    )
    
    graph.add_edge("execute", "verify")
    
    # Conditional edge: after verification, continue or handle error
    graph.add_conditional_edges(
        "verify",
        check_verification,
        {
            "success": "perceive",     # Loop back for next step
            "failure": "handle_error",
            "complete": "complete"
        }
    )
    
    graph.add_conditional_edges(
        "handle_error",
        check_recovery_possible,
        {
            "retry": "perceive",       # Try again
            "replan": "plan",          # Generate new plan
            "escalate": END            # Give up
        }
    )
    
    graph.add_edge("complete", END)
    
    return graph
```

### 6.2 State Graph Design for GUI Automation

**Detailed Node Implementations:**

```python
async def perceive_screen(state: DesktopAgentState) -> dict:
    """Capture and analyze the current screen state"""
    screenshot = capture_screenshot()
    uia_tree = capture_uia_tree()
    active_window = get_active_window_title()
    
    return {
        "screen_state": {
            "screenshot": screenshot,
            "dimensions": get_screen_dimensions()
        },
        "uia_tree": uia_tree,
        "active_window": active_window,
        "messages": [{"role": "system", "content": f"Screen captured: {active_window}"}]
    }

async def generate_plan(state: DesktopAgentState) -> dict:
    """Generate or update the execution plan"""
    prompt = f"""
    Task: {state['task']}
    Current step: {state['current_step']}
    Active window: {state['active_window']}
    Screen state: {describe_screen(state['screen_state'])}
    UIA tree summary: {summarize_uia(state['uia_tree'])}
    Previous actions: {state.get('messages', [])[-5:]}
    
    What is the next action to take? Respond with:
    1. The specific action (click, type, etc.)
    2. The target element
    3. Expected result
    Or "COMPLETE" if the task is done.
    """
    
    response = await llm.ainvoke(prompt)
    
    if "COMPLETE" in response:
        return {"steps": [], "messages": [{"role": "assistant", "content": response}]}
    
    action = parse_action(response)
    return {
        "steps": state.get("steps", []) + [action],
        "last_action": action,
        "messages": [{"role": "assistant", "content": response}]
    }

async def execute_action(state: DesktopAgentState) -> dict:
    """Execute the planned action"""
    action = state["steps"][-1] if state.get("steps") else None
    if not action:
        return {"last_result": "no_action"}
    
    try:
        result = await action_executor.execute(action)
        return {
            "last_result": result,
            "error_count": 0,
            "messages": [{"role": "system", "content": f"Executed: {action} -> {result}"}]
        }
    except Exception as e:
        return {
            "last_result": f"error: {e}",
            "error_count": state.get("error_count", 0) + 1,
            "messages": [{"role": "system", "content": f"Error: {e}"}]
        }

# Routing functions for conditional edges
def should_continue(state: DesktopAgentState) -> str:
    if not state.get("steps"):
        return "complete"
    if state.get("error_count", 0) > 5:
        return "error"
    return "execute"

def check_verification(state: DesktopAgentState) -> str:
    if state.get("error_count", 0) > 3:
        return "failure"
    if state.get("last_result") == "task_complete":
        return "complete"
    return "success"

def check_recovery_possible(state: DesktopAgentState) -> str:
    if state.get("error_count", 0) > 10:
        return "escalate"
    if state.get("error_count", 0) > 5:
        return "replan"
    return "retry"
```

### 6.3 Conditional Edges for Branching Logic

```python
# Complex branching example for dialog handling
def route_after_action(state: DesktopAgentState) -> str:
    """Determine what to do after executing an action"""
    
    uia = state.get("uia_tree", {})
    
    # Check for unexpected dialogs
    if has_dialog(uia, "Save Changes"):
        return "handle_save_dialog"
    elif has_dialog(uia, "Error"):
        return "handle_error_dialog"
    elif has_dialog(uia, "UAC"):
        return "handle_uac_prompt"
    elif has_dialog(uia, "Update Available"):
        return "dismiss_update_dialog"
    
    # Check for expected outcomes
    if state.get("last_action", {}).get("expected_element"):
        if element_exists(uia, state["last_action"]["expected_element"]):
            return "advance_step"
        else:
            return "retry_action"
    
    # Default: advance to next step
    return "advance_step"

# Build graph with complex branching
graph = StateGraph(DesktopAgentState)

graph.add_node("execute", execute_action)
graph.add_node("handle_save_dialog", handle_save_dialog)
graph.add_node("handle_error_dialog", handle_error_dialog)
graph.add_node("handle_uac_prompt", handle_uac_prompt)
graph.add_node("dismiss_update_dialog", dismiss_update_dialog)
graph.add_node("advance_step", advance_step)
graph.add_node("retry_action", retry_action)

graph.add_conditional_edges(
    "execute",
    route_after_action,
    {
        "handle_save_dialog": "handle_save_dialog",
        "handle_error_dialog": "handle_error_dialog",
        "handle_uac_prompt": "handle_uac_prompt",
        "dismiss_update_dialog": "dismiss_update_dialog",
        "advance_step": "advance_step",
        "retry_action": "retry_action"
    }
)
```

### 6.4 Persistence and Checkpointing in LangGraph

```python
from langgraph.checkpoint.memory import MemorySaver
# For production, use:
# from langgraph.checkpoint.postgres import PostgresSaver
# from langgraph.checkpoint.sqlite import SqliteSaver

# Create the graph with persistence
def build_persistent_agent():
    graph = build_desktop_agent_graph()
    
    # Add checkpointer for persistence
    checkpointer = MemorySaver()  # or PostgresSaver(conn_string)
    
    compiled = graph.compile(
        checkpointer=checkpointer,
        interrupt_before=["execute"],  # Pause before execution for approval
    )
    
    return compiled

# Usage with persistence:
agent = build_persistent_agent()

# Start a new task (creates a new thread)
config = {"configurable": {"thread_id": "task-001"}}
result = agent.invoke(
    {"task": "Create a budget report from the Q4 sales data"},
    config=config
)

# Resume from checkpoint (e.g., after crash or restart)
result = agent.invoke(None, config=config)  # Pass None to resume

# Inspect checkpoint history
checkpointer.get_tuple(config)

# Rollback to a specific checkpoint
checkpoint = checkpointer.get_tuple(config)
# Modify state and re-invoke
modified_state = checkpoint.checkpoint["channel_values"]
modified_state["current_step"] = 2  # Go back to step 2
agent.invoke(modified_state, config=config)
```

**Human-in-the-Loop with LangGraph Interrupt:**
```python
from langgraph.types import interrupt, Command

async def execute_with_approval(state: DesktopAgentState):
    """Execute action but pause for human approval"""
    action = state["steps"][-1]
    
    # This pauses execution and sends state to the user
    approval = interrupt({
        "action": action,
        "risk_level": assess_risk(action),
        "screenshot": state["screen_state"]["screenshot"],
        "message": f"About to execute: {action['description']}. Approve?"
    })
    
    if approval.get("approved"):
        result = await action_executor.execute(action)
        return {"last_result": result}
    else:
        return {"last_result": "skipped", "messages": [{"role": "human", "content": "Skipped"}]}

# Resuming after interrupt:
result = agent.invoke(
    Command(resume={"approved": True}),
    config=config
)
```

---

## 7. Safety and Permission Control

### 7.1 Operation Approval Workflows

**Risk-Based Approval System:**
```python
class RiskLevel(Enum):
    LOW = "low"          # Read-only operations, no approval needed
    MEDIUM = "medium"    # Modifications within current app, auto-approve with logging
    HIGH = "high"        # Cross-app modifications, require approval
    CRITICAL = "critical" # Destructive operations, require explicit human approval

class OperationRiskClassifier:
    def classify(self, action: Action) -> RiskLevel:
        # Critical: delete, format, send, publish, financial transactions
        if action.type in ["delete_file", "send_email", "execute_command", 
                           "modify_registry", "format_disk"]:
            return RiskLevel.CRITICAL
        
        # High: cross-application, external communication
        if action.crosses_application_boundary:
            return RiskLevel.HIGH
        if action.type in ["write_file", "modify_settings", "install_software"]:
            return RiskLevel.HIGH
        
        # Medium: modifications within current app
        if action.type in ["type_text", "modify_document", "save_file"]:
            return RiskLevel.MEDIUM
        
        # Low: read-only, navigation
        if action.type in ["click", "scroll", "navigate", "read", "screenshot"]:
            return RiskLevel.LOW
        
        return RiskLevel.MEDIUM  # Default to medium for unknown

class ApprovalWorkflow:
    async def approve(self, action: Action, context: dict) -> bool:
        risk = self.classifier.classify(action)
        
        if risk == RiskLevel.LOW:
            return True  # Auto-approve
        
        if risk == RiskLevel.MEDIUM:
            self.audit_log.log(action, "auto-approved", risk)
            return True  # Auto-approve with logging
        
        if risk == RiskLevel.HIGH:
            # Notify user, wait for approval (with timeout)
            return await self.request_approval(action, context, timeout=60)
        
        if risk == RiskLevel.CRITICAL:
            # Require explicit confirmation with details
            return await self.request_explicit_approval(action, context)
```

### 7.2 Sandboxing Dangerous Operations

**Operation Sandboxing Architecture:**
```python
class OperationSandbox:
    def __init__(self):
        self.allowed_paths: List[str] = []       # File system whitelist
        self.allowed_urls: List[str] = []         # Network whitelist
        self.blocked_actions: Set[str] = set()    # Hard-blocked actions
        self.rate_limits: Dict[str, int] = {}     # Actions per minute
    
    async def execute_sandboxed(self, action: Action) -> Result:
        # Pre-execution checks
        if action.type in self.blocked_actions:
            raise BlockedActionError(f"Action {action.type} is blocked")
        
        # File system sandbox
        if action.target_path:
            if not any(action.target_path.startswith(p) for p in self.allowed_paths):
                raise SandboxViolationError(f"Path {action.target_path} not allowed")
        
        # Network sandbox
        if action.target_url:
            if not any(action.target_url.startswith(u) for u in self.allowed_urls):
                raise SandboxViolationError(f"URL {action.target_url} not allowed")
        
        # Rate limiting
        if self.is_rate_limited(action):
            raise RateLimitError(f"Rate limit exceeded for {action.type}")
        
        # Execute with timeout
        try:
            return await asyncio.wait_for(
                action.execute(),
                timeout=action.timeout or 30
            )
        except asyncio.TimeoutError:
            raise TimeoutError(f"Action {action.type} timed out")
```

**Windows-Specific Sandboxing:**
```python
class WindowsSandbox:
    """
    Recommended sandbox boundaries for Windows desktop agents:
    """
    
    # File system restrictions
    ALLOWED_DIRECTORIES = [
        "%TEMP%\\agent_workspace",     # Temporary workspace
        "%USERPROFILE%\\Documents",    # User documents (read/write)
        "%USERPROFILE%\\Downloads",    # Downloads (read/write)
    ]
    
    BLOCKED_DIRECTORIES = [
        "%WINDIR%",                     # Windows system directory
        "%PROGRAMFILES%",              # Program files
        "%APPDATA%\\Microsoft\\Windows\\Start Menu",  # Start menu
        "HKLM\\",                       # System registry hive
    ]
    
    # Network restrictions
    ALLOWED_DOMAINS = [
        "*.office.com",
        "*.office365.com",
        # Add task-specific domains
    ]
    
    # Process restrictions
    BLOCKED_PROCESSES = [
        "cmd.exe",       # Unless explicitly allowed
        "powershell.exe",
        "reg.exe",
        "taskkill.exe",
    ]
    
    # Registry restrictions
    ALLOWED_REGISTRY_PATHS = [
        "HKCU\\Software\\AgentFramework",  # Agent's own settings
    ]
```

### 7.3 Audit Logging

```python
class AuditLogger:
    def __init__(self, storage: AuditStorage):
        self.storage = storage
    
    async def log_action(self, action: Action, result: Result, 
                         context: dict, agent_id: str):
        entry = AuditEntry(
            timestamp=datetime.utcnow(),
            agent_id=agent_id,
            task_id=context.get("task_id"),
            action_type=action.type,
            action_details=action.to_dict(),
            target=action.target,
            result=result.status,
            result_details=result.to_dict(),
            risk_level=self.classifier.classify(action).value,
            approved_by=context.get("approved_by", "auto"),
            screenshot_before=context.get("screenshot_before"),
            screenshot_after=context.get("screenshot_after"),
            duration_ms=result.duration_ms,
            error=context.get("error"),
        )
        
        await self.storage.append(entry)
        
        # Real-time alerting for critical actions
        if entry.risk_level == "critical":
            await self.alert_team(entry)

class AuditEntry(BaseModel):
    timestamp: datetime
    agent_id: str
    task_id: Optional[str]
    action_type: str
    action_details: dict
    target: str
    result: str
    result_details: dict
    risk_level: str
    approved_by: str
    screenshot_before: Optional[str]  # Base64 or file path
    screenshot_after: Optional[str]
    duration_ms: int
    error: Optional[str]
```

### 7.4 Rate Limiting

```python
class RateLimiter:
    def __init__(self):
        self.counters: Dict[str, List[float]] = {}
        self.limits = {
            "click": 60,          # per minute
            "type_text": 30,      # per minute
            "file_write": 10,     # per minute
            "file_delete": 3,     # per minute
            "send_email": 5,      # per minute
            "api_call": 100,      # per minute
            "process_launch": 5,  # per minute
        }
    
    def check_rate_limit(self, action_type: str) -> bool:
        now = time.time()
        window_start = now - 60  # 1-minute window
        
        if action_type not in self.counters:
            self.counters[action_type] = []
        
        # Clean old entries
        self.counters[action_type] = [
            t for t in self.counters[action_type] if t > window_start
        ]
        
        limit = self.limits.get(action_type, 30)  # Default 30/min
        
        if len(self.counters[action_type]) >= limit:
            return False
        
        self.counters[action_type].append(now)
        return True
    
    async def wait_if_limited(self, action_type: str):
        while not self.check_rate_limit(action_type):
            await asyncio.sleep(1.0)
```

---

## Recommended Architecture for GOAI Competition

### Synthesis: Desktop Agent with AgentTeams

```
┌──────────────────────────────────────────────────────────────────┐
│                        User / IM Channel                          │
└──────────────────────────────┬───────────────────────────────────┘
                               │
┌──────────────────────────────┴───────────────────────────────────┐
│                     Manager Agent (Planner)                       │
│  - Receives task from user                                        │
│  - Creates TaskConstellation DAG (UFO^3 pattern)                  │
│  - Monitors progress, handles replanning                          │
│  - LangGraph StateGraph for state management                      │
└──────────────────────────────┬───────────────────────────────────┘
                               │
          ┌────────────────────┼────────────────────┐
          │                    │                     │
┌─────────┴─────────┐ ┌──────┴──────┐ ┌───────────┴──────────┐
│  Team Leader:      │ │Team Leader: │ │  Team Leader:         │
│  Office Suite      │ │System Ops   │ │  Communication        │
│                    │ │             │ │                       │
│  Workers:          │ │ Workers:    │ │  Workers:             │
│  - Word Worker     │ │- File Mgmt  │ │  - Email Worker       │
│  - Excel Worker    │ │- Settings   │ │  - Teams Worker       │
│  - PPT Worker      │ │- Registry   │ │  - Browser Worker     │
│                    │ │- Processes  │ │                       │
└─────────┬──────────┘ └──────┬──────┘ └───────────┬──────────┘
          │                    │                     │
┌─────────┴────────────────────┴─────────────────────┴──────────┐
│                     Shared Infrastructure                       │
│  - SharedContext (data passing)                                 │
│  - CheckpointManager (state persistence)                        │
│  - AuditLogger (compliance)                                     │
│  - WindowManager (focus management)                             │
│  - ClipboardManager (safe clipboard use)                        │
│  - OperationSandbox (safety)                                    │
│  - ApprovalWorkflow (human-in-the-loop)                         │
├────────────────────────────────────────────────────────────────┤
│                     ACI Layer                                   │
│  - UIA Automation (primary)                                     │
│  - COM/API Automation (preferred when available)                │
│  - Visual Recognition (fallback)                                │
├────────────────────────────────────────────────────────────────┤
│                     Windows OS                                  │
└────────────────────────────────────────────────────────────────┘
```

### Key Technology Recommendations

| Component | Recommended Technology | Rationale |
|-----------|----------------------|-----------|
| State Management | LangGraph StateGraph | Built-in checkpointing, conditional edges, persistence |
| Multi-Agent Framework | AgentTeams (required) | GOAI competition requirement |
| GUI Automation | Windows UIA (pywinauto) | Most reliable for Windows, accessibility-based |
| Screen Perception | Screenshot + VLM (GPT-4V/Qwen-VL) | Handles novel UI layouts |
| Task Planning | Hybrid (template + LLM) | Fast for known patterns, flexible for novel tasks |
| Error Recovery | Progressive retry + fallback chain | Graceful degradation |
| Data Passing | SharedContext + temp files | Reliable cross-app data transfer |
| Audit/Compliance | Structured audit log + AgentLoop | GOAI competition requirement |
| Safety | Risk classifier + sandbox + approval | Defense in depth |

### Implementation Priority

1. **Phase 1 (Foundation):**
   - Basic LangGraph state graph with perceive-plan-execute-verify loop
   - UIA automation layer (pywinauto)
   - Simple checkpoint/recovery
   - Single-agent operation

2. **Phase 2 (Multi-Agent):**
   - AgentTeams integration with Manager-TL-Worker structure
   - SharedContext for cross-app data passing
   - WindowManager and ClipboardManager
   - Application-specific workers

3. **Phase 3 (Intelligence):**
   - Hybrid planner (template + LLM)
   - VLM-based screen perception
   - Adaptive error recovery
   - Human-in-the-loop approval workflow

4. **Phase 4 (Production):**
   - Full audit logging and AgentLoop integration
   - Risk-based operation approval
   - Sandboxing and rate limiting
   - Skill encapsulation and reuse

---

## Sources

- [UFO 3 - Weaving the Digital Agent Galaxy (arXiv)](https://arxiv.org/html/2511.11332v1)
- [2026 GOAI Competition - Agent Infra Track](https://developer.aliyun.com/article/1750732)
- [AgentTeams Architecture (Aliyun Developer)](https://developer.aliyun.com/article/1748655)
- [AgentTeams + AgentLoop Deep Analysis](https://www.cnblogs.com/itech/p/21558230)
- [Agent-S3 Framework Analysis](https://blog.csdn.net/weixin_43796399/article/details/161820790)
- [Agent S: Open Agentic Framework](https://blog.csdn.net/qq_41185868/article/details/142892292)
- [LangGraph State: Checkpoints, Threads, Recovery](https://eastondev.com/blog/en/posts/ai/20260424-langgraph-agent-architecture/)
- [LangGraph Checkpoint and Rollback](https://blog.csdn.net/2301_76268839/article/details/162016325)
- [Hierarchical Planning for LLM Agents (arXiv)](https://arxiv.org/html/2508.19076v1)
- [NVIDIA Security Guide for Agent Workflows](https://developer.nvidia.cn/blog/practical-security-guidance-for-sandboxing-agentic-workflows-and-managing-execution-risk/)
- [Five Architecture Patterns for Stateful Agents](https://baijiahao.baidu.com/s?id=1863813538653319913)
- [Desktop AI Agent Complete Guide](https://blog.csdn.net/weixin_46388941/article/details/158348785)
- [UFO^3 Galaxy Core Technologies](https://blog.csdn.net/gitblog_00851/article/details/151698490)
- [Agent-S vs S2 vs S3 Comparison](https://www.verdent.ai/guides/agent-s-vs-agent-s2-vs-agent-s3)
- [LangGraph add_conditional_edges Details](https://blog.csdn.net/tongbowen_123/article/details/162588611)
