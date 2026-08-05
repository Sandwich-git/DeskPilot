# DeskPilot Qoder 辅助并行开发执行计划

> **模块定位**：最小黄金链路代码实现阶段的多 SubAgent 并行开发执行计划，定义 SubAgent 拆分、协调机制、Qoder 能力使用方案与集成验收检查点。  
> **上游**：[07_开发实施规划](./07_开发实施规划.md)（依赖 DAG/G 组排期）、[08_最小黄金链路开发方案](./08_最小黄金链路开发方案.md)（MVP 范围/任务拆解）  
> **下游**：代码仓库实际提交  
> **版本**：v1.0 | 2026-08-03

---

## 1. 并行开发可行性评估

### 1.1 判定原则

依据 docs/07 §3 依赖 DAG，模块并行安全当且仅当：**① 文件集互不重叠；② 共同依赖仅为已冻结的数据契约（models/exceptions/profile-models）；③ 测试不竞争独占资源（真实窗口）**。

### 1.2 串行/并行判定表

| 模块组 | 判定 | 理由 |
|--------|------|------|
| G0 骨架 + 数据契约（models/exceptions/profile-models/config） | **必须串行** | 所有模块的共同依赖，必须先行冻结，是唯一"单一事实来源" |
| G1 感知基础（screenshot/uia_scanner/fusion） | ✅ 可并行 | 仅依赖契约 |
| G2 执行与定位（window_manager/executor/coord_mapper/resolver） | ✅ 可并行（与 G1 文件集无交集） | 仅依赖契约 |
| 安全与决策（rules/guard/audit/llm client） | ✅ 可并行 | 仅依赖契约，与感知/执行零交集 |
| Profile 知识链（store/consumer/planner/verifier/retry） | ✅ 可并行 | 纯逻辑 + 文件 IO，仅依赖契约 |
| G3 engine 集成 | **必须串行**（合并点） | 汇聚 G1+G2 产物 |
| G4 operator 闭环 | **必须串行**（合并点） | 汇聚 engine+executor+guard+verifier，是黄金链路主干 |
| inspector（探查） | 半并行 | 逻辑编排可与 G4 并行编写，但依赖 uia_scanner（G1 产物）完成后才能联调 |
| manager + cli 集成 | **必须串行**（合并点） | 全链路装配 |
| 集成测试（真实窗口） | **必须串行执行** | 真实窗口/键鼠是独占资源，并行跑会互相干扰；编写可并行、执行必须排队 |

### 1.3 结论

**可以开启多 SubAgent 并行，采用「1 Coordinator + 4 SubAgent」结构**：契约冻结与三个合并点（engine/operator/cli）由主会话串行把控，四个互不重叠的模块组并行推进。预计将 Day 1-3 的模块实现从串行 ~6 人天压缩到 ~3 天墙钟时间，为 Day 4-5 的集成留出缓冲。

> **现实约束声明**：若实际环境中并行 SubAgent 会话受限（数量/资源），本计划**退化为同一会话按相同时序串行执行**，顺序与检查点不变，仅墙钟时间拉长——计划本身不依赖并行才成立。

---

## 2. SubAgent 拆分方案

### 2.1 分配表

