"""Подписанные cookie-сессии для manage-API."""

from __future__ import annotations

import hashlib
import hmac
import time

from .config import SETTINGS

COOKIE_NAME = "rz3_presence"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30


def _sign(discord_id: str) -> str:
    return hmac.new(
        SETTINGS.session_secret.encode(), discord_id.encode(), hashlib.sha256
    ).hexdigest()[:32]


def make_cookie_value(discord_id: str) -> str:
    return f"{discord_id}.{int(time.time())}.{_sign(discord_id)}"


def read_cookie_value(value: str | None) -> str | None:
    if not value or value.count(".") != 2:
        return None
    discord_id, _ts, sig = value.split(".", 2)
    if not discord_id.isdigit():
        return None
    if not hmac.compare_digest(sig, _sign(discord_id)):
        return None
    return discord_id
