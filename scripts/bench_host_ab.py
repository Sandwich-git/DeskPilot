"""DeskPilot WAA 宿主驱动 A/B harness（WP3，交互式 PoC）。

被测两臂（同宿主 Qoder、同 instruction 原文、同机同环境）：
- Arm A = 宿主 + deskpilot 能力层（Qoder 经 deskpilot_observe/act 驱动）
- Arm B = 裸 computer-use（Qoder 内置 ComputerUse，截图+坐标）

本脚本负责：setup/teardown（waa_pocket 步骤词表）、机器判定（复用 AutoJudge
waa_state，读真实系统状态）、分臂记录（成功率/步数/token）、A/B 对比报告
+ 「跑通」判据自动检查。任务执行本身由宿主交互式完成（host_reuse，推理在
宿主侧），脚本只在执行前后做环境准备与结果判定。

用法：
    python scripts/bench_host_ab.py list                 # 列出任务与指令原文
    python scripts/bench_host_ab.py setup <task_id>      # 任务前置准备
    python scripts/bench_host_ab.py record <task_id> --arm A \\
        --steps 8 --tokens 1200 [--host-fail] [--note ...]   # 判定+记录+自动恢复
    python scripts/bench_host_ab.py teardown <task_id>   # 手动恢复（一般无需）
    python scripts/bench_host_ab.py report               # A/B 对比 + 判据检查
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deskpilot.eval.judge import _WAA_STATE_GETTERS  # noqa: E402
from deskpilot.eval.judge import judge as auto_judge  # noqa: E402
from deskpilot.eval.waa_pocket import WAA_POCKET_TASKS  # noqa: E402

RECORD_DIR = Path.home() / ".deskpilot" / "recordings"
RESULTS_PATH = RECORD_DIR / "waa_host_ab_results.json"
SESSION_STATE_PATH = RECORD_DIR / "waa_session_state.json"

# Chrome 常见安装位置（本机探测）
_CHROME_CANDIDATES = [
    Path.home() / "AppData/Local/Google/Chrome/Application/chrome.exe",
    Path(r"C:/Program Files/Google/Chrome/Application/chrome.exe"),
    Path(r"C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
]


# ── 基础工具 ────────────────────────────────────────────────────────

def _task_by_id(task_id: str) -> dict:
    for t in WAA_POCKET_TASKS:
        if t["id"] == task_id:
            return t
    raise SystemExit(f"[FAIL] 未知任务: {task_id}")


def _load_results() -> dict:
    if RESULTS_PATH.exists():
        return json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    return {"results": []}


def _save_results(data: dict) -> None:
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                            encoding="utf-8")


def _load_session_state() -> dict:
    if SESSION_STATE_PATH.exists():
        return json.loads(SESSION_STATE_PATH.read_text(encoding="utf-8"))
    return {}


def _save_session_state(state: dict) -> None:
    SESSION_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    SESSION_STATE_PATH.write_text(json.dumps(state, ensure_ascii=False),
                                  encoding="utf-8")


def _find_chrome() -> Path | None:
    for p in _CHROME_CANDIDATES:
        if p.exists():
            return p
    return None


def _kill_process(process_name: str) -> None:
    try:  # pragma: no cover - 依赖真实系统
        subprocess.run(["taskkill", "/F", "/IM", process_name],
                       capture_output=True, text=True, timeout=10)
    except Exception:
        pass


def _launch_detached(args: list[str]) -> None:
    """分离式拉起进程（不阻塞 harness、不继承控制台）。"""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0)  # pragma: no cover
    subprocess.Popen(args, creationflags=flags,  # pragma: no cover
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ── setup / teardown 步骤执行器 ─────────────────────────────────────

def _run_setup_step(step: dict) -> None:
    stype = step.get("type")

    if stype == "write_pages":
        base = Path(step["dir"]).expanduser()
        base.mkdir(parents=True, exist_ok=True)
        for page in step.get("pages", []):
            html = (f"<html><head><title>{page['title']}</title></head>"
                    f"<body>{page['title']}</body></html>")
            (base / page["file"]).write_text(html, encoding="utf-8")
        print(f"[OK] 素材页已写入 {base}")

    elif stype == "launch_chrome_test_profile":
        chrome = _find_chrome()
        if not chrome:  # pragma: no cover - 依赖真实环境
            print("[FAIL] 未找到 Chrome，请先安装")
            return
        udd = str(Path(step["user_data_dir"]).expanduser())
        _launch_detached([str(chrome), f"--user-data-dir={udd}",
                          "--no-first-run", "--no-default-browser-check"])
        print(f"[OK] Chrome 已以隔离 profile 启动: {udd}")

    elif stype == "open_urls":
        chrome = _find_chrome()
        if not chrome:  # pragma: no cover
            print("[FAIL] 未找到 Chrome")
            return
        base = Path(step["dir"]).expanduser()
        udd = str(Path("~/.deskpilot/waa/chrome_profile").expanduser())
        urls = [(base / f).as_uri() for f in step.get("files", [])]
        _launch_detached([str(chrome), f"--user-data-dir={udd}"] + urls)
        print(f"[OK] 已打开 {len(urls)} 个本地页")

    elif stype == "close_tab_by_title":
        # 交互式 PoC：程序化关闭特定标签不可靠，交由操作者手动完成
        print(f"[NEXT] 请手动激活并关闭标签「{step.get('title')}」"
              f"（Ctrl+W），随后开始任务")

    elif stype == "record_state":
        getter = _WAA_STATE_GETTERS.get(step.get("getter", ""))
        value = getter(step) if getter else None
        state = _load_session_state()
        state[step.get("save_as", "")] = {"getter": step.get("getter"),
                                          "value": value}
        _save_session_state(state)
        print(f"[OK] 已记录原始状态 {step.get('save_as')}={value!r}")

    else:  # pragma: no cover
        print(f"[WARN] 未实现的 setup 类型: {stype}")


def _restore_state(getter: str, value) -> None:
    """把 record_state 记录的状态恢复回去（时区/通知）。"""
    try:  # pragma: no cover - 依赖真实系统
        if getter == "system_timezone" and value:
            subprocess.run(["tzutil", "/s", str(value)],
                           capture_output=True, timeout=15)
            print(f"[OK] 时区已恢复: {value}")
        elif getter == "system_notifications_enabled" and value is not None:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion"
                r"\PushNotifications", 0, winreg.KEY_SET_VALUE)
            try:
                winreg.SetValueEx(
                    key, "ToastEnabled", 0,
                    winreg.REG_DWORD, 1 if value else 0)
            finally:
                winreg.CloseKey(key)
            print(f"[OK] 通知开关已恢复: {value}")
        else:
            print(f"[WARN] 无法恢复 {getter}（值 {value!r}）")
    except Exception as e:  # pragma: no cover
        print(f"[WARN] 恢复 {getter} 失败: {e}")


def _run_teardown(task: dict) -> None:
    for step in task.get("teardown") or []:
        stype = step.get("type")
        if stype == "kill_process":
            _kill_process(step.get("process_name", ""))
            print(f"[OK] 已清理 {step.get('process_name')}")
        elif stype == "restore_state":
            state = _load_session_state()
            rec = state.get(step.get("from", "")) or {}
            _restore_state(rec.get("getter", step.get("getter", "")),
                           rec.get("value"))


# ── 子命令 ─────────────────────────────────────────────────────────

def cmd_list(_: argparse.Namespace) -> None:
    for t in WAA_POCKET_TASKS:
        print(f"{t['id']} [{t['app']}] {t['name']} (waa_id={t['waa_id'][:8]}…)")
        print(f"    指令原文: {t['instruction']}")
        print(f"    判定: {t['judge']['getter']} / {t['judge']['match']}")


def cmd_setup(args: argparse.Namespace) -> None:
    task = _task_by_id(args.task_id)
    for step in task.get("setup") or []:
        _run_setup_step(step)
    print(f"[NEXT] 请让宿主按以下指令执行任务（Arm A 用 deskpilot_observe/act，"
          f"Arm B 用裸 ComputerUse），完成后 record：\n    {task['instruction']}")


def cmd_record(args: argparse.Namespace) -> None:
    task = _task_by_id(args.task_id)
    time.sleep(args.settle)  # 等待应用落盘/状态稳定

    class _HostResult:
        def __init__(self, success: bool):
            self.success = success
            self.error = None if success else "宿主自报失败"
            self.history = []

    verdict = auto_judge({"judge": task["judge"]}, _HostResult(args.host_success))
    _run_teardown(task)  # 判定完成后自动恢复环境（时区/通知/关 Chrome）

    data = _load_results()
    data["results"] = [r for r in data["results"]
                       if not (r["id"] == task["id"] and r["arm"] == args.arm)]
    data["results"].append({
        "id": task["id"], "arm": args.arm, "name": task["name"],
        "app": task.get("app", ""),
        "passed": verdict["passed"], "reason": verdict["reason"],
        "judge_type": verdict["judge_type"],
        "steps": args.steps, "tokens_total": args.tokens,
        "host_self_report": args.host_success,
        "note": args.note or "",
        "judged_at": datetime.now().isoformat(timespec="seconds"),
    })
    _save_results(data)
    mark = "PASS" if verdict["passed"] else "FAIL"
    print(f"[{mark}] {task['id']} Arm-{args.arm} | {verdict['reason'] or 'ok'}")
    print(f"[OK] 已记录 → {RESULTS_PATH}")


def cmd_teardown(args: argparse.Namespace) -> None:
    _run_teardown(_task_by_id(args.task_id))


def cmd_report(_: argparse.Namespace) -> None:
    data = _load_results()
    rows = {(r["id"], r["arm"]): r for r in data["results"]}
    ids = sorted({r["id"] for r in data["results"]})
    if not ids:
        print("[FAIL] 暂无记录，请先 record")
        return

    lines = [
        "# WAA 宿主驱动 A/B 对比报告（PoC）",
        "",
        f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}",
        "- Arm A = 宿主 + deskpilot 能力层；Arm B = 裸 computer-use（同宿主受控）",
        "- 判定：AutoJudge waa_state（执行式机器判定，读真实系统状态）",
        "",
        "## 任务级对比",
        "",
        "| ID | 任务 | Arm A | Arm B | A步数 | B步数 | A token | B token |",
        "|----|------|-------|-------|-------|-------|---------|---------|",
    ]
    for tid in ids:
        a, b = rows.get((tid, "A")), rows.get((tid, "B"))
        name = (a or b or {}).get("name", "")
        am = "PASS" if a and a["passed"] else ("FAIL" if a else "-")
        bm = "PASS" if b and b["passed"] else ("FAIL" if b else "-")
        lines.append(
            f"| {tid} | {name} | {am} | {bm} "
            f"| {a['steps'] if a else '-'} | {b['steps'] if b else '-'} "
            f"| {a['tokens_total'] if a else '-'} "
            f"| {b['tokens_total'] if b else '-'} |")

    def _agg(arm: str) -> tuple[int, int, float, float]:
        rs = [r for r in data["results"] if r["arm"] == arm]
        n = len(rs)
        passed = sum(1 for r in rs if r["passed"])
        avg_steps = sum(r.get("steps", 0) for r in rs) / n if n else 0.0
        avg_tokens = sum(r.get("tokens_total") or 0 for r in rs) / n if n else 0.0
        return passed, n, avg_steps, avg_tokens

    pa, na, sa, ta = _agg("A")
    pb, nb, sb, tb = _agg("B")
    lines += [
        "",
        "## 总体统计",
        "",
        "| 指标 | Arm A（宿主+deskpilot） | Arm B（裸 CU） |",
        "|------|------------------------|----------------|",
        f"| 通过率 | {pa}/{na} | {pb}/{nb} |",
        f"| 平均步数 | {sa:.1f} | {sb:.1f} |",
        f"| 平均 token | {ta:.0f} | {tb:.0f} |",
    ]

    # ── 「跑通」判据自动检查 ────────────────────────────────────────
    c1 = all((tid, "A") in rows or (tid, "B") in rows for tid in ids) \
        and all(rows[(tid, arm)]["judge_type"] == "waa_state"
                for tid in ids for arm in ("A", "B") if (tid, arm) in rows)
    c2 = pa + pb > 0 and na > 0 and nb > 0
    c3 = (na and nb) and ((pa / na > pb / nb) or (sa < sb) or (ta < tb))
    lines += [
        "",
        "## 「跑通」判据",
        "",
        f"- [{'x' if c1 else ' '}] 1. 每任务均有 waa_state 机器判定",
        f"- [{'x' if c2 else ' '}] 2. 两臂均出完整数字",
        f"- [{'x' if c3 else ' '}] 3. Arm A 在成功率/步数/token 有可见优势",
        "",
        f"> 结论：{'链路跑通，值得投入扩大' if (c1 and c2 and c3) else '尚未全部满足，继续迭代'}",
    ]
    out = RECORD_DIR / "waa_host_ab_report.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\n报告已保存: {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description="WAA 宿主驱动 A/B harness（WP3）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出任务与指令原文")
    p_setup = sub.add_parser("setup", help="任务前置准备")
    p_setup.add_argument("task_id")
    p_rec = sub.add_parser("record", help="判定并记录（判定后自动恢复环境）")
    p_rec.add_argument("task_id")
    p_rec.add_argument("--arm", choices=["A", "B"], required=True,
                       help="A=宿主+deskpilot，B=裸 ComputerUse")
    p_rec.add_argument("--steps", type=int, required=True, help="动作步数")
    p_rec.add_argument("--tokens", type=int, default=0, help="宿主 token 消耗")
    p_rec.add_argument("--settle", type=float, default=2.0,
                       help="判定前状态稳定等待秒数")
    p_rec.add_argument("--host-fail", dest="host_success",
                       action="store_false", help="宿主自报失败（默认成功）")
    p_rec.set_defaults(host_success=True)
    p_rec.add_argument("--note", default="")
    p_td = sub.add_parser("teardown", help="手动恢复环境")
    p_td.add_argument("task_id")
    sub.add_parser("report", help="A/B 对比报告 + 判据检查")

    args = parser.parse_args()
    {"list": cmd_list, "setup": cmd_setup, "record": cmd_record,
     "teardown": cmd_teardown, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    main()
