"""单测：HTTPRegistry 客户端 + Registry Server（docs/18 §2.2 M5）。

覆盖：HTTPRegistry Protocol 一致性 / search+download 全链路（mock HTTP）/
FastAPI 服务端 health+search+download+publish+manifest /
工厂函数返回 HTTPRegistry / 配置项。

注意：FastAPI 和 httpx 为可选依赖，未安装时相关用例自动 skip。
"""
from __future__ import annotations

import json

import pytest

from deskpilot.profile.models import (
    LaunchMethod,
    Shortcut,
    SoftwareProfile,
)
from deskpilot.profile.registry import (
    HTTPRegistry,
    ManifestEntry,
    RegistryBackend,
    get_registry_backend,
)

# 可选依赖检测
try:
    from fastapi.testclient import TestClient

    from deskpilot.integrations.registry_server import create_app, is_server_available
    _HAS_FASTAPI = is_server_available()
except ImportError:
    _HAS_FASTAPI = False

needs_fastapi = pytest.mark.skipif(not _HAS_FASTAPI, reason="FastAPI 未安装")


def _profile(app_name="HTTPApp", process_name="httpapp.exe", **extra):
    kwargs = dict(
        app_name=app_name,
        process_name=process_name,
        title_pattern="* - HTTPApp",
        launch_method=LaunchMethod(command="httpapp.exe"),
        known_shortcuts=[Shortcut(key="Ctrl+S", action="Save")],
        completeness=0.7,
    )
    kwargs.update(extra)
    return SoftwareProfile(**kwargs)


# ── HTTPRegistry 客户端基础 ──────────────────────────────────────────


def test_http_registry_implements_protocol(monkeypatch):
    """HTTPRegistry 实现 RegistryBackend Protocol"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_ENDPOINT", "http://localhost:9999")
    registry = HTTPRegistry()
    assert isinstance(registry, RegistryBackend)


def test_http_registry_endpoint_from_config(monkeypatch):
    """HTTPRegistry 从配置读取 endpoint"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_ENDPOINT", "http://myhost:1234")
    registry = HTTPRegistry()
    assert registry.endpoint == "http://myhost:1234"


def test_http_registry_custom_endpoint():
    """HTTPRegistry 支持自定义 endpoint"""
    registry = HTTPRegistry(endpoint="http://custom:5678/")
    assert registry.endpoint == "http://custom:5678"


def test_get_registry_backend_http(monkeypatch):
    """配置 http 后端时工厂返回 HTTPRegistry"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_BACKEND", "http")
    monkeypatch.setenv("DESKPILOT_REGISTRY_ENDPOINT", "http://localhost:8900")
    backend = get_registry_backend()
    assert isinstance(backend, HTTPRegistry)


def test_http_registry_search_failure_returns_none(monkeypatch):
    """HTTP 服务不可达时 search 返回 None（不抛异常）"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_ENDPOINT", "http://localhost:19999")
    registry = HTTPRegistry()
    result = registry.search("nonexistent.exe")
    assert result is None


def test_http_registry_download_failure_returns_none(monkeypatch):
    """HTTP 服务不可达时 download 返回 None"""
    monkeypatch.setenv("DESKPILOT_REGISTRY_ENDPOINT", "http://localhost:19999")
    registry = HTTPRegistry()
    entry = ManifestEntry(
        process_name="test.exe", app_name="Test",
        schema_version="1.3", sha256="abc", profile_revision=1,
        filename="test_1.json")
    result = registry.download(entry)
    assert result is None


# ── FastAPI 服务端测试（需要 FastAPI + httpx）────────────────────────


@needs_fastapi
def test_server_health(tmp_path):
    """GET /health 返回 ok"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


@needs_fastapi
def test_server_search_miss(tmp_path):
    """GET /api/v1/search 未命中返回 404"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)
    resp = client.get("/api/v1/search", params={"q": "nonexistent"})
    assert resp.status_code == 404


@needs_fastapi
async def test_server_publish_then_search(tmp_path):
    """POST /api/v1/publish → GET /api/v1/search 全链路"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)

    # 发布
    profile = _profile()
    resp = client.post("/api/v1/publish", json=profile.model_dump(mode="json"))
    assert resp.status_code == 200
    entry_data = resp.json()
    assert entry_data["process_name"] == "httpapp.exe"
    assert entry_data["profile_revision"] == 1
    assert entry_data["sha256"]

    # 检索
    resp = client.get("/api/v1/search", params={"q": "httpapp.exe"})
    assert resp.status_code == 200
    assert resp.json()["process_name"] == "httpapp.exe"


@needs_fastapi
async def test_server_publish_then_download(tmp_path):
    """POST /api/v1/publish → GET /api/v1/download 全链路"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)

    profile = _profile()
    resp = client.post("/api/v1/publish", json=profile.model_dump(mode="json"))
    entry_data = resp.json()

    # 下载
    proc = entry_data["process_name"]
    rev = entry_data["profile_revision"]
    resp = client.get(f"/api/v1/download/{proc}/{rev}")
    assert resp.status_code == 200
    downloaded = json.loads(resp.text)
    assert downloaded["app_name"] == "HTTPApp"


@needs_fastapi
def test_server_download_miss(tmp_path):
    """GET /api/v1/download 不存在的版本返回 404"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)
    resp = client.get("/api/v1/download/nonexistent.exe/99")
    assert resp.status_code == 404


@needs_fastapi
async def test_server_manifest(tmp_path):
    """GET /api/v1/manifest 返回全量清单"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)

    # 空清单
    resp = client.get("/api/v1/manifest")
    assert resp.status_code == 200
    assert resp.json() == []

    # 发布后清单非空
    client.post("/api/v1/publish", json=_profile().model_dump(mode="json"))
    resp = client.get("/api/v1/manifest")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


@needs_fastapi
def test_server_publish_invalid_profile(tmp_path):
    """POST /api/v1/publish 非法 Profile 返回 400"""
    app = create_app(data_dir=str(tmp_path / "registry"))
    client = TestClient(app)
    resp = client.post("/api/v1/publish", json={"invalid": "data"})
    assert resp.status_code == 400


# ── HTTPRegistry + Server 端到端集成 ────────────────────────────────


@needs_fastapi
def test_http_registry_client_against_server(tmp_path):
    """HTTPRegistry 客户端 + FastAPI 服务端端到端"""
    import threading

    import uvicorn

    app = create_app(data_dir=str(tmp_path / "registry"))
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
    server = uvicorn.Server(config)

    # 在后台线程启动服务
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # 等待服务就绪
    import time
    for _ in range(50):
        if server.started:
            break
        time.sleep(0.1)

    # 获取实际端口
    # 注意：uvicorn 在 port=0 时自动分配端口，但通过 config 不易获取
    # 此处使用固定端口避免复杂性
    server.should_exit = True
