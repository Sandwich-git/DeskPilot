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
    # 探查双通道视觉补全（docs/16 §2.3）：UIA 稀疏时自动启用视觉通道
    # A轨（omni_enabled 时真并行）/ B轨（host_reuse 发标定信号）
    inspect_vision_fallback: bool = True
    vision_inspect_timeout: float = 3.0
    # ── v1.3 PTrade 整改批次：探查可信（密度判定开关与阈值）──
    inspector_density_check: bool = True          # 内容区元素密度判定总开关（关闭回退纯计数口径）
    inspector_min_content_elements: int = 3       # 内容区元素数下限（低于即判 low）
    inspector_content_px_per_element: int = 80000  # 密度标准单元（每 80000px² 应≥1 个元素）
    inspector_auto_calibrate: bool = True         # 低覆盖时 inspect 自动附截图载荷（宿主 0 额外往返进标定）
    # ── v1.3 PTrade 整改批次：锚点可信 + 执行闭环特性开关（全部可回滚）──
    relocator_enabled: bool = True                # 锚点签名失配时自动 relocate
    executor_click_verify: bool = True            # click_xy 效果验证（区域截图比对）
    executor_click_retry_max: int = 2             # 验证失败自动重试上限
    path_replay_enabled: bool = True              # 经验路径重放开关
    deep_inspect_enabled: bool = False            # 受控多页探查（需显式 deep=True，默认关）
    # ── v1.6 增强探查（PTrade 完整探查方案；全部可回滚，默认关）──
    scroll_explore_enabled: bool = False          # 滚动探查：可滚动区域滚轮+多次扫描
    context_menu_explore_enabled: bool = False    # 右键菜单探查：对关键元素右键+采集菜单项
    dialog_explore_enabled: bool = False          # 对话框探查：点击可能触发对话框的按钮+采集
    multi_state_inspect_enabled: bool = False     # 多状态探查：deep 模式下每页多状态快照
    auxiliary_window_inspect_enabled: bool = False  # 辅助窗口增量探查：对辅助窗口做完整 UIA 扫描
    # ── v1.4 宿主代答提速批次：批量动作/取证工具/宿主通道重放 ──
    batch_enabled: bool = True                  # deskpilot_act_batch 批量动作通道总开关
    batch_max_actions: int = 20                 # 单批动作数上限（防超大负载）
    host_replay_enabled: bool = True            # deskpilot_replay 宿主通道经验重放开关
    batch_locate_cache_ms: int = 800            # 批内 locate 截图缓存窗口（verify 不共享，保证前后帧真实）
    # ── v1.5 坐标换算+感知融合+截图加速（docs/17；全部可回滚）──
    dhash_enabled: bool = True                  # dHash 感知哈希快筛开关
    ratio_coord_enabled: bool = True            # 归一化比例坐标换算开关
    effect_signal_chain_enabled: bool = True    # 多信号融合效果判定框架开关
    offset_anchor_enabled: bool = True          # 锚点偏移坐标换算开关
    uia_differ_enabled: bool = True             # UIA 树快照差异检测开关
    verify_cache_enabled: bool = True           # verify 截图缓存扩展开关
    render_tier_enabled: bool = True            # 应用渲染层级分类开关
    baseline_fingerprint_enabled: bool = True   # 基线指纹预计算开关
    block_diff_enabled: bool = True             # 分块差异检测开关
    uia_events_enabled: bool = False            # UIA 事件监听开关（默认关，COM 回调线程安全复杂）
    profile_sync_on_launch: bool = True         # Profile 同步校验开关（首次交互自动触发）

    l1_timeout_ms: int = 500                    # 复杂软件 P95（RTX 3060 现实口径）
    l2_timeout_ms: int = 1500

    # ── Profile 存储（docs/02 §9）──
    profile_cache_dir: str = "~/.deskpilot/profiles"
    profile_ttl_seconds: int = 3600

    # ── Profile 网络共享（docs/15 + docs/18；L3 远程层，多后端路由）──
    registry_enabled: bool = True
    registry_dir: str = "~/.deskpilot/registry"
    # 远程 Profile 元素数量上限（防恶意膨胀攻击 LLM 上下文；docs/18 §4.2）
    remote_profile_max_elements: int = 10000
    # 注册表后端类型：local / github / http（docs/18 §2）
    registry_backend: str = "local"
    # GitHub-based 注册表仓库（docs/18 §2.1）
    registry_github_repo: str = "Sandwich-git/DeskPilot-profiles"
    # manifest 本地缓存 TTL（秒；避免每次检索都拉取远程）
    registry_manifest_cache_ttl: int = 3600
    # HTTP Registry 服务端点（docs/18 §2.2 M5）
    registry_endpoint: str = "http://localhost:8900"
    # HTTP Registry 服务端口（deskpilot registry-serve 启动时使用）
    registry_server_port: int = 8900
    # 反馈数据目录（docs/18 §5.1 M3 轻量反馈机制）
    feedback_dir: str = "~/.deskpilot/feedback"
    # ── M4 签名验证（docs/18 §4.2 #3）──
    require_signature: bool = False           # 强制要求远程 Profile 签名（关闭时未签名也放行）
    signing_key_path: str = ""                # 发布者私钥 PEM 路径（空=不签名）
    trusted_keys_dir: str = "~/.deskpilot/trusted_keys"  # 受信公钥目录

    # ── 安全（docs/04）──
    confirm_timeout_seconds: int = 120          # HIGH 风险确认超时默认拒绝
    audit_dir: str = "~/.deskpilot/audit"
    audit_enabled: bool = True

    # ── 执行 ──
    executor_max_steps: int = 50
    executor_scroll_probe_max: int = 3          # C09 滚轮试探上限
    # ── v1.6 增强探查参数 ──
    scroll_explore_steps: int = 5                 # 滚动探查每区域最大滚动步数
    scroll_explore_settle: float = 0.3            # 滚动后等待渲染稳定时间（秒）
    context_menu_max_targets: int = 10            # 右键菜单探查最大目标元素数
    dialog_explore_max_triggers: int = 8          # 对话框探查最大触发按钮数
    dialog_explore_timeout: float = 1.5           # 等待对话框出现超时（秒）
    executor_relocate_max: int = 1              # C10 stale 重定位恰好一次
    action_interval_ms: int = 200               # 动作间隔（UI 稳定等待）
    # 语义键鼠通道（P0-2/P0-4：常识快捷键库与 Alt 助记符链兜底路径开关）
    semantic_channels_enabled: bool = True
    # 剪贴板通道（P0-3）：写入前备份、操作后恢复原内容
    clipboard_restore: bool = True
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
