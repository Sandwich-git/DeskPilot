"""单测：信誉体系（docs/18 §5.2 M6）。

覆盖：
- ManifestEntry 信誉字段默认值与序列化
- calculate_reputation 多维度计算 + 边界
- update_entry_from_feedback 更新 success_count/failure_count/success_rate
- apply_reputation_to_manifest 批量同步
- search 排序融入信誉分
- compute_contributor_reputation
- FastAPI 服务端 feedback/reputation/leaderboard API（需要 FastAPI）
"""
from __future__ import annotations

import json

import pytest

from deskpilot.profile.models import LaunchMethod, SoftwareProfile
from deskpilot.profile.registry import (
    MANIFEST_FILE,
    LocalDirRegistry,
    ManifestEntry,
)
from deskpilot.profile.reputation import (
    Contributor,
    apply_reputation_to_manifest,
    calculate_reputation,
    compute_contributor_reputation,
    update_entry_from_feedback,
)

# 可选依赖检测
try:
    from fastapi.testclient import TestClient

    from deskpilot.integrations.registry_server import create_app, is_server_available
    _HAS_FASTAPI = is_server_available()
except ImportError:
    _HAS_FASTAPI = False

needs_fastapi = pytest.mark.skipif(not _HAS_FASTAPI, reason="FastAPI 未安装")


def _entry(**kwargs):
    defaults = dict(
        process_name="test.exe",
        app_name="Test",
        schema_version="1.3",
        sha256="abc123",
    )
    defaults.update(kwargs)
    return ManifestEntry(**defaults)


# ── ManifestEntry 信誉字段 ──────────────────────────────────────────


def test_manifest_entry_reputation_defaults():
    """ManifestEntry 信誉字段默认值为零/空"""
    e = _entry()
    assert e.success_count == 0
    assert e.failure_count == 0
    assert e.success_rate == 0.0
    assert e.contributor_id == ""
    assert e.contributor_reputation == 0.0
    assert e.verified is False


def test_manifest_entry_reputation_roundtrip():
    """信誉字段序列化/反序列化往返"""
    e = _entry(
        success_count=10, failure_count=2, success_rate=0.83,
        contributor_id="alice", contributor_reputation=75.5, verified=True)
    data = e.model_dump(mode="json")
    restored = ManifestEntry.model_validate(data)
    assert restored.success_count == 10
    assert restored.failure_count == 2
    assert abs(restored.success_rate - 0.83) < 0.01
    assert restored.contributor_id == "alice"
    assert restored.contributor_reputation == 75.5
    assert restored.verified is True


# ── calculate_reputation ─────────────────────────────────────────────


def test_calculate_reputation_zero():
    """空贡献者信誉分为 0"""
    assert calculate_reputation(Contributor()) == 0.0


def test_calculate_reputation_full():
    """满维度信誉分计算"""
    c = Contributor(
        profile_count=6,       # 6*5=30（上限 30）
        total_downloads=25,    # min(25, 20)=20
        avg_success_rate=0.9,  # 0.9*30=27
        review_count=4,        # 4*3=12→上限 10
        penalty_score=0,
    )
    score = calculate_reputation(c)
    assert score == 30 + 20 + 27 + 10  # = 87


def test_calculate_reputation_penalty():
    """惩罚项扣减"""
    c = Contributor(profile_count=2, penalty_score=15)
    score = calculate_reputation(c)
    # 2*5=10, penalty=15 → max(0, 10-15) = 0
    assert score == 0.0


def test_calculate_reputation_clamp():
    """信誉分限制在 [0, 100]，无惩罚时最大 90（30+20+30+10）"""
    c = Contributor(profile_count=100, total_downloads=100,
                    avg_success_rate=1.0, review_count=100)
    score = calculate_reputation(c)
    assert score == 90.0  # min(100*5,30) + min(100,20) + 1.0*30 + min(100*3,10) = 90


# ── update_entry_from_feedback ──────────────────────────────────────


def test_update_entry_from_feedback():
    """反馈更新 entry 信誉字段"""
    e = _entry()
    update_entry_from_feedback(e, success_count=8, failure_count=2)
    assert e.success_count == 8
    assert e.failure_count == 2
    assert abs(e.success_rate - 0.8) < 0.01


