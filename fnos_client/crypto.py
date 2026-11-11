"""本地凭据加密：使用 Fernet，密钥保存在用户目录，权限仅当前用户可读。"""

from __future__ import annotations

import base64
import os

from cryptography.fernet import Fernet, InvalidToken

from . import paths

_cached: Fernet | None = None


def _load_key() -> bytes:
    key_file = paths.secret_key_path()
    if os.path.exists(key_file):
        with open(key_file, "rb") as handle:
            data = handle.read().strip()
        if data:
            return data
    key = Fernet.generate_key()
    with open(key_file, "wb") as handle:
        handle.write(key)
    try:  # Windows 下尽量限制为当前用户
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return key


def _fernet() -> Fernet:
    global _cached
    if _cached is None:
        _cached = Fernet(_load_key())
    return _cached


def encrypt(text: str) -> str:
    if not text:
        return ""
    return _fernet().encrypt(text.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        # 旧版本或密钥丢失时退化为明文（早期数据兼容）
        try:
            return base64.b64decode(token.encode("ascii")).decode("utf-8")
        except Exception:
            return ""
