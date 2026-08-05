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
        text = _read_editable_text(spec.get("app_process", ""))
        expected = spec.get("text", "")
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

    return {"passed": False, "judge_type": judge_type,
            "reason": f"未知判定类型: {judge_type}"}


def _read_editable_text(process_name: str = "") -> str | None:
    """读取目标应用编辑区文本（应用无关）；失败返回 None（调用方降级）。

    兼容三类文本容器：Edit（经典 Win32）/ Document（Win11 UWP/WinAppSDK）/
    RichEdit（富文本）。目标窗口选择：前台窗口优先；无前台（非交互会话）
    时回退按进程名/标题定位顶层窗口，避免误降级。
    """
    try:  # pragma: no cover - 依赖真实系统
        import uiautomation as auto

        win = auto.GetForegroundControl()
        if win is None:
            win = _locate_window_control(process_name)
        if win is None:
            return None
        for ctrl in (win.EditControl(searchDepth=8),
                     win.DocumentControl(searchDepth=8),
                     win.Control(ControlType=auto.ControlType.DocumentControl, searchDepth=8)):
            try:
                if ctrl.Exists(maxSearchSeconds=1):
                    pattern = ctrl.GetValuePattern()
                    value = pattern.Value if pattern else ""
                    if not value:
                        value = ctrl.Name or ""
                    return value
            except Exception:
                continue
        return ""
    except Exception as e:
        logger.warning("UIA 读取编辑区文本失败: %s", e)
        return None


def _locate_window_control(process_name: str = ""):
    """无前台窗口时的目标窗口回退定位（UIA RootControl 检索）。"""
    try:  # pragma: no cover - 依赖真实系统
        import uiautomation as auto

        root = auto.GetRootControl()
        if process_name:
            stem = process_name[:-4] if process_name.lower().endswith(".exe") else process_name
            for win in root.GetChildren():
                try:
                    if stem.lower() in (win.Name or "").lower() and win.Name:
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
