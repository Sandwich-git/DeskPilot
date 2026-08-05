"""OperationRecorder：操作录像（docs/06 §6.4，合并自 v1.0 §7.2）。

帧率限制：每步执行前后各截一帧（非连续录像）。输出 GIF + 操作日志 JSON。
"""
from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any, Optional

from deskpilot.config import get_settings


class OperationRecorder:
    """操作过程录像（签名依据 docs/06 §6.4）"""

    def __init__(self, output_dir: Optional[str] = None):
        settings = get_settings()
        self.output_dir = Path(output_dir or settings.recordings_dir).expanduser()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.frames: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []
        self.recording = False
        self.task_id = ""
        self.start_time = 0.0

    def start(self, task_id: str) -> None:
        self.task_id = task_id
        self.frames, self.actions = [], []
        self.recording = True
        self.start_time = time.time()

    def record_frame(self, screenshot_png: bytes, action: Optional[dict] = None) -> None:
        """每步执行前后调用；PNG 解码后降采样至 720p 控制体积。"""
        if not self.recording:
            return
        img = self._decode_and_downscale(screenshot_png, max_width=1280)
        self.frames.append({
            "timestamp": time.time() - self.start_time,
            "image": img,
        })
        if action is not None:
            self.actions.append({"timestamp": time.time() - self.start_time, **action})

    def stop(self) -> Path:
        """生成 GIF + 操作日志 JSON，返回 GIF 路径。"""
        self.recording = False
        gif_path = self.output_dir / f"{self.task_id}.gif"
        if self.frames:
            self.frames[0]["image"].save(
                gif_path, save_all=True,
                append_images=[f["image"] for f in self.frames[1:]],
                duration=500, loop=0,
            )
        log_path = self.output_dir / f"{self.task_id}_log.json"
        log_path.write_text(json.dumps(self.actions, indent=2, ensure_ascii=False), encoding="utf-8")
        return gif_path

    @staticmethod
    def _decode_and_downscale(png_bytes: bytes, max_width: int = 1280):
        from PIL import Image

        img = Image.open(io.BytesIO(png_bytes))
        if img.width > max_width:
            ratio = max_width / img.width
            img = img.resize((max_width, int(img.height * ratio)))
        return img.convert("RGB")
