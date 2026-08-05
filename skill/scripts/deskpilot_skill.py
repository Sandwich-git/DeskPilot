"""DeskPilot Skill 脚本入口（SKILL.md 调用；docs/05 §5.1）。

委托 deskpilot.integrations.skill.DeskPilotSkill.run_cli（能力定义单一来源）。
用法见 skill/SKILL.md：
    python skill/scripts/deskpilot_skill.py --task "在记事本中输入 Hello"
    python skill/scripts/deskpilot_skill.py --inspect 画图
"""
from __future__ import annotations

import sys
from pathlib import Path

# 未 pip 安装时回退源码根目录（仓库内直接运行）
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deskpilot.integrations.skill import main  # noqa: E402

if __name__ == "__main__":
    main()
