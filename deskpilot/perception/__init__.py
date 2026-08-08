"""perception：感知层（L0-L3 渐进式并行感知，docs/01）。"""
from deskpilot.perception.engine import PerceptionEngine
from deskpilot.perception.render_tier import (
    HYBRID,
    SELF_DRAWN,
    UIA_RICH,
    detect_render_tier,
    get_anchor_strategy,
    get_effect_signal_strategy,
)

__all__ = [
    "PerceptionEngine",
    "UIA_RICH",
    "HYBRID",
    "SELF_DRAWN",
    "detect_render_tier",
    "get_anchor_strategy",
    "get_effect_signal_strategy",
]
