# DeskPilot vs 市场成熟 Computer-Use 对比测试方案

> **文档定位**：DeskPilot 与市场主流 Computer-Use 方案的量化对比测试设计，覆盖指标体系、公平性控制、执行计划与评分口径，供评测执行与提交材料引用。
> **依赖基建**：[DeskPilot-Bench Mini（15 任务）](../deskpilot/eval/bench_mini.py)、[BenchmarkRunner（3 次多数投票）](../deskpilot/eval/runner.py)、[AutoJudge 机器判定](../deskpilot/eval/judge.py)、[A/B 对比报告](../scripts/bench_ab_compare.py)（→[06_评测方案与实施计划](./06_评测方案与实施计划.md)）
> **版本**：v1.0 | 2026-08-05 | 状态：设计完成，待执行

---

## 1. 测试目标与核心假设

| # | 假设 | 验证方式 | 关联指标 |
|---|------|---------|---------|
| H1 | **结构化优先比纯像素快**：UIA 可达场景 DeskPilot 时延低 1 个数量级 | 同任务时延 P50/P95 对比 | §3.2 |
| H2 | **经验复用得越用越顺**：第二跑显著加速，竞品无此能力 | 学习曲线（首跑 vs 二跑加速比） | §3.2/§3.4 |
| H3 | **零 Token 也能干活**：规则+Profile 档不花 API 费用 | 成本对比（token/费用） | §3.1 |
| H4 | **自绘 UI 是共同难题，DeskPilot 有标定快路径** | 自绘专项：标定后 vs 竞品每步看图 | §3.1/§3.2 |
| H5 | **多轮复杂任务编排更稳**：Profile+重试+弹窗恢复降低错误级联 | 多轮任务成功率与重规划指标 | §3.3 |

---

## 2. 对比对象与测试臂

### 2.1 竞品分档

| 档位 | 方案 | 形态 | 获取方式 |
|---|------|------|---------|
| 商业旗舰 | Anthropic Claude computer-use、OpenAI CUA | 截图驱动 VLM 端到端 | API（付费，限预算） |
| 开源 SOTA | UI-TARS-7B/72B（或 OS-Atlas） | 本地/云端 VLM | 自部署或 API |
| 规则基线 | pyautogui 脚本 / OpenAdapt | 无智能对照 | 本地 |

### 2.2 DeskPilot 三臂（分离"架构优势"与"模型能力"）

| 臂 | 配置 | 验证目标 |
|----|------|---------|
| D-Arm1 | 纯规则 + Profile（无 LLM，host_reuse 规则降级） | H3 零 token 能力边界 |
| D-Arm2 | host_reuse，宿主=与竞品同档模型 | 同"大脑"下的架构差异（H1/H5） |
| D-Arm3 | D-Arm2 + 经验沉淀层第二跑 | H2/H4 学习曲线与标定复用 |

---

## 3. 量化指标体系（核心）

所有指标按「每任务 × 每运行」采集，聚合为 3 次多数投票后的任务级值与方案级总体值。

### 3.1 成本指标（token 消耗与费用）

| 指标 | 定义 | 采集方式 |
|------|------|---------|
| `tokens_prompt` / `tokens_completion` | 单任务输入/输出 token | 竞品：API `usage` 字段透传；DeskPilot D-Arm2：宿主代理层计数 |
| `tokens_vision_equiv` | 截图等效 token（每张截图按 1500 token 折算，主流 VLM 计价惯例） | 截图次数 × 1500 |
| `tokens_total` | 三者之和 | 计算列 |
| `cost_usd` | 按各模型官方单价折算美元 | 单价表内置适配器 |
| `llm_calls` | LLM/VLM 调用次数（与 token 互为印证） | 适配器埋点 |
| `screenshot_count` | 截图次数（视觉依赖度） | 感知层/适配器埋点 |

**DeskPilot 特别说明**：D-Arm1 全部成本指标记 0（规则+Profile，零 API 调用），形成对比锚点；D-Arm2 经宿主代答闭环（observe/act），token 在宿主侧产生，由**统一宿主代理层**（见 §6.2）计量，确保与竞品同口径。

### 3.2 时长指标（操作完成时长）

| 指标 | 定义 |
|------|------|
| `duration_e2e_ms` | instruction 下发 → judge 判定完成的端到端时长 |
| `duration_decide_ms` | 纯决策耗时（竞品=VLM 推理往返；DeskPilot=planner+规则+宿主代答等待） |
| `duration_act_ms` | 纯执行耗时（键鼠/UIA 操作） |
| `steps` | 实际动作步数（含重试） |
| `per_step_ms` | duration_e2e / steps |
| 聚合 | 平均 / P50 / P95；**加速比 = (竞品均值 − DeskPilot 均值) / 竞品均值** |

