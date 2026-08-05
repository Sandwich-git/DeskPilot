"""契约检查脚本（docs/09 §3.1/§3.3）。

职责：
1. 遍历全部包执行 import（抓导入错误）
2. 用 inspect.signature 对比公开类方法签名与快照
3. 输出差异报告；--update 重新生成快照

用法：
    python scripts/check_contracts.py            # 检查
    python scripts/check_contracts.py --update   # 更新快照
"""
from __future__ import annotations

import importlib
import inspect
import json
import pkgutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SNAPSHOT_PATH = ROOT / "scripts" / "contracts_snapshot.json"

# 契约文件中的公开类（冻结对象，签名变更需 Coordinator 仲裁）
CONTRACT_MODULES = [
    "deskpilot.models",
    "deskpilot.exceptions",
    "deskpilot.profile.models",
    "deskpilot.config",
]

ALL_PACKAGES = ["deskpilot"]


def collect_signatures() -> dict[str, str]:
    signatures: dict[str, str] = {}
    for mod_name in CONTRACT_MODULES:
        module = importlib.import_module(mod_name)
        for name, obj in inspect.getmembers(module, inspect.isclass):
            if obj.__module__ != mod_name:
                continue
            for m_name, m_obj in inspect.getmembers(obj, inspect.isfunction):
                if m_name.startswith("_"):
                    continue
                try:
                    signatures[f"{mod_name}.{name}.{m_name}"] = str(inspect.signature(m_obj))
                except (ValueError, TypeError):
                    signatures[f"{mod_name}.{name}.{m_name}"] = "<unresolvable>"
    return signatures


def import_all() -> list[str]:
    """遍历导入全部子模块，返回失败列表"""
    failures: list[str] = []
    for pkg_name in ALL_PACKAGES:
        pkg = importlib.import_module(pkg_name)
        for _finder, mod_name, _ispkg in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + "."):
            try:
                importlib.import_module(mod_name)
            except NotImplementedError:
                pass  # 桩文件抛出属正常
            except Exception as e:  # noqa: BLE001
                failures.append(f"{mod_name}: {type(e).__name__}: {e}")
    return failures


def main() -> int:
    update = "--update" in sys.argv

    print("== 导入检查 ==")
    failures = import_all()
    if failures:
        for f in failures:
            print(f"  [FAIL] {f}")
    else:
        print("  [PASS] 全部模块导入成功")

    print("== 契约签名检查 ==")
    current = collect_signatures()
    if update:
        SNAPSHOT_PATH.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"  快照已更新: {SNAPSHOT_PATH}（{len(current)} 个签名）")
        return 0

    if not SNAPSHOT_PATH.exists():
        print("  [WARN] 快照不存在，使用 --update 生成")
        return 0

    snapshot = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    drift = []
    for key, sig in current.items():
        if key not in snapshot:
            drift.append(f"  [NEW]  {key}{sig}")
        elif snapshot[key] != sig:
            drift.append(f"  [DIFF] {key}\n         快照: {snapshot[key]}\n         当前: {sig}")
    for key in snapshot:
        if key not in current:
            drift.append(f"  [GONE] {key}")

    if drift:
        print("  发现契约漂移（需 Coordinator 仲裁）:")
        print("\n".join(drift))
        return 1
    print(f"  [PASS] {len(current)} 个契约签名与快照一致")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
