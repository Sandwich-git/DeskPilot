"""render_tier：UI 渲染层级分类（docs/17 §2）。

职责：
- detect_render_tier：按 Profile 信息将目标软件归入渲染层级
  - uia_rich：UIA 控件丰富（>70% 可交互元素有 UIA 表示）
  - hybrid：UIA + 自绘混合（UIA 覆盖 30-70%）
  - self_drawn：纯自绘 GUI（UIA 覆盖 <30%）

- 分类结果影响运行时决策：锚点策略、坐标换算、效果验证信号源

设计约束：
- 本模块不依赖 planner/consumer（被 planner 单向引用，避免循环导入）
- 分类结果缓存在 Profile.render_tier，仅首次或元素变化 >20% 时重新判定
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from deskpilot.profile.models import SoftwareProfile

# 渲染层级常量
UIA_RICH = "uia_rich"
HYBRID = "hybrid"
SELF_DRAWN = "self_drawn"

# 元素变化重判定阈值（>20% 增减时重新判定）
RETIER_THRESHOLD = 0.20


def detect_render_tier(profile: SoftwareProfile) -> str:
    """Profile → render_tier 分类。

    判定规则（按优先级依次判定）：
    1. uia_coverage == "high" 且 interactive_elements ≥ 30 → uia_rich
    2. uia_coverage == "low" 且 vision_calibrated == True → self_drawn
    3. 其余情况 → hybrid
    """
    n_elements = len(profile.interactive_elements)
    if profile.uia_coverage == "high" and n_elements >= 30:
        return UIA_RICH
    if profile.uia_coverage == "low" and profile.vision_calibrated:
        return SELF_DRAWN
    return HYBRID


def should_retier(profile: SoftwareProfile, current_element_count: int) -> bool:
    """判定是否需要重新分类（元素变化 >20% 时触发）"""
    old_count = len(profile.interactive_elements)
    if old_count == 0:
        return True
    change_ratio = abs(current_element_count - old_count) / old_count
    return change_ratio > RETIER_THRESHOLD


def get_anchor_strategy(tier: str) -> str:
    """渲染层级 → 锚点策略名

    - uia_rich: UIA 锚点优先（automation_id > name）
    - hybrid: 混合（UIA + vision 双通道）
    - self_drawn: 视觉锚点优先（anchor_signature + relocator）
    """
    if tier == UIA_RICH:
        return "uia_first"
    if tier == SELF_DRAWN:
        return "vision_first"
    return "mixed"


def get_effect_signal_strategy(tier: str) -> str:
    """渲染层级 → 效果验证信号策略名

    - uia_rich: UIA 树差异 → 截图兜底
    - hybrid: UIA 快查 → dHash → 截图
    - self_drawn: dHash → 截图（无 UIA 信号）
    """
    if tier == UIA_RICH:
        return "uia_then_screenshot"
    if tier == SELF_DRAWN:
        return "dhash_then_screenshot"
    return "uia_then_dhash"