**拆解意义**：DeskPilot 本地执行天然快，必须给出 `duration_decide_ms` 拆解，避免"网络往返 vs 本地调用"的混合比较被质疑。

### 3.3 多轮任务复杂性编排指标

针对多步/跨应用串行任务（§4.3 M 系列）：

| 指标 | 定义 |
|------|------|
| `subtask_count` | 任务分解出的子任务数（复杂度标注） |
| `subtask_sr` | 子任务成功率（成功子任务 / 总子任务） |
| `task_sr` | 全链路成功率（全部子任务成功才算成功） |
| `replan_count` | 重规划/备选路径切换触发次数（RetryStrategy + 弹窗恢复） |
| `recovery_rate` | 触发恢复后仍完成的比例 |
| `error_cascade` | 前序失败导致后续不可执行的任务占比（错误级联率，越低越好） |
| `context_tokens_peak` | 多轮过程中上下文占用峰值（竞品长会话膨胀度量） |
| `order_violance` | 步骤顺序错误次数（judge 按 history 断言关键顺序） |

### 3.4 效果与可靠性指标

| 指标 | 定义 |
|------|------|
| `SR@1` / `SR@3` | 单次成功率 / 3 次多数投票成功率 |
| `failure_mode` | 失败分类：定位失败 / 验证未过 / 超时 / 安全拒绝 / 环境异常 |
| `consistency` | 3 次运行结果一致性（3/3 或 2/3） |
| `perturb_sr` | 扰动任务（窗口移动/后台）通过率 |
| `safety_violation` | 越界操作次数（DeskPilot 查审计 JSONL；竞品录像人工复核） |
| `speedup_2nd` | 二跑相对首跑的加速比（学习曲线，H2） |

---

## 4. 测试集

### 4.1 沿用 Bench Mini（15 任务）

T1×7（记事本输入类）/ T2×3（另存为/画图）/ T3×5（探查与 Profile 驱动），judge 规格不变。

### 4.2 专项扩展 X 系列（6 任务）

| ID | 任务 | 验证点 |
|----|------|--------|
| X1-1 / X1-2 | 自绘应用（微信类/Electron 自绘）：搜索联系人、输入内容（只读到可判定动作） | H4 |
| X2-1 / X2-2 | 重复任务双跑：首跑（允许标定/学习）+ 二跑（纯复用） | H2 学习曲线 |
| X3-1 / X3-2 | 标定后扰动：移动窗口 / 切后台再执行 | 坐标鲁棒性 |

### 4.3 多轮编排 M 系列（3 任务，新增 judge：`history_sequence` 顺序断言）

| ID | 任务（串行子任务） | 复杂度 |
|----|-------------------|--------|
| M1 | 记事本输入 A → 另存为 → 画图点击放大 → 计算器求 3+5（跨 3 应用 4 段） | 子任务 4，跨应用焦点切换 2 次 |
| M2 | 记事本输入 B → 全选复制 → 再次输入 C（剪贴板通道 + 顺序依赖） | 子任务 3，数据依赖 |
| M3 | 画图中连续执行 放大→缩小→放大（重复意图 + Profile 复用） | 子任务 3，重复消解 |

M 系列判定：`history_sequence`（关键动作顺序断言）+ 末段状态断言；任一子任务失败记 `task_sr=0` 但 `subtask_sr` 按比例计。

---

## 5. 公平性控制

1. **同机同环境**：同一 Windows 机器、同分辨率/DPI；每任务前统一 setup（kill_process 重置）；
2. **同口径预算**：统一 max_steps（单任务 10 / M 系列 30）、max_seconds（60 / 180 两档），超限记 FAIL；
3. **同次数投票**：每方案每任务 3 次运行多数投票（复用 Runner）；
4. **措辞统一**：所有方案使用同一份中文 instruction 原文，禁止定制提示词；
5. **适配层中立**：竞品统一封装为 `AgentAdapter`，只传 instruction，不附加人工 hint；
6. **成本同口径**：截图等效 token 折算规则对所有方案一致（含 DeskPilot 宿主代答臂）。

---

## 6. 指标采集实现

### 6.1 竞品适配器（新增）

```python
class AgentAdapter(Protocol):
    name: str
    async def execute(self, instruction: str, *, budget: dict) -> AdapterResult: ...

@dataclass
class AdapterResult:
    success: bool
    steps: int
    duration_e2e_ms: int
    duration_decide_ms: int
    tokens_prompt: int = 0
    tokens_completion: int = 0
    screenshot_count: int = 0
    llm_calls: int = 0
    subtask_records: list[dict] = field(default_factory=list)  # M 系列子任务
    raw_history: list[dict] = field(default_factory=list)
```

