"""Custom Presence Publisher: публикация конфигурации Editor в Discord.

Отдельный контур от шаблонов (presence.py + presence.users): токены
берутся из presence.editor_auth, состояние — в presence.editor_presence.

Гарантии:
- scope sdk.social_layer_presence проверяется до любой публикации;
  старые токены identify+guilds → reauthorization_required.
- Публикация сериализована общим advisory lock `presence-publish:{id}` —
  тем же, что у template publish: два источника не гонятся.
- Идемпотентность: тот же config_hash не создаёт новую сессию.
- Version guard: результат пишется только если version не устарела.
- Токены и session token — только в зашифрованном виде, в логи не идут.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from . import crypto, db, discord_api
from .config import SETTINGS

logger = logging.getLogger(__name__)

PUBLISH_SCOPE = "sdk.social_layer_presence"
TOKEN_REFRESH_MARGIN = 300

STATES = ("idle", "publishing", "active", "failed", "boost_lost")

_ACTIVITY_TYPES = {"playing": 0, "streaming": 1, "listening": 2, "watching": 3, "competing": 5}
_PLATFORMS = {"desktop", "ios", "android", "xbox", "ps5", "ps4"}
_PROGRESS_TYPES = {"listening", "watching"}


class PublishError(Exception):
    """Ошибка публикации с HTTP-семантикой для API-слоя."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ------------------------------------------------------------- scope/token


def has_publish_scope(scope: str | None) -> bool:
    return bool(scope) and PUBLISH_SCOPE in scope.split()


async def ensure_editor_token(auth: dict[str, Any]) -> str | None:
    """Валидный plaintext access token из editor_auth (зеркало
    presence.ensure_fresh_token, но для editor-таблицы)."""
    expires_at = auth.get("token_expires_at")
    exp_ts = expires_at.timestamp() if expires_at else 0
    access_enc = auth.get("access_token") or ""
    refresh_enc = auth.get("refresh_token") or ""

    if access_enc and exp_ts - time.time() > TOKEN_REFRESH_MARGIN:
        try:
            return crypto.decrypt(access_enc)
        except RuntimeError:
            pass

    if not refresh_enc:
        return crypto.decrypt(access_enc) if access_enc else None

    try:
        refresh_token = crypto.decrypt(refresh_enc)
        tokens = await discord_api.refresh(refresh_token)
    except discord_api.DiscordAuthError as exc:
        logger.warning("editor token refresh failed for %s: %s", auth["discord_id"], exc.error)
        return None
    except Exception:  # noqa: BLE001
        logger.exception("editor token refresh crashed for %s", auth["discord_id"])
        return None

    await db.execute(
        """UPDATE presence.editor_auth
           SET access_token = $2, refresh_token = COALESCE($3, refresh_token),
               token_expires_at = to_timestamp($4), updated_at = now()
           WHERE discord_id = $1""",
        auth["discord_id"],
        crypto.encrypt(tokens.access_token),
        crypto.encrypt(tokens.refresh_token) if tokens.refresh_token else None,
        tokens.expires_at,
    )
    return tokens.access_token


async def _editor_auth(discord_id: str) -> dict[str, Any] | None:
    row = await db.fetch_one(
        "SELECT * FROM presence.editor_auth WHERE discord_id = $1", discord_id
    )
    return dict(row) if row else None


# ------------------------------------------------------- activity builder


