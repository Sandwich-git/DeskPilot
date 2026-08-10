#!/usr/bin/env python
"""Profile 安全扫描工具（CI 集成；docs/18 §4.2）。

扫描维度：
1. 高危快捷键动作（无审批保护的删除/格式化/执行命令操作）
2. 动作类型白名单合规性（远程 Profile 仅允许安全动作模式）
3. 元素数量异常（可能是恶意膨胀攻击 LLM 上下文）

用法：
    python scripts/security_scan.py <profile_dir_or_file> [--strict] [--max-elements N]

退出码：
    0 = 安全检查通过
    1 = 发现安全问题
    2 = 参数错误
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# ── 高危关键词（与 registry.py _HIGH_RISK_KEYWORDS 保持一致）──────────

_HIGH_RISK_KEYWORDS = ("删除", "格式化", "清空", "永久", "drop", "format", "purge")

# ── 危险动作类型前缀（与 registry.py _DANGEROUS_ACTION_PREFIXES 保持一致）
_DANGEROUS_ACTION_PREFIXES = (
    "execute_command", "delete_file", "run:", "exec:", "shell:", "system:",
)

# ── 安全动作白名单（与 registry.py _REMOTE_ACTION_WHITELIST 保持一致）
_SAFE_ACTION_PATTERNS = [
    re.compile(r"^type:.{0,500}$", re.I | re.S),
    re.compile(r"^click$", re.I),
    re.compile(r"^scroll_(up|down)$", re.I),
]

# 标准快捷键模式（key 字段匹配即放行）
_STD_SHORTCUT_RE = re.compile(
    r"^(Ctrl|Alt|Ctrl\+Alt)\+([A-Za-z0-9]|F([1-9]|1[0-2]))$|^(F([1-9]|1[0-2]))$", re.I
)


def _is_safe_action(action: str, key: str = "") -> bool:
    """检查动作是否安全（与 registry.py _is_safe_remote_action 逻辑一致）"""
    if not action or action == "keyboard_shortcut":
        return True
    action_lower = action.lower()
    if any(action_lower.startswith(p) for p in _DANGEROUS_ACTION_PREFIXES):
        return False
    if key and _STD_SHORTCUT_RE.match(key):
        return True
    return any(p.match(action) for p in _SAFE_ACTION_PATTERNS)


def scan_profile(data: dict, max_elements: int = 10000) -> list[str]:
    """扫描单个 Profile JSON，返回安全告警列表"""
    findings = []

    # 元素数量异常检查
    elements = data.get("interactive_elements", [])
    if len(elements) > max_elements:
        findings.append(
            f"  [interactive_elements] 元素数 {len(elements)} 超过上限 {max_elements}"
            f"（可能恶意膨胀攻击）")

    # 快捷键安全检查
    for i, sc in enumerate(data.get("known_shortcuts", [])):
        prefix = f"known_shortcuts[{i}]"
        key = sc.get("key", "")
        action = sc.get("action", "")

        # 高危关键词检查
        if any(kw in (action or "").lower() for kw in _HIGH_RISK_KEYWORDS):
            findings.append(
                f"  [{prefix}] 高危语义: key={key}, action={action[:60]}")

        # 动作白名单检查
        if not _is_safe_action(action, key):
            findings.append(
                f"  [{prefix}] 动作不在白名单: key={key}, action={action[:60]}")

    return findings


def scan_file(path: Path, max_elements: int = 10000) -> list[str]:
    """扫描单个 Profile JSON 文件"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return [f"  [文件解析失败] {path.name}: {e}"]
    findings = scan_profile(data, max_elements)
    if findings:
        return [f"[FILE] {path}"] + findings
    return []


def scan_directory(dir_path: Path, max_elements: int = 10000) -> list[str]:
    """扫描目录下所有 Profile JSON 文件"""
    all_findings = []
    for json_file in sorted(dir_path.rglob("*.json")):
        if json_file.name == "manifest.json":
            continue
        findings = scan_file(json_file, max_elements)
        all_findings.extend(findings)
    return all_findings


def main():
    parser = argparse.ArgumentParser(description="Profile 安全扫描工具（docs/18 §4.2）")
    parser.add_argument("path", help="Profile JSON 文件或目录路径")
    parser.add_argument("--strict", action="store_true",
                        help="严格模式：任何告警即退出码 1")
    parser.add_argument("--max-elements", type=int, default=10000,
                        help="元素数量上限（默认 10000）")
    args = parser.parse_args()

    target = Path(args.path)
    if not target.exists():
        print(f"错误: 路径不存在: {target}", file=sys.stderr)
        sys.exit(2)

    if target.is_file():
        findings = scan_file(target, args.max_elements)
    else:
        findings = scan_directory(target, args.max_elements)

    if findings:
        count = len([f for f in findings if f.startswith('  [')])
        print(f"[WARN] 发现 {count} 项安全问题：")
        for f in findings:
            print(f)
        sys.exit(1 if args.strict else 0)
    else:
        print("[PASS] 安全扫描通过，未发现高危快捷键动作")
        sys.exit(0)


if __name__ == "__main__":
    main()
