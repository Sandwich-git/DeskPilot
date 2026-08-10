"""DeskPilotMCPServer：MCP Server - 对外接口层（docs/05 §2.2 / §4）。

使 Claude 等 AI 助手通过标准 MCP 协议调用 DeskPilot 能力；与 Skill/CLI/SDK
复用同一 DeskPilotSkill 装配（能力定义单一来源，docs/05 §5.3）。

传输：stdio 优先（本地 AI 助手，免网络攻击面，docs/05 B1）；sse 为占位。
依赖可选组 [mcp]（mcp>=1.27,<2.0）：未安装时模块仍可导入，run() 抛 ImportError。

Tool 清单（docs/05 §4.2 + §6.3 宿主代答通道）：
    deskpilot_execute / deskpilot_inspect / deskpilot_dry_run /
    deskpilot_export_profile / deskpilot_import_profile / deskpilot_list_profiles /
    deskpilot_observe / deskpilot_act（host_reuse 默认下宿主自行决策的闭环）/
    deskpilot_calibrate / deskpilot_commit_calibration（视觉标定，经验沉淀层 docs/12）

Claude Desktop 配置示例（docs/05 §4.3）：
    {"mcpServers": {"deskpilot": {"command": "python",
     "args": ["-m", "deskpilot.cli", "mcp-serve"]}}}
"""
from __future__ import annotations

import logging
from typing import Optional
from uuid import uuid4

logger = logging.getLogger(__name__)


class DeskPilotMCPServer:
    """MCP Server（签名依据 docs/05 §2.2；工具委托 DeskPilotSkill）"""

    def __init__(self, skill=None):
        from deskpilot.integrations.skill import DeskPilotSkill

        self.skill = skill or DeskPilotSkill()
        self._mcp = None  # FastMCP 实例（懒构建）
        # v1.9 会话级 hwnd 缓存（避免 observe/act 反复拉起新进程）
        self._session_hwnd_cache: dict[str, int] = {}

    # ── 工具注册 ─────────────────────────────────────────────────────

    def build_mcp(self):
        """构建 FastMCP 实例并注册全部 Tools（懒构建，避免 import 期依赖）"""
        try:
            from mcp.server.fastmcp import FastMCP
        except ImportError as e:
            raise ImportError(
                "mcp 未安装：pip install \"deskpilot[mcp]\"（可选组，mcp>=1.27,<2.0）"
            ) from e

        mcp = FastMCP("deskpilot")
        skill = self.skill

        @mcp.tool()
        async def deskpilot_execute(task: str, target_app: str = "",
                                    mode: str = "auto", max_steps: int = 50) -> str:
            """执行桌面自动化任务。task=自然语言任务描述（如"在画图中点击 放大"）；
            target_app=目标软件（可选，自动识别）；mode=auto/dry_run/confirm。"""
            from deskpilot.integrations.skill import SkillRequest

            request = SkillRequest(task_id=f"mcp_{uuid4().hex[:8]}", task=task,
                                   context={"target_app": target_app},
                                   mode=mode, max_steps=max_steps)
            result = await skill.execute(request)
            return self._format_result(result)

        @mcp.tool()
        async def deskpilot_inspect(app_name: str, deep: bool = False,
                                    enhanced: bool = False) -> str:
            """探查陌生软件生成 SoftwareProfile。app_name=软件名称/进程名/标题关键词。
            deep=True：受控多页探查（逐标签页选中+扫描，产出 page_snapshots）。
            enhanced=True：v1.6 全量增强探查（滚动/右键/对话框/多状态/辅助窗口）。
            v1.3：低覆盖时自动附标定截图载荷。"""
            import asyncio
            import base64
            import json as _json

            # deep 模式自动开启 v1.6 增强探查（绕过 lru_cache 配置缓存）
            if deep:
                from deskpilot.config import get_settings
                settings = get_settings()
                settings.deep_inspect_enabled = True
                settings.scroll_explore_enabled = True
                settings.context_menu_explore_enabled = True
                settings.dialog_explore_enabled = True
                settings.multi_state_inspect_enabled = True
                settings.auxiliary_window_inspect_enabled = True
                settings.uia_max_elements = max(settings.uia_max_elements, 500)

            try:
                profile = await skill.inspect_app(app_name, deep=deep)
            except Exception as e:
                return f"[FAIL] 探查失败: {e}"
            text = self._format_profile(profile)
            # v1.3 auto_calibrate（P-02）：低覆盖且未标定 → 同次返回截图载荷，
            # 宿主 0 额外往返直接进入标定闭环
            try:
                from deskpilot.config import get_settings

                settings = get_settings()
                if (settings.inspector_auto_calibrate
                        and profile.uia_coverage == "low"
                        and not profile.vision_calibrated):
                    manager = skill._get_manager()
                    hwnd = (manager.window_manager.find_window(
                        process_name=profile.process_name)
                        or manager.window_manager.find_window(
                            title_pattern=f"*{app_name}*") or 0)
                    if hwnd:
                        from deskpilot.perception.screenshot import ScreenCapture

                        png = await asyncio.to_thread(
                            ScreenCapture().capture_client, hwnd)
                        payload = {
                            "profile_summary": text,
                            "auto_calibrate": {
                                "app_name": app_name, "hwnd": hwnd,
                                "client_size": list(profile.calibration_info.window_size),
                                "dpi": profile.calibration_info.dpi,
                                "content_density": profile.content_density,
                                "coverage_weakness": profile.coverage_weakness,
                                "screenshot_b64": base64.b64encode(png).decode("ascii"),
                                "hint": "探查判定 UIA 覆盖不足，截图已附上：请枚举图中"
                                        "可交互元素（建议按页加前缀，如 研究页-xx），"
                                        "调 deskpilot_commit_calibration 回传",
                            },
                        }
                        return _json.dumps(payload, ensure_ascii=False)
            except Exception as e:
                logger.debug("auto_calibrate 附加快照失败（不阻断）: %s", e)
            return text

        @mcp.tool()
        async def deskpilot_dry_run(task: str, target_app: str = "") -> str:
            """只读预览：展示执行意图，不实际操作（高风险场景适用）。"""
            from deskpilot.integrations.skill import SkillRequest

            request = SkillRequest(task_id=f"dry_{uuid4().hex[:8]}", task=task,
                                   context={"target_app": target_app}, mode="dry_run")
            result = await skill.execute(request)
            return f"[DRY-RUN] success={result.success} 说明: {result.error or '无'}"

        @mcp.tool()
        async def deskpilot_list_profiles() -> str:
            """列出已探查的全部 SoftwareProfile。"""
            from deskpilot.profile.store import SoftwareProfileStore

            profiles = await SoftwareProfileStore().list_all()
            if not profiles:
                return "暂无 Profile（先用 deskpilot_inspect 探查）"
            lines = [f"{p.app_name} | proc={p.process_name} | 元素={len(p.interactive_elements)}"
                     f" | 菜单={len(p.menu_structure)} | 快捷键={len(p.known_shortcuts)}"
                     f" | completeness={p.completeness:.2f}" for p in profiles]
            return "\n".join(lines)

        @mcp.tool()
        async def deskpilot_export_profile(app_name: str, output_path: str = "") -> str:
            """导出 Profile 为 JSON（社区共享）。output_path 缺省导出到缓存目录。"""
            from pathlib import Path

            from deskpilot.profile.store import SoftwareProfileStore

            store = SoftwareProfileStore()
            profile = await store.get_by_app_name(app_name)
            if profile is None:
                return f"[FAIL] 无 {app_name} 的 Profile"
            out = Path(output_path).expanduser() if output_path else store._path_for(app_name)
            await store.export(profile, str(out))
            return f"[OK] 已导出: {out}"

        @mcp.tool()
        async def deskpilot_import_profile(file_path: str) -> str:
            """导入社区共享的 Profile JSON 文件。"""
            from deskpilot.profile.store import SoftwareProfileStore

            try:
                profile = await SoftwareProfileStore().import_from_file(file_path)
            except Exception as e:
                return f"[FAIL] 导入失败: {e}"
            return f"[OK] 已导入 {profile.app_name} 的 Profile"

        @mcp.tool()
        async def deskpilot_annotate(app_name: str, annotations: dict) -> str:
            """宿主批量语义标注：把视觉/语义理解结果回写 Profile 的 semantic_tag，
            提升分片检索命中率。annotations={元素标识(automation_id或元素名): 语义标签
            （建议形如 \"图层面板/混合模式\"）}。宿主结合 deskpilot_inspect/observe
            返回的元素清单与截图理解生成映射。"""
            from deskpilot.profile.merger import apply_annotations
            from deskpilot.profile.sharding import ShardedProfileStore
            from deskpilot.profile.store import SoftwareProfileStore

            if not isinstance(annotations, dict) or not annotations:
                return "[FAIL] annotations 需为非空 dict：{元素标识: 语义标签}"
            store = SoftwareProfileStore()
            # 分片型分支（目录形态探测）
            sharded = ShardedProfileStore(cache_dir=str(store.cache_dir),
                                          ttl_seconds=store.ttl_seconds)
            if sharded.is_sharded(app_name):
                hit = await sharded.apply_annotations(app_name, annotations)
                return f"[OK] 已标注 {hit} 个元素（分片型 Profile）"
            profile = await store.get_by_app_name(app_name)
            if profile is None:
                return f"[FAIL] 无 {app_name} 的 Profile（先 deskpilot_inspect）"
            hit = apply_annotations(profile, annotations)
            await store.save(profile)
            return f"[OK] 已标注 {hit} 个元素（未命中 {len(annotations) - hit} 条）"

        @mcp.tool()
        async def deskpilot_publish_profile(
            app_name: str,
            community: bool = False,
    ) -> str:
            """发布本地 Profile 到注册表（docs/15 + docs/18 多后端；发布前自动隐私
            脱敏，本地经验不外流）。community=True 时发布到社区注册表（GitHub PR 流程）。
            """
            from deskpilot.profile.registry import get_registry_backend
            from deskpilot.profile.store import SoftwareProfileStore

            store = SoftwareProfileStore()
            profile = await store.get_by_app_name(app_name)
            if profile is None:
                return f"[FAIL] 无 {app_name} 的 Profile（先 deskpilot_inspect）"
            if community:
                from deskpilot.config import get_settings
                settings = get_settings()
                original = settings.registry_backend
                settings.registry_backend = "github"
            try:
                registry = get_registry_backend()
                entry = await registry.publish(profile)
                result = (f"[OK] 已发布 {entry.app_name} rev={entry.profile_revision}"
                          f"（sha256={entry.sha256[:12]}... completeness={entry.completeness:.2f}"
                          f" backend={type(registry).__name__}）")
                if community:
                    repo = get_settings().registry_github_repo
                    result += f"\n请提交 PR 到 https://github.com/{repo}"
                return result
            finally:
                if community:
                    settings.registry_backend = original

        # ── 宿主代答通道（host_reuse 默认，docs/05 §6.3）──

        @mcp.tool()
        async def deskpilot_observe(task: str, target_app: str = "") -> str:
            """结构化感知（宿主代答通道）：定位目标窗口并返回 Observation JSON
            （元素名/类型/快捷键 + 窗口信息 + active_tab 状态预检信号）。宿主 Agent
            据此自行决策，再调 deskpilot_act 执行。DeskPilot 自身不调 LLM
            （默认 host_reuse，无需 Key）。"""
            import asyncio
            import json

            manager = skill._get_manager()
            text = f"{task} {target_app}".strip()
            target_key, target = await manager.resolve_target(text)
            if target is None:
                return "[FAIL] 无法识别目标应用（任务文本需含应用名，或先 deskpilot_inspect）"
            try:
                # v1.9 会话级缓存 + 多键降级查找（避免重复拉起进程）
                hwnd = self._get_or_find_hwnd(manager, target_key, target)
                if not hwnd and target.launch_command:
                    hwnd = manager.window_manager.launch_and_wait(
                        target.launch_command, process_name=target.process_name,
                        title_pattern=target.title_pattern)
                    # 新拉起实例回填缓存
                    if hwnd:
                        self._session_hwnd_cache[target_key] = hwnd
            except Exception as e:
                return f"[FAIL] 目标应用定位失败: {e}"
            if not hwnd:
                return f"[FAIL] 未找到 {target.process_name} 窗口"
            obs = await manager.operator.perception.observe(hwnd, target_hint=task)
            # v1.5 Profile 同步校验（首次交互自动触发）
            try:
                from deskpilot.config import get_settings as _gs
                if _gs().profile_sync_on_launch:
                    await self._auto_sync_profile(
                        manager, target_key, hwnd)
            except Exception as _sync_err:
                logger.debug("自动同步校验失败（不阻断）: %s", _sync_err)
            # v1.3 轻量状态预检信号（P-11）：当前选中 TabItem 随观察返回，
            # 宿主据此判断活动页，避免基于记忆状态决策；
            # v1.4（O6）：携带 Profile 支持匿名标签页 IoU 语义映射
            try:
                tab_profile = await manager.profile_store.get_by_app_name(target_key)
            except Exception:
                tab_profile = None
            try:
                active_tab = await asyncio.to_thread(
                    manager.operator._active_tab_name, hwnd, tab_profile)
            except Exception:
                active_tab = ""
            payload = {
                "success": True,
                "target_app": target_key,
                "window": hwnd,
                "layer": obs.layer,
                "latency_ms": obs.latency_ms,
                "active_tab": active_tab,
                "elements": [
                    {"name": e.get("name"), "control_type": e.get("control_type"),
                     "shortcut": e.get("accelerator_key"),
                     "automation_id": e.get("automation_id")}
                    for e in (obs.elements or [])[:60]],
                "hint": "宿主 Agent 基于上述元素自行决策，"
                        "再调 deskpilot_act(action_json) 执行",
            }
            # v1.9 Profile 融合数据（宿主可据此用元素名精确 click，无需盲打键盘）
            if tab_profile is not None:
                # v2.0 缺口 1：补全 interactive_element_names，宿主可直接用元素名 click
                enabled_names = [
                    el.name for el in tab_profile.interactive_elements
                    if el.name and el.is_enabled
                ][:50]
                profile_summary = {
                    "elements_count": len(tab_profile.interactive_elements),
                    "completeness": tab_profile.completeness,
                    "known_shortcuts": [
                        {"key": s.key, "action": s.action}
                        for s in (tab_profile.known_shortcuts or [])[:10]
                    ],
                    "interactive_element_names": enabled_names,
                }
                payload["profile_summary"] = profile_summary
                payload["hint"] += (
                    f"\n已有 Profile（{profile_summary['elements_count']} 个元素，"
                    f"completeness={profile_summary['completeness']:.2f}），"
                    "建议用元素名 click 而非盲打键盘")
            return json.dumps(payload, ensure_ascii=False)

        @mcp.tool()
        async def deskpilot_act(action_json: str, target_app: str = "") -> str:
            """执行宿主 Agent 决策出的动作（宿主代答通道）。action_json=Action JSON，
            如 {"type":"click","target":"放大"} 或
            {"type":"type_text","target":"编辑区","params":{"text":"Hello"}}。
            v1.3 支持宏动作：{"type":"macro","target":"rename_file",
            "params":{"item_name":"untitled1.txt","new_name":"RBM"}} 自动展开为
            原子序列逐步执行。经 SafetyGuard 安全检查后由 ActionExecutor 执行。"""
            import asyncio
            import json

            from deskpilot.models import Action

            try:
                raw = json.loads(action_json)
            except Exception as e:
                return f"[FAIL] action_json 非法: {e}"
            manager = skill._get_manager()
            hwnd = 0
            if target_app:
                # v1.9 会话级缓存 + 多键降级查找
                hwnd = self._get_or_find_hwnd(manager, target_app)
            # v2.0 焦点保障：确保目标窗口在前台（键盘操作完全依赖前台窗口，
            # 切换失败则操作必然发到错误窗口 → 硬失败）
            if hwnd:
                try:
                    manager.window_manager.ensure_focus(hwnd)
                except Exception as e:
                    return f"[FAIL] 目标窗口焦点切换失败（操作将发送到错误窗口）: {e}"
            # v1.4（O2）宏展开升级：批形态优先（anchor_ref+locate，自绘 UI 可用），
            # 旧形态（UIA 定位）兜底
            if isinstance(raw, dict) and raw.get("type") == "macro":
                from deskpilot.profile.macros import expand_macro, expand_macro_batch

                profile = None
                if target_app:
                    profile = await manager.profile_store.get_by_app_name(target_app)
                batch_steps = expand_macro_batch(raw.get("target", ""),
                                                 raw.get("params") or {})
                if batch_steps:
                    result = await self._run_batch(manager, batch_steps, hwnd,
                                                   profile)
                    if result["ok"]:
                        return f"[OK] 宏执行完成（批通道，{len(batch_steps)} 步）"
                    return (f"[FAIL] 宏批执行失败于步骤 "
                            f"{result['failed_step']}: {json.dumps(result['steps'], ensure_ascii=False)}")
                steps = expand_macro(raw.get("target", ""), raw.get("params") or {})
                if not steps:
                    return f"[FAIL] 未知宏或缺少参数: {raw.get('target')}"
                results = []
                for st in steps:
                    if not await manager.operator.safety.approve(st):
                        return "[FAIL] 宏步骤被安全护栏拒绝: " + st.target
                    r = await asyncio.to_thread(
                        manager.operator.executor.execute, st, hwnd)
                    if not r.success:
                        return (f"[FAIL] 宏步骤失败({st.target}): {r.error}；"
                                f"已完成: {', '.join(results) or '(无)'}")
                    results.append(st.target or st.type.value)
                return f"[OK] 宏执行完成: {' → '.join(results)}"
            try:
                action = Action.model_validate(raw)
            except Exception as e:
                return f"[FAIL] action_json 非法: {e}"
            if not await manager.operator.safety.approve(action):
                return "[FAIL] 操作被安全护栏拒绝"
            # v2.0 缺口 2：Profile 增强（补全 automation_id / anchor_signature / ratio_xy 等）
            if target_app:
                act_profile = await manager.profile_store.get_by_app_name(target_app)
                action = self._enrich_action_with_profile(action, act_profile, hwnd)
            try:
                result = await asyncio.to_thread(
                    manager.operator.executor.execute, action, hwnd)
            except Exception as e:
                return f"[FAIL] 执行异常: {e}"
            if result.success:
                # T3 经验沉淀：宿主决策的快捷键成功 → candidate（复用验证通过才晋升，docs/12）
                if action.type.value == "press_shortcut" and action.shortcut:
                    await self._record_candidate(manager, target_app,
                                                 action.target or "", action.shortcut)
                return f"[OK] 已执行: {action.type} -> {action.target or ''}"
            return f"[FAIL] 执行失败: {result.error}"

        # ── v1.4 提速批次：批量动作/取证定位/经验重放（O1/O3/O4）──

        @mcp.tool()
        async def deskpilot_act_batch(batch_json: str, target_app: str = "") -> str:
            """批量执行动作序列（一次调用，服务端逐步执行+验证，失败即停返回断点）。
            batch_json={\"record_as\":\"可选意图名，成功后录制为可重放路径\",
            \"stop_on_fail\":true, \"actions\":[...]}。步骤支持：常规 Action JSON、
            anchor_ref 锚点引用（{\"type\":\"click_xy\",\"anchor_ref\":\"研究页-新建文本文件\"}）、
            locate 取证（{\"type\":\"locate\",\"strategy\":\"selected_row\",\"bind_to\":\"ROW\"}）、
            变量绑定（\"xy\":\"$ROW.center\"）。连续键盘动作自动合并为单事务。"""
            import json

            from deskpilot.config import get_settings

            settings = get_settings()
            if not settings.batch_enabled:
                return "[FAIL] 批量通道已关闭（batch_enabled=False）"
            try:
                batch = json.loads(batch_json)
            except Exception as e:
                return f"[FAIL] batch_json 非法: {e}"
            steps = batch.get("actions") if isinstance(batch, dict) else batch
            if not isinstance(steps, list) or not steps:
                return "[FAIL] 缺少非空 actions 数组"
            if len(steps) > settings.batch_max_actions:
                return f"[FAIL] 批动作数超限（>{settings.batch_max_actions}）"
            manager = skill._get_manager()
            hwnd = 0
            if target_app:
                # v1.9 会话级缓存 + 多键降级查找
                hwnd = self._get_or_find_hwnd(manager, target_app)
            # v2.0 焦点保障：确保目标窗口在前台（键盘操作完全依赖前台窗口）
            if hwnd:
                try:
                    manager.window_manager.ensure_focus(hwnd)
                except Exception as e:
                    return f"[FAIL] 目标窗口焦点切换失败（操作将发送到错误窗口）: {e}"
            profile = None
            if target_app:
                profile = await manager.profile_store.get_by_app_name(target_app)
            # v1.5 Profile 同步校验（首次交互自动触发）
            try:
                from deskpilot.config import get_settings as _gs
                if _gs().profile_sync_on_launch and profile is not None:
                    await self._auto_sync_profile(
                        manager, target_app, hwnd)
            except Exception as _sync_err:
                logger.debug("自动同步校验失败（不阻断）: %s", _sync_err)
            # 执行前安全审批（临时 Action 口径：靶点名取 target/anchor_ref）
            approved = await self._approve_batch(manager, steps)
            if approved is not None:
                return approved
            result = await self._run_batch(manager, steps, hwnd, profile)
            # O4 录制：全批成功且带 record_as → 沉淀为可重放路径
            record_as = batch.get("record_as") if isinstance(batch, dict) else None
            if result["ok"] and record_as and profile is not None:
                from deskpilot.profile.learning import TaskPathRecorder

                TaskPathRecorder().record_batch(profile, steps, record_as)
                try:
                    await manager.profile_store.save(profile)
                except Exception as e:
                    logger.warning("批路径落盘失败（不阻断）: %s", e)
            return json.dumps(result, ensure_ascii=False)

        @mcp.tool()
        async def deskpilot_locate(request_json: str, target_app: str = "") -> str:
            """像素取证定位（服务端截图+策略计算，直接返回坐标，宿主免写脚本）。
            request_json={\"strategy\":\"selected_row|bold_text_row|color_region|icon_row\",
            \"index\":-1, \"roi\":[x,y,w,h], ...}。返回
            {\"ok\",\"xy\":[cx,cy],\"bbox\":[x,y,w,h],\"confidence\"}。
            可单独调用，也可作为 act_batch 内 locate 步骤。"""
            import asyncio
            import json

            try:
                request = json.loads(request_json)
            except Exception as e:
                return f"[FAIL] request_json 非法: {e}"
            manager = skill._get_manager()
            hwnd = 0
            if target_app:
                hwnd = (manager.window_manager.find_window(process_name=target_app)
                        or manager.window_manager.find_window(
                            title_pattern=f"*{target_app}*") or 0)
            if not hwnd:
                return "[FAIL] 未找到目标窗口"
            try:
                from deskpilot.perception import locator_strategies
                from deskpilot.perception.pixel_locator import load_image
                from deskpilot.perception.screenshot import ScreenCapture

                png = await asyncio.to_thread(ScreenCapture().capture_client, hwnd)
                r = locator_strategies.locate(load_image(png), request)
            except Exception as e:
                return f"[FAIL] 定位异常: {e}"
            return json.dumps(r, ensure_ascii=False)

        @mcp.tool()
        async def deskpilot_replay(intent_json: str, target_app: str = "") -> str:
            """经验路径重放（v1.4 O4：宿主通道第二次执行同任务的快通道）。
            intent_json={\"intent\":\"意图名\",\"vars\":{\"new_name\":\"MM3\"}}。
            命中 act_batch(record_as=...) 沉淀的路径 → 服务端整段执行（锐点
            重解析+locate 重定位，漂移免疫）；未命中返回 no_path，宿主走正常流程。
            成功/失败自动更新路径经验（连续 2 败移除）。"""
            import json
            from datetime import datetime

            from deskpilot.config import get_settings

            settings = get_settings()
            if not settings.host_replay_enabled:
                return "[FAIL] 宿主重放已关闭（host_replay_enabled=False）"
            try:
                req = json.loads(intent_json)
            except Exception as e:
                return f"[FAIL] intent_json 非法: {e}"
            intent = (req.get("intent") or "").strip() if isinstance(req, dict) else ""
            variables = req.get("vars") or {}
            if not intent:
                return "[FAIL] 缺少 intent"
            manager = skill._get_manager()
            if not target_app:
                return "[FAIL] 重放需指定 target_app（窗口定位+Profile 加载）"
            hwnd = (manager.window_manager.find_window(process_name=target_app)
                    or manager.window_manager.find_window(
                        title_pattern=f"*{target_app}*") or 0)
            if not hwnd:
                return "[FAIL] 未找到目标窗口"
            # v2.0 焦点保障：重放路径同样依赖前台窗口（键盘操作）
            try:
                manager.window_manager.ensure_focus(hwnd)
            except Exception as e:
                return f"[FAIL] 目标窗口焦点切换失败（操作将发送到错误窗口）: {e}"
            profile = await manager.profile_store.get_by_app_name(target_app)
            if profile is None:
                return "[FAIL] 无 Profile（先 deskpilot_inspect）"
            from deskpilot.profile.learning import TaskPathRecorder, apply_vars

            tp = TaskPathRecorder.match(profile, intent)
            if tp is None:
                return json.dumps({"ok": False, "reason": "no_path",
                                   "hint": "无匹配经验路径，宿主正常流程执行，"
                                           "可用 act_batch(record_as=...) 录制"},
                                  ensure_ascii=False)
            steps = apply_vars([dict(s) for s in tp.steps], variables)
            approved = await self._approve_batch(manager, steps)
            if approved is not None:
                return approved
            result = await self._run_batch(manager, steps, hwnd, profile)
            if result["ok"]:
                tp.success_count += 1
                tp.fail_count = 0
                tp.last_used_at = datetime.now()
                result["replayed"] = tp.intent
            else:
                TaskPathRecorder.record_replay_failure(profile, tp.intent)
                result["replay_failed"] = tp.intent
            try:
                await manager.profile_store.save(profile)
            except Exception as e:
                logger.warning("重放经验落盘失败（不阻断）: %s", e)
            return json.dumps(result, ensure_ascii=False)

        # ── Profile 同步校验（v1.5 锚点可信闭环）──

        @mcp.tool()
        async def deskpilot_sync_profile(app_name: str) -> str:
            """Profile 同步校验：对当前运行中的软件执行感知探查，与已存储 Profile
            逐项对比，自动修正不一致的锚点（bbox/签名/存在性）。
            返回同步结果摘要（更新了哪些、新增了哪些、标记失效了哪些）。"""
            import asyncio
            import json


            manager = skill._get_manager()
            profile = await manager.profile_store.get_by_app_name(app_name)
            if profile is None:
                return f"[FAIL] 无 {app_name} 的 Profile（先 deskpilot_inspect）"
            hwnd = (manager.window_manager.find_window(process_name=app_name)
                    or manager.window_manager.find_window(
                        title_pattern=f"*{app_name}*") or 0)
            if not hwnd:
                return f"[FAIL] 未找到 {app_name} 窗口（请先启动该软件）"
            try:
                from deskpilot.perception.screenshot import ScreenCapture
                from deskpilot.profile.sync import sync_profile

                shot_png = await asyncio.to_thread(
                    ScreenCapture().capture_client, hwnd)
                # 获取当前窗口尺寸
                try:
                    meta = await asyncio.to_thread(self._calibration_meta, hwnd)
                    window_size, dpi = meta["client_size"], meta["dpi"]
                except Exception:
                    window_size = profile.calibration_info.window_size
                    dpi = profile.calibration_info.dpi
                if not window_size or window_size == (0, 0):
                    return "[FAIL] 无法获取窗口尺寸"
                synced, report = sync_profile(
                    profile, shot_png, window_size, dpi)
                # 保存同步后的 Profile
                try:
                    await manager.profile_store.save(synced)
                except Exception as e:
                    logger.warning("同步后 Profile 保存失败: %s", e)
                return json.dumps(report.to_dict(), ensure_ascii=False)
            except Exception as e:
                return f"[FAIL] 同步校验失败: {e}"

        # ── 视觉标定（经验沉淀层 T4，docs/12 §8.3）──

        @mcp.tool()
        async def deskpilot_calibrate(app_name: str) -> str:
            """视觉标定（纯自绘 GUI 应用）：定位窗口并返回客户区截图（base64）+
            窗口元数据。宿主 Agent 看图枚举交互元素，再经
            deskpilot_commit_calibration 回传入库（DeskPilot 不调视觉模型）。
            标定后同软件后续操作优先按 Profile vision 锚点编排，窗口未缩放时免重复看图。"""
            import asyncio
            import base64
            import json

            manager = skill._get_manager()
            hwnd = (manager.window_manager.find_window(process_name=app_name)
                    or manager.window_manager.find_window(title_pattern=f"*{app_name}*")
                    or 0)
            if not hwnd:
                return f"[FAIL] 未找到 {app_name} 窗口（请先启动该软件）"
            try:
                meta = await asyncio.to_thread(self._calibration_meta, hwnd)
                from deskpilot.perception.screenshot import ScreenCapture

                png = await asyncio.to_thread(ScreenCapture().capture_client, hwnd)
            except Exception as e:
                return f"[FAIL] 标定截图失败: {e}"
            payload = {"success": True, "app_name": app_name, "hwnd": hwnd,
                       "client_size": meta["client_size"], "dpi": meta["dpi"],
                       "screenshot_b64": base64.b64encode(png).decode("ascii"),
                       "hint": "请枚举图中可交互元素，调 deskpilot_commit_calibration 回传："
                               "[{\"name\": \"语义名\", \"bbox\": [x, y, w, h], "
                               "\"control_type\": \"Button\"}]（客户区坐标）"}
            return json.dumps(payload, ensure_ascii=False)

        @mcp.tool()
        async def deskpilot_commit_calibration(app_name: str, elements_json: str) -> str:
            """提交视觉标定结果：将宿主枚举的元素清单写入 Profile（source=vision）。
            elements_json=[{\"name\", \"bbox\": [x,y,w,h], \"control_type\"?}]，
            bbox 为客户区坐标。校验：名称非空、bbox 在客户区内、总数 ≤ 100；
            v1.3 闭环校验：逐锚点区域内容存在性交叉检查（拒绝全背景色 bbox），
            并采集 anchor_signature（运行时 relocate 用）。"""
            import asyncio
            import json

            from deskpilot.profile.learning import ExperienceLearner
            from deskpilot.profile.models import SoftwareProfile

            try:
                elements = json.loads(elements_json)
                if not isinstance(elements, list):
                    raise ValueError("elements_json 需为数组")
            except Exception as e:
                return f"[FAIL] elements_json 非法: {e}"
            manager = skill._get_manager()
            profile = await manager.profile_store.get_by_app_name(app_name)
            if profile is None:
                # 纯自绘应用可能从未探查：创建骨架 Profile（uia_coverage=low）
                profile = SoftwareProfile(app_name=app_name, process_name=app_name,
                                          uia_coverage="low")
            # 窗口尺寸：优先当前运行窗口实测，其次既有标定元数据
            hwnd = (manager.window_manager.find_window(process_name=app_name)
                    or manager.window_manager.find_window(title_pattern=f"*{app_name}*")
                    or 0)
            shot_png = None
            if hwnd:
                try:
                    meta = await asyncio.to_thread(self._calibration_meta, hwnd)
                    window_size, dpi = meta["client_size"], meta["dpi"]
                    from deskpilot.perception.screenshot import ScreenCapture

                    shot_png = await asyncio.to_thread(
                        ScreenCapture().capture_client, hwnd)
                except Exception:
                    window_size = profile.calibration_info.window_size
                    dpi = profile.calibration_info.dpi
            else:
                window_size = profile.calibration_info.window_size
                dpi = profile.calibration_info.dpi
            if not window_size or window_size == (0, 0):
                return "[FAIL] 无法确定客户区尺寸（请先运行应用并 deskpilot_calibrate）"
            learner = ExperienceLearner()
            # v1.5.2: 传递探查预选参照锚点给标定阶段
            ref_names = set(profile.ref_anchor_names) if profile.ref_anchor_names else set()
            if ref_names:
                ref_dicts = []
                for el in profile.interactive_elements:
                    if el.name in ref_names and el.is_ref_anchor:
                        x, y, w, h = el.bounding_rect
                        ref_dicts.append({"name": el.name, "bbox": (x, y, w, h)})
                if ref_dicts:
                    learner.set_ref_anchor_candidates(ref_dicts)
            # v1.3 闭环校验（P-06）：传入当次截图做区域存在性检查+签名采集
            commit_result = learner.commit_vision_elements(
                elements, window_size, dpi, screenshot_png=shot_png)
            if commit_result["stored"] == 0:
                return f"[FAIL] 无有效元素: {json.dumps(commit_result['skipped'], ensure_ascii=False)}"
            await learner.flush(profile, manager.profile_store)
            return json.dumps({"ok": True, **commit_result}, ensure_ascii=False)

        # ── M7 生态打通（docs/18 §7.2）──────────────────────

        @mcp.tool()
        async def deskpilot_skill_export(
            app_name: str,
            output_path: str = "",
        ) -> str:
            """导出 Profile 为 SKILL.md 格式（AgentTeams 兼容，docs/18 §7.2 M7）。
            app_name=目标软件名；output_path 缺省导出到 ~/.deskpilot/skills/。"""
            from deskpilot.profile.skill_export import profile_to_skill_file
            from deskpilot.profile.store import SoftwareProfileStore

            store = SoftwareProfileStore()
            profile = await store.get_by_app_name(app_name)
            if profile is None:
                return f"[FAIL] 无 {app_name} 的 Profile（先 deskpilot_inspect）"
            path = profile_to_skill_file(profile, output_dir=output_path)
            return f"[OK] SKILL.md 已导出: {path}"

        @mcp.tool()
        async def deskpilot_skill_list() -> str:
            """列出所有可导出为 SKILL.md 的 Profile（docs/18 §7.2 M7）"""
            from deskpilot.profile.skill_export import list_skill_exports
            from deskpilot.profile.store import SoftwareProfileStore

            profiles = await SoftwareProfileStore().list_all()
            if not profiles:
                return "[INFO] 无可用 Profile"
            exports = list_skill_exports(profiles)
            lines = [f"{e['app_name']} | proc={e['process_name']}"
                     f" | completeness={e['completeness']:.2f}"
                     f" | 快捷键={e['shortcut_count']}"
                     f" | 菜单={e['menu_count']}"
                     f" | 元素={e['element_count']}"
                     + (" | 有经验路径" if e['has_task_paths'] else "")
                     for e in exports]
            return "\n".join(lines)

        self._mcp = mcp
        return mcp

    # ── 经验沉淀辅助（docs/12）───────────────────────────

    async def _approve_batch(self, manager, steps: list[dict]) -> Optional[str]:
        """批步骤执行前安全审批：逐步构造临时 Action 过 SafetyGuard。

        locate 步骤无副作用跳过；靶点名取 target/anchor_ref（语义风险判定
        依据）；$ 绑定变量从审批 params 中排除。任一步被拒返回 [FAIL] 文案，
        全部通过返回 None。
        """

        from deskpilot.models import Action

        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                return f"[FAIL] 批步骤 {i} 非法（需 dict）"
            if step.get("type") == "locate":
                continue  # 只读取证，无副作用
            prov: dict = {"type": step.get("type"),
                          "target": step.get("target") or step.get("anchor_ref", "")}
            if step.get("shortcut"):
                prov["shortcut"] = step["shortcut"]
            params = {k: v for k, v in (step.get("params") or {}).items()
                      if not (isinstance(v, str) and v.startswith("$"))}
            xy = step.get("xy")
            if xy is not None and not (isinstance(xy, str) and xy.startswith("$")):
                params["xy"] = xy
            if params:
                prov["params"] = params
            try:
                action = Action.model_validate(prov)
            except Exception as e:
                return f"[FAIL] 批步骤 {i} 非法: {e}"
            if not await manager.operator.safety.approve(action):
                return f"[FAIL] 批步骤 {i} 被安全护栏拒绝: {action.target}"
        return None

    async def _run_batch(self, manager, steps: list[dict], hwnd: int,
                         profile) -> dict:
        """BatchRunner 包装：工作线程执行批步骤，返回结构化结果"""
        import asyncio

        from deskpilot.agents.batch_runner import BatchRunner

        runner = BatchRunner(manager.operator.executor)
        return await asyncio.to_thread(runner.run, steps, hwnd, profile, True)

    @staticmethod
    async def _record_candidate(manager, target_app: str, intent: str,
                                key: str) -> None:
        """宿主代答快捷键成功 → candidate 入库（T3；无 Profile 时跳过）"""
        if not target_app or not intent or not key:
            return
        try:
            profile = await manager.profile_store.get_by_app_name(target_app)
            if profile is None:
                return
            manager.operator.learner.record_success(
                intent, key, source="candidate")
            await manager.operator.learner.flush(profile, manager.profile_store)
        except Exception as e:  # 经验增益失败不影响执行结果
            logger.warning("candidate 沉淀失败（忽略）: %s", e)

    @staticmethod
    def _calibration_meta(hwnd: int) -> dict:
        """窗口标定元数据：客户区尺寸 + 系统 DPI（同步，to_thread 调用）"""
        try:  # pragma: no cover - 依赖真实系统
            import win32gui

            rect = win32gui.GetClientRect(hwnd)  # (0, 0, w, h)
            client_size = (rect[2], rect[3])
        except Exception:
            client_size = (0, 0)
        try:
            from deskpilot.perception.coord_mapper import get_system_dpi

            dpi = get_system_dpi()
        except Exception:
            dpi = 96
        return {"client_size": client_size, "dpi": dpi}

    async def _auto_sync_profile(self, manager, app_name: str, hwnd: int) -> None:
        """自动 Profile 同步校验（首次交互触发，结果仅日志记录，不阻断主流程）"""
        import asyncio

        from deskpilot.perception.screenshot import ScreenCapture
        from deskpilot.profile.sync import sync_profile

        profile = await manager.profile_store.get_by_app_name(app_name)
        if profile is None:
            return
        # 仅对有 vision 锚点的 Profile 做同步
        vision_count = sum(1 for e in profile.interactive_elements
                          if e.source == "vision")
        if vision_count == 0:
            return
        try:
            shot_png = await asyncio.to_thread(
                ScreenCapture().capture_client, hwnd)
            meta = await asyncio.to_thread(self._calibration_meta, hwnd)
            window_size, dpi = meta["client_size"], meta["dpi"]
            if not window_size or window_size == (0, 0):
                return
            synced, report = sync_profile(profile, shot_png, window_size, dpi)
            if report.anchors_updated > 0 or report.anchors_stale > 0:
                await manager.profile_store.save(synced)
                logger.info("自动同步 [%s]: %s", app_name, report.summary)
        except Exception as e:
            logger.debug("自动同步校验失败（不阻断）: %s", e)

    # ── 启动 ─────────────────────────────────────────────────────────

    async def run(self, transport: str = "stdio"):
        """启动 MCP Server（stdio 优先；docs/05 §4.1）

        注意：FastMCP.run() 内部调 anyio.run，无法在已有事件循环中 await；
        直接 await run_stdio_async 以兼容 asyncio.run(server.run()) 调用方式。
        """
        mcp = self._mcp or self.build_mcp()
        if transport == "stdio":
            await mcp.run_stdio_async()
        elif transport == "sse":
            raise NotImplementedError("SSE 传输为 Day 11+ 增强（MVP 仅 stdio）")
        else:
            raise ValueError(f"未知传输方式: {transport}（支持 stdio）")

    # ── 格式化 ───────────────────────────────────────────────────────

    @staticmethod
    def _format_result(result) -> str:
        """执行结果 → 可读文本（步骤摘要 + 审计要点）"""
        status = "SUCCESS" if result.success else "FAIL"
        lines = [f"[{status}] 耗时 {result.duration_ms}ms | 步数 {len(result.steps)}"
                 f" | Profile: {result.profile_used or '无'}"]
        for i, step in enumerate(result.steps, 1):
            action = step.get("action", {})
            mark = "OK" if step.get("success") else "FAIL"
            lines.append(f"  {mark} step{i}: {action.get('type')}"
                         f" -> {action.get('target') or action.get('params', {}).get('text', '')}")
        if result.error:
            lines.append(f"error: {result.error}")
        return "\n".join(lines)

    @staticmethod
    def _format_profile(profile) -> str:
        """SoftwareProfile → 可读摘要"""
        shortcuts = ", ".join(s.key for s in profile.known_shortcuts[:10]) or "(无)"
        text = (f"[OK] Profile: {profile.app_name}\n"
                f"进程: {profile.process_name} | 类名: {profile.window_class}\n"
                f"元素: {len(profile.interactive_elements)} | 菜单: {len(profile.menu_structure)}"
                f" | completeness: {profile.completeness:.2f} | coverage: {profile.coverage}\n"
                f"快捷键: {shortcuts}")
        if getattr(profile, "inspection_hint", ""):
            text += f"\n指引: {profile.inspection_hint}"
        # v1.3 探查可信字段（存在时展示，旧 Profile 无字段时跳过）
        weakness = getattr(profile, "coverage_weakness", [])
        if weakness:
            text += f"\n弱项: {', '.join(weakness)} | 内容区密度: " \
                    f"{getattr(profile, 'content_density', 0):.2f}"
        anon = getattr(profile, "anonymous_tabs", [])
        if anon:
            text += f"\n匿名标签页: {len(anon)} 个（建议标定后 deskpilot_annotate 回填语义）"
        paths = getattr(profile, "task_paths", [])
        if paths:
            text += f"\n经验路径: {len(paths)} 条（{', '.join(p.intent for p in paths[:5])}）"
        # v1.5.2 参照锚点预选信息
        ref_names = getattr(profile, "ref_anchor_names", [])
        if ref_names:
            s1 = s2 = 0
            for el in profile.interactive_elements:
                if getattr(el, "is_ref_anchor", False):
                    if getattr(el, "ref_stability", "") == "S1":
                        s1 += 1
                    else:
                        s2 += 1
            text += f"\n参照锚点: {len(ref_names)} 个（S1: {s1}, S2: {s2}）"
        # v1.6 增强探查结果
        enhanced_parts = []
        if getattr(profile, "scroll_explored", False):
            enhanced_parts.append("滚动✓")
        if getattr(profile, "context_menu_explored", False):
            ctx_count = len(getattr(profile, "context_menus", []))
            enhanced_parts.append(f"右键菜单✓({ctx_count}项)")
        if getattr(profile, "dialog_explored", False):
            dlg_count = len(getattr(profile, "dialog_elements", []))
            enhanced_parts.append(f"对话框✓({dlg_count}项)")
        if getattr(profile, "auxiliary_inspected", False):
            enhanced_parts.append("辅助窗口✓")
        if enhanced_parts:
            text += f"\n增强探查: {' | '.join(enhanced_parts)}"
        variants = getattr(profile, "state_variants", [])
        if variants:
            text += f"\n状态变体: {len(variants)} 个" \
                    f"（{', '.join(v.state_name for v in variants[:5])}）"
        return text

    # ── v2.0 缺口 2：Profile 驱动动作增强 ────────────────────────────

    @staticmethod
    def _enrich_action_with_profile(action, profile, hwnd: int):
        """用 Profile 信息增强 Action（补全 Profile 派生参数）。

        增强链（仅 CLICK / CLICK_XY 生效）：
        1. ProfileConsumer 四策略查找 → 目标 UIAElement
        2. 元素有 automation_id → 设 target_automation_id（UIA 精确路径）
        3. 元素有 anchor_signature → 设 anchor_signature + anchor_bbox（relocate）
        4. 元素有 ratio_rect → 设 ratio_xy（坐标换算）
        5. 元素有 page_context → 设 page_context（页上下文预检）

        不覆盖宿主已显式设置的参数（setdefault 语义）。
        """
        if profile is None:
            return action
        from deskpilot.models import ActionType as _AT
        if action.type not in (_AT.CLICK, _AT.CLICK_XY):
            return action
        try:
            from deskpilot.profile.consumer import ProfileConsumer
            consumer = ProfileConsumer(profile)
            el = consumer.get_element_for_action(action.target or "")
        except Exception:
            return action
        if el is None:
            return action

        params = dict(action.params or {})
        # 补全 automation_id（UIA 精确路径）
        if el.automation_id and not action.target_automation_id:
            action.target_automation_id = el.automation_id
        # 补全锚点签名（relocate 用）
        if el.anchor_signature and "anchor_signature" not in params:
            params["anchor_signature"] = el.anchor_signature
            x, y, w, h = el.bounding_rect
            params["anchor_bbox"] = [x, y, w, h]
            params.setdefault("xy", [x + w // 2, y + h // 2])
            params["path_method"] = "profile_enhanced"
        # 补全归一化坐标（坐标换算）
        if el.ratio_rect and "ratio_xy" not in params:
            params["ratio_xy"] = el.ratio_rect
        # 补全页上下文（预检用）
        if el.page_context and "page_context" not in params:
            params["page_context"] = el.page_context
        action.params = params
        return action

    # ── v1.9 会话级 hwnd 缓存 + 多键降级查找 ────────────────────────────

    def _get_or_find_hwnd(self, manager, target_app: str,
                          target=None) -> int:
        """会话级 hwnd 缓存 + 多键降级查找（避免重复拉起进程）。

        查找顺序：
        1. 会话缓存（IsWindow 验证有效性）
        2. 进程名精确匹配
        3. 标题模式降级（UWP 应用进程名可能不匹配）
        4. 窗口类名降级
        5. 全部失败返回 0（调用方决定是否拉起）

        找到后回填缓存，供后续 act/observe 复用。
        """
        # 1. 缓存快路径
        cached = self._session_hwnd_cache.get(target_app)
        if cached:
            try:
                import win32gui
                if win32gui.IsWindow(cached):
                    return cached
            except Exception:
                pass
            # 缓存失效，清除
            self._session_hwnd_cache.pop(target_app, None)

        # 2-4. 多键降级查找
        hwnd = 0
        wm = manager.window_manager
        if target is not None:
            # 有 AppTarget 信息时走完整降级链
            process_name = getattr(target, "process_name", "") or ""
            title_pattern = getattr(target, "title_pattern", "") or ""
            window_class = getattr(target, "window_class", "") or ""
            if process_name:
                hwnd = wm.find_window(process_name=process_name) or 0
            if not hwnd and title_pattern:
                hwnd = wm.find_window(title_pattern=title_pattern) or 0
            if not hwnd and window_class:
                hwnd = wm.find_window(window_class=window_class) or 0
        elif target_app:
            # 无 AppTarget（act 通道）走 process_name + title_pattern 降级
            hwnd = (wm.find_window(process_name=target_app)
                    or wm.find_window(title_pattern=f"*{target_app}*")
                    or 0)

        # 5. 回填缓存
        if hwnd:
            self._session_hwnd_cache[target_app] = hwnd
        return hwnd

    def _invalidate_hwnd_cache(self, target_app: str) -> None:
        """清除指定 target_app 的缓存（窗口关闭时调用）"""
        self._session_hwnd_cache.pop(target_app, None)
