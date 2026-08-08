"""DeskPilot vs Qoder ComputerUse 对比评测 harness（docs/13 P1 竞品臂）。

竞品臂为 Qoder 内置 ComputerUse 子代理（本地桌面操作，非 API），由 Qoder 会话
内逐任务拉起并人工计时；本脚本负责：环境隔离（setup）、机器判定（judge，
复用 AutoJudge 口径）、结果记录（record）、对比报告（report）。

用法：
    python scripts/bench_qoder_cu.py list                      # 列出可比任务与指令
    python scripts/bench_qoder_cu.py setup <task_id>           # 杀目标进程+清理产物
    python scripts/bench_qoder_cu.py judge <task_id> --duration-ms 65000 \\
        [--cu-success/--cu-fail] [--steps N] [--note ...]     # 判定并记录
    python scripts/bench_qoder_cu.py report <deskpilot_report.json>
                                                               # 生成对比 Markdown

可比任务口径（docs/13 §5 公平性）：仅保留机器可判任务——uia_value_contains /
task_success / file_exists（另存为改用落盘断言）；T3 探查类与 history_first
（DeskPilot 内部决策路径断言）对竞品不可比，排除。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deskpilot.eval.bench_mini import BENCH_MINI_TASKS  # noqa: E402

RESULTS_PATH = Path.home() / ".deskpilot" / "recordings" / "qoder_cu_results.json"

# 另存为类任务：CU 臂改用 file_exists 口径（DeskPilot 臂维持 history_first，
# 两臂判定差异在报告中显式标注；默认保存目录为用户 Documents）
CU_JUDGE_OVERRIDE: dict[str, dict] = {
    "T2-1": {"type": "file_exists",
             "path": str(Path.home() / "Documents" / "dp_bench_out.txt")},
    "T2-3": {"type": "file_exists",
             "path": str(Path.home() / "Documents" / "dp_bench_var.txt")},
}
EXCLUDED_TIERS = {"T3"}  # 探查类任务对竞品不可比（DeskPilot 专属能力维度）


def _comparable_tasks() -> list[dict]:
    tasks = []
    for t in BENCH_MINI_TASKS:
        if t["tier"] in EXCLUDED_TIERS:
            continue
        jtype = (t.get("judge") or {}).get("type", "")
        if jtype in ("uia_value_contains", "task_success", "file_exists") \
                or t["id"] in CU_JUDGE_OVERRIDE:
            tasks.append(t)
    return tasks


def _task_by_id(task_id: str) -> dict:
    for t in _comparable_tasks():
        if t["id"] == task_id:
            return t
    raise SystemExit(f"[FAIL] 未知或不可比任务: {task_id}")


def _kill_process(process_name: str) -> int:
    try:
        out = subprocess.run(
            ["taskkill", "/F", "/IM", process_name],
            capture_output=True, text=True, timeout=10)
        return 0 if out.returncode == 0 else 1
    except Exception:
        return 1


def cmd_list(_: argparse.Namespace) -> None:
    for t in _comparable_tasks():
        judge_spec = CU_JUDGE_OVERRIDE.get(t["id"], t.get("judge", {}))
        print(f"{t['id']} [{t['tier']}] {t['name']} | judge={judge_spec.get('type')}")
        print(f"    指令: {t['instruction']}")


def cmd_setup(args: argparse.Namespace) -> None:
    task = _task_by_id(args.task_id)
    setup = task.get("setup") or {}
    if setup.get("type") == "kill_process":
        _kill_process(setup["process_name"])
        print(f"[OK] 已清理 {setup['process_name']}")
    judge_spec = CU_JUDGE_OVERRIDE.get(task["id"], task.get("judge", {}))
    if judge_spec.get("type") == "file_exists":
        p = Path(judge_spec["path"]).expanduser()
        if p.exists():
            p.unlink()
            print(f"[OK] 已清理产物 {p}")
    print(f"[NEXT] 拉起 Qoder ComputerUse，指令原文: {task['instruction']}")


def cmd_judge(args: argparse.Namespace) -> None:
    task = _task_by_id(args.task_id)
    judge_spec = dict(CU_JUDGE_OVERRIDE.get(task["id"], task.get("judge", {})))
    # CU 臂运行期间前台为 IDE/终端 → UIA 读取必须按目标进程显式定位窗口
    if judge_spec.get("type") == "uia_value_contains" and not judge_spec.get("app_process"):
        setup = task.get("setup") or {}
        if setup.get("process_name"):
            judge_spec["app_process"] = setup["process_name"]

    # 构造 AutoJudge 输入：task_success 类用 CU 自报结果；其余按桌面真实状态判
    class _CUResult:
        def __init__(self, success: bool):
            self.success = success
            self.error = None if success else "ComputerUse 自报失败"
            self.history = []

    from deskpilot.eval.judge import judge as auto_judge

    verdict = auto_judge({"judge": judge_spec}, _CUResult(args.cu_success))

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    results = json.loads(RESULTS_PATH.read_text(encoding="utf-8")) \
        if RESULTS_PATH.exists() else {"arm": "qoder_computer_use", "results": []}
    results["results"] = [r for r in results["results"] if r["id"] != task["id"]]
    results["results"].append({
        "id": task["id"], "tier": task["tier"], "name": task["name"],
        "passed": verdict["passed"], "reason": verdict["reason"],
        "judge_type": verdict["judge_type"],
        "duration_ms": args.duration_ms,
        "steps": args.steps if args.steps is not None else -1,
        "cu_self_report": args.cu_success,
        "tokens_total": None,  # ComputerUse 子代理不暴露 usage，按 N/A 记录
        "note": args.note or "",
        "judged_at": datetime.now().isoformat(timespec="seconds"),
    })
    RESULTS_PATH.write_text(json.dumps(results, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    mark = "PASS" if verdict["passed"] else "FAIL"
    print(f"[{mark}] {task['id']} {task['name']} | judge={verdict['judge_type']} "
          f"| {args.duration_ms}ms | {verdict['reason'] or 'ok'}")
    print(f"[OK] 已记录 → {RESULTS_PATH}")


def cmd_report(args: argparse.Namespace) -> None:
    dp = json.loads(Path(args.deskpilot_report).read_text(encoding="utf-8"))
    cu = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    dp_rows = {r["id"]: r for r in dp["results"]}
    cu_rows = {r["id"]: r for r in cu["results"]}

    lines = [
        "# DeskPilot vs Qoder ComputerUse 对比报告（docs/13）",
        "",
        f"- DeskPilot 臂：{dp.get('generated_at', '-')}（A 臂有 Profile，"
        f"{dp.get('runs_per_task', 3)} 次/任务多数投票）",
        f"- Qoder CU 臂：{datetime.now().date()}（单跑，"
        f"{len(cu_rows)} 个可比任务，端到端墙钟计时）",
        "",
        "## 任务级对比",
        "",
        "| ID | 任务 | DeskPilot | Qoder CU | DP 耗时(ms) | CU 耗时(ms) | CU 提速 | 判定口径 |",
        "|----|------|-----------|----------|-------------|-------------|---------|---------|",
    ]
    cu_durs, dp_durs = [], []
    for tid, cr in cu_rows.items():
        dr = dp_rows.get(tid)
        if not dr:
            continue
        dp_mark = "PASS" if dr["passed"] else "FAIL"
        cu_mark = "PASS" if cr["passed"] else "FAIL"
        d_ms, c_ms = dr.get("avg_duration_ms", 0), cr.get("duration_ms", 0)
        delta = f"{(c_ms - d_ms) / c_ms * 100:+.0f}%" if c_ms else "-"
        dp_durs.append(d_ms)
        cu_durs.append(c_ms)
        lines.append(f"| {tid} | {cr['name']} | {dp_mark} | {cu_mark} | {d_ms} "
                     f"| {c_ms} | {delta} | {cr.get('judge_type', '')} |")

    def _stats(durs: list[int]) -> tuple[float, int]:
        if not durs:
            return 0.0, 0
        return sum(durs) / len(durs), sorted(durs)[min(len(durs) - 1,
                                                        int(len(durs) * 0.95))]

    dp_avg, dp_p95 = _stats(dp_durs)
    cu_avg, cu_p95 = _stats(cu_durs)
    dp_pass = sum(1 for tid in cu_rows if dp_rows.get(tid, {}).get("passed"))
    cu_pass = sum(1 for r in cu_rows.values() if r["passed"])
    lines += [
        "",
        "## 总体统计",
        "",
        "| 指标 | DeskPilot | Qoder CU | 说明 |",
        "|------|-----------|----------|------|",
        f"| 通过率（可比任务） | {dp_pass}/{len(cu_rows)} | {cu_pass}/{len(cu_rows)} | 同口径机器判定 |",
        f"| 平均耗时(ms) | {dp_avg:.0f} | {cu_avg:.0f} | CU 为端到端墙钟（含视觉推理往返） |",
        f"| P95 耗时(ms) | {dp_p95} | {cu_p95} | |",
        "| token 成本 | 0（规则+Profile） | N/A（子代理不暴露 usage） | docs/13 §3.1 |",
        "",
        "> 口径说明：DeskPilot 为本地规则+Profile 快路径（D-Arm1，零 token）；"
        "Qoder ComputerUse 为截图驱动视觉子代理；两臂同机、同指令原文、"
        "统一机器判定（另存为类 CU 臂用 file_exists，DeskPilot 臂用 "
        "history_first 判定决策路径，差异如实标注）。",
    ]
    out = RESULTS_PATH.parent / "vs_qoder_cu.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\n报告已保存: {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description="DeskPilot vs Qoder ComputerUse harness")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出可比任务")
    p_setup = sub.add_parser("setup", help="任务前置清理")
    p_setup.add_argument("task_id")
    p_judge = sub.add_parser("judge", help="判定并记录")
    p_judge.add_argument("task_id")
    p_judge.add_argument("--duration-ms", type=int, required=True)
    p_judge.add_argument("--cu-success", action="store_true",
                         help="ComputerUse 自报成功（默认）")
    p_judge.add_argument("--cu-fail", dest="cu_success", action="store_false",
                         help="ComputerUse 自报失败")
    p_judge.set_defaults(cu_success=True)
    p_judge.add_argument("--steps", type=int, default=None)
    p_judge.add_argument("--note", default="")
    p_report = sub.add_parser("report", help="生成对比报告")
    p_report.add_argument("deskpilot_report")

    args = parser.parse_args()
    {"list": cmd_list, "setup": cmd_setup, "judge": cmd_judge,
     "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    main()
