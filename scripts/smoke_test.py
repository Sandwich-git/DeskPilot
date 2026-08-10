#!/usr/bin/env python
"""Profile 冒烟测试工具（CI 集成；docs/18 §3.2）。

基础完整性检查：
1. schema_version 合规（major 版本为 1）
2. completeness > 0
3. 至少含 1 个可用快捷键或 UIA 元素
4. process_name 非空
5. app_name 非空

用法：
    python scripts/smoke_test.py <profile_dir_or_file> [--strict]

退出码：
    0 = 冒烟测试通过
    1 = 发现不合规 Profile
    2 = 参数错误
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def validate_profile(data: dict) -> list[str]:
    """校验单个 Profile JSON，返回告警列表"""
    findings = []

    # schema_version 合规
    sv = data.get("schema_version", "")
    if not sv or not sv.split(".")[0].isdigit():
        findings.append(f"  [schema_version] 缺失或无效: {sv}")
    elif sv.split(".")[0] != "1":
        findings.append(f"  [schema_version] major 版本不兼容: {sv}")

    # process_name 非空
    if not data.get("process_name", "").strip():
        findings.append("  [process_name] 为空")

    # app_name 非空
    if not data.get("app_name", "").strip():
        findings.append("  [app_name] 为空")

    # completeness > 0
    comp = data.get("completeness", 0)
    if comp <= 0:
        findings.append(f"  [completeness] 为 0 或负值: {comp}")

    # 至少含 1 个可用快捷键或 UIA 元素
    shortcuts = data.get("known_shortcuts", [])
    elements = data.get("interactive_elements", [])
    available_shortcuts = [s for s in shortcuts if s.get("is_available", True)]
    if not available_shortcuts and not elements:
        findings.append("  [coverage] 无可用快捷键且无 UIA 元素")

    return findings


def check_file(path: Path) -> list[str]:
    """检查单个 Profile JSON 文件"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return [f"  [parse] 解析失败: {path.name}: {e}"]
    findings = validate_profile(data)
    if findings:
        return [f"[FILE] {path}"] + findings
    return []


def check_directory(dir_path: Path) -> list[str]:
    """检查目录下所有 Profile JSON 文件"""
    all_findings = []
    for json_file in sorted(dir_path.rglob("*.json")):
        if json_file.name == "manifest.json":
            continue
        findings = check_file(json_file)
        all_findings.extend(findings)
    return all_findings


def main():
    parser = argparse.ArgumentParser(description="Profile 冒烟测试工具（docs/18 §3.2）")
    parser.add_argument("path", help="Profile JSON 文件或目录路径")
    parser.add_argument("--strict", action="store_true",
                        help="严格模式：任何告警即退出码 1")
    args = parser.parse_args()

    target = Path(args.path)
    if not target.exists():
        print(f"Error: path not found: {target}", file=sys.stderr)
        sys.exit(2)

    if target.is_file():
        findings = check_file(target)
    else:
        findings = check_directory(target)

    if findings:
        count = len([f for f in findings if f.startswith("  [")])
        print(f"[WARN] {count} smoke test failures:")
        for f in findings:
            print(f)
        sys.exit(1 if args.strict else 0)
    else:
        print("[PASS] Smoke test passed")
        sys.exit(0)


if __name__ == "__main__":
    main()
