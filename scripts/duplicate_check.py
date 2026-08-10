#!/usr/bin/env python
"""Profile 重复检测工具（CI 集成；docs/18 §3.4）。

检测新提交 Profile 是否与已有条目高度重复：
1. process_name 完全相同
2. completeness 差异 < 5%（可能是同一软件的低质量重复提交）

用法：
    python scripts/duplicate_check.py <new_profiles_dir> <manifest.json> [--threshold PCT]

退出码：
    0 = 无重复
    1 = 发现重复
    2 = 参数错误
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _key_of(process_name: str) -> str:
    """进程名归一化键"""
    return (process_name or "").strip().lower()


def check_duplicates(
    new_profiles_dir: Path,
    manifest_path: Path,
    threshold: float = 0.05,
) -> list[str]:
    """检测新 Profile 与已有 manifest 条目的重复度"""
    findings = []

    # 加载已有 manifest
    if not manifest_path.exists():
        return []  # 无 manifest 说明首次提交，无重复
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return []

    existing = {}
    for entry in manifest:
        key = _key_of(entry.get("process_name", ""))
        if key:
            existing[key] = entry

    # 扫描新 Profile
    for json_file in sorted(new_profiles_dir.rglob("*.json")):
        if json_file.name == "manifest.json":
            continue
        try:
            data = json.loads(json_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        key = _key_of(data.get("process_name", ""))
        if not key or key not in existing:
            continue
        new_comp = data.get("completeness", 0)
        old_comp = existing[key].get("completeness", 0)
        diff = abs(new_comp - old_comp)
        if diff < threshold:
            findings.append(
                f"  [{json_file.name}] process_name={key} "
                f"completeness diff={diff:.1%} (new={new_comp:.2f} vs "
                f"existing={old_comp:.2f})"
            )

    return findings


def main():
    parser = argparse.ArgumentParser(
        description="Profile 重复检测工具（docs/18 §3.4）")
    parser.add_argument("profiles_dir", help="新提交的 Profile 目录")
    parser.add_argument("manifest", help="已有 manifest.json 路径")
    parser.add_argument("--threshold", type=float, default=0.05,
                        help="completeness 差异阈值（默认 0.05 即 5%%）")
    args = parser.parse_args()

    profiles_dir = Path(args.profiles_dir)
    manifest_path = Path(args.manifest)
    if not profiles_dir.exists():
        print(f"Error: profiles dir not found: {profiles_dir}", file=sys.stderr)
        sys.exit(2)

    findings = check_duplicates(profiles_dir, manifest_path, args.threshold)
    if findings:
        print(f"[WARN] {len(findings)} duplicate profiles detected:")
        for f in findings:
            print(f)
        sys.exit(1)
    else:
        print("[PASS] No duplicate profiles detected")
        sys.exit(0)


if __name__ == "__main__":
    main()
