"""单测：eval 模块（bench_mini 任务定义 + AutoJudge + Runner 投票）。

不依赖真实窗口：UIA 判定走降级路径，runner 用 fake manager 注入。
"""
from __future__ import annotations

import json

import pytest

from deskpilot.eval import judge as judge_mod
from deskpilot.eval.bench_mini import BENCH_MINI_TASKS, load_tasks
from deskpilot.eval.runner import BenchmarkRunner
from deskpilot.models import StepRecord, TaskResult

# ── bench_mini 定义 ─────────────────────────────────────────────────

def test_load_tasks_mini():
    tasks = load_tasks("mini")
    assert len(tasks) >= 5
    assert all({"id", "instruction", "judge"} <= set(t) for t in tasks)


def test_load_tasks_unknown_suite_raises():
    with pytest.raises(ValueError):
        load_tasks("full")


def test_task_ids_unique():
    ids = [t["id"] for t in BENCH_MINI_TASKS]
    assert len(ids) == len(set(ids))


# ── AutoJudge ───────────────────────────────────────────────────────

def test_judge_task_success():
    spec = {"judge": {"type": "task_success"}}
    assert judge_mod.judge(spec, TaskResult.completed([]))["passed"] is True
    failed = judge_mod.judge(spec, TaskResult.failed("boom"))
    assert failed["passed"] is False
    assert failed["reason"] == "boom"


def test_judge_file_exists(tmp_path):
    f = tmp_path / "out.txt"
    f.write_text("x")
    spec = {"judge": {"type": "file_exists", "path": str(f)}}
    assert judge_mod.judge(spec, TaskResult.completed([]))["passed"] is True
    spec2 = {"judge": {"type": "file_exists", "path": str(tmp_path / "no.txt")}}
    assert judge_mod.judge(spec2, TaskResult.completed([]))["passed"] is False


def test_judge_unknown_type():
    spec = {"judge": {"type": "clipboard_contains"}}
    assert judge_mod.judge(spec, TaskResult.completed([]))["passed"] is False


def _result_with_first_action(action: dict) -> TaskResult:
    return TaskResult(success=False, total_steps=1,
                      history=[StepRecord(step=0, action=action, success=True)])


def test_judge_history_first_pass():
    spec = {"judge": {"type": "history_first", "action_type": "press_shortcut",
                      "shortcut": "Ctrl+Shift+S"}}
    result = _result_with_first_action(
        {"type": "press_shortcut", "shortcut": "Ctrl+Shift+S",
         "decided_by": "rule+profile"})
    verdict = judge_mod.judge(spec, result)
    assert verdict["passed"] is True


def test_judge_history_first_type_mismatch():
    spec = {"judge": {"type": "history_first", "action_type": "press_shortcut"}}
    result = _result_with_first_action({"type": "type_text", "decided_by": "rule"})
    verdict = judge_mod.judge(spec, result)
    assert verdict["passed"] is False
    assert "首步类型不符" in verdict["reason"]


def test_judge_history_first_decided_by():
    spec = {"judge": {"type": "history_first",
                      "decided_by_contains": "profile"}}
    ok = _result_with_first_action({"type": "press_shortcut", "decided_by": "rule+profile"})
    assert judge_mod.judge(spec, ok)["passed"] is True
    no = _result_with_first_action({"type": "press_shortcut", "decided_by": "rule"})
    assert judge_mod.judge(spec, no)["passed"] is False


def test_judge_history_first_empty_history():
    spec = {"judge": {"type": "history_first", "action_type": "press_shortcut"}}
    verdict = judge_mod.judge(spec, TaskResult.failed("未进入执行"))
    assert verdict["passed"] is False
    assert "无执行历史" in verdict["reason"]


# ── BenchmarkRunner（fake manager 注入）────────────────────────────

class _FakeManager:
    def __init__(self, success=True):
        self.success = success
        self.calls = 0

    async def handle_task(self, instruction):
        self.calls += 1
        if self.success:
            return TaskResult.completed([])
        return TaskResult.failed("fake failure")