def test_update_entry_from_feedback_zero_total():
    """零反馈时 success_rate 为 0"""
    e = _entry()
    update_entry_from_feedback(e, success_count=0, failure_count=0)
    assert e.success_rate == 0.0


# ── apply_reputation_to_manifest ────────────────────────────────────


def test_apply_reputation_to_manifest(tmp_path, monkeypatch):
    """批量同步反馈数据到 manifest"""
    reg_dir = tmp_path / "registry"
    fb_dir = tmp_path / "feedback"
    reg_dir.mkdir()
    fb_dir.mkdir()

    # 写入 manifest
    entry = _entry(process_name="notepad.exe", app_name="Notepad")
    manifest_path = reg_dir / MANIFEST_FILE
    manifest_path.write_text(
        json.dumps([entry.model_dump(mode="json")]), encoding="utf-8")

    # 写入反馈
    fb_file = fb_dir / "notepad.exe.jsonl"
    fb_file.write_text(
        '{"ts":"2026-01-01T00:00:00","process_name":"notepad.exe",'
        '"revision":1,"outcome":"success"}\n'
        '{"ts":"2026-01-01T00:01:00","process_name":"notepad.exe",'
        '"revision":1,"outcome":"success"}\n'
        '{"ts":"2026-01-01T00:02:00","process_name":"notepad.exe",'
        '"revision":1,"outcome":"failure","reason":"timeout"}\n',
        encoding="utf-8")

    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(reg_dir))
    monkeypatch.setenv("DESKPILOT_FEEDBACK_DIR", str(fb_dir))

    updated = apply_reputation_to_manifest(
        registry_dir=str(reg_dir), feedback_dir=str(fb_dir))
    assert updated == 1

    # 验证 manifest 已更新
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    e = ManifestEntry.model_validate(data[0])
    assert e.success_count == 2
    assert e.failure_count == 1
    assert abs(e.success_rate - 2/3) < 0.01


