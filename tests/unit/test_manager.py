"""单测：agents/manager.py 目标识别 + 线性调度（fake 注入，不触真实窗口）。"""
from __future__ import annotations

from dataclasses import dataclass, field

from deskpilot.agents.manager import APP_KEYWORDS, ManagerAgent
from deskpilot.models import StepResult


def test_extract_target_app_notepad():
    assert ManagerAgent.extract_target_app("在记事本中输入 Hello") == "记事本"


def test_extract_target_app_english():
    assert ManagerAgent.extract_target_app("open Notepad and type") == "notepad"


def test_extract_target_app_none():
    assert ManagerAgent.extract_target_app("帮我整理数据") is None


def test_extract_target_app_paint():
    assert ManagerAgent.extract_target_app("在画图中画一个圆") == "画图"
    assert ManagerAgent.extract_target_app("open paint and zoom") == "paint"


def test_app_keywords_have_launch_info():
    for key, target in APP_KEYWORDS.items():
        assert target.process_name, f"{key} 缺少 process_name"


def test_app_keywords_include_paint():
    """画图（mspaint.exe）已纳入内置关键词表（非记事本应用支持）"""
    for key in ("画图", "paint", "mspaint"):
        assert key in APP_KEYWORDS, f"缺少关键词 {key}"
    assert APP_KEYWORDS["画图"].process_name == "mspaint.exe"


class FakeWindowManager:
    def __init__(self, hwnd=42):
        self._hwnd = hwnd

    def find_window(self, **kwargs):
        return self._hwnd

    def launch_and_wait(self, command, **kwargs):
        return self._hwnd

    def ensure_focus(self, hwnd):
        return True


class FakeOperator:
    def __init__(self, success=True):
        self.success = success
        self.received_task = None
        self.profile = None

    def use_profile(self, profile):
        self.profile = profile

    async def execute_task(self, task):
        self.received_task = task
        if self.success:
            return StepResult.completed([])
        return StepResult.failed("执行失败")


class FakeProfileStore:
    """返回 None 的假 store，隔离磁盘 Profile 状态（避免真实 Notepad Profile 干扰）"""

    async def get_by_app_name(self, app_name):
        return None


class FakeInspector:
    async def inspect(self, hwnd, app_name_hint=""):
        raise RuntimeError("单测不探查")


async def test_handle_task_success_flow():
    operator = FakeOperator(success=True)
    manager = ManagerAgent(window_manager=FakeWindowManager(hwnd=99), operator=operator,
                           profile_store=FakeProfileStore(), inspector=FakeInspector())
    result = await manager.handle_task("在记事本中输入 Hello DeskPilot")
    assert result.success
    assert operator.received_task.target_window == 99
    assert operator.received_task.target_app == "记事本"


async def test_handle_task_unknown_app_fails_gracefully():
    manager = ManagerAgent(window_manager=FakeWindowManager(), operator=FakeOperator(),
                           profile_store=FakeProfileStore(), inspector=FakeInspector())
    result = await manager.handle_task("帮我做一件无法识别的事")
    assert not result.success
    assert "无法识别目标应用" in (result.error or "")


async def test_handle_task_operator_failure_propagates():
    manager = ManagerAgent(window_manager=FakeWindowManager(), operator=FakeOperator(success=False),
                           profile_store=FakeProfileStore(), inspector=FakeInspector())
    result = await manager.handle_task("在记事本中输入 X")
    assert not result.success and result.failed_steps == 1


async def test_decompose_task_single_node():
    manager = ManagerAgent(window_manager=FakeWindowManager(), operator=FakeOperator(),
                           profile_store=FakeProfileStore(), inspector=FakeInspector())
    dag = await manager.decompose_task("在记事本中输入 X")
    assert len(dag.nodes) == 1


# ── resolve_target / Profile 驱动发现（通用能力，非记事本）─────────────


@dataclass
class FakeLaunchMethod:
    command: str = ""
    window_class: str = ""
    title_pattern: str = ""


