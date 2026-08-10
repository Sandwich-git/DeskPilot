"""ed25519 签名/验签模块（docs/18 §4.2 #3 M4）。

发布侧：用本地私钥对 Profile payload 签名，签名写入 manifest.signature。
下载侧：用受信公钥目录中的公钥验签，校验失败拒绝加载。

依赖 cryptography 库（可选）：未安装时 gracefully degrade——
签名/验签函数返回 False/None，require_signature=True 时拒绝未签名 Profile。
"""
from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Optional

from deskpilot.config import get_settings

logger = logging.getLogger(__name__)

# cryptography 可选依赖检测
_CRYPTO_AVAILABLE = False
try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )
    _CRYPTO_AVAILABLE = True
except ImportError:
    pass


def is_signing_available() -> bool:
    """检查 ed25519 签名功能是否可用（cryptography 库是否已安装）"""
    return _CRYPTO_AVAILABLE


def generate_keypair() -> tuple[bytes, bytes]:
    """生成 ed25519 密钥对（私钥 PEM + 公钥 PEM）。

    Returns:
        (private_key_pem, public_key_pem) 均为 bytes
    Raises:
        RuntimeError: cryptography 库未安装
    """
    if not _CRYPTO_AVAILABLE:
        raise RuntimeError(
            "cryptography 库未安装，无法生成 ed25519 密钥对。"
            "请运行: pip install cryptography"
        )
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def save_keypair(key_dir: str = "~/.deskpilot/keys") -> tuple[Path, Path]:
    """生成并保存密钥对到指定目录。

    Returns:
        (private_key_path, public_key_path)
    """
    key_path = Path(key_dir).expanduser()
    key_path.mkdir(parents=True, exist_ok=True)
    private_pem, public_pem = generate_keypair()
    private_path = key_path / "signing_key.pem"
    public_path = key_path / "signing_key.pub"
    private_path.write_bytes(private_pem)
    public_path.write_bytes(public_pem)
    # 私钥文件权限限制（Windows 上 os.chmod 有限，但仍设置）
    try:
        private_path.chmod(0o600)
    except OSError:
        pass
    logger.info("ed25519 密钥对已生成: %s / %s", private_path, public_path)
    return private_path, public_path


def sign_payload(payload: str, private_key_path: Optional[str] = None) -> Optional[str]:
    """对 payload 进行 ed25519 签名。

    Args:
        payload: 待签名的字符串（通常为 Profile JSON）
        private_key_path: 私钥 PEM 文件路径（空则从配置读取）

    Returns:
        base64 编码的签名字符串；签名不可用或未配置时返回 None
    """
    if not _CRYPTO_AVAILABLE:
        logger.debug("cryptography 未安装，跳过签名")
        return None

    settings = get_settings()
    key_path_str = private_key_path or settings.signing_key_path
    if not key_path_str:
        return None

    key_path = Path(key_path_str).expanduser()
    if not key_path.exists():
        logger.warning("签名私钥不存在: %s", key_path)
        return None

    try:
        private_pem = key_path.read_bytes()
        private_key = serialization.load_pem_private_key(private_pem, password=None)
        if not isinstance(private_key, Ed25519PrivateKey):
            logger.warning("私钥类型非 ed25519: %s", key_path)
            return None
        signature = private_key.sign(payload.encode("utf-8"))
        return base64.b64encode(signature).decode("ascii")
    except Exception as e:
        logger.warning("签名失败: %s", e)
        return None


def verify_payload(
    payload: str,
    signature_b64: str,
    trusted_keys_dir: Optional[str] = None,
) -> bool:
    """用受信公钥目录中的公钥验证签名。

    遍历 trusted_keys_dir 下所有 .pub 文件，任一公钥验证通过即返回 True。

    Args:
        payload: 原始 payload 字符串
        signature_b64: base64 编码的签名
        trusted_keys_dir: 受信公钥目录（空则从配置读取）

    Returns:
        验证通过返回 True，否则返回 False
    """
    if not _CRYPTO_AVAILABLE:
        logger.debug("cryptography 未安装，验签跳过（视为失败）")
        return False

    settings = get_settings()
    keys_dir = Path(trusted_keys_dir or settings.trusted_keys_dir).expanduser()
    if not keys_dir.exists():
        logger.warning("受信公钥目录不存在: %s", keys_dir)
        return False

    try:
        signature = base64.b64decode(signature_b64)
    except Exception as e:
        logger.warning("签名 base64 解码失败: %s", e)
        return False

    for pub_file in sorted(keys_dir.glob("*.pub")):
        try:
            pub_pem = pub_file.read_bytes()
            public_key = serialization.load_pem_public_key(pub_pem)
            if not isinstance(public_key, Ed25519PublicKey):
                continue
            public_key.verify(signature, payload.encode("utf-8"))
            logger.debug("验签通过（公钥: %s）", pub_file.name)
            return True
        except Exception:
            continue

    logger.warning("验签失败：无匹配的受信公钥")
    return False


def verify_or_reject(
    payload: str,
    signature: Optional[str],
) -> bool:
    """综合验签决策（供 store._fetch_remote 调用）。

    逻辑：
    1. require_signature=False 且无签名 → 放行（返回 True）
    2. require_signature=False 且有签名 → 尝试验签，失败仅警告但放行
    3. require_signature=True 且无签名 → 拒绝（返回 False）
    4. require_signature=True 且有签名 → 必须验签通过（返回验签结果）
    """
    settings = get_settings()
    require = settings.require_signature

    if not signature:
        if require:
            logger.warning("require_signature=True 但 Profile 无签名，拒绝加载")
            return False
        return True

    # 有签名：尝试验证
    ok = verify_payload(payload, signature)
    if not ok and require:
        logger.warning("require_signature=True 且验签失败，拒绝加载")
        return False
    if not ok:
        logger.warning("Profile 签名验证失败（require_signature=False，仅警告）")
    return True if not require else ok
