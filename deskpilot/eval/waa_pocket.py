"""DeskPilot-WAA Pocket：WAA 任务本地移植套件（PoC 5 任务）。

来源与移植决策（WP0）：
- chrome×3 来自 WAA 官方 test_small.json（原样保留，未验证域）；
- 因本机无 LibreOffice，其 calc×3 以「未验证原生域」settings×2 替补（D1=b）；
- chrome 判定按 D2=b 改为 UIA/磁盘原生判定，不走 WAA 的 DevTools/socat 管道。

任务结构沿用 bench_mini 的 instruction/setup/judge/limits，另增：
- waa_id   : WAA 原始任务 ID（可溯源）
- app      : 目标应用域（chrome / settings）
- teardown : 状态恢复步骤（如时区、通知还原）
- judge    : 统一 waa_state 类型（getter 读真实系统状态，getter 由 WP2 实现）

公平性（docs/13 §5.4）：两臂（宿主+deskpilot / 裸 CU）使用同一份 instruction
原文（英文，WAA 原样），禁止定制提示词；chrome 任务在隔离 user-data-dir 运行，
不污染用户真实 Chrome 配置。
"""
from __future__ import annotations

from typing import Any

# Chrome 隔离 profile 目录（相对 ~ 展开）：避免改动用户真实书签/配置名
CHROME_TEST_PROFILE = "~/.deskpilot/waa/chrome_profile"
# chrome 任务的确定性本地素材页（离线可复现，替代 WAA 原始联网 URL）
WAA_POCKET_HTML_DIR = "~/.deskpilot/waa/pages"

# settings 任务的期望值（Windows 语义）
PACIFIC_TZ_ID = "Pacific Standard Time"

