"""WAA→DeskPilot 任务规格移植适配器（WP1）。

本模块不执行任务，只承载「移植契约」：
1. WAA task JSON → deskpilot task spec 的字段映射（可溯源、可复述）；
2. setup/teardown 步骤类型词表（WP3 harness 负责真正执行）；
3. waa_state 判定的 getter 注册表（WP2 在 judge.py 中实现各 getter）。

设计原则：PoC 的 5 个任务因判定/环境被本地化改写（D1/D2），不做逐字段机械
转换，而在 waa_pocket.py 中按本映射手工落地；本模块提供映射依据与校验，
便于后续批量移植 WAA 任务时保持一致口径。
"""
from __future__ import annotations

from typing import Any

from deskpilot.eval.waa_pocket import WAA_POCKET_TASKS

# ── 1. WAA → deskpilot 字段映射（移植依据）────────────────────────
# WAA task JSON 字段          deskpilot task spec 字段      说明
WAA_TO_DESKPILOT_MAP: dict[str, str] = {
    "id": "waa_id",            # 原样保留，供溯源
    "instruction": "instruction",  # 原文直传，两臂共用（公平性 docs/13 §5.4）
    "config[type=launch]": "setup[type=launch_*]",  # 拉起应用（本地化变体）
    "config[type=execute]": "setup[type=execute_command]",  # PowerShell/命令
    "config[type=download]": "setup[type=write_pages|write_file]",  # 本地素材替代
    "config[type=chrome_open_tabs]": "setup[type=open_urls]",
    "config[type=chrome_close_tabs]": "setup[type=close_tab_by_title]",
    "evaluator.func": "judge.type",  # 见下方判定映射
    "evaluator.result.type": "judge.getter",  # 结果读取方式 → getter
    "evaluator.expected.rules": "judge.expected",  # 期望值/规则
}

# WAA evaluator.func/result.type → deskpilot waa_state getter 的映射
EVALUATOR_TO_GETTER: dict[str, str] = {
    "exact_match:profile_name": "chrome_profile_name",
    "is_expected_tabs:open_tabs_info": "chrome_open_tab_titles",
    "is_expected_bookmarks:bookmarks": "chrome_bookmark_urls",
    "exact_match:system_notifications": "system_notifications_enabled",
    "exact_match:system_timezone": "system_timezone",
}

# ── 2. setup / teardown 步骤类型词表（WP3 执行）────────────────────
SETUP_TYPES = {
    "launch_chrome_test_profile",  # 以隔离 user-data-dir 拉起 Chrome
    "write_pages",                 # 写入本地 HTML 素材页（离线可复现）
    "open_urls",                   # 在 Chrome 打开指定本地页
    "close_tab_by_title",          # 关闭指定标题标签（构造 reopen 前置态）
    "record_state",                # 记录当前系统状态供 teardown 恢复
    "execute_command",             # 通用 PowerShell 前置命令
    "write_file",                  # 写文件（与 bench_mini 同名复用）
    "kill_process",                # 清理进程（与 bench_mini 同名复用）
}
TEARDOWN_TYPES = {
    "kill_process",      # 关闭目标应用
    "restore_state",     # 恢复 record_state 记录的状态（时区/通知）
}

# ── 3. waa_state 判定 getter 注册表（WP2 实现）────────────────────
# 每个 getter 返回「真实系统状态」，judge 按 match 模式与 expected 比较。
STATE_GETTERS: dict[str, str] = {
    "chrome_profile_name": "读隔离 profile 的 Local State/Preferences 中配置文件名",
    "chrome_open_tab_titles": "UIA 读取 Chrome 各标签页标题（D2 结构化判定）",
    "chrome_bookmark_urls": "读隔离 profile 的 Bookmarks JSON 中书签 URL",
    "system_notifications_enabled": "PowerShell/注册表读系统通知开关（布尔）",
    "system_timezone": "PowerShell [TimeZoneInfo]::Local 读当前时区 ID",
}

# 判定匹配模式
MATCH_MODES = {"exact", "contains", "contains_all"}


def validate_pocket_spec(spec: dict[str, Any]) -> list[str]:
    """校验单条 PoC 任务规格的结构完备性，返回问题清单（空=通过）。"""
    problems: list[str] = []
    for key in ("id", "waa_id", "instruction", "judge"):
        if key not in spec:
            problems.append(f"缺字段 {key}")
    judge = spec.get("judge") or {}
    if judge.get("type") != "waa_state":
        problems.append("judge.type 应为 waa_state")
    else:
        if judge.get("getter") not in STATE_GETTERS:
            problems.append(f"未知 getter: {judge.get('getter')}")
        if judge.get("match") not in MATCH_MODES:
            problems.append(f"未知 match: {judge.get('match')}")
        if "expected" not in judge:
            problems.append("judge 缺 expected")
    for step in spec.get("setup") or []:
        if step.get("type") not in SETUP_TYPES:
            problems.append(f"未知 setup 类型: {step.get('type')}")
    for step in spec.get("teardown") or []:
        if step.get("type") not in TEARDOWN_TYPES:
            problems.append(f"未知 teardown 类型: {step.get('type')}")
    return problems


def validate_all() -> dict[str, list[str]]:
    """校验全部 PoC 任务；返回 {task_id: 问题清单}，仅含有问题的任务。"""
    report: dict[str, list[str]] = {}
    for spec in WAA_POCKET_TASKS:
        problems = validate_pocket_spec(spec)
        if problems:
            report[spec.get("id", "?")] = problems
    return report
