"""A/B 对比报告生成（docs/06 §5：有/无 Profile 对比实验）。

用法：
    python scripts/bench_ab_compare.py <report_with_profile.json> <report_without_profile.json> [-o 输出路径]

输入：两份 BenchmarkRunner 报告 JSON（profile_mode=on / off）。
输出：对比 Markdown 报告（默认写到 A 报告同目录 ab_comparison.md），
含任务级成功率/耗时/加速比与总体统计，供初赛提交材料引用。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _load(path: str) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if "results" not in data:
        raise ValueError(f"非法报告文件（缺 results）: {path}")
    return data


def _by_id(report: dict) -> dict[str, dict]:
    return {r["id"]: r for r in report["results"]}


def _fmt_delta(a_ms: int, b_ms: int) -> str:
    """耗时对比表述：正数表示 Profile 加速百分比"""
    if b_ms <= 0:
        return "-"
    delta = (b_ms - a_ms) / b_ms * 100
    return f"{delta:+.0f}%"


def build_markdown(rep_a: dict, rep_b: dict) -> str:
    """生成对比 Markdown（A=有 Profile，B=无 Profile）"""
    ids = [r["id"] for r in rep_a["results"]]
    rows_a, rows_b = _by_id(rep_a), _by_id(rep_b)

    lines = [
        "# DeskPilot-Bench Mini · A/B 对比报告（有/无 Profile）",
        "",
        f"- A 臂（有 Profile）：{rep_a.get('generated_at', '-')}，"
        f"{rep_a['runs_per_task']} 次/任务多数投票",
        f"- B 臂（无 Profile）：{rep_b.get('generated_at', '-')}，"
        f"{rep_b['runs_per_task']} 次/任务多数投票",
        "",
        "## 任务级对比",
        "",
        "| ID | 任务 | A 结果 | B 结果 | A 耗时(ms) | B 耗时(ms) | 耗时变化 |",
        "|----|------|--------|--------|-----------|-----------|---------|",
    ]
    for tid in ids:
        ra = rows_a.get(tid)
        rb = rows_b.get(tid)
        if not ra or not rb:
            continue
        mark_a = "PASS" if ra["passed"] else "FAIL"
        mark_b = "PASS" if rb["passed"] else "FAIL"
        lines.append(
            f"| {tid} | {ra.get('name', '')} | {mark_a} | {mark_b} | "
            f"{ra.get('avg_duration_ms', 0)} | {rb.get('avg_duration_ms', 0)} | "
            f"{_fmt_delta(ra.get('avg_duration_ms', 0), rb.get('avg_duration_ms', 0))} |"
        )

    # ── 总体统计 ──
    def _stats(rep: dict) -> tuple[int, int, float, float]:
        results = rep["results"]
        passed = sum(1 for r in results if r["passed"])
        durs = [r.get("avg_duration_ms", 0) for r in results]
        avg = sum(durs) / len(durs) if durs else 0.0
        p95 = sorted(durs)[min(len(durs) - 1, int(len(durs) * 0.95))] if durs else 0.0
        return passed, len(results), avg, p95

    pa, ta, avg_a, p95_a = _stats(rep_a)
    pb, tb, avg_b, p95_b = _stats(rep_b)

    lines += [
        "",
        "## 总体统计",
        "",
        "| 指标 | A 臂（有 Profile） | B 臂（无 Profile） | 差异 |",
        "|------|-------------------|-------------------|------|",
        f"| 通过率 | {pa}/{ta}（{pa / ta:.0%}） | {pb}/{tb}（{pb / tb:.0%}） | "
        f"{(pa / ta - pb / tb) * 100:+.0f}pp |",
        f"| 平均耗时(ms) | {avg_a:.0f} | {avg_b:.0f} | {_fmt_delta(int(avg_a), int(avg_b))} |",
        f"| P95 耗时(ms) | {p95_a:.0f} | {p95_b:.0f} | {_fmt_delta(int(p95_a), int(p95_b))} |",
        "",
        "> 口径说明：A 臂为缓存 Profile 命中（warm）；B 臂注入 NullProfileStore+NullInspector，"
        "Profile 永不命中且不触发自动探查，执行走纯实时感知路径（隔离 Profile 增益）。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 Bench Mini A/B 对比报告")
    parser.add_argument("report_a", help="A 臂（有 Profile）报告 JSON")
    parser.add_argument("report_b", help="B 臂（无 Profile）报告 JSON")
    parser.add_argument("-o", "--output", default="", help="输出路径（默认 A 报告同目录）")
    args = parser.parse_args()

    rep_a, rep_b = _load(args.report_a), _load(args.report_b)
    md = build_markdown(rep_a, rep_b)

    out = (Path(args.output) if args.output
           else Path(args.report_a).parent / "ab_comparison.md")
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"\n对比报告已保存: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