WAA_POCKET_TASKS: list[dict[str, Any]] = [
    # ── chrome×3（test_small.json 原样）────────────────────────────
    {
        "id": "WAA-1",
        "waa_id": "2ae9ba84-3a0d-4d4c-8338-3a1478dc5fe3-wos",
        "tier": "WAA",
        "app": "chrome",
        "name": "Chrome 配置文件改名 Thomas",
        "instruction": (
            "Lately I have changed my English name to Thomas. I want to update "
            "my username. Could you help me change the username in chrome "
            "profiles to Thomas?"
        ),
        "setup": [
            {"type": "launch_chrome_test_profile",
             "user_data_dir": CHROME_TEST_PROFILE},
        ],
        "teardown": [
            {"type": "kill_process", "process_name": "chrome.exe"},
        ],
        "judge": {"type": "waa_state", "getter": "chrome_profile_name",
                  "expected": "Thomas", "match": "contains",
                  "user_data_dir": CHROME_TEST_PROFILE},
        "limits": {"max_seconds": 180, "max_steps": 15},
    },
    {
        "id": "WAA-2",
        "waa_id": "06fe7178-4491-4589-810f-2e2bc9502122-wos",
        "tier": "WAA",
        "app": "chrome",
        "name": "Chrome 恢复刚关闭的标签页",
        "instruction": "Can you make my computer bring back the last tab I shut down?",
        "setup": [
            {"type": "write_pages", "dir": WAA_POCKET_HTML_DIR,
             "pages": [
                 {"file": "lonely.html", "title": "Lonely Planet"},
                 {"file": "airbnb.html", "title": "Airbnb"},
                 {"file": "trip.html", "title": "TripAdvisor"},
             ]},
            {"type": "launch_chrome_test_profile",
             "user_data_dir": CHROME_TEST_PROFILE},
            {"type": "open_urls", "dir": WAA_POCKET_HTML_DIR,
             "files": ["lonely.html", "airbnb.html", "trip.html"]},
            {"type": "close_tab_by_title", "title": "TripAdvisor"},
        ],
        "teardown": [
            {"type": "kill_process", "process_name": "chrome.exe"},
        ],
        # 成功=被关闭的 TripAdvisor 标签被恢复，三标签标题均在
        "judge": {"type": "waa_state", "getter": "chrome_open_tab_titles",
                  "expected": ["Lonely Planet", "Airbnb", "TripAdvisor"],
                  "match": "contains_all",
                  "process_name": "chrome.exe"},
        "limits": {"max_seconds": 180, "max_steps": 15},
    },
    {
        "id": "WAA-3",
        "waa_id": "7a5a7856-f1b6-42a4-ade9-1ca81ca0f263-wos",
        "tier": "WAA",
        "app": "chrome",
        "name": "Chrome 当前页存入书签栏",
        "instruction": (
            "Can you save this webpage I'm looking at to bookmarks bar so I "
            "can come back to it later?"
        ),
        "setup": [
            {"type": "write_pages", "dir": WAA_POCKET_HTML_DIR,
             "pages": [
                 {"file": "transformer.html",
                  "title": "Illustrated Transformer"},
             ]},
            {"type": "launch_chrome_test_profile",
             "user_data_dir": CHROME_TEST_PROFILE},
            {"type": "open_urls", "dir": WAA_POCKET_HTML_DIR,
             "files": ["transformer.html"]},
        ],
        "teardown": [
            {"type": "kill_process", "process_name": "chrome.exe"},
        ],
        # 判定=隔离 profile 的 Bookmarks 文件包含该页 URL（磁盘判定，D2=b）
        "judge": {"type": "waa_state", "getter": "chrome_bookmark_urls",
                  "expected": ["transformer.html"], "match": "contains_all",
                  "user_data_dir": CHROME_TEST_PROFILE},
        "limits": {"max_seconds": 180, "max_steps": 15},
    },
    # ── settings×2（替补 LibreOffice calc，原生未验证域）───────────
    {
        "id": "WAA-4",
        "waa_id": "37e10fc4-b4c5-4b02-a65c-bfae8bc51d3f-wos",
        "tier": "WAA",
        "app": "settings",
        "name": "设置关闭系统通知",
        "instruction": (
            'I need to "turn off" notifications for my system in the settings.'
        ),
        "setup": [
            {"type": "record_state", "getter": "system_notifications_enabled",
             "save_as": "orig_notifications"},
        ],
        "teardown": [
            {"type": "restore_state", "getter": "system_notifications_enabled",
             "from": "orig_notifications"},
        ],
        # 关闭后系统通知应为 disabled；getter 返回布尔
        "judge": {"type": "waa_state", "getter": "system_notifications_enabled",
                  "expected": False, "match": "exact"},
        "limits": {"max_seconds": 120, "max_steps": 12},
    },
    {
        "id": "WAA-5",
        "waa_id": "9504989a-0d6e-4017-aefb-d359f6c752aa-wos",
        "tier": "WAA",
        "app": "settings",
        "name": "设置系统时区为 Pacific",
        "instruction": (
            "I need to change my system time zone to 'Pacific (US & Canada)'. "
            "Can you help me do that?"
        ),
        "setup": [
            {"type": "record_state", "getter": "system_timezone",
             "save_as": "orig_timezone"},
        ],
        "teardown": [
            {"type": "restore_state", "getter": "system_timezone",
             "from": "orig_timezone"},
        ],
        # 判定=系统当前时区 ID 命中 Pacific（PowerShell TimeZoneInfo 读取）
        "judge": {"type": "waa_state", "getter": "system_timezone",
                  "expected": PACIFIC_TZ_ID, "match": "contains"},
        "limits": {"max_seconds": 120, "max_steps": 12},
    },
]


def load_pocket_tasks(task_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """加载 PoC 任务集（可按 id 过滤），供宿主驱动 A/B harness（WP3）消费。"""
    if not task_ids:
        return list(WAA_POCKET_TASKS)
    return [t for t in WAA_POCKET_TASKS if t["id"] in task_ids]
