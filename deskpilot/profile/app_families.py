"""软件族识别 + 常识快捷键库（P0-2 通道化改造，docs/02 通道阶梯 C 组）。

职责：
- detect_family：按进程名/窗口类/标题关键词将目标软件归入应用族
- COMMON_SHORTCUTS：各应用族的通用快捷键常识（与 UIA 探查无关，
  探查失败/Profile 缺失时的语义键鼠兜底来源）

设计约束：
- 本模块不依赖 planner/consumer（被 planner 单向引用，避免循环导入）
- 常识条目是「启发式」，置信度低于 Profile 实测快捷键，planner 中作为
  最末档兜底（method="common_shortcut"），误匹配时由 RetryStrategy 切换
"""
from __future__ import annotations

# ── 应用族常量 ──────────────────────────────────────────────────────

UNKNOWN = "unknown"
BROWSER = "browser"
EDITOR = "editor"
OFFICE = "office"
CHAT = "chat"
IMAGE_EDITOR = "image_editor"
FILE_MANAGER = "file_manager"

# 族判定规则：(族, 进程名/窗口类/标题关键词集合)；按顺序匹配，先到先得
_FAMILY_RULES: list[tuple[str, tuple[str, ...]]] = [
    (BROWSER, ("chrome", "msedge", "firefox", "iexplore", "brave", "opera", "vivaldi")),
    (OFFICE, ("winword", "excel", "powerpnt", "wps", "wpp")),
    (CHAT, ("wechat", "weixin", "qq", "dingtalk", "teams", "slack",
            "telegram", "feishu", "lark", "wxwork")),
    (IMAGE_EDITOR, ("mspaint", "photoshop", "gimp", "figma")),
    (EDITOR, ("notepad", "wordpad", "code", "devenv", "sublime",
              "idea", "pycharm", "gvim")),
    (FILE_MANAGER, ("explorer", "everything", "totalcmd", "xyplorer")),
]

# ── 常识快捷键库（保守通用集；不含应用私有快捷键，那属于 Profile 职责）──

COMMON_SHORTCUTS: dict[str, list[tuple[str, str]]] = {
    EDITOR: [
        ("Ctrl+N", "新建"), ("Ctrl+O", "打开"), ("Ctrl+S", "保存"),
        ("Ctrl+Shift+S", "另存为"), ("Ctrl+W", "关闭"),
        ("Ctrl+Z", "撤销"), ("Ctrl+Y", "重做"), ("Ctrl+A", "全选"),
        ("Ctrl+C", "复制"), ("Ctrl+X", "剪切"), ("Ctrl+V", "粘贴"),
        ("Ctrl+F", "查找"), ("Ctrl+H", "替换"), ("Ctrl+P", "打印"),
    ],
    OFFICE: [
        ("Ctrl+N", "新建"), ("Ctrl+O", "打开"), ("Ctrl+S", "保存"),
        ("Ctrl+Shift+S", "另存为"), ("Ctrl+Z", "撤销"), ("Ctrl+Y", "重做"),
        ("Ctrl+A", "全选"), ("Ctrl+C", "复制"), ("Ctrl+X", "剪切"),
        ("Ctrl+V", "粘贴"), ("Ctrl+F", "查找"), ("Ctrl+P", "打印"),
        ("Ctrl+B", "加粗"), ("Ctrl+I", "倾斜"), ("Ctrl+U", "下划线"),
    ],
    BROWSER: [
        ("F5", "刷新"), ("Ctrl+T", "新建标签页"), ("Ctrl+W", "关闭标签页"),
        ("Ctrl+L", "地址栏"), ("Ctrl+D", "添加书签"), ("Ctrl+H", "历史记录"),
        ("Ctrl+F", "页面查找"), ("Ctrl+Shift+T", "恢复关闭的标签页"),
    ],
    IMAGE_EDITOR: [
        ("Ctrl+N", "新建"), ("Ctrl+O", "打开"), ("Ctrl+S", "保存"),
        ("Ctrl+Z", "撤销"), ("Ctrl+Y", "重做"), ("Ctrl+A", "全选"),
        ("Ctrl+C", "复制"), ("Ctrl+V", "粘贴"),
    ],
    CHAT: [
        ("Ctrl+F", "查找"),
    ],
    FILE_MANAGER: [
        ("F5", "刷新"), ("F2", "重命名"), ("Ctrl+C", "复制"),
        ("Ctrl+X", "剪切"), ("Ctrl+V", "粘贴"), ("Alt+Up", "返回上级目录"),
    ],
}


def detect_family(process_name: str = "", window_class: str = "",
                  title: str = "") -> str:
    """进程名/窗口类/标题关键词 → 应用族；无命中返回 UNKNOWN。

    匹配口径：小写子串匹配；三处线索合并为一段文本一次扫描，
    避免同一关键词在多字段重复规则。
    """
    haystack = " ".join(filter(None, (process_name, window_class, title))).lower()
    if not haystack:
        return UNKNOWN
    for family, keywords in _FAMILY_RULES:
        if any(kw in haystack for kw in keywords):
            return family
    return UNKNOWN


def common_shortcuts_for(family: str) -> list[tuple[str, str]]:
    """族 → 常识快捷键列表 [(key, action)]；未知族返回空列表"""
    return list(COMMON_SHORTCUTS.get(family, []))
