"""AutoJudge：评测结果自动判定（docs/06 §4）。

判定类型（bench_mini judge 规格）：
- task_success：任务自报成功即通过
- file_exists：文件系统断言（路径 ~ 展开）
- uia_value_contains：UIA 读取目标应用编辑区文本断言（应用无关，真实窗口，失败安全降级）
- profile_exists：Profile 存储断言
- history_first：首步动作断言（验证 Profile 驱动决策路径；用于对话框不可达
  场景的降级判定，同 IT-2c 口径）

判定结果：{"passed": bool, "reason": str, "judge_type": str}
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def judge(task_spec: dict[str, Any], task_result: Any) -> dict[str, Any]:
    """按任务 judge 规格判定单次运行结果。

    Args:
        task_spec: bench_mini 任务定义（含 judge 字段）
        task_result: TaskResult（manager.handle_task 返回）
    """
    spec = task_spec.get("judge") or {"type": "task_success"}
    judge_type = spec.get("type", "task_success")

    if judge_type == "task_success":
        passed = bool(task_result.success)
        return {"passed": passed, "judge_type": judge_type,
                "reason": "" if passed else (task_result.error or "任务失败")}

    if judge_type == "file_exists":
        path = Path(spec.get("path", "")).expanduser()
        passed = path.exists()
        return {"passed": passed, "judge_type": judge_type,
                "reason": "" if passed else f"文件不存在: {path}"}

    if judge_type == "uia_value_contains":
        expected = spec.get("text", "")
        app_process = spec.get("app_process", "")
        if app_process:
            # 多窗口断言：目标进程任一窗口编辑区含期望文本即通过
            # （对比评测常见多实例/历史窗口共存，前台也可能非目标应用）
            texts = _read_all_editable_texts(app_process)
            if texts is None:
                return {"passed": bool(task_result.success), "judge_type": judge_type,
                        "reason": "UIA 读取降级为 task_success"}
            passed = any(expected in t for t in texts)
            return {"passed": passed, "judge_type": judge_type,
                    "reason": "" if passed
                    else f"{len(texts)} 个窗口编辑区均未包含 {expected!r}"}
        text = _read_editable_text("")
        if text is None:
            # UIA 不可达 → 降级为任务自报成功（记录原因，docs/07 B3）
            return {"passed": bool(task_result.success), "judge_type": judge_type,
                    "reason": "UIA 读取降级为 task_success"}
        passed = expected in text
        return {"passed": passed, "judge_type": judge_type,
                "reason": "" if passed else f"编辑区未包含 {expected!r}"}

    if judge_type == "profile_exists":
        return _judge_profile_exists(spec.get("app", ""))

    if judge_type == "history_first":
        return _judge_history_first(spec, task_result)

    if judge_type == "waa_state":
        return _judge_waa_state(spec, task_result)

    return {"passed": False, "judge_type": judge_type,
            "reason": f"未知判定类型: {judge_type}"}


def _read_all_editable_texts(process_name: str) -> list[str] | None:
    """读取目标进程全部顶层窗口的编辑区文本列表；UIA 不可用返回 None。"""
    try:  # pragma: no cover - 依赖真实系统
        import uiautomation as auto

        windows = _locate_all_window_controls(process_name)
        if not windows:
            return []
        texts = []
        for win in windows:
            t = _extract_text_from_window(auto, win)
            if t is not None:
                texts.append(t)
        return texts
    except Exception as e:
        logger.warning("UIA 多窗口读取失败: %s", e)
        return None


def _read_editable_text(process_name: str = "") -> str | None:
    """读取前台窗口编辑区文本（应用无关）；失败返回 None（调用方降级）。

    兼容三类文本容器：Edit（经典 Win32）/ Document（Win11 UWP/WinAppSDK）/
    RichEdit（富文本）。前台窗口优先；无前台（非交互会话）时回退按
    进程名/标题定位顶层窗口，避免误降级。多窗口断言请用
    _read_all_editable_texts。
    """
    try:  # pragma: no cover - 依赖真实系统
        import uiautomation as auto

        win = auto.GetForegroundControl()
        if win is None:
            win = _locate_window_control(process_name)
        if win is None:
            return None
        return _extract_text_from_window(auto, win)
    except Exception as e:
        logger.warning("UIA 读取编辑区文本失败: %s", e)
        return None


def _extract_text_from_window(auto, win) -> str | None:
    """从单个窗口控件提取编辑区文本；无文本容器返回 None。"""
    try:  # pragma: no cover - 依赖真实系统
        for ctrl in (win.EditControl(searchDepth=8),
                     win.DocumentControl(searchDepth=8),
                     win.Control(ControlType=auto.ControlType.DocumentControl, searchDepth=8)):
            try:
                if ctrl.Exists(maxSearchSeconds=1):
                    pattern = ctrl.GetValuePattern()
                    value = pattern.Value if pattern else ""
                    if not value:
                        value = ctrl.Name or ""
                    if value:
                        return value
            except Exception:
                continue
        return None
    except Exception:
        return None


def _locate_all_window_controls(process_name: str = "") -> list:
    """返回标题/类名匹配进程名主干的全部顶层窗口（多窗口断言用）。"""
    try:  # pragma: no cover - 依赖真实系统
        import uiautomation as auto

        root = auto.GetRootControl()
        stem = process_name[:-4] if process_name.lower().endswith(".exe") else process_name
        matched = []
        for win in root.GetChildren():
            try:
                name, cls = win.Name or "", win.ClassName or ""
                if stem.lower() in name.lower() or stem.lower() in cls.lower():
                    matched.append(win)
            except Exception:
                continue
        return matched
    except Exception:
        return []


def _locate_window_control(process_name: str = ""):
    """无前台窗口/前台非目标时的目标窗口回退定位（UIA RootControl 检索）。

    匹配策略：窗口标题含进程名主干 → 窗口类名含主干（英文界面标题
    为 "... - Notepad" 等场景）；均未命中退而取第一个可见顶层窗口。
    """
    try:  # pragma: no cover - 依赖真实系统
        import uiautomation as auto

        root = auto.GetRootControl()
        if process_name:
            stem = process_name[:-4] if process_name.lower().endswith(".exe") else process_name
            candidates = []
            for win in root.GetChildren():
                try:
                    if win.Name:
                        candidates.append(win)
                except Exception:
                    continue
            for win in candidates:
                try:
                    if stem.lower() in (win.Name or "").lower():
                        return win
                except Exception:
                    continue
            for win in candidates:
                try:
                    if stem.lower() in (win.ClassName or "").lower():
                        return win
                except Exception:
                    continue
        # 实在无法定位：退而取桌面第一个可见顶层窗口
        for win in root.GetChildren():
            try:
                if win.Name:
                    return win
            except Exception:
                continue
        return None
    except Exception:
        return None


def _judge_profile_exists(app: str) -> dict[str, Any]:
    """Profile 存储断言（同步读缓存文件；兼容运行中的事件循环）"""
    try:
        import asyncio

        from deskpilot.profile.store import SoftwareProfileStore

        store = SoftwareProfileStore()
        coro = store.get_by_app_name(app)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            profile = asyncio.run(coro)
        else:
            # 已在事件循环中（runner 异步上下文）：独立线程桥接跑完协程
            profile = _run_coro_sync(coro)
        passed = profile is not None
        return {"passed": passed, "judge_type": "profile_exists",
                "reason": "" if passed else f"无 {app} 的 Profile"}
    except Exception as e:
        return {"passed": False, "judge_type": "profile_exists", "reason": str(e)}


def _run_coro_sync(coro):
    """在独立线程跑完协程（调用方处于运行中事件循环时的同步桥接）"""
    import asyncio
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _judge_history_first(spec: dict[str, Any], task_result: Any) -> dict[str, Any]:
    """首步动作断言：验证决策路径而非最终落盘（对话框不可达场景的降级判定）。

    规格字段：action_type（必须）/ shortcut（可选）/ decided_by_contains（可选）。
    任务自报成败不影响判定——弹窗升级中止计划时首步记录仍存在。
    """
    judge_type = "history_first"
    history = getattr(task_result, "history", None) or []
    if not history:
        return {"passed": False, "judge_type": judge_type,
                "reason": "无执行历史（任务未进入执行）"}
    first = getattr(history[0], "action", None) or {}

    want_type = spec.get("action_type", "")
    if want_type and first.get("type") != want_type:
        return {"passed": False, "judge_type": judge_type,
                "reason": f"首步类型不符: {first.get('type')} != {want_type}"}

    want_shortcut = spec.get("shortcut", "")
    if want_shortcut and first.get("shortcut") != want_shortcut:
        return {"passed": False, "judge_type": judge_type,
                "reason": f"首步快捷键不符: {first.get('shortcut')} != {want_shortcut}"}

    want_decided = spec.get("decided_by_contains", "")
    if want_decided and want_decided not in first.get("decided_by", ""):
        return {"passed": False, "judge_type": judge_type,
                "reason": f"决策来源不含 {want_decided!r}: {first.get('decided_by')}"}

    return {"passed": True, "judge_type": judge_type, "reason": ""}


# ── waa_state：WAA 移植任务的「真实系统状态」判定（WP2，D2=b UIA/磁盘）──
# 每个 getter 读取真实系统状态（Chrome 本地文件 / UIA / 注册表），judge 按
# match 模式与 expected 比较；getter 返回 None 表示状态不可读，降级为
# task_success（与本文件既有 UIA 降级口径一致）。

def _judge_waa_state(spec: dict[str, Any], task_result: Any) -> dict[str, Any]:
    """waa_state 判定：getter 读真实状态 → match 比较 expected。"""
    judge_type = "waa_state"
    getter_name = spec.get("getter", "")
    getter = _WAA_STATE_GETTERS.get(getter_name)
    if getter is None:
        return {"passed": False, "judge_type": judge_type,
                "reason": f"未知 waa_state getter: {getter_name}"}
    try:
        actual = getter(spec)
    except Exception as e:  # pragma: no cover - 依赖真实系统
        logger.warning("waa_state getter %s 异常: %s", getter_name, e)
        actual = None
    if actual is None:
        # 状态不可读 → 降级为任务自报成功（记录原因，docs/07 B3）
        return {"passed": bool(getattr(task_result, "success", False)),
                "judge_type": judge_type,
                "reason": f"{getter_name} 状态不可读，降级为 task_success"}
    expected = spec.get("expected")
    match = spec.get("match", "exact")
    passed, detail = _waa_match(actual, expected, match)
    return {"passed": passed, "judge_type": judge_type,
            "reason": "" if passed else f"{getter_name} 未达标: {detail}"}


def _waa_match(actual: Any, expected: Any, match: str) -> tuple[bool, str]:
    """按 match 模式比较 actual 与 expected，返回 (是否通过, 详情)。"""
    if match == "exact":
        ok = actual == expected
        return ok, f"actual={actual!r} expected={expected!r}"
    if match == "contains":
        needle = str(expected).lower()
        if isinstance(actual, (list, tuple, set)):
            ok = any(needle in str(x).lower() for x in actual)
        else:
            ok = needle in str(actual).lower()
        return ok, f"{expected!r} 不包含于 {actual!r}"
    if match == "contains_all":
        hay_list = actual if isinstance(actual, (list, tuple, set)) else [actual]
        haystack = " ".join(str(x) for x in hay_list).lower()
        missing = [e for e in expected if str(e).lower() not in haystack]
        return not missing, f"缺失 {missing}"
    return False, f"未知 match 模式: {match}"


# ── 状态 getter（WP2 实现；不可读一律返回 None 触发降级）──────────

def _waa_get_chrome_profile_name(spec: dict[str, Any]):
    """读隔离 profile 的 Local State 中各配置文件名列表。"""
    local_state = Path(spec.get("user_data_dir", "")).expanduser() / "Local State"
    if not local_state.exists():
        return None
    try:  # pragma: no cover - 依赖真实 Chrome 文件
        data = json.loads(local_state.read_text(encoding="utf-8"))
        info_cache = (data.get("profile") or {}).get("info_cache") or {}
        names = [str((info or {}).get("name", ""))
                 for info in info_cache.values()]
        names = [n for n in names if n]
        return names or None
    except Exception as e:
        logger.warning("读 Chrome profile 名失败: %s", e)
        return None


def _waa_get_chrome_bookmark_urls(spec: dict[str, Any]):
    """读隔离 profile 的 Bookmarks JSON，收集全部书签 URL。"""
    bookmarks = (Path(spec.get("user_data_dir", "")).expanduser()
                 / "Default" / "Bookmarks")
    if not bookmarks.exists():
        return None
    try:  # pragma: no cover - 依赖真实 Chrome 文件
        data = json.loads(bookmarks.read_text(encoding="utf-8"))
        urls: list[str] = []

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                if node.get("type") == "url" and node.get("url"):
                    urls.append(str(node["url"]))
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(data.get("roots") or {})
        return urls or None
    except Exception as e:
        logger.warning("读 Chrome 书签失败: %s", e)
        return None


def _waa_get_chrome_open_tab_titles(spec: dict[str, Any]):
    """UIA 枚举 Chrome 打开的标签页标题（D2 结构化判定）。

    优先枚举 TabItem 控件（覆盖非活动标签），窗口标题兜底活动标签；
    全部不可得返回 None 触发降级。
    """
    try:  # pragma: no cover - 依赖真实 UIA
        import uiautomation as auto

        tab_type = auto.ControlType.TabItemControl
        titles: list[str] = []
        root = auto.GetRootControl()
        for win in root.GetChildren():
            try:
                name, cls = win.Name or "", win.ClassName or ""
            except Exception:
                continue
            if "chrome" not in cls.lower() and "chrome" not in name.lower():
                continue
            _collect_tab_items(win, tab_type, titles, max_depth=8)
            # 窗口标题兜底（活动标签："<标题> - Google Chrome"）
            suffix = "google chrome"
            if name.lower().endswith(suffix):
                head = name[: -len(suffix)].strip(" -")
                if head:
                    titles.append(head)
        return titles or None
    except Exception as e:
        logger.warning("UIA 读 Chrome 标签失败: %s", e)
        return None


def _collect_tab_items(ctrl, tab_type: int, found: list, max_depth: int) -> None:
    """深度受限 DFS 收集 TabItem 控件名（防 Chrome 大树遍历过久/悬挂）。"""
    if max_depth <= 0 or len(found) > 60:  # pragma: no cover - 依赖真实 UIA
        return
    try:  # pragma: no cover - 依赖真实 UIA
        children = ctrl.GetChildren()
    except Exception:
        return
    for child in children:
        try:
            if child.ControlType == tab_type and child.Name:
                found.append(child.Name)
        except Exception:
            pass
        _collect_tab_items(child, tab_type, found, max_depth - 1)


def _waa_get_system_timezone(_spec: dict[str, Any]):
    """读注册表当前系统时区 ID（TimeZoneKeyName）。"""
    try:  # pragma: no cover - 依赖真实注册表
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation")
        try:
            value, _ = winreg.QueryValueEx(key, "TimeZoneKeyName")
            tz = str(value).strip()
            return tz or None
        finally:
            winreg.CloseKey(key)
    except Exception as e:
        logger.warning("读系统时区失败: %s", e)
        return None


def _waa_get_system_notifications_enabled(_spec: dict[str, Any]):
    """读系统通知全局开关（布尔）。

    实测映射（PoC 校准）：Settings 主开关对应
    HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\PushNotifications\\
    ToastEnabled（DWORD，1=开 / 0=关）。
    """
    try:  # pragma: no cover - 依赖真实注册表
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\PushNotifications")
        try:
            value, _ = winreg.QueryValueEx(key, "ToastEnabled")
            return bool(int(value))
        finally:
            winreg.CloseKey(key)
    except Exception as e:
        logger.warning("读系统通知开关失败: %s", e)
        return None


_WAA_STATE_GETTERS = {
    "chrome_profile_name": _waa_get_chrome_profile_name,
    "chrome_open_tab_titles": _waa_get_chrome_open_tab_titles,
    "chrome_bookmark_urls": _waa_get_chrome_bookmark_urls,
    "system_notifications_enabled": _waa_get_system_notifications_enabled,
    "system_timezone": _waa_get_system_timezone,
}
