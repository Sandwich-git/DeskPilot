"""单测：safety/rules.py 静态风险分级 + 关键词/场景规则（纯逻辑）。"""
from __future__ import annotations

from deskpilot.models import RiskLevel
from deskpilot.safety import rules


def test_static_risk_critical():
    assert rules.classify_static_risk("delete_file") == RiskLevel.CRITICAL
    assert rules.classify_static_risk("execute_command") == RiskLevel.CRITICAL
    assert rules.classify_static_risk("financial_transaction") == RiskLevel.CRITICAL


def test_static_risk_high():
    assert rules.classify_static_risk("write_file") == RiskLevel.HIGH
    assert rules.classify_static_risk("install_software") == RiskLevel.HIGH


def test_static_risk_medium():
    assert rules.classify_static_risk("save_file") == RiskLevel.MEDIUM
    assert rules.classify_static_risk("type_text") == RiskLevel.MEDIUM


def test_static_risk_clipboard_write_is_medium():
    """P0-3：剪贴板写入为全局共享资源副作用，静态分级 MEDIUM"""
    assert rules.classify_static_risk("clipboard_write") == RiskLevel.MEDIUM


def test_static_risk_low_default():
    assert rules.classify_static_risk("click") == RiskLevel.LOW
    assert rules.classify_static_risk("scroll") == RiskLevel.LOW


def test_match_sensitive_irreversible():
    hit = rules.match_sensitive("确定删除该文件吗")
    assert hit is not None and hit[1] == "irreversible"


def test_match_sensitive_financial():
    hit = rules.match_sensitive("确认转账 1000 元")
    assert hit is not None and hit[1] == "financial"


def test_match_sensitive_none():
    assert rules.match_sensitive("打开文件") is None
    assert rules.match_sensitive("") is None


def test_is_sensitive_app():
    assert rules.is_sensitive_app("XX 交易系统")
    assert rules.is_sensitive_app("Windows PowerShell")
    assert not rules.is_sensitive_app("记事本")
    assert not rules.is_sensitive_app("")


def test_risk_from_keyword_category():
    assert rules.risk_from_keyword_category("irreversible") == RiskLevel.CRITICAL
    assert rules.risk_from_keyword_category("financial") == RiskLevel.CRITICAL
    assert rules.risk_from_keyword_category("network") == RiskLevel.HIGH
    assert rules.risk_from_keyword_category("destructive") == RiskLevel.HIGH
