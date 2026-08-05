"""DeskPilot 全局配置（pydantic Settings，环境变量注入）。

配置优先级：环境变量 > .env > 默认值（docs/07 §6.3）。
环境变量前缀：DESKPILOT_（如 DESKPILOT_LLM_API_KEY）。
"""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全局配置 - 各模块通过 get_settings() 获取单例"""

    model_config = SettingsConfigDict(
        env_prefix="DESKPILOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── LLM（docs/05 §6 双模式；默认模式 A host_reuse，项目不配置 Key）──
    llm_mode: str = "host_reuse"            # host_reuse（默认）/ self_managed / auto
    llm_api_key: str = ""                       # 仅显式启用 self_managed（评测/对照）时需要
    llm_base_url: str = ""                      # 兼容端点（DashScope 等）
    llm_model: str = "qwen-vl-plus"             # 决策模型（需视觉能力）
    llm_text_model: str = ""                    # 纯文本任务分解模型（缺省复用 llm_model）
    llm_timeout: float = 30.0

    # ── 感知层（docs/01 §9 PerceptionConfig 的全局映射）──
    uia_max_depth: int = 5
    uia_max_elements: int = 300
    screenshot_use_print_window: bool = True
    screenshot_client_area_only: bool = True
    omni_endpoint: str = "http://127.0.0.1:8933"
    omni_enabled: bool = False                  # MVP 阶段 L2 默认关闭（docs/08 §2.2）
    l1_timeout_ms: int = 500                    # 复杂软件 P95（RTX 3060 现实口径）
    l2_timeout_ms: int = 1500

    # ── Profile 存储（docs/02 §9）──
    profile_cache_dir: str = "~/.deskpilot/profiles"
    profile_ttl_seconds: int = 3600

    # ── 安全（docs/04）──
    confirm_timeout_seconds: int = 120          # HIGH 风险确认超时默认拒绝
    audit_dir: str = "~/.deskpilot/audit"
    audit_enabled: bool = True

    # ── 执行 ──
    executor_max_steps: int = 50
    executor_scroll_probe_max: int = 3          # C09 滚轮试探上限
    executor_relocate_max: int = 1              # C10 stale 重定位恰好一次
    action_interval_ms: int = 200               # 动作间隔（UI 稳定等待）
    # pyautogui 保险丝（鼠标在屏幕角落时拒绝执行，人工急停通道）；
    # 无人值守评测环境可用 DESKPILOT_EXECUTOR_PYAUTOGUI_FAILSAFE=false 关闭
    executor_pyautogui_failsafe: bool = True

    # ── 窗口定位（core/window_manager）──
    window_launch_timeout: float = 15.0         # launch_and_wait 等待窗口出现
    window_match_title_fuzzy: bool = True       # 标题子串匹配开关

    # ── 录像与日志 ──
    recordings_dir: str = "~/.deskpilot/recordings"
    log_level: str = "INFO"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取全局配置单例（测试中可用 get_settings.cache_clear() 重置）"""
    return Settings()