@dataclass
class FakeProfile:
    """最小 SoftwareProfile 替身（仅含发现所需字段）"""
    app_name: str
    process_name: str = ""
    window_class: str = ""
    title_pattern: str = ""
    launch_method: FakeLaunchMethod = field(default_factory=FakeLaunchMethod)


class FakeProfileStoreWithProfiles:
    """带已存 Profile 的假 store（验证 Profile 驱动发现）"""

    def __init__(self, profiles):
        self._profiles = profiles

    async def get_by_app_name(self, app_name):
        for p in self._profiles:
            if p.app_name == app_name:
                return p
        return None

    async def list_all(self):
        return list(self._profiles)


def _make_manager_with_profiles(profiles):
    return ManagerAgent(window_manager=FakeWindowManager(), operator=FakeOperator(),
                        profile_store=FakeProfileStoreWithProfiles(profiles),
                        inspector=FakeInspector())


async def test_resolve_target_keyword_fastpath():
    """内置关键词命中走快路径（无需 Profile）"""
    manager = _make_manager_with_profiles([])
    key, target = await manager.resolve_target("在画图中点击放大")
    assert key == "画图"
    assert target.process_name == "mspaint.exe"


async def test_resolve_target_profile_discovery():
    """陌生软件未在关键词表，但已探查 Profile → 自动发现（通用能力核心）"""
    profile = FakeProfile(
        app_name="SumatraPDF",
        process_name="SumatraPDF.exe",
        window_class="SUMATRA_PDF_MAIN",
        title_pattern="* - SumatraPDF",
        launch_method=FakeLaunchMethod(command="SumatraPDF.exe",
                                       title_pattern="* - SumatraPDF"),
    )
    manager = _make_manager_with_profiles([profile])
    key, target = await manager.resolve_target("用 SumatraPDF 打开文档")
    assert key == "SumatraPDF", "应以 Profile.app_name 为目标键"
    assert target.process_name == "SumatraPDF.exe"
    assert target.launch_command == "SumatraPDF.exe"
    assert target.title_pattern == "* - SumatraPDF"


async def test_resolve_target_no_match_returns_none():
    """关键词表与 Profile 均未命中 → (None, None)，调用方优雅失败"""
    manager = _make_manager_with_profiles([])
    key, target = await manager.resolve_target("帮我做一件完全无关的事")
    assert key is None and target is None


async def test_handle_task_profile_discovered_app():
    """端到端：任务提及已探查的陌生软件（非关键词表）→ 定位窗口并分派 operator"""
    profile = FakeProfile(app_name="写字板", process_name="wordpad.exe",
                          title_pattern="*写字板*")
    operator = FakeOperator(success=True)
    manager = ManagerAgent(window_manager=FakeWindowManager(hwnd=77), operator=operator,
                           profile_store=FakeProfileStoreWithProfiles([profile]),
                           inspector=FakeInspector())
    # “写字板”不在 APP_KEYWORDS → 强制走 Profile 发现路径
    result = await manager.handle_task("在写字板中输入文字")
    assert result.success
    assert operator.received_task.target_window == 77
    assert operator.profile is profile, "应加载并注入发现的 Profile"


def test_profile_match_score():
    p = FakeProfile(app_name="画图", process_name="mspaint.exe")
    assert ManagerAgent._profile_match_score(p, "在画图中操作") == 100
    assert ManagerAgent._profile_match_score(p, "打开 mspaint 绘图") == 90
    assert ManagerAgent._profile_match_score(p, "完全无关的文本") == 0


def test_apptarget_from_profile():
    p = FakeProfile(app_name="X", process_name="x.exe", window_class="XCls",
                    title_pattern="*X*",
                    launch_method=FakeLaunchMethod(command="x.exe", title_pattern="*X*"))
    t = ManagerAgent._apptarget_from_profile(p)
    assert t.process_name == "x.exe"
    assert t.launch_command == "x.exe"
    assert t.window_class == "XCls"
    assert t.title_pattern == "*X*"
