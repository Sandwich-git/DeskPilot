"""信誉体系核心逻辑（docs/18 §5.2 M6）。

提供：
- calculate_reputation(): 贡献者信誉分计算（0-100）
- update_entry_from_feedback(): 从反馈数据更新 ManifestEntry 信誉字段
- apply_reputation_to_manifest(): 批量同步本地反馈到 manifest 信誉字段
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from deskpilot.config import get_settings
from deskpilot.profile.registry import MANIFEST_FILE, ManifestEntry

logger = logging.getLogger(__name__)


@dataclass
class Contributor:
    """贡献者信誉分计算输入（docs/18 §5.2）"""
    profile_count: int = 0          # 提交 Profile 数量
    total_downloads: int = 0        # 被下载次数
    avg_success_rate: float = 0.0   # 全局平均成功率
    review_count: int = 0           # Review 他人 PR 次数
    penalty_score: float = 0.0      # 惩罚分（恶意 -50/次，低质量 -5/次）


def calculate_reputation(contributor: Contributor) -> float:
    """计算贡献者信誉分（0-100）（docs/18 §5.2）。

    计算维度：
    - 提交 Profile 数量（每个有效 Profile +5，上限 30）
    - 被下载次数（每次 +1，上限 20）
    - 全局成功率（success_rate × 30，权重最高）
    - Review 贡献（Review 他人 PR +3/次，上限 10）
    - 惩罚项（恶意 Profile -50/次，低质量被拒 -5/次）
    """
    score = 0.0
    score += min(contributor.profile_count * 5, 30)
    score += min(contributor.total_downloads, 20)
    score += contributor.avg_success_rate * 30
    score += min(contributor.review_count * 3, 10)
    score -= contributor.penalty_score
    return max(0.0, min(100.0, score))


def update_entry_from_feedback(entry: ManifestEntry,
                               success_count: int,
                               failure_count: int) -> ManifestEntry:
    """从反馈统计更新 ManifestEntry 的信誉字段（docs/18 §5.2）。

    更新 success_count / failure_count / success_rate。
    """
    entry.success_count = success_count
    entry.failure_count = failure_count
    total = success_count + failure_count
    entry.success_rate = success_count / total if total > 0 else 0.0
    return entry


def apply_reputation_to_manifest(registry_dir: str = "",
                                 feedback_dir: str = "") -> int:
    """批量同步本地反馈数据到 manifest 信誉字段（docs/18 §5.2）。

    读取 feedback JSONL 文件，计算每个 process_name 的 success/failure，
    更新 manifest.json 中对应条目的 success_count/failure_count/success_rate。

    Returns:
        更新的条目数量
    """
    from deskpilot.profile.feedback import ProfileFeedbackTracker

    settings = get_settings()
    reg_dir = Path(registry_dir or settings.registry_dir).expanduser()
    manifest_path = reg_dir / MANIFEST_FILE

    if not manifest_path.exists():
        logger.warning("manifest.json 不存在: %s", manifest_path)
        return 0

    tracker = ProfileFeedbackTracker(feedback_dir=feedback_dir or None)
    updated = 0

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = [ManifestEntry.model_validate(e) for e in raw]
    except Exception as e:
        logger.warning("manifest 加载失败: %s", e)
        return 0

    for entry in entries:
        stats = tracker.get_stats(entry.process_name)
        if stats["total"] > 0:
            old_rate = entry.success_rate
            update_entry_from_feedback(
                entry, stats["success"], stats["failure"])
            if entry.success_rate != old_rate:
                updated += 1

    if updated > 0:
        data = json.dumps(
            [e.model_dump(mode="json") for e in entries],
            indent=2, ensure_ascii=False)
        try:
            manifest_path.write_text(data, encoding="utf-8")
            logger.info("信誉字段已同步: %d 条目更新", updated)
        except OSError as e:
            logger.warning("manifest 写入失败: %s", e)
            return 0

    return updated


def compute_contributor_reputation(
    entries: list[ManifestEntry],
    contributor_id: str = "",
) -> float:
    """根据贡献者在注册表中的 Profile 集合计算信誉分。

    Args:
        entries: 该贡献者发布的所有 ManifestEntry
        contributor_id: 贡献者标识

    Returns:
        信誉分（0-100）
    """
    if not entries:
        return 0.0

    total_success = sum(e.success_count for e in entries)
    total_failure = sum(e.failure_count for e in entries)
    total = total_success + total_failure
    avg_rate = total_success / total if total > 0 else 0.0
    total_downloads = sum(e.download_count for e in entries)

    contributor = Contributor(
        profile_count=len(entries),
        total_downloads=total_downloads,
        avg_success_rate=avg_rate,
    )
    return calculate_reputation(contributor)