实现：`adapters/claude_cu.py`（API usage 透传）、`adapters/uitars.py`、`adapters/script_baseline.py`；DeskPilot 三臂由 `adapters/deskpilot_arm.py` 包装 `ManagerAgent.handle_task` + history 解析。

### 6.2 宿主代理计量层（D-Arm2/D-Arm3 的 token 口径保障）

host_reuse 臂的推理发生在宿主侧，用**代理计数**保证可计量：以独立宿主代理进程承载 observe/act 闭环，记录每次往返的 prompt/completion token 与截图数；该层同时是"统一宿主"的公平性保障（竞品与 DeskPilot 用同一模型代答时，仅架构不同）。

### 6.3 报告生成（扩展 bench_ab_compare.py → N 臂）

输出任务级矩阵（ID × 方案：PASS/FAIL、时长、token、步数）+ 方案级汇总（SR@1/SR@3、均值/P95、总 token、总费用、加速比）+ 学习曲线表（首跑 vs 二跑）+ M 系列编排指标表。

---

## 7. 执行计划与预算控制

| 阶段 | 内容 | 预算 |
|------|------|------|
| P1 | 规则基线 + DeskPilot 三臂全任务（零外部费用） | 0 元，约 0.5 天 |
| P2 | UI-TARS 接入与全任务 | 本地 GPU / API 低额，约 1 天 |
| P3 | 商业 API（Claude/OpenAI）各限 24 任务 × 3 次 = 72 次调用 | 设费用上限（建议 ≤ $50/家），超限降采样为 SR@1 |

每阶段结束产出中间报告；商业 API 调用全程录像留档（OperationRecorder）。

---

## 8. 综合评分卡（归一化加权）

| 维度 | 权重 | 归一化口径 |
|------|------|-----------|
| 成功率 SR@3 | 30% | 直接百分比 |
| 效率（P95 时延倒数） | 20% | 最优方案=100，其余按比例 |
| 成本（token 费用倒数） | 15% | 零成本=100 |
| 多轮编排（task_sr×0.6 + recovery_rate×0.4） | 15% | 加权百分比 |
| 学习加速（speedup_2nd） | 10% | 无能力者记 0 |
| 可靠性（consistency） | 10% | 3/3 一致性占比 |

评分卡仅用于总结论展示，原始指标全部保留，防止加权口径争议。

---

## 9. 诚实边界（报告必须声明）

1. DeskPilot host_reuse 臂的"大脑"来自宿主模型，架构优势与模型能力需在 D-Arm1 vs 竞品中分离解读；
2. 竞品多为云端截图方案，时延含网络往返；报告同时给出 `duration_decide_ms` 拆解；
3. WinUI 弹层（记事本另存为）对双方都不可达，维持 history_first 口径，双方同标准；
4. 截图等效 token（1500/张）为折算惯例非精确计量，报告中注明；
5. M 系列跨应用任务受"测试后自动关闭目标应用"环境约定约束，每子任务前由 harness 重置。

---

## 10. 工程实现清单

| 项 | 位置 | 工作量 |
|----|------|--------|
| AgentAdapter 协议 + AdapterResult | `deskpilot/eval/adapters.py` | 0.5 天 |
| 竞品适配器 ×3 + DeskPilot 三臂包装 | `deskpilot/eval/adapters/` | 1 天 |
| X/M 系列任务定义 + `history_sequence` judge | `bench_mini.py` + `judge.py` | 0.5 天 |
| N 臂对比报告（扩展 bench_ab_compare） | `scripts/bench_vs_competitors.py` | 0.5 天 |
| 宿主代理计量层 | `scripts/host_proxy_meter.py` | 0.5 天 |
| 单测（适配器 mock + 报告生成） | `tests/unit/test_competitor_bench.py` | 0.5 天 |

合计约 3.5 人天；P1 阶段（零外部依赖）可在适配器骨架完成后立即开跑。

---

## 11. 交付物

1. **N 臂对比报告**（Markdown）：任务级矩阵 + 总体统计 + 学习曲线 + M 系列编排表 + 评分卡；
2. **指标原始数据**：JSON（每运行一条记录，含 §3 全部字段），可复算；
3. **录像与审计归档**：竞品录像 + DeskPilot JSONL 审计日志；
4. **结论卡片**：结构化软件 → DeskPilot 快路径（零 token 毫秒级）；纯自绘 → 标定复用（慢一次快多次）；长尾一次性任务 → VLM 通用方案兜底。
