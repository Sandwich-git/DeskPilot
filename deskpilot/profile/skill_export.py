"""Profile → SKILL.md 转换器（docs/18 §7.2 M7）。

将 SoftwareProfile 导出为 SKILL.md 格式，使 AgentTeams Worker 可直接消费。
支持：
- profile_to_skill_md(): 单 Profile 转换
- profile_to_skill_file(): 转换并写入文件
- list_skill_exports(): 列出可导出的 Profile
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from deskpilot.profile.models import SoftwareProfile

logger = logging.getLogger(__name__)


def profile_to_skill_md(profile: SoftwareProfile) -> str:
    """将 SoftwareProfile 导出为 SKILL.md 格式（docs/18 §7.2 M7）。

    输出包含：
    - frontmatter（name/version/author/description/tags）
    - 快捷键列表
    - 菜单路径（Top-5）
    - 窗口/进程信息
    - 交互元素摘要（Top-20）
    - 任务路径（如有）
    """
    # ── Frontmatter ──
    tags = ["desktop", "windows", "automation"]
    if profile.app_family:
        tags.append(profile.app_family)
    tags_str = ", ".join(tags)

    # ── 快捷键 ──
    available_shortcuts = [
        sc for sc in profile.known_shortcuts if sc.is_available
    ]
    if available_shortcuts:
        shortcuts_md = "\n".join(
            f"- `{sc.key}`: {sc.action}"
            for sc in available_shortcuts
        )
    else:
        shortcuts_md = "（无可用快捷键）"

    # ── 菜单路径（Top-5）──
    top_menus = profile.menu_structure[:5]
    if top_menus:
        menus_md = "\n".join(
            f"- {' → '.join(m.path)}"
            + (f"  （`{m.shortcut}`）" if m.shortcut else "")
            for m in top_menus
        )
    else:
        menus_md = "（无菜单结构）"

    # ── 交互元素摘要（Top-20）──
    top_elements = profile.interactive_elements[:20]
    if top_elements:
        elements_md = "\n".join(
            f"- `{e.control_type}` **{e.name or e.automation_id or '?'}**"
            + (f"  （{e.semantic_tag}）" if e.semantic_tag else "")
            for e in top_elements
        )
    else:
        elements_md = "（无交互元素）"

    # ── 任务路径 ──
    if profile.task_paths:
        tasks_md = "\n".join(
            f"- **{tp.intent}**: {len(tp.steps)} 步"
            f"  （置信度 {tp.experience_confidence:.0%}）"
            for tp in profile.task_paths[:5]
        )
    else:
        tasks_md = ""

    # ── 组装 ──
    now = datetime.now().strftime("%Y-%m-%d")
    parts = [
        f"""---
name: deskpilot-{profile.process_name.replace('.exe', '')}
version: 1.0.0
author: DeskPilot Community
description: {profile.app_name} 桌面操作技能（自动生成自 SoftwareProfile）
tags: [{tags_str}]
generated_at: {now}
schema_version: {profile.schema_version}
completeness: {profile.completeness:.2f}
---""",
        f"# {profile.app_name}",
        f"DeskPilot 自动生成的 {profile.app_name} 操作技能。"
        f"基于运行时探查，覆盖度 {profile.completeness:.0%}。",
        "## 快捷键",
        shortcuts_md,
        "## 菜单路径",
        menus_md,
        "## 窗口信息",
        f"- process_name: `{profile.process_name}`",
        f"- window_class: `{profile.window_class or 'N/A'}`",
        f"- title_pattern: `{profile.title_pattern or 'N/A'}`",
        f"- launch: `{profile.launch_method.command or 'N/A'}`",
    ]

    if top_elements:
        parts.extend(["## 交互元素（Top-20）", elements_md])

    if tasks_md:
        parts.extend(["## 经验任务路径", tasks_md])

    # ── 语义标签 ──
    if profile.semantic_tags:
        parts.extend([
            "## 语义标签",
            ", ".join(f"`{t}`" for t in profile.semantic_tags),
        ])

    # ── 限制 ──
    parts.extend([
        "## 已知限制",
        "- 自绘 UI 区域（如画布/Canvas）不可操作",
        "- 视觉标定锚点可能跨会话漂移",
        "- 任务路径为经验沉淀，需结合实际环境验证",
    ])

    return "\n\n".join(parts) + "\n"


def profile_to_skill_file(profile: SoftwareProfile,
                          output_dir: str = "") -> Path:
    """转换 Profile 并写入 SKILL.md 文件。

    Args:
        profile: SoftwareProfile 实例
        output_dir: 输出目录（默认 ~/.deskpilot/skills/<process_name>/）

    Returns:
        写入的文件路径
    """
    from deskpilot.config import get_settings
    settings = get_settings()

    base_dir = Path(output_dir).expanduser() if output_dir else (
        Path(settings.profile_cache_dir).expanduser().parent / "skills"
    )
    skill_dir = base_dir / profile.process_name.replace(".exe", "")
    skill_dir.mkdir(parents=True, exist_ok=True)

    content = profile_to_skill_md(profile)
    path = skill_dir / "SKILL.md"
    path.write_text(content, encoding="utf-8")
    logger.info("SKILL.md 已导出: %s", path)
    return path


def list_skill_exports(profiles: list[SoftwareProfile]) -> list[dict]:
    """列出可导出为 SKILL.md 的 Profile 摘要。

    Returns:
        [{app_name, process_name, completeness, shortcut_count, menu_count}]
    """
    result = []
    for p in profiles:
        result.append({
            "app_name": p.app_name,
            "process_name": p.process_name,
            "completeness": p.completeness,
            "shortcut_count": sum(1 for s in p.known_shortcuts
                                  if s.is_available),
            "menu_count": len(p.menu_structure),
            "element_count": len(p.interactive_elements),
            "has_task_paths": len(p.task_paths) > 0,
        })
    return result
