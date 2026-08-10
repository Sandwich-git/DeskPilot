# 贡献指南（Contributing Guide）

感谢你对 DeskPilot 项目的关注！DeskPilot 是一个面向 Windows 桌面自动化的开源智能体框架，致力于让 AI 能够像人类一样「探查 → 理解 → 操作 → 验证」陌生软件。

本文档将帮助你快速融入社区并高效地贡献代码。

---

## 目录

- [行为准则](#行为准则)
- [贡献类型](#贡献类型)
- [开发环境搭建](#开发环境搭建)
- [项目架构速览](#项目架构速览)
- [代码规范](#代码规范)
- [测试要求](#测试要求)
- [安全相关贡献须知](#安全相关贡献须知)
- [Pull Request 流程](#pull-request-流程)
- [Issue 提交指南](#issue-提交指南)
- [版本发布策略](#版本发布策略)
- [获取帮助](#获取帮助)

---

## 行为准则

本项目采用 [Contributor Covenant](https://www.contributor-covenant.org/version/2/1/code_of_conduct/) 行为准则。参与即表示你同意遵守其条款，共同维护开放、友善、包容的社区环境。

---

## 贡献类型

DeskPilot 欢迎以下形式的贡献（不限于此）：

| 类型 | 说明 | 门槛 |
|------|------|------|
| 🐛 Bug 修复 | 修复已知 Issue 中的缺陷 | 需附测试用例 |
| ✨ 新功能 | 新增感知通道、动作类型、Profile 字段等 | 需设计讨论 + 测试 |
| 📱 应用兼容性 | 报告/修复特定应用的适配问题 | 填写兼容性模板 |
| 📖 文档改进 | 修正错别字、补充说明、翻译 | 无硬性门槛 |
| 🧪 测试补充 | 补充单元测试 / 集成测试覆盖 | 需通过 CI |
| 🔒 安全改进 | 安全护栏规则补充、审计增强 | 见 [安全相关贡献须知](#安全相关贡献须知) |
| 🌍 国际化 | 文档/错误信息的英文翻译 | 无硬性门槛 |

**首次贡献？** 在 Issue 列表中查找标记为 [`good first issue`](https://github.com/Sandwich-git/DeskPilot/labels/good%20first%20issue) 或 [`help wanted`](https://github.com/Sandwich-git/DeskPilot/labels/help%20wanted) 的任务。

---

## 开发环境搭建

### 系统要求

- **操作系统**：Windows 10（22H2+）或 Windows 11
- **Python**：>= 3.11（推荐 3.11.x，CI 同时测试 3.11 和 3.12）
- **桌面环境**：需要交互式桌面会话（不支持 Session 0 / 无头服务）
- **GPU**（可选）：NVIDIA GPU + CUDA，仅在启用 OmniParser L2 视觉通道时需要

### 安装步骤

```powershell
# 1. 克隆仓库
git clone https://github.com/Sandwich-git/DeskPilot.git
cd deskpilot

# 2. 创建虚拟环境（推荐使用 uv）
pip install uv
uv venv .venv --python 3.11
.venv\Scripts\activate

# 3. 安装项目（开发模式，含全部开发依赖）
uv pip install -e ".[dev]"

# 4. （可选）安装 LangGraph 编排 / MCP Server 依赖
uv pip install -e ".[orchestration]"
uv pip install -e ".[mcp]"

# 5. 环境自检（验证依赖 / UIA / 截图 / DPI / 权限）
deskpilot doctor
```

### 验证安装

```powershell
# 运行单元测试（不依赖真实窗口，CI 同此命令）
pytest tests/unit -q

# 代码风格检查
ruff check deskpilot tests

# 运行一个最小任务验证全链路可用
deskpilot run "在记事本中输入 Hello DeskPilot"
```

### 配置说明

DeskPilot 通过 `pydantic-settings` 管理配置，所有选项以 `DESKPILOT_` 为环境变量前缀。开发阶段常用配置：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `DESKPILOT_LLM_MODE` | `host_reuse` | LLM 调用模式：`host_reuse`（默认，由宿主 Agent 提供推理）/ `self_managed` / `auto` |
| `DESKPILOT_LLM_API_KEY` | 空 | 仅 `self_managed` 模式需要配置 |
| `DESKPILOT_OMNI_ENABLED` | `false` | L2 OmniParser 视觉通道开关（默认关闭，需独立部署 sidecar） |
| `DESKPILOT_LOG_LEVEL` | `INFO` | 日志级别，调试时可设为 `DEBUG` |
| `DESKPILOT_AUDIT_ENABLED` | `true` | 审计日志开关 |

完整配置项参见 [deskpilot/config.py](deskpilot/config.py)。

---

## 项目架构速览

DeskPilot 采用分层架构，核心链路为 **「探查 → Profile → 操作 → 验证」**：

```
┌─────────────────────────────────────────────────────────────────┐
│                        CLI / SDK / MCP / Skill                   │  产品形态层
├─────────────────────────────────────────────────────────────────┤
│  ManagerAgent ──► OperatorAgent ──► VerifierAgent               │  Agent 编排层
├─────────────────────────────────────────────────────────────────┤
│  SafetyGuard（静态分级 + 关键词黑名单 + LLM 语义 + 审批流）       │  安全护栏层
├─────────────────────────────────────────────────────────────────┤
│  PerceptionEngine（L0 截图 / L1 UIA 融合 / L2 OmniParser）       │  感知层
├─────────────────────────────────────────────────────────────────┤
│  SoftwareProfile（快捷键 / 菜单 / 锚点 / 应用族常识）             │  经验沉淀层
├─────────────────────────────────────────────────────────────────┤
│  WindowManager · UIA Scanner · ScreenCapture · CoordMapper       │  基础设施层
└─────────────────────────────────────────────────────────────────┘
```

各模块详细设计参见 `docs/` 目录：

| 文档 | 内容 |
|------|------|
| `docs/01_感知层设计.md` | L0/L1/L2 渐进感知架构 |
| `docs/02_SoftwareProfile接入与推理机制.md` | Profile 数据结构与推理策略 |
| `docs/03_Agent编排与协作.md` | 多 Agent 协作机制 |
| `docs/04_安全与审计.md` | 金融级安全护栏设计 |
| `docs/07_开发实施规划.md` | 文件级架构与依赖 DAG |
| `docs/11_使用手册.md` | 完整使用手册 |

---

## 代码规范

### 通用规则

- **语言**：代码注释使用**中文**编写；公开 API 的 docstring 建议中英双语（中文为主，关键术语保留英文）
- **行宽**：110 字符（`ruff` 配置 `line-length = 110`）
- **Python 版本**：目标 Python 3.11（`target-version = "py311"`），可使用 `match`/`case`、`X | Y` 类型联合等新语法
- **类型标注**：鼓励为公开函数添加类型标注；内部函数不强求

### 格式化工具

项目使用 [Ruff](https://docs.astral.sh/ruff/) 统一处理格式化和 lint：

```powershell
# 检查代码风格
ruff check deskpilot tests

# 自动修复可修复的问题
ruff check deskpilot tests --fix

# 格式化（如配置了 ruff format）
ruff format deskpilot tests
```

启用的规则集：`E`（pycodestyle errors）、`F`（pyflakes）、`I`（isort）、`W`（pycodestyle warnings），忽略 `E501`（行长度由 ruff 自身管理）。

### 命名约定

| 类型 | 风格 | 示例 |
|------|------|------|
| 模块/文件 | `snake_case` | `uia_scanner.py`、`safety_guard.py` |
| 类 | `PascalCase` | `PerceptionEngine`、`SafetyGuard` |
| 函数/方法 | `snake_case` | `classify_static_risk()`、`ensure_focus()` |
| 常量 | `UPPER_SNAKE_CASE` | `SENSITIVE_PATTERNS`、`_CRITICAL_TYPES` |
| 配置项 | `snake_case`，环境变量加 `DESKPILOT_` 前缀 | `llm_api_key` → `DESKPILOT_LLM_API_KEY` |

### 文件头声明

每个 `.py` 文件顶部应包含 License 声明：

```python
# Copyright 2026 DeskPilot Team
# SPDX-License-Identifier: Apache-2.0
```

### 模块文档字符串

每个模块文件应包含 docstring，说明模块职责并标注设计文档引用：

```python
"""SafetyGuard：安全护栏（docs/04 §2.1）。

MVP 两级风险判定：静态分级（快路径）+ 关键词/场景规则。
"""
```

### 新增配置项规范

新增可调参数时，必须遵循以下模式：

1. 在 `deskpilot/config.py` 的 `Settings` 类中声明，带默认值和中文注释
2. 注释中标注关联的设计文档章节（如 `# docs/04 §2.1`）
3. 提供 `DESKPILOT_` 前缀的环境变量覆盖能力
4. 如果是实验性功能，**必须提供开关**（`xxx_enabled: bool`），默认关闭

```python
# ── v1.6 新功能（docs/XX §Y.Y；实验性，默认关闭）──
new_feature_enabled: bool = False           # 新功能总开关
```

---

## 测试要求

### 测试分层

| 层级 | 目录 | 说明 | 执行环境 |
|------|------|------|----------|
| 单元测试 | `tests/unit/` | 不依赖真实 Windows 窗口，mock 外部依赖 | CI（GitHub Actions）|
| 集成测试 | `tests/integration/` | 依赖真实 Windows 窗口和 UIA | 本地 / Self-hosted runner |
| 端到端测试 | `tests/e2e/` | 基于 Bench Mini 的全链路评测 | 本地 |

### 运行测试

```powershell
# 仅单元测试（CI 执行此命令）
pytest tests/unit -q

# 全量测试（含集成测试，需 Windows 桌面环境）
pytest tests -q

# 排除集成测试
pytest tests -q -m "not integration"

# 带覆盖率
pytest tests/unit --cov=deskpilot --cov-report=term-missing
```

### 编写测试规范

- **测试文件命名**：`test_<module_name>.py`，与被测模块一一对应
- **测试函数命名**：`test_<行为描述>`，清晰表达测试意图
- **异步测试**：项目配置 `asyncio_mode = "auto"`，异步测试函数无需额外标记
- **超时保护**：为可能阻塞的测试添加 `@pytest.mark.timeout(seconds)`
- **集成测试标记**：依赖真实窗口的测试必须添加 `@pytest.mark.integration`

```python
import pytest
from deskpilot.safety.rules import classify_static_risk
from deskpilot.models import RiskLevel


class TestClassifyStaticRisk:
    """静态风险分级测试（docs/04 §2.1）"""

    def test_click_is_low_risk(self):
        assert classify_static_risk("click") == RiskLevel.LOW

    def test_delete_file_is_critical(self):
        assert classify_static_risk("delete_file") == RiskLevel.CRITICAL

    def test_financial_transaction_is_critical(self):
        assert classify_static_risk("financial_transaction") == RiskLevel.CRITICAL
```

### 提交前自检

```powershell
# 提交 PR 前务必通过
ruff check deskpilot tests
pytest tests/unit -q
```

---

## 安全相关贡献须知

DeskPilot 具备**金融级安全护栏**设计，这是项目核心差异化能力。涉及安全层的贡献需特别注意：

### 安全护栏架构

```
操作请求
  │
  ▼
┌──────────────────────────┐
│ 层 1：静态风险分级        │  _classify_risk()：按 action_type 快速判定
│   LOW / MEDIUM / HIGH /  │  CRITICAL 类型白名单（rules.py）
├──────────────────────────┤
│ 层 2：敏感关键词检测      │  关键词黑名单 + 敏感窗口场景（rules.py）
│   中英文双语覆盖          │  「删除」「提交订单」「发送」等
├──────────────────────────┤
│ 层 3：LLM 语义判定（可选）│  SemanticRiskAnalyzer（semantic_risk.py）
│   上下文感知的风险评估     │
├──────────────────────────┤
│ 层 4：交互审批            │  ApprovalWorkflow（approval.py）
│   confirm 模式人工确认     │  HIGH → 限时确认 / CRITICAL → 显式批准
└──────────────────────────┘
  │
  ▼
AuditLogger（JSONL 全操作审计）
```

### 安全贡献规则

1. **新增安全规则**：修改 `deskpilot/safety/rules.py` 中的 `SENSITIVE_PATTERNS` 或风险类型白名单时，必须：
   - 在 PR 描述中说明新增规则的场景和理由
   - 提供至少一个单元测试覆盖新规则
   - 确保不引入误报（false positive），避免阻碍正常使用

2. **审计日志不可绕过**：任何操作路径都必须经过 `AuditLogger`，不允许出现「静默执行」的旁路。

3. **经验沉淀受护栏约束**：被安全护栏拒绝的动作**不得**写入 Profile（参见 `docs/04 §1.3` 经验沉淀层安全口径）。

4. **剪贴板操作需备份恢复**：`CLIPBOARD_WRITE` 类型动作默认标记为 `MEDIUM` 风险，实现时必须遵循写前备份、操作后恢复的约定。

5. **第三方许可隔离**：OmniParser 的 `icon_detect` 权重为 AGPL-3.0 许可，**不得**与 Apache 2.0 主代码打包分发。相关改动需保持 HTTP sidecar 隔离架构。

---

## SoftwareProfile 社区贡献指南

除了代码贡献，你还可以贡献 SoftwareProfile（软件操作知识库），帮助其他用户快速操作陌生软件。

### 发布流程

```powershell
# 1. 探查目标软件（生成 Profile）
deskpilot inspect Notepad

# 2. 发布到本地注册表
deskpilot publish Notepad

# 3. 发布到社区注册表（GitHub PR 流程）
deskpilot publish Notepad --community
# 输出：
# [OK] 已发布 Notepad rev=1（sha256=abc123... completeness=0.85 backend=GitHubRegistry）
# 请提交 PR 到 https://github.com/Sandwich-git/DeskPilot-profiles
```

### 质量标准

| 指标 | 最低要求 | 推荐值 |
|------|----------|--------|
| `completeness` | > 0.3 | ≥ 0.7 |
| 快捷键数量 | ≥ 1 | ≥ 5 |
| UIA 元素数量 | ≥ 1 | ≥ 10 |
| 隐私脱敏 | 必须通过 CI 隐私扫描 | 发布前 `python scripts/privacy_scan.py` 自检 |

### CI 校验清单

提交 PR 后，CI 自动检查：
1. **Schema 合规**：Profile JSON 通过 pydantic 模型校验
2. **隐私扫描**：无绝对路径/用户名/邮箱等敏感信息
3. **安全扫描**：无高危快捷键动作（无审批保护的删除/格式化操作）
4. **冒烟测试**：completeness > 0，至少含 1 个可用快捷键或 UIA 元素
5. **重复检测**：与已有 Profile 的 completeness 差异 ≥ 5%

详见 →[18_SoftwareProfile社区共建实施方案](./docs/18_SoftwareProfile社区共建实施方案.md)

---

## Pull Request 流程

### 1. Fork 与分支

```powershell
# Fork 仓库后克隆本地副本
git clone https://github.com/<your-username>/deskpilot.git
cd deskpilot

# 创建功能分支（从 main 分支切出）
git checkout -b feat/your-feature-name
# 或修复 Bug
git checkout -b fix/issue-42-crash-on-startup
```

**分支命名约定**：

| 前缀 | 用途 | 示例 |
|------|------|------|
| `feat/` | 新功能 | `feat/popup-recovery-strategy` |
| `fix/` | Bug 修复 | `fix/uia-element-not-found` |
| `docs/` | 文档变更 | `docs/add-architecture-diagram` |
| `test/` | 测试补充 | `test/safety-guard-coverage` |
| `refactor/` | 重构 | `refactor/perception-engine` |
| `ci/` | CI/CD 变更 | `ci/add-windows-runner` |

### 2. 开发与提交

```powershell
# 开发过程中保持与上游同步
git remote add upstream https://github.com/Sandwich-git/DeskPilot.git
git fetch upstream main
git rebase upstream/main

# 提交（使用语义化提交信息）
git add .
git commit -m "feat(safety): 新增注册表操作为 CRITICAL 风险类型

- 修改 rules.py 将 modify_registry 加入 _CRITICAL_TYPES
- 补充对应单元测试
- 关联设计文档 docs/04 §2.1"
```

**语义化提交格式**：

```
<type>(<scope>): <简短描述>

<可选的详细说明>

<可选：关联信息>
```

常用 `type`：`feat`、`fix`、`docs`、`test`、`refactor`、`ci`、`chore`、`perf`

常用 `scope`：`safety`、`perception`、`profile`、`executor`、`cli`、`mcp`、`eval`、`config`

### 3. 提交前检查清单

- [ ] `ruff check deskpilot tests` 无新增告警
- [ ] `pytest tests/unit -q` 全部通过
- [ ] 新增/修改的代码有对应的单元测试
- [ ] 涉及配置变更的，已在 `config.py` 中添加功能开关
- [ ] 涉及安全敏感操作的，已在 `safety/` 中添加或更新对应规则
- [ ] 代码注释使用中文
- [ ] 新增文件包含 License Header
- [ ] 无硬编码的本地绝对路径
- [ ] 无调试代码残留（`print()`、`breakpoint()`、注释掉的代码块）

### 4. 发起 PR

1. 推送分支到你的 Fork：`git push origin feat/your-feature-name`
2. 在 GitHub 上发起 Pull Request，填写 PR 模板
3. 在 PR 描述中：
   - 清晰说明变更内容和动机
   - 关联相关 Issue（`Closes #42`）
   - 说明测试策略（如何验证改动正确性）
   - 如涉及感知层或安全护栏变更，说明对现有行为的影响

### 5. Review 与合并

- 至少需要 **1 名 Maintainer** 批准后方可合并
- CI 流水线（lint + unit test）必须全部通过
- Review 期间请及时响应评审意见；超过 **14 天**无响应的 PR 将被关闭（可随时重新打开）
- 合并方式：优先使用 **Squash merge** 保持主分支历史整洁

---

## Issue 提交指南

### Bug 报告

使用 `Bug Report` 模板提交，请尽量包含：

- **环境信息**：Windows 版本、Python 版本、DeskPilot 版本
- **复现步骤**：目标应用名称 + 详细操作步骤
- **期望行为 vs 实际行为**
- **日志输出**：`~/.deskpilot/audit/` 下的相关 JSONL 审计日志片段
- **感知层级**：问题发生在 L0 / L1 / L2 哪一层

### 应用兼容性报告

使用 `应用兼容性报告` 模板提交，请包含：

- 应用名称、版本、类型（Win32/WPF/Qt/Electron/Java/自绘 UI）
- 任务描述与执行结果
- UIA 元素可达性情况（如有）

### 功能建议

使用 `Feature Request` 模板提交，请说明：

- 使用场景（你需要操作什么软件、完成什么任务）
- 期望方案
- 替代方案（如有）

---

## 版本发布策略

DeskPilot 遵循 [语义化版本（SemVer）](https://semver.org/) 规范：

| 版本段 | 含义 | 示例 |
|--------|------|------|
| `0.x.y` | 初始开发阶段，API 可能变更 | `0.1.0`（首发）、`0.2.0`（新增感知通道） |
| `1.0.0+` | API 稳定，遵循向后兼容承诺 | 社区验证后的正式版本 |

- **变更日志**：每个版本发布时更新 `CHANGELOG.md`，遵循 [Keep a Changelog](https://keepachangelog.com/) 格式
- **发布节奏**：功能版本（minor）约每 4-6 周发布一次；修复版本（patch）按需发布
- **Roadmap**：在 GitHub Projects 中公开开发计划，社区可追踪进度

---

## 获取帮助

- **文档**：`docs/` 目录包含完整的技术设计文档
- **讨论区**：通过 GitHub Discussions 提问、交流想法
- **安全漏洞**：请通过 `SECURITY.md` 中描述的私有渠道报告，**不要**在公开 Issue 中披露安全漏洞

---

*感谢每一位贡献者！你的参与让 DeskPilot 变得更好。*
