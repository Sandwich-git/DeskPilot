"""单测：profile/signing.py ed25519 签名/验签（docs/18 §4.2 #3 M4）。

覆盖：密钥生成 / 签名 / 验签 / verify_or_reject 四种分支 /
cryptography 缺失降级 / ManifestEntry.signature 字段往返。

注意：cryptography 为可选依赖，未安装时相关用例自动 skip。
"""
from __future__ import annotations

import pytest

from deskpilot.profile.models import LaunchMethod, Shortcut, SoftwareProfile
from deskpilot.profile.registry import LocalDirRegistry, ManifestEntry
from deskpilot.profile.signing import (
    _CRYPTO_AVAILABLE,
    generate_keypair,
    is_signing_available,
    save_keypair,
    sign_payload,
    verify_or_reject,
    verify_payload,
)

# cryptography 未安装时跳过需要真实加密的用例
needs_crypto = pytest.mark.skipif(
    not _CRYPTO_AVAILABLE,
    reason="cryptography 库未安装，跳过 ed25519 测试",
)


def _profile(app_name="SignApp", process_name="signapp.exe", **extra):
    kwargs = dict(
        app_name=app_name,
        process_name=process_name,
        title_pattern="* - SignApp",
        launch_method=LaunchMethod(command="signapp.exe"),
        known_shortcuts=[Shortcut(key="Ctrl+S", action="Save")],
        completeness=0.6,
    )
    kwargs.update(extra)
    return SoftwareProfile(**kwargs)


# ── 功能可用性检查 ──────────────────────────────────────────────────


def test_is_signing_available_reflects_crypto():
    """is_signing_available 与 _CRYPTO_AVAILABLE 一致"""
    assert is_signing_available() == _CRYPTO_AVAILABLE


# ── 密钥生成 ────────────────────────────────────────────────────────


@needs_crypto
def test_generate_keypair_returns_pem():
    """生成密钥对返回 PEM 格式 bytes"""
    private_pem, public_pem = generate_keypair()
    assert b"BEGIN PRIVATE KEY" in private_pem
    assert b"BEGIN PUBLIC KEY" in public_pem


@needs_crypto
def test_save_keypair_creates_files(tmp_path):
    """save_keypair 生成私钥和公钥文件"""
    key_dir = str(tmp_path / "keys")
    private_path, public_path = save_keypair(key_dir)
    assert private_path.exists()
    assert public_path.exists()
    assert b"PRIVATE KEY" in private_path.read_bytes()
    assert b"PUBLIC KEY" in public_path.read_bytes()


# ── 签名与验签 ──────────────────────────────────────────────────────


@needs_crypto
def test_sign_and_verify_roundtrip(tmp_path, monkeypatch):
    """签名后验签通过"""
    monkeypatch.setenv("DESKPILOT_SIGNING_KEY_PATH", "")
    key_dir = str(tmp_path / "keys")
    private_path, public_path = save_keypair(key_dir)
    monkeypatch.setenv("DESKPILOT_SIGNING_KEY_PATH", str(private_path))

    trusted_dir = str(tmp_path / "trusted")
    (tmp_path / "trusted").mkdir()
    import shutil
    shutil.copy(str(public_path), str(tmp_path / "trusted" / "signer.pub"))
    monkeypatch.setenv("DESKPILOT_TRUSTED_KEYS_DIR", trusted_dir)

    payload = '{"test": "data"}'
    sig = sign_payload(payload)
    assert sig is not None
    assert verify_payload(payload, sig) is True


@needs_crypto
def test_verify_wrong_payload_fails(tmp_path, monkeypatch):
    """篡改 payload 后验签失败"""
    key_dir = str(tmp_path / "keys")
    private_path, public_path = save_keypair(key_dir)
    monkeypatch.setenv("DESKPILOT_SIGNING_KEY_PATH", str(private_path))

    trusted_dir = str(tmp_path / "trusted")
    (tmp_path / "trusted").mkdir()
    import shutil
    shutil.copy(str(public_path), str(tmp_path / "trusted" / "signer.pub"))
    monkeypatch.setenv("DESKPILOT_TRUSTED_KEYS_DIR", trusted_dir)

    payload = '{"test": "data"}'
    sig = sign_payload(payload)
    assert sig is not None
    # 篡改 payload
    assert verify_payload('{"test": "tampered"}', sig) is False


