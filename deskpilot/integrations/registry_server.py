"""Profile Registry HTTP 服务端（docs/18 §2.2 M5）。

FastAPI 实现独立 Registry 服务，底层复用 LocalDirRegistry 存储。
API 端点：
- GET  /api/v1/search?q={name}&app_version=&os_version=  → ManifestEntry
- GET  /api/v1/download/{process_name}/{revision}         → Profile JSON
- POST /api/v1/publish                                    → ManifestEntry
- GET  /api/v1/manifest                                   → list[ManifestEntry]
- GET  /health                                            → {"status": "ok"}

启动方式：
    deskpilot registry-serve [--port 8900] [--data-dir ~/.deskpilot/registry]
或：
    uvicorn deskpilot.integrations.registry_server:app --port 8900
"""
from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)

# FastAPI 可选依赖检测
_FASTAPI_AVAILABLE = False
try:
    from fastapi import FastAPI, HTTPException, Query
    from fastapi.responses import PlainTextResponse
    _FASTAPI_AVAILABLE = True
except ImportError:
    pass


def is_server_available() -> bool:
    """检查 Registry 服务端依赖是否可用"""
    return _FASTAPI_AVAILABLE


def create_app(data_dir: str = "") -> "FastAPI":
    """创建 FastAPI Registry 服务应用。

    Args:
        data_dir: 数据存储目录（默认取 settings.registry_dir）
    """
    if not _FASTAPI_AVAILABLE:
        raise RuntimeError(
            "FastAPI 未安装，无法启动 Registry 服务。"
            "请运行: pip install fastapi uvicorn"
        )

    from deskpilot.profile.models import SoftwareProfile
    from deskpilot.profile.registry import (
        MANIFEST_FILE,
        LocalDirRegistry,
    )

    app = FastAPI(
        title="DeskPilot Profile Registry",
        description="SoftwareProfile 社区注册表 HTTP 服务（docs/18 §2.2 M5）",
        version="1.0.0",
    )

    registry = LocalDirRegistry(registry_dir=data_dir or None)

    @app.get("/health")
    async def health():
        """健康检查"""
        return {"status": "ok", "backend": "LocalDirRegistry"}

    @app.get("/api/v1/search")
    async def search(
        q: str = Query(..., description="搜索关键词（process_name 或 app_name）"),
        app_version: str = Query("", description="应用版本（可选）"),
        os_version: str = Query("", description="操作系统版本（可选）"),
    ):
        """检索 Profile（最优匹配）"""
        entry = registry.search(q, app_version=app_version, os_version=os_version)
        if entry is None:
            raise HTTPException(status_code=404, detail="Profile not found")
        return entry.model_dump(mode="json")

    @app.get("/api/v1/download/{process_name}/{revision}")
    async def download(process_name: str, revision: int):
        """下载 Profile JSON（sha256 完整性保证）"""
        # 构造临时 ManifestEntry 用于 download 调用
        entries = registry._load_manifest()
        target = None
        for e in entries:
            if (e.process_name.lower() == process_name.lower()
                    and e.profile_revision == revision):
                target = e
                break
        if target is None:
            raise HTTPException(status_code=404, detail="Profile revision not found")
        payload = registry.download(target)
        if payload is None:
            raise HTTPException(status_code=404, detail="Profile file missing or corrupted")
        return PlainTextResponse(content=payload, media_type="application/json")

    @app.post("/api/v1/publish")
    async def publish(profile_data: dict):
        """发布 Profile（脱敏 → sha256 → 签名 → 登记）"""
        try:
            profile = SoftwareProfile.model_validate(profile_data)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid profile: {e}")
        entry = await registry.publish(profile)
        return entry.model_dump(mode="json")

    @app.get("/api/v1/manifest")
    async def manifest():
        """获取全量 manifest"""
        entries = registry._load_manifest()
        return [e.model_dump(mode="json") for e in entries]

    @app.post("/api/v1/feedback")
    async def report_feedback(
        process_name: str,
        revision: int,
        outcome: str,  # "success" or "failure"
    ):
        """上报复用反馈，更新条目信誉字段（docs/18 §5.2 M6）"""
        entries = registry._load_manifest()
        target = None
        for e in entries:
            if (e.process_name.lower() == process_name.lower()
                    and e.profile_revision == revision):
                target = e
                break
        if target is None:
            raise HTTPException(status_code=404, detail="Entry not found")
        if outcome == "success":
            target.success_count += 1
        elif outcome == "failure":
            target.failure_count += 1
        else:
            raise HTTPException(status_code=400, detail="outcome must be 'success' or 'failure'")
        total = target.success_count + target.failure_count
        target.success_rate = target.success_count / total if total > 0 else 0.0
        # 回写 manifest
        registry._atomic_write(
            registry.registry_dir / MANIFEST_FILE,
            json.dumps([e.model_dump(mode="json") for e in entries],
                       indent=2, ensure_ascii=False))
        return {"process_name": target.process_name,
                "success_count": target.success_count,
                "failure_count": target.failure_count,
                "success_rate": target.success_rate}

    @app.get("/api/v1/reputation/{contributor_id}")
    async def get_reputation(contributor_id: str):
        """查询贡献者信誉分（docs/18 §5.2 M6）"""
        from deskpilot.profile.reputation import compute_contributor_reputation
        entries = registry._load_manifest()
        contrib_entries = [e for e in entries
                           if e.contributor_id == contributor_id]
        if not contrib_entries:
            raise HTTPException(status_code=404, detail="Contributor not found")
        score = compute_contributor_reputation(contrib_entries, contributor_id)
        return {"contributor_id": contributor_id,
                "reputation": score,
                "profile_count": len(contrib_entries),
                "profiles": [{"process_name": e.process_name,
                              "success_rate": e.success_rate,
                              "download_count": e.download_count,
                              "verified": e.verified}
                             for e in contrib_entries]}

    @app.get("/api/v1/leaderboard")
    async def leaderboard(
        top: int = Query(10, description="返回前 N 名贡献者"),
    ):
        """贡献者信誉排行榜（docs/18 §5.3 M6）"""
        from deskpilot.profile.reputation import compute_contributor_reputation
        entries = registry._load_manifest()
        # 按 contributor_id 分组
        groups: dict[str, list] = {}
        for e in entries:
            cid = e.contributor_id or "anonymous"
            groups.setdefault(cid, []).append(e)
        ranking = []
        for cid, group in groups.items():
            score = compute_contributor_reputation(group, cid)
            ranking.append({
                "contributor_id": cid,
                "reputation": score,
                "profile_count": len(group),
                "avg_success_rate": (
                    sum(e.success_rate for e in group) / len(group)
                    if group else 0.0),
            })
        ranking.sort(key=lambda x: -x["reputation"])
        return ranking[:top]

    return app


# 默认 app 实例（uvicorn 直接引用）
try:
    app = create_app()
except Exception:
    # FastAPI 未安装时允许 import 不报错
    app = None