| Agent | 角色 | 负责模块（文件所有权） | 附加上下文（输入） | 预计产出 |
|-------|------|----------------------|-------------------|---------|
| **C0 Coordinator（主会话）** | 契约守护者 + 集成者 | `models.py`、`exceptions.py`、`profile/models.py`、`config.py`、全部 `__init__.py`、`pyproject.toml`、`perception/engine.py`、`agents/operator.py`、`agents/manager.py`、`cli.py`、`tests/conftest.py`、`scripts/check_contracts.py` | 总纲 + docs/07 §2/§3 + docs/08 全文 | 骨架、契约、三个合并点集成、契约检查脚本、集成测试 |
| **SA-A 感知组** | 感知实现 | `perception/screenshot.py`、`perception/uia_scanner.py`、`perception/element_fusion.py`、`agents/inspector.py`（Day 5 起）、`tests/unit/test_uia_scanner.py`、`test_element_fusion.py`、`tests/integration/test_inspect_notepad.py` | docs/01 §2/§3/§6、docs/02 §9.1（记事本 Profile 案例）、契约文件 | L0-L1 感知可用；inspector 产出合法 Profile |
| **SA-B 执行定位组** | 执行实现 | `core/window_manager.py`、`agents/executor.py`、`perception/coord_mapper.py`、`profile/resolver.py`、`tests/unit/test_window_manager.py`、`test_executor.py`、`test_resolver.py`、`test_coord_mapper.py` | docs/01 §3.6、docs/02 §3（resolver）、docs/03 §3.2（executor 集成点）、C01/C09/C10 阻塞点条目、契约文件 | 三键定位 + 四类操作执行 + 可见性检查 |
| **SA-C 安全决策组** | 安全与 LLM | `safety/rules.py`、`safety/guard.py`、`safety/audit.py`、`llm/client.py`、`llm/prompts.py`、`tests/unit/test_safety_rules.py`、`test_llm_client.py` | docs/04 §2.1/§2.2（静态分级+黑名单）、docs/05 §6（模式 B）、契约文件 | 静态风险分级 + JSONL 审计 + LLM 模式 B 客户端 |
| **SA-D Profile 知识组** | Profile 链路 | `profile/store.py`、`profile/consumer.py`、`profile/planner.py`、`profile/verifier.py`、`profile/retry.py`、`tests/unit/test_profile_store.py`、`test_path_planner.py`、`test_result_verifier.py` | docs/02 §1/§2/§4/§9、契约文件 | 三层缓存 + 路径推理 + 双信号验证 + 单次重试 |

### 2.2 文件所有权铁律

1. **每个文件有且只有一个 Owner**，非 Owner 不得修改（含格式化）
2. **契约文件（models.py / exceptions.py / profile/models.py）只有 C0 可改**；SubAgent 发现契约缺陷 → 提交「契约变更请求」（文字描述问题与建议），C0 当日仲裁并统一修改后广播
3. `pyproject.toml` 新增依赖：SubAgent 提出，C0 统一加入（防止依赖版本冲突）
4. 共享 fixture（conftest.py）只有 C0 可改

---

## 3. 协调机制

### 3.1 契约冻结流程（Day 0，串行）

```mermaid
graph TB
    A[C0 按 docs/07 §2.1 生成骨架] --> B[完整实现三个契约文件]
    B --> C[生成全部类签名桩 实现体...]
    C --> D[生成 scripts/check_contracts.py]
    D --> E[记录签名快照 contracts_snapshot.json]
    E --> F[四个 SubAgent 开工]
```

`check_contracts.py` 职责：① 遍历全部包执行 import（抓导入错误）② 用 `inspect.signature` 对比公开类方法签名与快照 ③ 输出差异报告。**每日收工前与每次合并前必须运行**。

### 3.2 合并流程（每个合并点执行）

```
SubAgent 完成模块 → 自跑 pytest 全绿 → 报告 C0
→ C0 运行 check_contracts.py（签名无漂移）
→ C0 运行该模块单测 + 已有全量单测（无回归）
→ C0 接口审查（调用点与签名一致）→ 合入主干
→ 发现不一致：定位 Owner → 当日修复 → 重跑
```

### 3.3 接口不一致的发现与修复

| 发现手段 | 时机 | 处理 |
|---------|------|------|
| check_contracts.py 签名 diff | 每日收工 + 每次合并 | 以设计文档签名为准，偏离方修改 |
| 全量 pytest（含跨模块 import） | 每日收工 | 红灯即修，不带病过夜 |
| C0 集成时的调用点审查 | 三个合并点 | 调用方适配被调方（被调方签名以文档为准） |
| CodeReview（Qoder 审查） | CP1/CP2/CP3 | 系统性偏差一次性整改 |

### 3.4 集成测试资源协调

真实窗口测试（IT 系列）执行权归 C0 排班：同一时刻只允许一个集成测试会话操作桌面；SubAgent 编写的集成用例先在 mock 环境自验，真实窗口执行统一放到检查点时段。

---

## 4. 执行时序图

