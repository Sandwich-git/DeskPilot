# DeskPilot

Windows 桌面智能体框架 —— 面向陌生软件的「探查 → Profile → 操作 → 验证」黄金链路。
GOAI 比赛 AI INFRA 赛道参赛作品。

## 核心能力

- **陌生软件零配置**：无 Profile 时自动 UIA 探查生成 SoftwareProfile，全程离线
- **Profile 驱动操作**：快捷键 > 菜单路径 > Alt 助记符链 > 元素直点 > 常识快捷键 的路径推理，失败自动切换备选路径
- **通道阶梯兜底**：UIA 不足时沿语义键鼠通道降级（应用族常识快捷键库 / Alt 助记符链 / 剪贴板写入+粘贴），不再只有视觉一条路
- **渐进感知**：L0（截图）/ L1（UIA 融合）毫秒级观测，OmniParser sidecar 可选增强（L2）
- **多信号验证**：像素 / UIA 变化 / 预期元素 / 错误弹窗 / 文本值 加权验证，缺失信号归一化
- **安全护栏**：静态风险分级 + 关键词黑名单 + 可选 LLM 语义判定 + JSONL 审计日志，
  confirm 模式高风险操作需交互审批
- **弹窗处理**：执行后主动检测模态弹窗，错误弹窗触发恢复重试（如文件名消毒）

## 安装

要求：Windows 10/11，Python >= 3.11，交互式桌面会话。

```powershell
pip install uv
uv venv .venv --python 3.11
.venv\Scripts\activate
uv pip install -e ".[dev]"
```

可选依赖组：`[orchestration]`（LangGraph）、`[mcp]`（MCP Server）。

## 快速上手

```powershell
# 环境自检（依赖 / UIA / 截图 / OmniParser / LLM / DPI / 权限）
deskpilot doctor

# 执行任务（黄金链路：目标识别 → Profile 检查/探查 → 推理 → 执行 → 验证 → 重试）
deskpilot run "在记事本中输入 Hello DeskPilot"

# 探查陌生软件生成 Profile
deskpilot inspect Notepad

# 查看已探查的 Profile
deskpilot list-profiles

# Bench Mini 评测（每任务 3 次运行多数投票）
deskpilot benchmark --suite mini --runs 3

# 启动 MCP Server（供 Claude 等 AI 助手经 MCP 协议调用，需 [mcp] 可选组）
deskpilot mcp-serve
```

AgentTeams Skill 入口见 `skill/SKILL.md`（脚本调用：
`python skill/scripts/deskpilot_skill.py --task "..."`）。
完整使用手册（安装/四种产品形态/评测/日志位置/FAQ）：
[docs/11_使用手册.md](docs/11_使用手册.md)

## 测试

```powershell
pytest tests/unit -q              # 单元测试（不依赖真实窗口）
pytest tests -q                   # 全量（含真实 Windows 窗口集成测试）
python scripts/check_contracts.py # 契约签名快照检查
ruff check deskpilot tests        # 代码风格
```

## 项目结构

见 [docs/07_开发实施规划.md](docs/07_开发实施规划.md)（文件级架构 / 依赖 DAG / 排期 / 测试方案）。
设计文档位于 `docs/01-06`，弹窗处理设计见 `docs/10`。

## 已知限制与降级说明

- Win11 记事本「另存为」对话框为 WinUI 弹层（PopupWindowSiteBridge），
  文件名框/保存键 UIA 与键盘均不可达，落盘无法自动化（已文档化，集成测试降级验证推进路径）
- OmniParser sidecar 未启用时 L2 视觉补全跳过（L0/L1 不受影响）
- 剪贴板通道（CLIPBOARD_WRITE）会临时占用全局剪贴板：默认写前备份、操作后恢复，
  可用 `DESKPILOT_CLIPBOARD_RESTORE=false` 关闭恢复；恢复失败仅告警不阻断
- 常识快捷键库与助记符链为启发式兜底（置信度低于 Profile 实测数据），
  误匹配时依赖重试策略切换备选路径；可用 `DESKPILOT_SEMANTIC_CHANNELS_ENABLED=false` 整体关闭
- L0 程序级通道适配器（CLI/文件导入导出/URL Protocol/CDP）与 Alt KeyTips OCR 探查
  为路线图项，当前版本未实现
- LLM 未配置时 L3 决策降级为规则决策，无法解析的任务优雅失败
- MCP Server 已实现（stdio + 6 工具，可选组 [mcp]）；HiClaw 集成保留接口桩（占位/未实现，docs/07 裁剪策略）
- 第三方与模型权重许可声明见 NOTICE.md

## 许可证

Apache 2.0（OmniParser icon_detect 权重为 AGPL-3.0，独立分发，见 NOTICE.md）
