---
name: deskpilot
version: 1.0.0
author: DeskPilot Team
license: Apache-2.0
description: Windows 桌面智能体技能 - 感知/决策/执行/验证全闭环
tags: [desktop, windows, automation, uia]
required_models: [vision]
llm_mode: host_preferred
safety: [dry_run, confirm_mode, audit_log, rate_limit]
---

# DeskPilot Skill

面向 Windows 桌面的智能体技能：对陌生软件运行时探查生成 SoftwareProfile，
基于 Profile 规划并执行操作（点击/输入/快捷键/菜单），含弹窗检测与安全审计。

## 能力

1. desktop_automation：自然语言 → 自动操作任意 UIA 可达的 Windows 桌面软件
2. software_inspection：运行时探查陌生软件，生成结构化 SoftwareProfile

## 环境要求

- Windows 10/11 交互式桌面会话（不可 Session 0）
- Python >= 3.11，已安装 deskpilot 包（`pip install -e .`）
- 无需配置 LLM Key（默认 host_reuse：推理由宿主 Agent 提供；无宿主代答时仅支持规则可解析的任务文案）

## 调用方式

```
python skill/scripts/deskpilot_skill.py --task "<自然语言任务>" [--app <目标软件>] [--mode auto|dry_run|confirm]
python skill/scripts/deskpilot_skill.py --inspect <软件名>
python skill/scripts/deskpilot_skill.py --manifest
```

## 输出

JSON（stdout）：`{success, steps[], audit_log[], profile_used, duration_ms, error}`

## 已知限制

- WinUI 弹层（如 Win11 记事本另存为）内控件不可达
- 画布/自绘区域（如画图绘图区）不可操作
- 任务文案超出规则意图表（另存为/输入/点击）时：宿主 Agent 经 deskpilot_observe/deskpilot_act 代答；CLI 独立场景优雅失败（项目不配置 LLM Key）