```mermaid
gantt
    dateFormat X
    axisFormat %s
    title Qoder 辅助并行开发时序（Day 0-7）
    section C0 Coordinator
    G0 骨架+契约冻结        :crit, g0, 0, 1
    G3 engine 集成          :crit, g3, 3, 4
    G4 operator 闭环        :crit, g4, 3, 5
    manager+cli+IT 集成     :crit, gi, 5, 7
    section SA-A 感知组
    screenshot+uia_scanner+fusion :sa1, 1, 3
    inspector 探查          :sa2, 5, 7
    section SA-B 执行定位组
    window_manager+executor :sb1, 1, 3
    resolver+coord_mapper   :sb2, 2, 4
    section SA-C 安全决策组
    rules+guard+audit       :sc1, 1, 2
    llm client+prompts      :sc2, 2, 3
    section SA-D Profile组
    store+consumer          :sd1, 1, 3
    planner+verifier+retry  :sd2, 3, 5
    section 检查点
    CP1 契约+单测全绿       :milestone, cp1, 3, 0
    CP2 M1 单窗口闭环       :milestone, cp2, 5, 0
    CP3 M2 全链路闭环       :milestone, cp3, 7, 0
```

---

## 5. Qoder 操作指令模板（逐步）

> 以下模板可直接复制使用，`{}` 为占位符。

### T0 骨架生成（C0，Day 0）

```
附加上下文：#file:docs/07_开发实施规划.md（§2.1 目录树 + §2.2 职责表）
           #file:docs/01_感知层设计.md（§2 数据模型）
           #file:GOAI_技术方案设计_优化版.md（§5 数据模型）
指令：按 docs/07 §2.1 生成项目骨架：
  1) 完整实现 models.py / exceptions.py / profile/models.py / config.py（数据模型以上下文文档为准）
  2) 其余 .py 生成类与方法签名桩（实现体 ...，docstring 注明对应设计文档章节）
  3) pyproject.toml（依赖按 docs/07 §6.1）+ tests 三级目录 + scripts/check_contracts.py（import 检查+签名快照对比）
  4) cli.py 的 doctor 命令（Python/UIA/截图/LLM 连通性自检）
验收：pip install -e ".[dev]" 成功；deskpilot doctor 全绿；python scripts/check_contracts.py 生成快照
```

### T1 SubAgent 创建（create-subagent，Day 0 末）

```
用 create-subagent 依次创建 4 个子代理，系统提示均包含以下固定条款：
  - 角色：DeskPilot {组名} 开发者
  - 铁律：① 只修改本组所有权文件（列表注入）② 不改契约文件，缺陷走变更请求
          ③ 实现严格按设计文档签名 ④ 每模块完成即写单测并跑绿 ⑤ UIA 调用只放单线程
  - 汇报格式：完成文件清单 / 单测结果 / 契约变更请求 / 阻塞点
```

### T2 模块实现四拍子（各 SubAgent，Day 1-4 循环）

```
① 附加：#file:{设计文档对应章节} #file:{依赖的契约或上游文件}
② 指令：实现 {文件路径} 的 {类名}，严格遵循上下文中的签名与 §{章节} 的设计；
        不改公开接口；异常用 exceptions.py 中已定义类型；日志用 logging
③ 指令：为 {类名} 生成 pytest 单测，覆盖 docs/07 §5.1 中 {测试文件行} 列出的范围；
        不依赖真实窗口的用 mock；参数化边界值
④ 终端：pytest {test_file} -v → 失败则附 traceback 迭代修复 → 全绿后汇报 C0
```

### T3 契约检查（C0，每日收工）

```
终端：python scripts/check_contracts.py && pytest tests/unit -x -q
指令（若红灯）：以下是签名差异/失败用例：{输出}。请定位 Owner 文件并修复，
     修复以设计文档签名为准；修复后重跑检查。
```

### T4 合并点集成（C0，G3/G4/GI 三次）

```
附加：#file:{合并点文件} #file:{被汇聚模块}
指令：实现 {engine/operator/manager+cli}，按 docs/{01/03/08} §{x} 装配以下已完成模块：
     {模块清单}；调用点与各自签名对齐；装配完成后输出调用链自查清单
终端：pytest tests/unit -q → pytest tests/integration/{对应 IT} -v
```

### T5 错误定位迭代（任意阶段）

```
附加：#file:{失败测试文件} #file:{被测模块}
指令：以下是 pytest 失败输出：{traceback}。请按「复现→定位→最小修复→回归」处理：
     先判断是实现缺陷还是测试预期错误（对照设计文档），修复后运行 {相关测试} 验证
```

### T6 里程碑审查（CP1/CP2/CP3）