def _safe_https_url(value: Any) -> str | None:
    """Строгая проверка внешнего URL изображения: https, публичный
    хост, не localhost/IP-private. None — не использовать."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url.startswith("https://") or len(url) > 512:
        return None
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return None
    if not host or "." not in host or host.lower() in {"localhost"}:
        return None
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return None
    except ValueError:
        pass  # обычный домен — ок
    return url


def _ms(ts: float) -> str:
    return str(int(ts * 1000))


def _config_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def build_custom_activity(
    config: dict[str, Any],
    discord_id: str,
    invite_url: str | None,
    timer_anchor: float,
) -> dict[str, Any]:
    """PresenceConfig (camelCase, уже провалидирован) → Discord payload.

    Правила: только whitelist-поля, timestamps строками ms,
    party.size объектом, кнопки — только с серверным invite URL,
    application_id — серверный, status_display_type не отправляем.
    """
    name = str(config.get("name") or "").strip()
    if not name:
        raise PublishError(422, "invalid_config")
    activity: dict[str, Any] = {
        "name": name[:128],
        "type": _ACTIVITY_TYPES.get(config.get("activityType"), 0),
        "application_id": SETTINGS.discord_client_id,
    }
    platform = config.get("platform")
    if platform in _PLATFORMS:
        activity["platform"] = platform

    details = str(config.get("details") or "").strip()
    state = str(config.get("state") or "").strip()
    if details:
        activity["details"] = details[:128]
    if state:
        activity["state"] = state[:128]

    assets: dict[str, Any] = {}
    for key, url_key, cfg_text_key, text_key in (
        ("largeImage", "large_image", "largeText", "large_text"),
        ("smallImage", "small_image", "smallText", "small_text"),
    ):
        img = config.get(key)
        url = _safe_https_url(img.get("url")) if isinstance(img, dict) else None
        if url:
            assets[url_key] = url
            text = str(config.get(cfg_text_key) or "").strip()
            if text:
                assets[text_key] = text[:128]
    if assets:
        activity["assets"] = assets

    # Кнопки: только непустые label (≤32), URL — серверный invite,
    # клиентский URL никогда не используется.
    if invite_url:
        labels = []
        buttons = config.get("buttons")
        if isinstance(buttons, list):
            for b in buttons[:2]:
                if isinstance(b, dict):
                    label = str(b.get("label") or "").strip()[:32]
                    if label:
                        labels.append(label)
        if labels:
            activity["buttons"] = [
                {"label": label, "url": invite_url} for label in labels
            ]

    cur, mx = config.get("partyCurrent"), config.get("partyMax")
    if (
        isinstance(cur, int)
        and not isinstance(cur, bool)
        and isinstance(mx, int)
        and not isinstance(mx, bool)
        and 1 <= cur <= mx <= 1_000_000
    ):
        activity["party"] = {
            "id": str(discord_id),
            "size": {"current": cur, "max": mx},
        }

    timer = config.get("timer") if isinstance(config.get("timer"), dict) else {}
    mode = timer.get("mode")
    elapsed = timer.get("elapsedSeconds") if isinstance(timer.get("elapsedSeconds"), int) else 0
    duration = timer.get("durationSeconds") if isinstance(timer.get("durationSeconds"), int) else 0
    end_at = timer.get("endAt")
    ts: dict[str, str] = {}
    if mode == "count_up":
        ts["start"] = _ms(timer_anchor)
    elif mode == "custom_elapsed" and elapsed > 0:
        ts["start"] = _ms(timer_anchor - elapsed)
    elif mode == "countdown" and duration > 0:
        ts["start"] = _ms(timer_anchor)
        ts["end"] = _ms(timer_anchor + duration)
    elif mode == "date_countdown" and isinstance(end_at, str) and end_at:
        try:
            end_ms = datetime.fromisoformat(end_at).timestamp()
        except ValueError:
            end_ms = 0
        if end_ms > 0:
            ts["start"] = _ms(timer_anchor)
            ts["end"] = _ms(end_ms)
    elif mode == "progress_bar" and duration > 0 and activity["type"] in (2, 3):
        start = timer_anchor - max(0, elapsed)
        ts["start"] = _ms(start)
        ts["end"] = _ms(start + duration)
    elif mode == "local_time":
        d = datetime.fromtimestamp(timer_anchor).replace(hour=0, minute=0, second=0, microsecond=0)
        ts["start"] = _ms(d.timestamp())
    if ts:
        activity["timestamps"] = ts
    return activity


# ------------------------------------------------------------- state read


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    return str(value)


def state_payload(row: dict[str, Any] | None) -> dict[str, Any]:
    if row is None:
        return {
            "state": "idle",
            "version": 0,
            "published_version": None,
            "last_error": None,
            "session_at": None,
            "updated_at": None,
        }
    return {
        "state": row["state"],
        "version": int(row["version"] or 0),
        "published_version": (
            int(row["published_version"]) if row["published_version"] is not None else None
        ),
        "last_error": row["last_error"],
        "session_at": _iso(row["session_at"]),
        "updated_at": _iso(row["updated_at"]),
        "boost_status": row.get("boost_status"),
    }


async def get_state(discord_id: str) -> dict[str, Any]:
    row = await db.fetch_one(
        "SELECT * FROM presence.editor_presence WHERE discord_id = $1", discord_id
    )
    return state_payload(dict(row) if row else None)


# ---------------------------------------------------------------- publish


async def _publish_locked(
    conn: Any,
    discord_id: str,
    auth: dict[str, Any],
    payload: dict[str, Any],
    invite_url: str | None,
    version: int,
    timer_anchor: float,
) -> dict[str, Any]:
    """Выполнить headless publish внутри advisory lock.

    conn — соединение, держащее pg_advisory_lock. Все UPDATE state
    идут с version-guard: устаревший результат не перезапишет новый.
    """
    access = await ensure_editor_token(auth)
    if not access:
        await _set_state(
            conn, discord_id, version, "failed", "no_access_token",
            next_retry=600,
        )
        return state_payload(await _row(conn, discord_id))

    session_enc = auth.get("_session_token_enc") or ""
    session_token = None
    if session_enc:
        try:
            session_token = crypto.decrypt(session_enc)
        except RuntimeError:
            session_token = None

    activity = build_custom_activity(
        payload["config"], discord_id, invite_url, timer_anchor
    )
    activity_json = json.dumps(activity, ensure_ascii=False)

    refreshed = False
    recreated = False
    fail_count = int(auth.get("_fail_count") or 0)

    for _ in range(3):
        try:
            result = await discord_api.headless_session(access, activity, session_token)
        except discord_api.DiscordAPIError as exc:
            logger.warning("editor publish discord error for %s: %s", discord_id, exc)
            await _set_state(
                conn, discord_id, version, "failed", "discord_unavailable",
                next_retry=120,
            )
            return state_payload(await _row(conn, discord_id))
        except Exception:  # noqa: BLE001
            logger.exception("editor publish crashed for %s", discord_id)
            await _set_state(
                conn, discord_id, version, "failed", "discord_unavailable",
                next_retry=120,
            )
            return state_payload(await _row(conn, discord_id))

        if result.ok:
            await conn.execute(
                """UPDATE presence.editor_presence
                   SET session_token = $3, session_at = now(), state = 'active',
                       activity = $4::jsonb, published_version = version,
                       last_error = NULL, fail_count = 0, next_retry_at = NULL,
                       updated_at = now()
                   WHERE discord_id = $1 AND version = $2""",
                discord_id,
                version,
                crypto.encrypt(result.session_token or session_token or ""),
                activity_json,
            )
            return state_payload(await _row(conn, discord_id))

        if result.unauthorized and not refreshed:
            refreshed = True
            await db.execute(
                "UPDATE presence.editor_auth SET token_expires_at = now() - interval '1 hour' WHERE discord_id = $1",
                discord_id,
            )
            fresh = await _editor_auth(discord_id)
            if fresh:
                auth = fresh
                access = await ensure_editor_token(auth)
                if not access:
                    await _set_state(
                        conn, discord_id, version, "failed", "no_access_token",
                        next_retry=600,
                    )
                    return state_payload(await _row(conn, discord_id))
            continue

        if session_token and not recreated and result.status not in (202, 429, 400):
            recreated = True
            session_token = None
            continue

        if result.status == 400:
            await _set_state(
                conn, discord_id, version, "failed", result.error or "invalid_activity",
                next_retry=86400, fail_count=99,
            )
            return state_payload(await _row(conn, discord_id))

        retry_after = result.retry_after or 0
        backoff = min(retry_after + fail_count * 30, 300)
        fail_count += 1
        await _set_state(
            conn, discord_id, version, "failed", result.error or "publish_failed",
            next_retry=backoff, fail_count=fail_count,
        )
        return state_payload(await _row(conn, discord_id))

    await _set_state(
        conn, discord_id, version, "failed", "unknown", next_retry=300,
    )
    return state_payload(await _row(conn, discord_id))


async def _row(conn: Any, discord_id: str) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        "SELECT * FROM presence.editor_presence WHERE discord_id = $1", discord_id
    )
    return dict(row) if row else None


async def _set_state(
    conn: Any,
    discord_id: str,
    version: int,
    state: str,
    error: str | None,
    *,
    next_retry: int | None = None,
    fail_count: int | None = None,
) -> None:
    await conn.execute(
        """UPDATE presence.editor_presence
           SET state = $3, last_error = $4,
               next_retry_at = CASE WHEN $5::int IS NOT NULL
                   THEN now() + make_interval(secs => $5) ELSE next_retry_at END,
               fail_count = COALESCE($6, fail_count),
               updated_at = now()
           WHERE discord_id = $1 AND version = $2""",
        discord_id,
        version,
        state,
        error,
        next_retry,
        fail_count,
    )


async def apply_presence(
    discord_id: str, payload: dict[str, Any], invite_url: str | None
) -> dict[str, Any]:
    """Применить конфигурацию: проверить scope, сохранить, опубликовать.

    Вызывается под _require_boost в роутере; scope проверяется здесь —
    publish не должен зависеть от того, какой endpoint позвал.
    """
    auth = await _editor_auth(discord_id)
    if auth is None:
        raise PublishError(401, "unauthenticated")
    if not has_publish_scope(auth.get("scope")):
        raise PublishError(403, "reauthorization_required")

    config_hash = _config_hash(payload)
    lock_key = f"presence-publish:{discord_id}"
    pool = db.pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            existing = await _row(conn, discord_id)
            now = time.time()
            if (
                existing is not None
                and existing["state"] == "active"
                and existing.get("config_hash") == config_hash
                and existing.get("published_version") == existing.get("version")
            ):
                # Идемпотентно: та же конфигурация уже активна.
                return state_payload(existing)

            same_config = (
                existing is not None and existing.get("config_hash") == config_hash
            )
            if same_config and existing is not None:
                version = int(existing["version"])
            elif existing is not None:
                version = int(existing["version"]) + 1
            else:
                version = 1
            # Таймер: новый отсчёт только при смене конфигурации;
            # повторная публикация той же — сохраняет якорь.
            timer_anchor = (
                existing["timer_started_at"].timestamp()
                if same_config
                and existing is not None
                and existing.get("timer_started_at") is not None
                else now
            )

            await conn.execute(
                """INSERT INTO presence.editor_presence
                     (discord_id, config, state, version, config_hash,
                      timer_started_at, updated_at)
                   VALUES ($1, $2::jsonb, 'publishing', $3, $4,
                           to_timestamp($5), now())
                   ON CONFLICT (discord_id) DO UPDATE SET
                     config = EXCLUDED.config,
                     state = 'publishing',
                     version = EXCLUDED.version,
                     config_hash = EXCLUDED.config_hash,
                     timer_started_at = EXCLUDED.timer_started_at,
                     last_error = NULL,
                     updated_at = now()""",
                discord_id,
                json.dumps(payload, ensure_ascii=False),
                version,
                config_hash,
                timer_anchor,
            )
            fresh = await _row(conn, discord_id)
            if fresh is None:
                raise PublishError(503, "db_error")

            auth_row = dict(auth)
            auth_row["_session_token_enc"] = fresh.get("session_token") or ""
            auth_row["_fail_count"] = fresh.get("fail_count") or 0
            return await _publish_locked(
                conn, discord_id, auth_row, payload, invite_url, version, timer_anchor
            )
        finally:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )


async def stop_presence(discord_id: str) -> dict[str, Any]:
    """Остановить Custom Presence: удалить headless-сессию, state=idle.
    Конфиг и пресеты сохраняются. Идемпотентно."""
    lock_key = f"presence-publish:{discord_id}"
    pool = db.pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            row = await _row(conn, discord_id)
            if row is None or row["state"] == "idle":
                return state_payload(row)

            session_enc = row.get("session_token") or ""
            if session_enc:
                auth = await _editor_auth(discord_id)
                if auth is not None and has_publish_scope(auth.get("scope")):
                    try:
                        access = await ensure_editor_token(auth)
                        if access:
                            await discord_api.headless_delete(
                                access, crypto.decrypt(session_enc)
                            )
                    except Exception:  # noqa: BLE001
                        logger.warning(
                            "editor session delete failed for %s", discord_id
                        )

            await conn.execute(
                """UPDATE presence.editor_presence
                   SET state = 'idle', session_token = NULL, session_at = NULL,
                       last_error = NULL, next_retry_at = NULL, updated_at = now()
                   WHERE discord_id = $1""",
                discord_id,
            )
            return state_payload(await _row(conn, discord_id))
        finally:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )
