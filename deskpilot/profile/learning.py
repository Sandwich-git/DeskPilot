"""ExperienceLearner：经验沉淀层（docs/12 统一方案）。

跨任务沉淀"已验证成功的操作经验"到 SoftwareProfile：
① 快捷键兑底路径（重试切换成功 / 宿主代答成功 → known_shortcuts 扩展条目）
② 视觉标定锚点（宿主回传元素清单 → interactive_elements vision 元素）
③ 任务经验路径（v1.3 PTrade 整改：成功任务动作序列 → task_paths 可重放）

职责边界（docs/12 §2）：只记录/合并/落盘/供消费；不执行动作、不做安全判定、
不做 UIA 扫描、不做视觉理解。纯内存缓冲 + 任务末批量落盘（不落脏数据）。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from deskpilot.profile.models import Shortcut, SoftwareProfile, TaskPath, UIAElement

logger = logging.getLogger(__name__)

VISION_INITIAL_CONFIDENCE = 0.8      # 标定初始置信度（docs/12 §3.3）
VISION_VERIFIED_THRESHOLD = 0.6      # "已验证"门槛：至少一次复用验证通过（docs/12 §6）
MAX_VISION_ELEMENTS = 100            # 单次标定元素上限（T4 校验）
FAIL_STREAK_DISABLE = 2              # 连续失败降级阈值（docs/12 §5.2）
MAX_TASK_PATHS = 20                  # v1.3：经验路径条数上限（LRU 淘汰）
PATH_REPLAY_CONFIDENCE = 0.6         # v1.3：路径重放置信门槛（与 vision 已验证口径对齐）
ANCHOR_FAIL_DECAY = 0.15             # v1.3：锚点复用失败置信衰减（P2 自维护）
ANCHOR_SUCCESS_GAIN = 0.05           # v1.3：锚点复用成功置信回升
ANCHOR_FLOOR = 0.1                   # v1.3：锚点置信下限（不删除，留审计痕迹）
_LEARNED_SOURCES = ("learned", "candidate")
_NEGATIVE_FEEDBACK_SOURCES = ("learned", "candidate", "manual")


class ExperienceLearner:
    """经验沉淀器（docs/12 §8.1；纯内存缓冲，flush 时批量合并落盘）"""

    def __init__(self):
        # 快捷键事件按序缓冲：{"intent", "key", "ok", "source", "risk_level"}
        self._shortcut_events: list[dict] = []
        # vision 标定缓冲（后提交覆盖先提交）
        self._vision_commit: Optional[dict] = None
        # v1.3 任务经验路径缓冲（同一 flush 口径落盘，P-10）
        self.path_recorder = TaskPathRecorder()
        # v1.3 锚点自维护事件（P2-9）：{"name", "ok"}
        self._anchor_events: list[dict] = []
        # v1.5.2 探查预选参照锚点（inspector 识别，标定阶段消费）
        self._ref_anchor_candidates: list[dict] = []

    # ── v1.5.2 探查预选参照锚点接收 ─────────────────────────────

    def set_ref_anchor_candidates(self, ref_elements: list[dict]) -> None:
        """接收探查预选的参照锚点（name + bbox 字典列表），标定时优先用作参照。

        ref_elements 格式: [{"name": "...", "bbox": (x, y, w, h)}, ...]
        来自 inspector 识别的 S1/S2 级稳定 UIA 元素。
        """
        self._ref_anchor_candidates = [
            e for e in ref_elements if e.get("name") and e.get("bbox")
        ]

    # ── 记录接口（触发源 T1/T3，docs/12 §4）─────────────────────────

    def record_success(self, intent: str, key: str, method: str = "shortcut",
                       source: str = "learned", risk_level: str = "LOW") -> None:
        """记录兜底路径成功（T1 重试切换成功 / T3 宿主代答成功）。

        护栏：common_shortcut 常识来源不沉淀；intent/key 为空忽略。
        """
        if not intent or not key:
            return
        if method == "common_shortcut":
            logger.debug("常识快捷键不沉淀（全局知识）: %s", intent)
            return
        self._shortcut_events.append({"intent": intent, "key": key, "ok": True,
                                      "source": source, "risk_level": risk_level})

    def record_failure(self, intent: str, key: str) -> None:
        """记录复用验证失败（仅对 learned/candidate/manual 条目生效，apply 时过滤）"""
        if not intent or not key:
            return
        self._shortcut_events.append({"intent": intent, "key": key, "ok": False,
                                      "source": "", "risk_level": ""})

    # ── 视觉标定（触发源 T4）────────────────────────────────────────

    def commit_vision_elements(self, elements: list[dict],
                               window_size: tuple[int, int], dpi: int = 96,
                               screenshot_png: Optional[bytes] = None
                               ) -> dict:
        """校验并缓冲宿主回传的视觉元素清单（docs/12 §8.3）。

        v1.3 闭环校验（P-06）：传入 screenshot_png（当次 calibrate 截图）时，
        逐锚点做区域内容存在性交叉检查（拒绝全背景色 bbox），并为有效
        锚点采集 anchor_signature（relocate 用）；名称含"页-"前缀时自动
        解析 page_context（跨页误点防护）。缺省截图时行为与 v1.2 一致。

        Returns: {"stored": N, "skipped": [{"name", "reason"}]}
        """
        win_w, win_h = window_size
        valid: list[dict] = []
        skipped: list[dict] = []
        if len(elements) > MAX_VISION_ELEMENTS:
            return {"stored": 0, "skipped": [
                {"name": "", "reason": f"元素数量超限（>{MAX_VISION_ELEMENTS}）"}]}
        # 截图仅加载一次（交叉检查与签名采集共用）
        shot_img = None
        if screenshot_png:
            try:
                from deskpilot.perception.pixel_locator import load_image

                shot_img = load_image(screenshot_png)
            except Exception as e:
                logger.warning("标定截图解析失败，跳过闭环校验: %s", e)
        for el in elements:
            name = (el.get("name") or "").strip()
            bbox = el.get("bbox")
            if not name:
                skipped.append({"name": "", "reason": "名称为空"})
                continue
            if (not isinstance(bbox, (list, tuple)) or len(bbox) != 4
                    or not all(isinstance(v, (int, float)) for v in bbox)):
                skipped.append({"name": name, "reason": "bbox 非法（需 4 元数值）"})
                continue
            x, y, w, h = (int(v) for v in bbox)
            if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > win_w or y + h > win_h:
                skipped.append({"name": name, "reason": "bbox 越出客户区"})
                continue
            sig = None
            if shot_img is not None:
                from deskpilot.perception import pixel_locator

                if not pixel_locator.region_has_content(shot_img, (x, y, w, h)):
                    skipped.append({"name": name, "reason": "区域无内容（与背景同色，疑似标定偏差）"})
                    continue
                sig = pixel_locator.compute_signature(shot_img, (x, y, w, h))
            valid.append({"name": name, "bbox": (x, y, w, h),
                          "control_type": el.get("control_type") or "Button",
                          "anchor_signature": sig,
                          "page_context": parse_page_context(name)})
        if valid:
            self._vision_commit = {"elements": valid, "window_size": (win_w, win_h),
                                   "dpi": dpi}
        # v1.5: 计算 ratio_rect 和 offset_from（docs/17 §3.2/§4.1）
        from deskpilot.perception.coord_mapper import rect_to_ratio
        # v1.5.2: 参照锚点候选池——优先使用探查预选的 UIA 参照锚点
        if self._ref_anchor_candidates:
            ref_pool = self._ref_anchor_candidates + valid  # UIA 参照 + vision 元素
        else:
            ref_pool = valid  # 无预选时回退当前行为
        for el_dict in valid:
            bbox = el_dict["bbox"]
            el_dict["ratio_rect"] = list(rect_to_ratio(bbox, (win_w, win_h)))
            # v1.5.1: X/Y 轴分离 offset_from（不同轴可使用不同参照锚点）
            el_dict["offset_from"] = self._compute_offset_from(
                bbox, (win_w, win_h), all_elements=ref_pool, self_name=el_dict["name"])
        return {"stored": len(valid), "skipped": skipped}

    # ── v1.3 任务路径便捷接口（operator 接线用，转发 path_recorder）──

    def path_begin(self) -> None:
        self.path_recorder.begin()

    def path_record(self, action_dict: dict) -> None:
        self.path_recorder.record_step(action_dict)

    def path_finish(self, intent: str, success: bool) -> None:
        self.path_recorder.finish(intent, success)

    # ── v1.3 锚点自维护（P2-9：复用成败→置信升降，接入既有 flush 通道）──

    def record_anchor_failure(self, name: str) -> None:
        """vision 锚点复用失败上报（executor/operator 验证失败时调用）"""
        if name:
            self._anchor_events.append({"name": name, "ok": False})

    def record_anchor_success(self, name: str) -> None:
        """vision 锚点复用成功上报（置信回升，逐步晋升已验证档）"""
        if name:
            self._anchor_events.append({"name": name, "ok": True})

    def _compute_offset_from(self, bbox: tuple[int, int, int, int],
                             window_size: tuple[int, int],
                             all_elements: Optional[list[dict]] = None,
                             self_name: str = "") -> Optional[dict]:
        """计算 bbox 中心相对于参照锚点的 X/Y 轴分离偏移（docs/17 §4.1）。

        v1.5.1：X/Y 轴可使用不同参照锚点。选择策略：
        - X 轴：优先选择目标左侧、靠近结构边界的锚点（如文件面板内按钮）
          → 当面板宽度变化时，参照锚点随面板移动，偏移量 dx 不变
        - Y 轴：优先选择目标上方、靠近工具栏的锚点（如标签页按钮）
          → 垂直布局通常稳定，dy 不变

        返回格式: {"x": {"ref": name, "dx": offset}, "y": {"ref": name, "dy": offset}}
        无合适参照时回退窗口左上角。
        """
        cx = bbox[0] + bbox[2] // 2
        cy = bbox[1] + bbox[3] // 2

        # 无其他锚点可参照时回退窗口左上角
        if not all_elements or len(all_elements) <= 1:
            return {"ref": "__window_top_left__", "dx": cx, "dy": cy}

        candidates = [e for e in all_elements
                      if e.get("name") and e["name"] != self_name]
        if not candidates:
            return {"ref": "__window_top_left__", "dx": cx, "dy": cy}

        # ── X 轴参照选择 ──
        # 策略：选目标左侧、X 最大的锚点（最靠近内容区左边界/面板右边缘）
        left_refs = [e for e in candidates
                     if (e["bbox"][0] + e["bbox"][2] // 2) < bbox[0]]
        if left_refs:
            x_ref = max(left_refs,
                        key=lambda e: e["bbox"][0] + e["bbox"][2] // 2)
        else:
            # 无左侧锚点，选 X 最小的锚点（最靠左的稳定元素）
            x_ref = min(candidates,
                        key=lambda e: e["bbox"][0] + e["bbox"][2] // 2)

        x_ref_cx = x_ref["bbox"][0] + x_ref["bbox"][2] // 2

        # ── Y 轴参照选择 ──
        # 策略：选目标上方、Y 最大的锚点（最靠近工具栏下边缘）
        top_refs = [e for e in candidates
                    if (e["bbox"][1] + e["bbox"][3] // 2) < bbox[1]]
        if top_refs:
            y_ref = max(top_refs,
                        key=lambda e: e["bbox"][1] + e["bbox"][3] // 2)
        else:
            # 无上方锚点，选 Y 最小的锚点（最靠上的稳定元素）
            y_ref = min(candidates,
                        key=lambda e: e["bbox"][1] + e["bbox"][3] // 2)

        y_ref_cy = y_ref["bbox"][1] + y_ref["bbox"][3] // 2

        return {
            "x": {"ref": x_ref["name"], "dx": cx - x_ref_cx},
            "y": {"ref": y_ref["name"], "dy": cy - y_ref_cy},
        }

    # ── 合并与落盘 ──────────────────────────────────────────────────

    def has_pending(self) -> bool:
        return bool(self._shortcut_events or self._vision_commit
                    or self.path_recorder.has_pending or self._anchor_events)

    def apply(self, profile: SoftwareProfile) -> bool:
        """合并缓冲 → Profile（不写盘）。返回是否有变更。"""
        changed = False
        if self._shortcut_events:
            changed |= self._apply_shortcut_events(profile)
            self._shortcut_events = []
        if self._vision_commit:
            changed |= self._apply_vision_commit(profile)
            self._vision_commit = None
        if self.path_recorder.has_pending:
            changed |= self.path_recorder.apply(profile)
        if self._anchor_events:
            changed |= self._apply_anchor_events(profile)
            self._anchor_events = []
        return changed

    async def flush(self, profile: SoftwareProfile, store) -> bool:
        """合并并经 Store 原子写落盘；无变更返回 False。写盘失败仅告警不抛出。"""
        if not self.apply(profile):
            return False
        try:
            await store.save(profile)
        except Exception as e:
            logger.warning("经验沉淀写盘失败（不阻塞任务）: %s", e)
            return False
        return True

    def reset(self) -> None:
        """丢弃缓冲（任务失败时不落脏数据，docs/12 T2）"""
        self._shortcut_events = []
        self._vision_commit = None
        self.path_recorder = TaskPathRecorder()
        self._anchor_events = []
        self._ref_anchor_candidates = []

    # ── 内部：快捷键事件合并 ─────────────────────────────────────────

    def _apply_shortcut_events(self, profile: SoftwareProfile) -> bool:
        changed = False
        for ev in self._shortcut_events:
            intent, key = ev["intent"], ev["key"]
            entry = self._find_entry(profile, intent, key)
            if ev["ok"]:
                if entry is None:
                    profile.known_shortcuts.append(Shortcut(
                        key=key, action=intent,
                        source="candidate" if ev["source"] == "candidate" else "learned",
                        success_count=1, risk_level=ev["risk_level"] or "LOW",
                        last_used_at=datetime.now()))
                else:
                    entry.success_count += 1
                    entry.last_used_at = datetime.now()
                    if entry.source == "candidate":
                        entry.source = "learned"  # 复用验证通过 → 晋升（docs/12 §5.2）
                    entry.fail_count = 0          # 成功重置连续失败计数
                changed = True
            else:
                if entry is None or entry.source not in _NEGATIVE_FEEDBACK_SOURCES:
                    continue  # 探查条目不做负反馈（UIA 实测数据可靠）
                entry.fail_count += 1
                if entry.source == "candidate":
                    profile.known_shortcuts.remove(entry)  # 未验证知识不容错
                elif entry.fail_count >= FAIL_STREAK_DISABLE:
                    entry.is_available = False     # 保留条目留审计痕迹
                changed = True
        self._dedupe_intent_conflicts(profile)
        return changed

    @staticmethod
    def _find_entry(profile: SoftwareProfile, intent: str,
                    key: str) -> Optional[Shortcut]:
        """精确定位 (intent, key) 条目（action 忽略大小写比对）"""
        for sc in profile.known_shortcuts:
            if sc.key.lower() == key.lower() and sc.action.lower() == intent.lower():
                return sc
        return None

    @staticmethod
    def _dedupe_intent_conflicts(profile: SoftwareProfile) -> None:
        """同 intent 多 key 冲突：保留置信度高者，败者 fail_count+1（docs/12 §5.1）"""
        by_intent: dict[str, list[Shortcut]] = {}
        for sc in profile.known_shortcuts:
            if sc.source in _LEARNED_SOURCES and sc.is_available:
                by_intent.setdefault(sc.action.lower(), []).append(sc)
        for entries in by_intent.values():
            if len(entries) < 2:
                continue
            entries.sort(key=lambda s: s.experience_confidence, reverse=True)
            for loser in entries[1:]:
                loser.fail_count += 1

    # ── 内部：vision 标定合并 ────────────────────────────────────────

    def _apply_vision_commit(self, profile: SoftwareProfile) -> bool:
        commit = self._vision_commit or {}
        win_w, win_h = commit.get("window_size", (0, 0))
        stored = 0
        for el in commit.get("elements", []):
            new_el = UIAElement(
                name=el["name"], control_type=el["control_type"],
                bounding_rect=el["bbox"], source="vision",
                confidence=VISION_INITIAL_CONFIDENCE,
                anchor_signature=el.get("anchor_signature"),
                page_context=el.get("page_context", ""),
                ratio_rect=el.get("ratio_rect"),
                offset_from=el.get("offset_from"))
            # 按名称去重：重复标定覆盖旧 bbox 并重置置信度（docs/12 §5.1）
            replaced = False
            for i, old in enumerate(profile.interactive_elements):
                if old.source == "vision" and old.name == el["name"]:
                    profile.interactive_elements[i] = new_el
                    replaced = True
                    break
            if not replaced:
                profile.interactive_elements.append(new_el)
            stored += 1
        if stored == 0:
            return False
        profile.vision_calibrated = True
        profile.vision_stale = False
        profile.calibration_info.window_size = (win_w, win_h)
        if commit.get("dpi"):
            profile.calibration_info.dpi = commit["dpi"]
        logger.info("视觉标定入库: %s（%d 元素, %dx%d）",
                    profile.app_name, stored, win_w, win_h)
        return True

    # ── 内部：v1.3 锚点自维护合并（P2-9）───────────────────

    def _apply_anchor_events(self, profile: SoftwareProfile) -> bool:
        """锚点置信升降：失败衰减（下限 ANCHOR_FLOOR，不删除留审计痕迹），
        成功回升（上限 1.0）；仅对 source=vision 条目生效"""
        changed = False
        by_name = {el.name: el for el in profile.interactive_elements
                   if el.source == "vision" and el.name}
        for ev in self._anchor_events:
            el = by_name.get(ev["name"])
            if el is None:
                continue
            if ev["ok"]:
                new_conf = min(1.0, el.confidence + ANCHOR_SUCCESS_GAIN)
            else:
                new_conf = max(ANCHOR_FLOOR, el.confidence - ANCHOR_FAIL_DECAY)
            if abs(new_conf - el.confidence) > 1e-9:
                el.confidence = round(new_conf, 3)
                changed = True
                if not ev["ok"] and new_conf < VISION_VERIFIED_THRESHOLD:
                    logger.info("锚点降级: %s → %.2f（跌出已验证档）",
                                ev["name"], new_conf)
        return changed


# ── v1.3 页上下文解析与任务路径沉淀（PTrade 整改批次）──────────────


def parse_page_context(name: str) -> str:
    """从"页名-元素名"约定解析页上下文（"研究页-新建文本文件" → "研究页"）"""
    if "页-" in name:
        return name.split("页-", 1)[0] + "页"
    return ""


def compact_step(action_dict: dict, calibration_size: Optional[tuple[int, int]] = None) -> dict:
    """动作序列沉淀前的压缩：去易变字段，保留可重放的最小集。

    v1.4（O4）：宿主批通道步骤额外保留可重放形态键：
    anchor_ref（锚点引用）/ strategy+bind_to（locate 取证）/ roi/index 策略参数。
    v1.5（docs/17 §3.2/§4.1）：新增 ratio_xy 归一化比例坐标 + offset_from 锚点偏移。
    """
    keep = {"type": action_dict.get("type"), "target": action_dict.get("target", "")}
    params = action_dict.get("params") or {}
    kept_params = {k: v for k, v in params.items()
                   if k in ("xy", "text", "keys", "keys_seq", "method", "to",
                            "seconds", "page_context")}
    # v1.5: 归一化比例坐标（docs/17 §3.2）
    if calibration_size and "xy" in kept_params:
        from deskpilot.perception.coord_mapper import to_ratio
        xy = kept_params["xy"]
        if isinstance(xy, (list, tuple)) and len(xy) == 2:
            kept_params["ratio_xy"] = list(to_ratio((xy[0], xy[1]), calibration_size))
    # v1.5: 锚点偏移坐标（docs/17 §4.1）
    if action_dict.get("offset_from") is not None:
        kept_params["offset_from"] = action_dict["offset_from"]
    if kept_params:
        keep["params"] = kept_params
    if action_dict.get("shortcut"):
        keep["shortcut"] = action_dict["shortcut"]
    for key in ("anchor_ref", "strategy", "bind_to", "roi", "index"):
        if action_dict.get(key) is not None:
            keep[key] = action_dict[key]
    return keep


def apply_vars(steps: list[dict], variables: Optional[dict]) -> list[dict]:
    """重放变量注入（v1.4 O4）：替换步骤中 "$name" 形态的字符串值。

    如 type_text 的 params.text="$new_name" + vars={"new_name":"MM3"}
    → text="MM3"；带 "." 的引用（如 $ROW.center）不属变量，留给绑定解析。
    """
    if not variables:
        return [dict(s) for s in steps]

    def sub(v):
        if isinstance(v, str) and v.startswith("$") and "." not in v:
            key = v[1:]
            if key in variables:
                return variables[key]
        return v

    out = []
    for step in steps:
        s = dict(step)
        if isinstance(s.get("params"), dict):
            s["params"] = {k: sub(v) for k, v in s["params"].items()}
        out.append(s)
    return out


class TaskPathRecorder:
    """任务经验路径沉淀器（v1.3 P-10）：成功任务动作序列 → Profile.task_paths

    与 ExperienceLearner 职责分离：本类只做路径缓冲与合并（纯内存），
    落盘仍走 ExperienceLearner.flush/store 原子写口径（任务末批量，
    失败任务不落脏数据）。重放门槛与失败降级沿用 Shortcut 同款
    经验口径（拉普拉斯置信度 + 连续 2 败移除）。
    """

    def __init__(self):
        self._steps: list[dict] = []
        self._recording = False
        # 任务末待合并结果：{"intent", "ok"}（apply 时消费）
        self._pending: Optional[dict] = None

    def begin(self) -> None:
        self._steps = []
        self._recording = True

    def record_step(self, action_dict: dict) -> None:
        if self._recording and action_dict:
            self._steps.append(compact_step(action_dict))

    def finish(self, intent: str, success: bool) -> None:
        """任务结束：成功且有步骤 → 缓冲待合并；失败/空序列 → 丢弃"""
        steps, self._steps, self._recording = self._steps, [], False
        if success and intent and steps:
            self._pending = {"intent": intent, "ok": True, "steps": steps}
        elif not success and intent:
            self._pending = {"intent": intent, "ok": False, "steps": []}
        else:
            self._pending = None

    def record_batch(self, profile: SoftwareProfile, steps: list[dict],
                     intent: str) -> bool:
        """宿主批通道录制（v1.4 O4）：压缩后直接合并入 profile.task_paths。

        与 finish/apply 的缓冲式不同：批通道在 MCP 层已确认全批成功，
        即时合并（后续由调用方 flush 落盘）。失败任务不调用本方法（T2 口径）。
        """
        if not intent or not steps:
            return False
        compacted = [compact_step(s) for s in steps]
        return self._commit_steps(profile, intent, compacted)

    @property
    def has_pending(self) -> bool:
        return self._pending is not None

    def apply(self, profile: SoftwareProfile) -> bool:
        """合并待处理结果 → Profile（不写盘）。返回是否有变更。"""
        pending, self._pending = self._pending, None
        if pending is None:
            return False
        if pending["ok"]:
            return self._commit_steps(profile, pending["intent"], pending["steps"])
        return self.record_replay_failure(profile, pending["intent"])

    def _commit_steps(self, profile: SoftwareProfile, intent: str,
                      steps: list[dict]) -> bool:
        """成功路径合并：同名路径更新+bump，新路径 LRU 入栈"""
        if not intent or not steps:
            return False
        for tp in profile.task_paths:
            if tp.intent.lower() == intent.lower():
                tp.steps = steps  # 最新成功序列为准（环境可能微调）
                tp.success_count += 1
                tp.fail_count = 0
                tp.last_used_at = datetime.now()
                return True
        profile.task_paths.append(TaskPath(
            intent=intent, steps=steps, source="learned",
            success_count=1, last_used_at=datetime.now()))
        # LRU 淘汰：超限移除置信最低且最久未用者
        if len(profile.task_paths) > MAX_TASK_PATHS:
            profile.task_paths.sort(
                key=lambda t: (t.experience_confidence,
                               t.last_used_at or datetime.min), reverse=True)
            del profile.task_paths[MAX_TASK_PATHS:]
        return True

    @staticmethod
    def record_replay_failure(profile: SoftwareProfile, intent: str) -> bool:
        """重放失败上报：连续 2 败移除路径（未验证知识不容错，candidate 同口径）"""
        for tp in profile.task_paths:
            if tp.intent.lower() == intent.lower():
                tp.fail_count += 1
                tp.success_count = 0
                if tp.fail_count >= FAIL_STREAK_DISABLE:
                    profile.task_paths.remove(tp)
                    logger.info("经验路径连续失败已移除: %s", intent)
                return True
        return False

    @staticmethod
    def match(profile: SoftwareProfile, intent: str,
              min_confidence: float = PATH_REPLAY_CONFIDENCE) -> Optional[TaskPath]:
        """意图 → 可重放路径（精确优先，子串兑底；置信度门槛过滤）"""
        if not intent:
            return None
        best: Optional[tuple[int, TaskPath]] = None
        for tp in profile.task_paths:
            if tp.fail_count >= FAIL_STREAK_DISABLE:
                continue
            if tp.experience_confidence < min_confidence:
                continue
            if tp.intent.lower() == intent.lower():
                score = 1000
            elif tp.intent.lower() in intent.lower() or intent.lower() in tp.intent.lower():
                score = 500 - abs(len(tp.intent) - len(intent))
            else:
                continue
            if best is None or score > best[0]:
                best = (score, tp)
        return best[1] if best else None


def anchor_quality_report(profile: SoftwareProfile) -> list[dict]:
    """v1.3 锚点质量报表（P2-11）：供宿主巡检/验收；按置信升序排，
    低置信与无签名锚点优先暴露。"""
    rows = []
    for el in profile.interactive_elements:
        if el.source != "vision":
            continue
        rows.append({"name": el.name or "",
                     "confidence": el.confidence,
                     "verified": el.confidence >= VISION_VERIFIED_THRESHOLD,
                     "has_signature": bool(el.anchor_signature),
                     "page_context": el.page_context,
                     "bbox": list(el.bounding_rect)})
    rows.sort(key=lambda r: r["confidence"])
    return rows
