"""Server-side symmetric encryption for environment secrets, AI API keys, and webhooks."""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from .auth import _signing_key

PREFIX = "enc:v1:"


def _fernet() -> Fernet:
    # Derive an independent 32-byte key from the platform master key for encryption-at-rest.
    derived = hashlib.sha256(b"interface-test:fernet:v1:" + _signing_key()).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt_secret(plaintext: str) -> str:
    token = _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
    return PREFIX + token


def decrypt_secret(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    if not ciphertext.startswith(PREFIX):
        raise ValueError("加密凭据格式无效")
    token = ciphertext[len(PREFIX):].encode("ascii")
    try:
        return _fernet().decrypt(token).decode("utf-8")
    except InvalidToken as error:
        raise ValueError("无法解密服务端凭据，请检查 PLATFORM_SECRET_KEY 配置") from error