def test_apply_reputation_no_manifest(tmp_path, monkeypatch):
    """manifest 不存在时返回 0"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(tmp_path / "nonexistent"))
    monkeypatch.setenv("DESKPILOT_FEEDBACK_DIR", str(tmp_path / "fb"))
    updated = apply_reputation_to_manifest()
    assert updated == 0


# ── search 排序融入信誉分 ───────────────────────────────────────────


def test_search_sort_incorporates_reputation(tmp_path, monkeypatch):
    """多候选时 success_rate 高的优先"""
    reg_dir = tmp_path / "registry"
    reg_dir.mkdir()
    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(reg_dir))

    # 两个同进程名条目，不同 success_rate
    e1 = _entry(process_name="app.exe", completeness=0.8, success_rate=0.5,
                download_count=10, profile_revision=1, sha256="aaa")
    e2 = _entry(process_name="app.exe", completeness=0.8, success_rate=0.95,
                download_count=5, profile_revision=2, sha256="bbb")
    manifest_path = reg_dir / MANIFEST_FILE
    manifest_path.write_text(
        json.dumps([e1.model_dump(mode="json"),
                     e2.model_dump(mode="json")]),
        encoding="utf-8")

    registry = LocalDirRegistry(registry_dir=str(reg_dir))
    result = registry.search("app.exe")
    # success_rate 0.95 > 0.5，权重 0.3 > completeness 差异 0
    assert result is not None
    assert result.success_rate == 0.95


# ── compute_contributor_reputation ──────────────────────────────────


def test_compute_contributor_reputation_empty():
    """空条目列表返回 0"""
    assert compute_contributor_reputation([]) == 0.0


def test_compute_contributor_reputation():
    """贡献者信誉分计算"""
    entries = [
        _entry(success_count=10, failure_count=2, download_count=50),
        _entry(success_count=5, failure_count=1, download_count=30),
    ]
    score = compute_contributor_reputation(entries)
    # avg_rate = 15/18 ≈ 0.833, profile_count=2, downloads=80
    # score = min(2*5,30) + min(80,20) + 0.833*30 = 10+20+25 = 55
    assert 50 < score < 60


# ── FastAPI 服务端信誉 API ──────────────────────────────────────────


@needs_fastapi
def test_server_feedback_api(tmp_path):
    """POST /api/v1/feedback 更新信誉字段"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)

    # 先发布一个 Profile
    profile = SoftwareProfile(
        app_name="RepApp", process_name="repapp.exe",
        title_pattern="* - RepApp",
        launch_method=LaunchMethod(command="repapp.exe"),
        completeness=0.7)
    resp = client.post("/api/v1/publish", json=profile.model_dump(mode="json"))
    assert resp.status_code == 200

    # 上报成功
    resp = client.post("/api/v1/feedback", params={
        "process_name": "repapp.exe", "revision": 1, "outcome": "success"})
    assert resp.status_code == 200
    assert resp.json()["success_count"] == 1

    # 上报失败
    resp = client.post("/api/v1/feedback", params={
        "process_name": "repapp.exe", "revision": 1, "outcome": "failure"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["failure_count"] == 1
    assert abs(data["success_rate"] - 0.5) < 0.01


@needs_fastapi
def test_server_feedback_invalid_outcome(tmp_path):
    """POST /api/v1/feedback 非法 outcome 返回 400"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)
    # 先发布
    profile = SoftwareProfile(
        app_name="X", process_name="x.exe",
        title_pattern="* - X",
        launch_method=LaunchMethod(command="x.exe"),
        completeness=0.5)
    client.post("/api/v1/publish", json=profile.model_dump(mode="json"))

    resp = client.post("/api/v1/feedback", params={
        "process_name": "x.exe", "revision": 1, "outcome": "invalid"})
    assert resp.status_code == 400


@needs_fastapi
def test_server_feedback_not_found(tmp_path):
    """POST /api/v1/feedback 不存在的条目返回 404"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)
    resp = client.post("/api/v1/feedback", params={
        "process_name": "nonexistent.exe", "revision": 1, "outcome": "success"})
    assert resp.status_code == 404


@needs_fastapi
def test_server_reputation_api(tmp_path):
    """GET /api/v1/reputation/{contributor_id} 查询信誉分"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)

    # 发布带 contributor_id 的 Profile
    profile = SoftwareProfile(
        app_name="Contrib", process_name="contrib.exe",
        title_pattern="* - Contrib",
        launch_method=LaunchMethod(command="contrib.exe"),
        completeness=0.8)
    resp = client.post("/api/v1/publish", json=profile.model_dump(mode="json"))
    assert resp.status_code == 200

    # 手动写入 contributor_id 到 manifest
    import json as _json

    from deskpilot.profile.registry import MANIFEST_FILE as _MF
    manifest_path = tmp_path / "registry" / _MF
    data = _json.loads(manifest_path.read_text(encoding="utf-8"))
    data[0]["contributor_id"] = "alice"
    data[0]["success_count"] = 10
    data[0]["failure_count"] = 2
    manifest_path.write_text(_json.dumps(data), encoding="utf-8")

    resp = client.get("/api/v1/reputation/alice")
    assert resp.status_code == 200
    body = resp.json()
    assert body["contributor_id"] == "alice"
    assert body["profile_count"] == 1
    assert body["reputation"] > 0


@needs_fastapi
def test_server_leaderboard(tmp_path):
    """GET /api/v1/leaderboard 返回排行榜"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)

    # 空排行榜
    resp = client.get("/api/v1/leaderboard")
    assert resp.status_code == 200
    assert resp.json() == []

    # 发布后排行榜非空
    profile = SoftwareProfile(
        app_name="LB", process_name="lb.exe",
        title_pattern="* - LB",
        launch_method=LaunchMethod(command="lb.exe"),
        completeness=0.6)
    client.post("/api/v1/publish", json=profile.model_dump(mode="json"))

    resp = client.get("/api/v1/leaderboard")
    assert resp.status_code == 200
    board = resp.json()
    assert len(board) >= 1
    assert "contributor_id" in board[0]
    assert "reputation" in board[0]