async def test_runner_majority_vote(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKPILOT_RECORDINGS_DIR", str(tmp_path))
    monkeypatch.setattr(BenchmarkRunner, "_kill_process", staticmethod(lambda name: None))
    from deskpilot.config import get_settings

    get_settings.cache_clear()

    manager = _FakeManager(success=True)
    runner = BenchmarkRunner(manager=manager)
    # task_success 判定任务 + 1 次运行
    report = await runner.run_suite("mini", runs=1, task_ids=["T3-2"])
    assert report["total"] == 1
    assert report["results"][0]["passed"] is True
    assert manager.calls == 1
    get_settings.cache_clear()


async def test_runner_failed_task(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKPILOT_RECORDINGS_DIR", str(tmp_path))
    monkeypatch.setattr(BenchmarkRunner, "_kill_process", staticmethod(lambda name: None))
    from deskpilot.config import get_settings

    get_settings.cache_clear()

    runner = BenchmarkRunner(manager=_FakeManager(success=False))
    report = await runner.run_suite("mini", runs=1, task_ids=["T3-2"])
    assert report["passed"] == 0
    assert report["results"][0]["passed"] is False
    get_settings.cache_clear()


def test_apply_setup_write_file(tmp_path):
    spec = {"setup": {"type": "write_file",
                      "path": str(tmp_path / "sub" / "a.txt"),
                      "content": "KNOWN"}}
    BenchmarkRunner._apply_setup(spec)
    assert (tmp_path / "sub" / "a.txt").read_text(encoding="utf-8") == "KNOWN"


def test_collect_cleanup_processes():
    """评测结束清理：汇总 setup/launch/内置 inspect 拉起规格的目标进程"""
    tasks = [
        {"instruction": "在记事本中输入 X",
         "setup": {"type": "kill_process", "process_name": "notepad.exe"}},
        {"instruction": "inspect:画图"},
        {"instruction": "inspect:计算器",
         "launch": {"command": "calc.exe", "process_name": "CalculatorApp.exe"}},
    ]
    procs = BenchmarkRunner._collect_cleanup_processes(tasks)
    assert procs == {"notepad.exe", "mspaint.exe", "CalculatorApp.exe"}


def test_collect_cleanup_processes_empty():
    assert BenchmarkRunner._collect_cleanup_processes([]) == set()


# ── waa_state 判定（WAA 移植，WP2）──────────────────────────────

def test_waa_match_modes():
    assert judge_mod._waa_match("Pacific Standard Time",
                                "Pacific Standard Time", "exact")[0] is True
    assert judge_mod._waa_match(["Thomas"], "Thomas", "contains")[0] is True
    assert judge_mod._waa_match("hello Thomas", "thomas", "contains")[0] is True
    assert judge_mod._waa_match(["Airbnb", "TripAdvisor"],
                                ["Airbnb"], "contains_all")[0] is True
    assert judge_mod._waa_match(["A"], ["C"], "contains_all")[0] is False
    assert judge_mod._waa_match(False, False, "exact")[0] is True
    assert judge_mod._waa_match(1, 2, "bogus")[0] is False


def test_waa_state_unknown_getter():
    spec = {"judge": {"type": "waa_state", "getter": "nope",
                      "expected": "x", "match": "exact"}}
    verdict = judge_mod.judge(spec, TaskResult.completed([]))
    assert verdict["passed"] is False
    assert "未知 waa_state getter" in verdict["reason"]


def test_waa_state_degrade_when_getter_none(monkeypatch):
    monkeypatch.setitem(judge_mod._WAA_STATE_GETTERS,
                        "system_timezone", lambda spec: None)
    spec = {"judge": {"type": "waa_state", "getter": "system_timezone",
                      "expected": "Pacific Standard Time", "match": "contains"}}
    ok = judge_mod.judge(spec, TaskResult.completed([]))
    assert ok["passed"] is True and "降级" in ok["reason"]
    fail = judge_mod.judge(spec, TaskResult.failed("x"))
    assert fail["passed"] is False


def test_waa_state_pass_and_fail(monkeypatch):
    monkeypatch.setitem(judge_mod._WAA_STATE_GETTERS,
                        "system_timezone", lambda spec: "Pacific Standard Time")
    spec = {"judge": {"type": "waa_state", "getter": "system_timezone",
                      "expected": "Pacific", "match": "contains"}}
    assert judge_mod.judge(spec, TaskResult.completed([]))["passed"] is True
    monkeypatch.setitem(judge_mod._WAA_STATE_GETTERS,
                        "system_timezone", lambda spec: "China Standard Time")
    assert judge_mod.judge(spec, TaskResult.completed([]))["passed"] is False


def test_waa_get_chrome_profile_name(tmp_path):
    ls = tmp_path / "Local State"
    ls.write_text(json.dumps(
        {"profile": {"info_cache": {"Default": {"name": "Thomas"}}}}),
        encoding="utf-8")
    got = judge_mod._waa_get_chrome_profile_name({"user_data_dir": str(tmp_path)})
    assert got == ["Thomas"]
    assert judge_mod._waa_get_chrome_profile_name(
        {"user_data_dir": str(tmp_path / "none")}) is None


def test_waa_get_chrome_bookmark_urls(tmp_path):
    default = tmp_path / "Default"
    default.mkdir()
    (default / "Bookmarks").write_text(json.dumps(
        {"roots": {"bookmark_bar": {"children": [
            {"type": "url", "url": "file:///pages/transformer.html"},
            {"type": "folder",
             "children": [{"type": "url", "url": "https://x.com"}]},
        ]}}}), encoding="utf-8")
    got = judge_mod._waa_get_chrome_bookmark_urls({"user_data_dir": str(tmp_path)})
    assert "file:///pages/transformer.html" in got
    assert "https://x.com" in got


def test_waa_pocket_specs_valid():
    from deskpilot.eval.waa_adapter import validate_all
    assert validate_all() == {}