@needs_crypto
def test_verify_no_trusted_keys_fails(tmp_path, monkeypatch):
    """无受信公钥时验签失败"""
    key_dir = str(tmp_path / "keys")
    private_path, _ = save_keypair(key_dir)
    monkeypatch.setenv("DESKPILOT_SIGNING_KEY_PATH", str(private_path))
    monkeypatch.setenv("DESKPILOT_TRUSTED_KEYS_DIR", str(tmp_path / "empty_trusted"))

    sig = sign_payload("test")
    assert sig is not None
    assert verify_payload("test", sig) is False


def test_sign_without_key_returns_none(monkeypatch):
    """未配置私钥时 sign_payload 返回 None"""
    monkeypatch.setenv("DESKPILOT_SIGNING_KEY_PATH", "")
    assert sign_payload("test") is None


# ── verify_or_reject 四种分支 ────────────────────────────────────────


def test_verify_or_reject_no_sig_no_require(monkeypatch):
    """无签名 + require=False → 放行"""
    monkeypatch.setenv("DESKPILOT_REQUIRE_SIGNATURE", "false")
    assert verify_or_reject("payload", None) is True


def test_verify_or_reject_no_sig_require_true(monkeypatch):
    """无签名 + require=True → 拒绝"""
    monkeypatch.setenv("DESKPILOT_REQUIRE_SIGNATURE", "true")
    assert verify_or_reject("payload", None) is False


@needs_crypto
def test_verify_or_reject_valid_sig_require_true(tmp_path, monkeypatch):
    """有效签名 + require=True → 放行"""
    key_dir = str(tmp_path / "keys")
    private_path, public_path = save_keypair(key_dir)
    monkeypatch.setenv("DESKPILOT_SIGNING_KEY_PATH", str(private_path))

    trusted_dir = str(tmp_path / "trusted")
    (tmp_path / "trusted").mkdir()
    import shutil
    shutil.copy(str(public_path), str(tmp_path / "trusted" / "signer.pub"))
    monkeypatch.setenv("DESKPILOT_TRUSTED_KEYS_DIR", trusted_dir)
    monkeypatch.setenv("DESKPILOT_REQUIRE_SIGNATURE", "true")

    payload = '{"data": "test"}'
    sig = sign_payload(payload)
    assert verify_or_reject(payload, sig) is True


@needs_crypto
def test_verify_or_reject_invalid_sig_require_false(tmp_path, monkeypatch):
    """无效签名 + require=False → 警告但放行（返回 True）"""
    monkeypatch.setenv("DESKPILOT_REQUIRE_SIGNATURE", "false")
    monkeypatch.setenv("DESKPILOT_TRUSTED_KEYS_DIR", str(tmp_path / "nonexist"))
    # 伪造一个无效签名
    import base64
    fake_sig = base64.b64encode(b"\x00" * 64).decode("ascii")
    assert verify_or_reject("payload", fake_sig) is True


# ── ManifestEntry.signature 字段 ────────────────────────────────────


def test_manifest_entry_signature_default_empty():
    """ManifestEntry.signature 默认为空"""
    entry = ManifestEntry(
        process_name="test.exe", app_name="Test",
        schema_version="1.3", sha256="abc")
    assert entry.signature == ""


def test_manifest_entry_signature_roundtrip():
    """ManifestEntry.signature 序列化往返"""
    entry = ManifestEntry(
        process_name="test.exe", app_name="Test",
        schema_version="1.3", sha256="abc",
        signature="base64sig==")
    data = entry.model_dump()
    restored = ManifestEntry.model_validate(data)
    assert restored.signature == "base64sig=="


# ── publish 自动签名集成 ────────────────────────────────────────────


@needs_crypto
async def test_publish_signs_payload_when_key_configured(tmp_path, monkeypatch):
    """配置私钥时 publish 自动签名，manifest 含 signature"""
    key_dir = str(tmp_path / "keys")
    private_path, _ = save_keypair(key_dir)
    monkeypatch.setenv("DESKPILOT_SIGNING_KEY_PATH", str(private_path))
    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(tmp_path / "registry"))

    registry = LocalDirRegistry()
    entry = await registry.publish(_profile())
    assert entry.signature != ""
    # 签名可解码为 bytes
    import base64
    sig_bytes = base64.b64decode(entry.signature)
    assert len(sig_bytes) == 64  # ed25519 签名固定 64 字节


async def test_publish_no_signature_when_no_key(tmp_path, monkeypatch):
    """未配置私钥时 publish 不签名，signature 为空"""
    monkeypatch.setenv("DESKPILOT_SIGNING_KEY_PATH", "")
    monkeypatch.setenv("DESKPILOT_REGISTRY_DIR", str(tmp_path / "registry"))

    registry = LocalDirRegistry()
    entry = await registry.publish(_profile())
    assert entry.signature == ""
