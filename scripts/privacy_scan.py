#!/usr/bin/env python
"""Profile 隐私扫描工具（CI 集成 + 发布前自检；docs/18 §4.3）。

扫描维度（对应 sanitize_for_publish 九维度）：
1. 绝对路径（Windows / UNC）
2. Windows 用户名模式（C:\\Users\\xxx）
3. 常见敏感信息（邮箱、手机号、IP 地址）
4. 未清除的经验数据（learned/candidate 计数 > 0）
5. 本机绑定数据（anchor_signature、state_fingerprints）
6. 窗口标题中的用户/机器名
7. UIAElement.name 中的文件路径
8. help_text 未清空
9. page_snapshots 未清空 / vision 标定状态残留

用法：
    python scripts/privacy_scan.py <profile_dir_or_file> [--strict]

退出码：
    0 = 无敏感信息
    1 = 发现敏感信息
    2 = 参数错误
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# ── 敏感模式定义 ──────────────────────────────────────────────────────

_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"]+|\\\\[^\s\"]+")
_USER_DIR_RE = re.compile(r"C:\\Users\\\w+", re.I)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE_RE = re.compile(r"1[3-9]\d{9}")
_IPV4_RE = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")
_TITLE_USER_RE = re.compile(r"[-–—]\s*(\S+@\S+|管理员|Administrator|User\d*)")


def _scan_string(value: str, field_path: str) -> list[str]:
    """扫描单个字符串中的敏感信息，返回告警列表"""
    findings = []
    if _PATH_RE.search(value):
        findings.append(f"  [{field_path}] 绝对路径: {value[:80]}")
    if _USER_DIR_RE.search(value):
        findings.append(f"  [{field_path}] 用户目录: {value[:80]}")
    if _EMAIL_RE.search(value):
        findings.append(f"  [{field_path}] 邮箱地址: {value[:80]}")
    if _PHONE_RE.search(value):
        findings.append(f"  [{field_path}] 手机号: {value[:80]}")
    if _IPV4_RE.search(value):
        findings.append(f"  [{field_path}] IP 地址: {value[:80]}")
    return findings


def scan_profile(data: dict) -> list[str]:
    """扫描单个 Profile JSON，返回告警列表"""
    findings = []

    # #1/#2 launch_method.command 路径
    lm = data.get("launch_method", {})
    cmd = lm.get("command", "")
    if cmd:
        findings.extend(_scan_string(cmd, "launch_method.command"))

    # #3 窗口标题中的用户/机器名
    title = data.get("title_pattern", "")
    if title and _TITLE_USER_RE.search(title):
        findings.append(f"  [title_pattern] 用户/机器名: {title[:80]}")
    if title:
        findings.extend(_scan_string(title, "title_pattern"))

    # #4/#5 UIA 元素
    for i, el in enumerate(data.get("interactive_elements", [])):
        prefix = f"interactive_elements[{i}]"
        name = el.get("name", "")
        if name:
            findings.extend(_scan_string(name, f"{prefix}.name"))
        # #8 help_text 未清空
        ht = el.get("help_text", "")
        if ht:
            findings.append(f"  [{prefix}.help_text] 未清空: {ht[:60]}")
        # #5 anchor_signature 未清空
        if el.get("anchor_signature"):
            findings.append(f"  [{prefix}] anchor_signature 未清空")
        # #9 is_ref_anchor 未重置
        if el.get("is_ref_anchor"):
            findings.append(f"  [{prefix}] is_ref_anchor 未重置")

    # #6/#7 经验数据未清除
    for i, sc in enumerate(data.get("known_shortcuts", [])):
        prefix = f"known_shortcuts[{i}]"
        src = sc.get("source", "")
        if src in ("learned", "candidate"):
            cnt = sc.get("success_count", 0) + sc.get("fail_count", 0)
            if cnt > 0:
                findings.append(
                    f"  [{prefix}] 经验未清除: source={src}, count={cnt}")

    # #7 state_fingerprints
    if data.get("state_fingerprints"):
        findings.append("  [state_fingerprints] 未清空")

    # #6 page_snapshots
    if data.get("page_snapshots"):
        findings.append(f"  [page_snapshots] 未清空（{len(data['page_snapshots'])} 条）")

    # vision 标定状态残留
    if data.get("vision_calibrated"):
        findings.append("  [vision_calibrated] 未重置")

    return findings


def scan_file(path: Path) -> list[str]:
    """扫描单个 Profile JSON 文件"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return [f"  [文件解析失败] {path.name}: {e}"]
    findings = scan_profile(data)
    if findings:
        return [f"[FILE] {path}"] + findings
    return []


def scan_directory(dir_path: Path) -> list[str]:
    """扫描目录下所有 Profile JSON 文件"""
    all_findings = []
    for json_file in sorted(dir_path.rglob("*.json")):
        if json_file.name == "manifest.json":
            continue
        findings = scan_file(json_file)
        all_findings.extend(findings)
    return all_findings


def main():
    parser = argparse.ArgumentParser(description="Profile 隐私扫描工具（docs/18 §4.3）")
    parser.add_argument("path", help="Profile JSON 文件或目录路径")
    parser.add_argument("--strict", action="store_true",
                        help="严格模式：任何告警即退出码 1")
    args = parser.parse_args()

    target = Path(args.path)
    if not target.exists():
        print(f"错误: 路径不存在: {target}", file=sys.stderr)
        sys.exit(2)

    if target.is_file():
        findings = scan_file(target)
    else:
        findings = scan_directory(target)

    if findings:
        count = len([f for f in findings if f.startswith('  [')])
        print(f"[WARN] 发现 {count} 项敏感信息：")
        for f in findings:
            print(f)
        sys.exit(1 if args.strict else 0)
    else:
        print("[PASS] 隐私扫描通过，未发现敏感信息")
        sys.exit(0)


if __name__ == "__main__":
    main()
