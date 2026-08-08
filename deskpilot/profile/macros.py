"""macros：动作前置条件库与宏模板（v1.3 PTrade 整改批次，P-12）。

把 PTrade 实测中"运行时试错才知道"的焦点/状态语义固化为可复用知识：
- DEFAULT_PRECONDITIONS：动作意图 → 前置条件清单（宿主/operator 规划时参考）
- expand_macro：宏意图 → 原子动作序列（旧形态，UIA 定位，兼容保留）
- expand_macro_batch（v1.4 O2）：宏意图 → 批动作序列（anchor_ref 锚点引用
  + locate 取证动态步骤），对自绘 UI 可用，由 BatchRunner/act_batch 消费

纯数据/纯函数模块，无系统依赖，可确定性单测。宏展开产出的步骤与
operator._run_action_sequence 兼容（list[Action] 计划口径）。
"""
from __future__ import annotations

from typing import Optional

from deskpilot.models import Action, ActionType

# 动作前置条件库（P-12）：意图 → 条件标识清单。
# 条件语义：
# - filebrowser_focus：文件面板持有焦点（键盘快捷键作用于文件面板）
# - item_selected：目标条目在文件面板中被选中
# - page:<页名>：需处于指定页（page_context 口径）
# - editor_focus：编辑器持有焦点
DEFAULT_PRECONDITIONS: dict[str, list[str]] = {
    "rename_file": ["filebrowser_focus", "item_selected"],
    "create_file": ["page:launcher_or_filebrowser"],
    "delete_file": ["filebrowser_focus", "item_selected"],
    "run_notebook": ["editor_focus"],
    # 中文意图别名（宿主任务文本常见表述，与英文键同条件）
    "重命名": ["filebrowser_focus", "item_selected"],
    "重命名文件": ["filebrowser_focus", "item_selected"],
    "新建文件": ["page:launcher_or_filebrowser"],
    "删除文件": ["filebrowser_focus", "item_selected"],
}


def preconditions_for(intent: str,
                      profile_preconditions: Optional[dict] = None) -> list[str]:
    """意图 → 前置条件（Profile 内沉淀优先，缺省查内置库；小写宽松匹配）"""
    key = (intent or "").strip().lower()
    if profile_preconditions:
        for k, v in profile_preconditions.items():
            if k.lower() == key:
                return list(v)
    for k, v in DEFAULT_PRECONDITIONS.items():
        if k == key or k in key or key in k:
            return list(v)
    return []


def expand_macro(intent: str, params: Optional[dict] = None) -> list[Action]:
    """宏意图 → 原子动作序列；未知宏返回空列表。

    支持的宏：
    - rename_file：params={"item_name": 条目锚点名, "new_name": 新文件名}
      展开为 [点击条目 → F2 → 键盘键入新名 → Enter]（PTrade/JupyterLab 实测流程）
    - create_file_from_launcher：params={"tile_anchor": 启动页卡片锚点名}
      展开为 [点击卡片]（创建后由宿主决定后续）
    """
    params = params or {}
    key = (intent or "").strip().lower()
    summary = params.get("task_summary", intent)

    if key in ("rename_file", "重命名文件", "重命名"):
        item = params.get("item_name", "")
        new_name = params.get("new_name", "")
        if not new_name:
            return []
        steps: list[Action] = []
        if item:
            steps.append(Action(type=ActionType.CLICK, target=item,
                                target_element_name=item,
                                task_summary=summary))
        steps.append(Action(type=ActionType.PRESS_SHORTCUT, shortcut="F2",
                            target="重命名", task_summary=summary))
        steps.append(Action(type=ActionType.TYPE_TEXT, target="重命名输入框",
                            params={"text": new_name, "method": "keyboard"},
                            task_summary=summary))
        steps.append(Action(type=ActionType.PRESS_SHORTCUT, shortcut="Enter",
                            target="确认重命名", task_summary=summary))
        return steps

    if key in ("create_file_from_launcher", "启动页新建文件"):
        tile = params.get("tile_anchor", "")
        if not tile:
            return []
        return [Action(type=ActionType.CLICK, target=tile,
                       target_element_name=tile, task_summary=summary)]

    return []


# ── v1.4 批形态宏（O2：anchor_ref + locate 动态步骤，自绘 UI 可用）──

MACRO_BATCHES: dict[str, list[dict]] = {
    # 重命名：locate 选中行（动态）→ 点击 → F2 → 键入新名 → 确认
    "rename_file": [
        {"type": "locate", "strategy": "selected_row", "panel": "file_browser",
         "bind_to": "ROW"},
        {"type": "click_xy", "target": "选中条目", "xy": "$ROW.center"},
        {"type": "press_shortcut", "target": "重命名", "shortcut": "F2"},
        {"type": "type_text", "target": "重命名输入框",
         "params": {"text": "$new_name", "method": "keyboard"}},
        {"type": "press_shortcut", "target": "确认重命名", "shortcut": "Enter"},
    ],
    # 启动页新建文本文件：文件面板"+" → 文本文件卡（锚点引用，漂移免疫）
    "create_file_from_launcher": [
        {"type": "click_xy", "anchor_ref": "研究页-文件面板新建按钮"},
        {"type": "click_xy", "anchor_ref": "研究页-新建文本文件",
         "expected_effect": {"type": "tab_count_changed", "mode": "best_effort"}},
    ],
}


def expand_macro_batch(intent: str, params: Optional[dict] = None) -> list[dict]:
    """宏意图 → 批动作序列（v1.4 O2）；未知宏返回空列表。

    params 提供变量值（如 new_name），替换步骤中 "$name" 占位；
    缺必需变量（如 rename_file 无 new_name）时返回空列表。
    """
    from deskpilot.profile.learning import apply_vars

    params = params or {}
    key = (intent or "").strip().lower()
    alias = {"重命名文件": "rename_file", "重命名": "rename_file",
             "启动页新建文件": "create_file_from_launcher"}
    key = alias.get(key, key)
    steps = MACRO_BATCHES.get(key)
    if steps is None:
        return []
    steps = apply_vars([dict(s) for s in steps], params)
    # 必需变量缺失检查：仍含 "$变量"（非绑定引用）视为缺失
    for step in steps:
        for v in (step.get("params") or {}).values():
            if isinstance(v, str) and v.startswith("$") and "." not in v:
                return []
    return steps
