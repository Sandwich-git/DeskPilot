"""集成测试：微信类自绘软件的真实环境只读探测（不发送任何消息）。

验证目标（需要本机已登录并打开微信；未安装/未运行时整个模块跳过）：
1. WindowManager 能定位微信窗口（进程名多候选：WeChat.exe / Weixin.exe）
2. 应用族识别在真实进程上归入 chat 族（G12/P0-2）
3. UIA 聚焦扫描确认「自绘软件 UIA 树稀疏」的客观事实（C02 口径），
   记录元素数量供后续 OCR 通道建设对比

合规与安全红线（必须遵守）：
- 本测试全程只读：仅窗口定位 + UIA 扫描，不下发任何键盘/鼠标/剪贴板动作，
  不执行 inspect 的菜单展开，绝不触发消息发送
- 微信用户协议禁止自动化，本测试仅为技术验证；不拉起、不关闭用户的微信
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

WECHAT_PROCESS_CANDIDATES = ("WeChat.exe", "Weixin.exe")
# 自绘软件 UIA 稀疏阈值：与 inspector C02 口径一致
LOW_UIA_COVERAGE_THRESHOLD = 30  # 与 inspector 双通道视觉补全口径同步（docs/16）


@pytest.fixture(scope="module")
def wechat_hwnd():
    """定位用户已打开的微信窗口；未运行则跳过（不拉起，避免登录态干扰）"""
    from deskpilot.core.window_manager import WindowManager

    wm = WindowManager()
    for proc in WECHAT_PROCESS_CANDIDATES:
        hwnd = wm.find_window(process_name=proc)
        if hwnd:
            return hwnd
    pytest.skip("微信未运行（WeChat.exe/Weixin.exe 均未找到窗口）；"
                "本测试不拉起微信，请手动打开并登录后重试")


def test_wechat_window_locatable(wechat_hwnd):
    """窗口定位：三键匹配能拿到 hwnd 与窗口元数据"""
    from deskpilot.core.window_manager import WindowManager

    wm = WindowManager()
    meta = wm.get_window_meta(wechat_hwnd)
    assert wechat_hwnd > 0
    assert meta.process_name.lower() in (p.lower() for p in WECHAT_PROCESS_CANDIDATES)


def test_wechat_detected_as_chat_family(wechat_hwnd):
    """应用族识别（真实进程名）→ chat 族，常识兜底通道据此启用"""
    from deskpilot.core.window_manager import WindowManager
    from deskpilot.profile.app_families import CHAT, detect_family

    wm = WindowManager()
    meta = wm.get_window_meta(wechat_hwnd)
    family = detect_family(meta.process_name, meta.class_name, meta.title)
    assert family == CHAT, f"微信应归入 chat 族，实际: {family}（process={meta.process_name}）"


@pytest.mark.asyncio
async def test_wechat_uia_tree_is_sparse(wechat_hwnd):
    """只读 UIA 扫描：记录可交互元素数量，验证自绘软件 C02 稀疏假设。

    说明：断言为「记录事实」而非硬阈值——微信 4.x 若改善 UIA 支持，
    元素数可能超过阈值，此时本测试输出提醒（而非失败）以便更新口径。
    """
    from deskpilot.perception.uia_scanner import UIAFocusScanner

    scanner = UIAFocusScanner()
    elements = await scanner.scan(wechat_hwnd)
    count = len(elements)
    # 软断言：稀疏是预期，但不因微信版本演进而红
    if count >= LOW_UIA_COVERAGE_THRESHOLD:
        import warnings

        warnings.warn(
            f"微信 UIA 元素数 {count} ≥ {LOW_UIA_COVERAGE_THRESHOLD}，"
            "不再符合自绘稀疏假设，请复核 C02 口径与微信版本")
    # 硬断言：扫描本身必须无异常完成（返回 list）
    assert isinstance(elements, list)