```
用 CodeReview 审查自上次检查点以来的增量，重点：
  ① UIA COM 是否跨线程 ② 裸 except 吞异常 ③ stale 重定位是否恰好一次
  ④ 审计日志无缺步 ⑤ 实现签名与设计文档一致性
输出问题按 严重/建议 分级，严重项当日修复后重审
```

---

## 6. Qoder 能力 × 开发阶段使用方案

| 能力 | Day 0 骨架 | Day 1-3 模块实现 | Day 3-5 集成 | Day 5-7 探查链路 | 检查点/验收 | 具体用法要点 |
|------|-----------|-----------------|--------------|------------------|-------------|-------------|
| 上下文附加与文件引用 | ✅ 主用 | ✅ 主用 | ✅ | ✅ | — | 每步只附加「设计文档章节 + 直接依赖文件」，不整库投喂；跨组问题才附加对方文件 |
| 计划模式/任务拆解 | ✅ 骨架前先出计划 | 复杂模块（executor/operator/inspector）开工前各出一次计划 | ✅ engine/operator 装配前出计划 | ✅ inspector 前出计划 | — | 计划产出 = 接口→分支→异常→测试四段；确认后再写码 |
| Todo 管理 | ✅ 总清单 | ✅ 每模块四拍子条目 | ✅ 集成步骤条目 | ✅ | ✅ 里程碑核对 | C0 维护总 Todo（16 文件 × 实现/单测/合并 三态）；SubAgent 每日汇报更新各自条目；依赖阻塞即时标注 |
| 代码生成 | 骨架+契约 | 按签名补全实现体 | 装配代码 | 探查流程代码 | — | 三段式：骨架→实现→签名对齐；禁止一次生成超大文件（>300 行分块） |
| 终端命令执行 | pip 安装 | pytest 单测 + ruff | pytest 集成 + CLI 冒烟 | inspect 实测 | doctor + 全量回归 | 命令输出直接回流对话；失败 traceback 即下一轮输入 |
| 测试生成 | — | ✅ 每模块同步生成 | IT 用例生成 | TC-C 系列用例 | — | 按 docs/07 §5.1 覆盖表生成；mock 优先，真实窗口用例单独标注慢测 |
| 代码审查 | — | — | ✅ 合并点审查 | ✅ | ✅ 里程碑审查 | 模块间一致性专项：调用点签名 vs 定义签名对照表 |
| 错误定位与修复 | doctor 报错 | 单测失败迭代 | 集成失败四层归因（感知/定位/执行/验证） | 探查异常归因 | — | 复现→定位→最小修复→回归；同一错误两次未修复升级计划模式 |
| 记忆/项目规范沉淀 | ✅ 初始沉淀 | ✅ 实测数据沉淀 | ✅ 踩坑沉淀 | ✅ | ✅ 里程碑结论 | 沉淀内容见 §6.1 |

### 6.1 应沉淀为项目记忆的规范清单（Day 0 首次沉淀，后续增量）

| 类别 | 内容 |
|------|------|
| 命名规范 | 文件 snake_case；类名与设计文档逐字一致（PerceptionEngine 等）；测试文件 test_{模块}.py |
| 模块边界 | 感知不决策（decide 在 operator）；执行不验证；契约文件唯一 Owner |
| 线程约定 | UIA/COM 调用集中在单一工作线程（asyncio.to_thread + 队列），禁止跨线程共享 COM 对象 |
| 性能约束 | L0≤30ms / L1≤500ms（简单软件）/ L2≤800ms GPU；Profile 加载 L1<10ms / L2<100ms |
| 异常约定 | 只使用 exceptions.py 定义类型；stale 元素恰好重定位一次；禁止裸 except |
| 实测数据 | L1 实测延迟、CacheRequest 生效软件清单、各软件 UIA 元素数（持续回填） |

---

## 7. 集成验收检查点

### CP1（Day 3 末）：契约与模块质量

| 检查项 | 判定 |
|--------|------|
| check_contracts.py 零差异 | import 全通 + 签名与快照一致 |
| 四组单测全绿 | pytest tests/unit 0 failed，核心模块覆盖 ≥80% |
| 关键实测记录 | 记事本 L1 扫描耗时、screenshot 耗时、window_manager 定位成功率 |
| 接口审查 | engine/operator 将要调用的方法全部存在且签名一致（干跑装配清单） |
| 通过条件 | 全绿方可进入 G3/G4 集成；任一红灯当日修复 |

