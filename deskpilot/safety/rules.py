"""安全静态规则：风险分级 + 敏感关键词黑名单（docs/04 §2.1/§2.2，纯逻辑可单测）。

MVP 安全层核心（SA-C 组）。语义风险 LLM 层（semantic_risk.py）为 Day 8+ 可选。
"""
from __future__ import annotations

from deskpilot.models import RiskLevel

# 静态风险分级（docs/04 §2.1 _classify_risk）
_CRITICAL_TYPES = {"delete_file", "execute_command", "modify_registry",
                   "send_network", "financial_transaction"}
_HIGH_TYPES = {"write_file", "modify_settings", "install_software"}
# clipboard_write（P0-3）：全局共享资源写入，影响范围超出目标应用 → MEDIUM
_MEDIUM_TYPES = {"save_file", "type_text", "close_window", "clipboard_write"}

# 敏感关键词黑名单（docs/04 §2.2 层 1）：(关键词, 风险类别)
SENSITIVE_PATTERNS: list[tuple[str, str]] = [
    ("删除", "irreversible"), ("清空", "irreversible"), ("格式化", "irreversible"),
    ("永久删除", "irreversible"), ("卸载", "irreversible"),
    ("提交订单", "financial"), ("确认转账", "financial"), ("确认支付", "financial"),
    ("发送", "network"), ("分享", "network"),
    ("覆盖", "destructive"), ("重置", "destructive"),
    ("delete", "irreversible"), ("remove", "destructive"), ("submit", "financial"),
]

# 敏感窗口场景（docs/04 §2.2 层 2）
SENSITIVE_APPS = ["交易", "网银", "支付", "注册表编辑器", "cmd", "powershell", "terminal"]


def classify_static_risk(action_type: str) -> RiskLevel:
    """静态风险分级（快路径，docs/04 §2.1）。"""
    if action_type in _CRITICAL_TYPES:
        return RiskLevel.CRITICAL
    if action_type in _HIGH_TYPES:
        return RiskLevel.HIGH
    if action_type in _MEDIUM_TYPES:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW  # click/scroll/read/screenshot 等


def match_sensitive(text: str) -> tuple[str, str] | None:
    """层 1 关键词命中检测；返回 (关键词, 类别) 或 None。"""
    if not text:
        return None
    lowered = text.lower()
    for keyword, category in SENSITIVE_PATTERNS:
        if keyword.lower() in lowered:
            return (keyword, category)
    return None


def is_sensitive_app(window_title: str) -> bool:
    """层 2 敏感窗口场景判定。"""
    if not window_title:
        return False
    lowered = window_title.lower()
    return any(app.lower() in lowered for app in SENSITIVE_APPS)


def risk_from_keyword_category(category: str) -> RiskLevel:
    """关键词类别 → 风险等级（irreversible/financial=CRITICAL，其余 HIGH）。"""
    if category in ("irreversible", "financial"):
        return RiskLevel.CRITICAL
    return RiskLevel.HIGH
