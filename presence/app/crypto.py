"""Шифрование OAuth-токенов at rest (Fernet)."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from .config import SETTINGS

_fernet: Fernet | None = None


def _get() -> Fernet:
    global _fernet
    if _fernet is None:
        key = SETTINGS.token_encryption_key
        if not key:
            raise RuntimeError("TOKEN_ENCRYPTION_KEY is not configured")
        _fernet = Fernet(key.encode() if isinstance(key, str) else key)
    return _fernet


def encrypt(value: str) -> str:
    return _get().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    try:
        return _get().decrypt(value.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError("token decryption failed") from exc