### CP2（Day 5 末）= M1：最小黄金链路（单窗口）

| 检查项 | 判定（对应 docs/08 §8.2） |
|--------|--------------------------|
| `deskpilot run "在记事本中输入 Hello DeskPilot" -v` | 任务成功，Edit 值断言通过，≤30s |
| 执行链路日志 | 感知(layer_used)→决策→安全分级→执行→验证 全链有日志 |
| 审计链 | audit.jsonl 含全部步骤，无缺步 |
| 失败注入 | 注入一次定位失败，重试逻辑生效且有日志（功能点 h） |
| 回归 | 全量 pytest 绿；CodeReview 严重项清零 |

### CP3（Day 7 末）= M2：完整黄金链路（探查-加载-操作）

| 检查项 | 判定 |
|--------|------|
| `deskpilot inspect Notepad` | Profile 生成：menu_structure ≥15 条、known_shortcuts ≥5 条、schema 合法（IT-1） |
| 自动加载 | 重跑任务日志显示 L1/L2 命中 <100ms（功能点 d） |
| 快路径推理 | 保存步骤日志显示 press_shortcut("Ctrl+S")，非 LLM 视觉决策（功能点 e） |
| 无 Profile 自动探查 | 删除 notepad.json 重跑任务，自动触发探查后任务仍成功（功能点 c） |
| 文件系统断言 | 桌面 dp_test.txt 存在且内容正确 |
| 追踪矩阵 | docs/08 §6.1 九行（a-i）逐行对证据，无空格 |
| 回归 | 全量 pytest（含 IT-1/IT-2）绿；M2 Demo 录制留档 |

---

## 8. 风险与缓解

| # | 并行特有风险 | 概率 | 缓解措施 |
|---|-------------|------|---------|
| R1 | 接口漂移（SubAgent 各自理解签名） | 中 | 契约冻结 + check_contracts.py 每日跑 + 变更请求仲裁制 |
| R2 | 文件冲突（越权修改） | 低 | 文件所有权铁律（§2.2）+ 合并前 diff 审查 |
| R3 | 集成测试资源竞争（真实窗口/键鼠互扰） | 高 | 集成执行权归 C0 排班，单会话串行；编写并行 |
| R4 | 并行假繁荣（模块都绿但装不起来） | 中 | CP1 干跑装配清单；Day 3 强制集成预演（engine 提前装配一次） |
| R5 | 依赖版本冲突（各自加依赖） | 低 | pyproject 唯一 Owner（C0）；依赖提案制 |
| R6 | SubAgent 上下文割裂导致风格差异 | 中 | 系统提示注入统一规范 + ruff 强制 + CP1 风格整改 |
| R7 | 并行会话环境受限无法真并行 | 中 | 本计划天然支持退化串行（§1.3），时序与检查点不变 |

---

## 9. 已知阻塞点及解决方案

| # | 阻塞点 | 风险等级 | 解决方案 | 降级方案 |
|---|--------|---------|---------|---------|
| B1 | create-subagent 创建的子代理无法访问主会话上下文 | 中 | 任务下发时将所需文档章节与契约文件路径显式写入提示词 | C0 单会话按同一时序串行执行 |
| B2 | 契约变更在并行中期发生（设计文档修订） | 中 | 变更冻结制：Day 1-7 契约只修 bug 不加字段；必要变更由 C0 一次性广播 | 受影响模块重跑四拍子 |
| B3 | 多会话同时跑 pytest 抢占真实窗口 | 中 | 单测全 mock；集成执行排班 | 集成测试全部移到检查点时段 |

---

## 10. 依赖的外部组件/库

| 组件 | 版本 | 用途 | 协议兼容性 |
|------|------|------|-----------|
| Qoder create-subagent | 内置 | 创建 4 个专职开发子代理 | — |
| pytest / pytest-asyncio | ≥8.0 / ≥0.23 | 各 SubAgent 单测自验 | MIT ✅ |
| ruff | ≥0.4 | 统一风格强制 | MIT ✅ |
| inspect（标准库） | — | check_contracts.py 签名快照对比 | PSF ✅ |
| 其余同 docs/08 §10 | — | MVP 依赖 | 见该文档 |
