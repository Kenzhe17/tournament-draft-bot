"""Editor: серверные сессии, проверка доступа и avatar-прокси.

Сессии — случайный токен в HttpOnly cookie, в PostgreSQL хранится только
sha256-хэш токена. Сессия имеет срок жизни и отзывается при logout.

Доступ к редактированию — любому участнику гильдии r!z3 (boost не
требуется). Проверка выполняется на backend при каждом запросе
/api/editor/access и /auth/me через bot token:
GET /guilds/{id}/members/{user} → membership. premium_since остаётся
информационным полем. Никакого клиентского доверия и длительного
кэша статуса доступа.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any

import httpx

from . import db, discord_api
from .config import SETTINGS, base_path

logger = logging.getLogger(__name__)

SESSION_COOKIE = "rz3_editor"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 дней
OAUTH_STATE_TTL_SECONDS = 60 * 10  # 10 минут

CDN = "https://cdn.discordapp.com"


def session_cookie_path() -> str:
    return f"{base_path()}/api/editor"


def session_cookie_secure() -> bool:
    return SETTINGS.public_url.startswith("https")


# ------------------------------------------------------------------- sessions


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_session(discord_id: str) -> str:
    """Создать серверную сессию. Возвращает сырой токен для cookie."""
    token = secrets.token_urlsafe(32)
    await db.execute(
        """INSERT INTO presence.editor_sessions (token_hash, discord_id, expires_at)
           VALUES ($1, $2, now() + make_interval(secs => $3))""",
        _hash_token(token),
        discord_id,
        SESSION_TTL_SECONDS,
    )
    return token


async def get_session(token: str | None) -> str | None:
    """discord_id живой сессии или None (нет/истекла/отозвана)."""
    if not token:
        return None
    row = await db.fetch_one(
        """SELECT discord_id FROM presence.editor_sessions
           WHERE token_hash = $1 AND revoked_at IS NULL AND expires_at > now()""",
        _hash_token(token),
    )
    return str(row["discord_id"]) if row else None


async def revoke_session(token: str | None) -> None:
    if not token:
        return
    await db.execute(
        "UPDATE presence.editor_sessions SET revoked_at = now() WHERE token_hash = $1",
        _hash_token(token),
    )


# ------------------------------------------------------------ oauth state


async def create_oauth_state() -> tuple[str, str]:
    """Создать OAuth state + PKCE пару. Возвращает (state, code_challenge);
    verifier хранится в БД и достаётся через consume_oauth_state."""
    state = secrets.token_urlsafe(24)
    verifier, challenge = discord_api.pkce_pair()
    # Гигиена: OAuth start редкий — заодно чистим просроченные записи.
    try:
        await db.execute(
            "DELETE FROM presence.editor_oauth_states WHERE expires_at < now()"
        )
        await db.execute(
            "DELETE FROM presence.editor_sessions WHERE expires_at < now()"
        )
    except Exception:  # noqa: BLE001
        pass
    await db.execute(
        """INSERT INTO presence.editor_oauth_states (state, code_verifier, expires_at)
           VALUES ($1, $2, now() + make_interval(secs => $3))""",
        state,
        verifier,
        OAUTH_STATE_TTL_SECONDS,
    )
    return state, challenge


async def consume_oauth_state(state: str) -> str | None:
    """Атомарно захватить state. Возвращает code_verifier или None."""
    row = await db.fetch_one(
        """UPDATE presence.editor_oauth_states SET used = true
           WHERE state = $1 AND used = false AND expires_at > now()
           RETURNING code_verifier""",
        state,
    )
    return str(row["code_verifier"]) if row else None


# ------------------------------------------------------------------- access


@dataclass(frozen=True)
class AccessInfo:
    membership: str  # "member" | "none" | "unknown"
    boost: bool | None
    can_edit: bool
    reason: str  # "ok" | "not_member" | "no_boost" | "check_failed"


async def evaluate_access(discord_id: str) -> AccessInfo:
    """Свежая серверная проверка членства в гильдии. Без кэша: каждый
    защищённый запрос ходит в Discord API, выход из сервера виден сразу.

    can_edit = membership=='member': буст больше не требуется
    (premium_since остаётся информационным полем). 'no_boost' в reason
    сохранён для обратной совместимости, но новыми проверками не
    возвращается."""
    try:
        member = await discord_api.get_guild_member(SETTINGS.guild_id, discord_id)
    except discord_api.DiscordAPIError as exc:
        logger.warning("access check failed for %s: %s", discord_id, exc)
        return AccessInfo("unknown", None, False, "check_failed")
    except Exception:  # noqa: BLE001
        logger.exception("access check crashed for %s", discord_id)
        return AccessInfo("unknown", None, False, "check_failed")

    if member is None:
        return AccessInfo("none", False, False, "not_member")

    boost = bool(member.get("premium_since"))
    return AccessInfo("member", boost, True, "ok")


async def get_editor_profile(discord_id: str) -> dict[str, Any] | None:
    row = await db.fetch_one(
        "SELECT * FROM presence.editor_auth WHERE discord_id = $1", discord_id
    )
    return dict(row) if row else None


# -------------------------------------------------------------------- avatar


def avatar_cdn_url(discord_id: str, avatar: str | None) -> str:
    if avatar:
        ext = "gif" if avatar.startswith("a_") else "png"
        return f"{CDN}/avatars/{discord_id}/{avatar}.{ext}?size=128"
    # Дефолтный аватар: индекс от snowflake (формула Discord).
    try:
        idx = (int(discord_id) >> 22) % 6
    except ValueError:
        idx = 0
    return f"{CDN}/embed/avatars/{idx}.png"


async def fetch_avatar(discord_id: str, avatar: str | None) -> tuple[bytes, str] | None:
    """Скачать аватар с CDN Discord. None при любой ошибке."""
    url = avatar_cdn_url(discord_id, avatar)
    try:
        client = await discord_api.http()
        resp = await client.get(url, timeout=8.0)
        if resp.status_code != 200 or not resp.content:
            return None
        ctype = resp.headers.get("content-type", "image/png").split(";")[0]
        if not ctype.startswith("image/"):
            ctype = "image/png"
        return resp.content, ctype
    except (httpx.HTTPError, ValueError):
        return None


# ------------------------------------------------------------- rate limit


class RateLimiter:
    """Простой sliding-window лимитер в памяти (per key)."""

    def __init__(self) -> None:
        self._hits: dict[str, list[float]] = {}

    def allow(self, key: str, limit: int, window_seconds: float) -> bool:
        now = time.monotonic()
        hits = [t for t in self._hits.get(key, []) if now - t < window_seconds]
        if len(hits) >= limit:
            self._hits[key] = hits
            return False
        hits.append(now)
        self._hits[key] = hits
        # Защита от разрастания словаря.
        if len(self._hits) > 10_000:
            self._hits = {
                k: v for k, v in self._hits.items() if v and now - v[-1] < window_seconds
            }
        return True


rate_limiter = RateLimiter()
