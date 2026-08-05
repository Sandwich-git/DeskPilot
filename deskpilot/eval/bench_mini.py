"""DeskPilot-Bench Mini：评测任务定义 + 判定标准（docs/06 §3 / docs/07 §5.3）。

MVP 收录 15 个代表用例（docs/07 §5.3 E2E-1~5 的可执行子集 + 非记事本陌生软件覆盖），
每条任务含 judge 规格（file_exists / uia_value_contains / task_success /
profile_exists / history_first）。完整 20 任务与 A/B 实验为 Phase 3 扩展。

任务 ID 约定：T1 标准 Win32 / T2 WPF·菜单·快捷键类 / T3 陌生软件探查与 Profile 驱动。
"""
from __future__ import annotations

from typing import Any

# T1 标准 Win32 / T2 WPF/Electron / T3 陌生软件（docs/06 §3.2）
BENCH_MINI_TASKS: list[dict[str, Any]] = [
    {
        "id": "T1-1",
        "tier": "T1",
        "name": "记事本输入",
        "instruction": "在记事本中输入 Hello DeskPilot",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        "judge": {"type": "uia_value_contains", "text": "Hello DeskPilot"},
        "limits": {"max_seconds": 30, "max_steps": 6},
    },
    {
        "id": "T1-7",
        "tier": "T1",
        "name": "引号文本输入",
        "instruction": "在记事本中输入 \"KNOWN_TEXT_77\"",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        "judge": {"type": "uia_value_contains", "text": "KNOWN_TEXT_77"},
        "limits": {"max_seconds": 30, "max_steps": 6},
    },
    {
        "id": "T1-2",
        "tier": "T1",
        "name": "中文文本输入",
        "instruction": "在记事本中输入 你好 DeskPilot",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        "judge": {"type": "uia_value_contains", "text": "你好 DeskPilot"},
        "limits": {"max_seconds": 30, "max_steps": 6},
    },
    {
        "id": "T1-3",
        "tier": "T1",
        "name": "符号文本输入",
        "instruction": "在记事本中输入 A1-B2_C3",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        "judge": {"type": "uia_value_contains", "text": "A1-B2_C3"},
        "limits": {"max_seconds": 30, "max_steps": 6},
    },
    {
        "id": "T1-4",
        "tier": "T1",
        "name": "长文本输入",
        "instruction": "在记事本中输入 DeskPilot-Bench-0123456789",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        "judge": {"type": "uia_value_contains", "text": "DeskPilot-Bench-0123456789"},
        "limits": {"max_seconds": 30, "max_steps": 6},
    },
    {
        "id": "T1-5",
        "tier": "T1",
        "name": "记事本菜单点击",
        "instruction": "在记事本中点击 文件",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        "judge": {"type": "task_success"},
        "limits": {"max_seconds": 30, "max_steps": 6},
    },
    {
        "id": "T1-6",
        "tier": "T1",
        "name": "混合文本输入",
        "instruction": "在记事本中输入 DeskPilot v0.1 评测",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        "judge": {"type": "uia_value_contains", "text": "DeskPilot v0.1 评测"},
        "limits": {"max_seconds": 30, "max_steps": 6},
    },
    {
        "id": "T2-1",
        "tier": "T2",
        "name": "记事本另存为",
        "instruction": "在记事本中输入 BenchMini 并另存为 dp_bench_out.txt",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        # 已知限制（Win11）：记事本另存为为 WinUI 弹层（PopupWindowSiteBridge），
        # 文件名框/保存键 UIA 与键盘均不可达，落盘无法自动化（README §已知限制）。
        # 判定降级为 history_first：验证「另存为」意图命中 Ctrl+Shift+S 快捷键计划（同 IT-2c
        # 口径），不硬断言落盘；待支持传统对话框软件后恢复 file_exists 判定。
        "judge": {"type": "history_first", "action_type": "press_shortcut",
                  "shortcut": "Ctrl+Shift+S"},
        "limits": {"max_seconds": 90, "max_steps": 8},
    },
    {
        "id": "T2-2",
        "tier": "T2",
        "name": "画图点击放大",
        "instruction": "在画图中点击 放大",
        "setup": {"type": "kill_process", "process_name": "mspaint.exe"},
        "judge": {"type": "task_success"},
        "limits": {"max_seconds": 60, "max_steps": 6},
    },
    {
        "id": "T2-3",
        "tier": "T2",
        "name": "记事本另存为（变体）",
        "instruction": "在记事本中输入 BenchVar 并另存为 dp_bench_var.txt",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        "judge": {"type": "history_first", "action_type": "press_shortcut",
                  "shortcut": "Ctrl+Shift+S"},
        "limits": {"max_seconds": 90, "max_steps": 8},
    },
    {
        "id": "T3-1",
        "tier": "T3",
        "name": "陌生软件探查",
        "instruction": "inspect:记事本",
        "judge": {"type": "profile_exists", "app": "记事本"},
        "limits": {"max_seconds": 60, "max_steps": 1},
    },
    {
        "id": "T3-2",
        "tier": "T3",
        "name": "Profile 驱动保存",
        "instruction": "在记事本中输入 Profile Driven 并保存",
        "setup": {"type": "kill_process", "process_name": "notepad.exe"},
        "judge": {"type": "task_success"},
        "limits": {"max_seconds": 60, "max_steps": 8},
    },
    {
        "id": "T3-3",
        "tier": "T3",
        "name": "陌生软件探查（画图）",
        "instruction": "inspect:画图",
        "judge": {"type": "profile_exists", "app": "画图"},
        "limits": {"max_seconds": 90, "max_steps": 1},
    },
    {
        "id": "T3-4",
        "tier": "T3",
        "name": "陌生软件探查（计算器）",
        "instruction": "inspect:计算器",
        # 计算器未运行时由 runner 按 launch 规格拉起（同 CLI inspect 行为）
        "launch": {"command": "calc.exe", "process_name": "CalculatorApp.exe",
                   "title_pattern": "*计算器*"},
        "judge": {"type": "profile_exists", "app": "计算器"},
        "limits": {"max_seconds": 120, "max_steps": 1},
    },
    {
        "id": "T3-5",
        "tier": "T3",
        "name": "重复探查幂等性",
        "instruction": "inspect:记事本",
        "judge": {"type": "profile_exists", "app": "记事本"},
        "limits": {"max_seconds": 60, "max_steps": 1},
    },
]


def load_tasks(suite: str = "mini") -> list[dict[str, Any]]:
    """加载评测任务集；suite=mini 返回代表用例子集"""
    if suite != "mini":
        raise ValueError(f"未知评测集: {suite}（当前仅支持 mini）")
    return [dict(t) for t in BENCH_MINI_TASKS]
