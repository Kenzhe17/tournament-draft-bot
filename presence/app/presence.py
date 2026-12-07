"""Публикация Rich Presence через headless sessions."""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from . import catalog, crypto, db, discord_api

logger = logging.getLogger(__name__)

# Heartbeat: сессия живёт 20 минут, обновляем каждые ~14.
SESSION_TTL_SECONDS = 20 * 60
HEARTBEAT_EVERY = 14 * 60
TOKEN_REFRESH_MARGIN = 300  # обновлять access token за 5 минут до истечения


def build_activity(
    user: Any,
    public_url: str,
    invite_url: str | None,
    session_start: float | None = None,
) -> dict[str, Any]:
    """Rich Presence активность.

    Все ссылки ведут напрямую на инвайт сервера — без /go-редиректов,
    click-tracking и Discord ID пользователя в URL.

    session_start — начало онлайн-сессии в Discord (epoch): elapsed-
    таймер отражает время в Discord, а не момент публикации. Смена
    оформления и heartbeat его не сбрасывают.
    """
    tpl = catalog.get(user["template_id"])
    link = invite_url or None
    activity: dict[str, Any] = {
        "name": tpl.activity_name[:128],
        "type": tpl.activity_type,
        "application_id": "",
        "platform": "desktop",
        "details": tpl.details[:128],
        "assets": {
            "large_image": f"{public_url}/assets/{tpl.image_key}.png",
            "large_text": tpl.image_text[:128],
        },
        # buttons — массив объектов {label,url}: единственный формат,
        # который Discord headless-sessions реально принимает (200 OK
        # в проде). Документированные array[string]+metadata.button_urls
        # отклоняются с 50035 Invalid Form Body (fields=activities).
        "buttons": [{"label": tpl.button_label[:32], "url": link}]
        if tpl.button_label and link
        else [],
    }
    if link:
        activity["details_url"] = link
    if tpl.state:
        activity["state"] = tpl.state[:128]
        if link:
            activity["state_url"] = link
    if tpl.timer == "elapsed":
        # start — начало онлайн-сессии Discord (не момент publish):
        # таймер не сбрасывается при смене оформления, heartbeat,
        # рефреше токенов и рестартах сервиса.
        start_ts = (
            int(session_start)
            if session_start
            else int(time.time())
        )
        activity["timestamps"] = {"start": str(start_ts * 1000)}
    return activity


def _with_app_id(activity: dict[str, Any]) -> dict[str, Any]:
    from .config import SETTINGS

    activity["application_id"] = SETTINGS.discord_client_id
    return activity


async def kill_switch_enabled() -> bool:
    """Kill-switch: env PRESENCE_KILL_SWITCH или kv-флаг из admin API."""
    from .config import SETTINGS

    if SETTINGS.kill_switch:
        return True
    try:
        return bool(await db.kv_get("kill_switch", False))
    except Exception:  # noqa: BLE001
        return SETTINGS.kill_switch


@asynccontextmanager
async def user_lock(discord_id: str):
    """Per-user advisory lock — ЕДИНЫЙ ключ для worker, /publish,
    /toggle, disable и revoke: все мутации presence-статуса
    пользователя сериализуются между процессами/репликами.

    Уступает lock_conn — внутри можно читать свежие строки под
    блокировкой (как делает /publish).
    """
    lock_key = f"presence-publish:{discord_id}"
    pool = db.pool()
    async with pool.acquire() as lock_conn:
        await lock_conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            yield lock_conn
        finally:
            await lock_conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )


async def ensure_fresh_token(user: dict[str, Any]) -> str | None:
    """Вернуть валидный access token, при необходимости обновив его."""
    expires_at = user.get("token_expires_at")
    exp_ts = expires_at.timestamp() if expires_at else 0
    access_enc = user.get("access_token") or ""
    refresh_enc = user.get("refresh_token") or ""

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
        logger.warning("token refresh failed for %s: %s", user["discord_id"], exc.error)
        await _mark_error(user["discord_id"], f"refresh: {exc.error}")
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("token refresh error for %s: %s", user["discord_id"], exc)
        return None

    await db.execute(
        """UPDATE presence.users
           SET access_token = $2, refresh_token = COALESCE($3, refresh_token),
               token_expires_at = to_timestamp($4), updated_at = now()
           WHERE discord_id = $1""",
        user["discord_id"],
        crypto.encrypt(tokens.access_token),
        crypto.encrypt(tokens.refresh_token) if tokens.refresh_token else None,
        tokens.expires_at,
    )
    return tokens.access_token


async def publish_user(
    user: dict[str, Any],
    public_url: str,
    record: bool = True,
    invite_url: str | None = None,
    session_start: float | None = None,
) -> dict[str, Any]:
    """Создать/обновить headless-сессию пользователя.

    Возвращает {'ok': bool, 'error': str|None, 'retry_after': float}.
    """
    discord_id = user["discord_id"]
    access = await ensure_fresh_token(user)
    if not access:
        # Нет валидного access token (refresh отклонён Discord) — backoff,
        # иначе worker будет долбить token endpoint каждый тик.
        await db.execute(
            """UPDATE presence.users
               SET fail_count = fail_count + 1, last_error = 'no_access_token',
                   next_retry_at = CASE WHEN fail_count + 1 >= 10
                                        THEN now() + interval '1 day'
                                        ELSE now() + interval '10 minutes' END,
                   status = CASE WHEN fail_count + 1 >= 10 THEN 'error' ELSE status END,
                   updated_at = now()
               WHERE discord_id = $1""",
            discord_id,
        )
        return {"ok": False, "error": "no_access_token", "retry_after": 600}

    session_enc = user.get("session_token") or ""
    session_token = None
    if session_enc:
        try:
            session_token = crypto.decrypt(session_enc)
        except RuntimeError:
            session_token = None

    activity = _with_app_id(
        build_activity(user, public_url, invite_url, session_start)
    )

    refreshed = False
    recreated = False
    for _ in range(3):
        result = await discord_api.headless_session(access, activity, session_token)
        if result.ok:
            await db.execute(
                """UPDATE presence.users
                   SET session_token = $2, session_at = now(), fail_count = 0,
                       last_error = NULL, status = 'active',
                       next_retry_at = NULL, updated_at = now(),
                       activity_started_at = COALESCE($4, activity_started_at),
                       first_install_used = true,
                       last_installed_template_id =
                           COALESCE($3, last_installed_template_id)
                   WHERE discord_id = $1""",
                discord_id,
                crypto.encrypt(result.session_token or session_token or ""),
                user.get("template_id"),
                (
                    datetime.fromtimestamp(session_start, UTC)
                    if session_start
                    else None
                ),
            )
            if record:
                await _event(discord_id, user["template_id"], "publish")
            return {"ok": True, "error": None, "retry_after": 0}

        if result.unauthorized and not refreshed:
            # access token мог протухнуть между проверкой и запросом — форс-рефреш
            refreshed = True
            await db.execute(
                "UPDATE presence.users SET token_expires_at = now() - interval '1 hour' WHERE discord_id = $1",
                discord_id,
            )
            fresh = await db.fetch_one(
                "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
            )
            if fresh:
                user = dict(fresh)
                access = await ensure_fresh_token(user)
                if not access:
                    return {"ok": False, "error": "no_access_token", "retry_after": 0}
            continue

        # Сессия могла истечь на стороне Discord — один раз создаём заново.
        if session_token and not recreated and result.status not in (202, 429, 400):
            recreated = True
            session_token = None
            continue

        # HTTP 400 — постоянная ошибка валидации payload: не долбим
        # Discord. Откладываем следующий автоматический retry на сутки;
        # явная переустановка через /status работает всегда.
        if result.status == 400:
            await db.execute(
                """UPDATE presence.users
                   SET fail_count = 99, last_error = $2, status = 'error',
                       next_retry_at = now() + interval '1 day', updated_at = now()
                   WHERE discord_id = $1""",
                discord_id,
                result.error,
            )
            return {"ok": False, "error": result.error, "retry_after": 86400}

        retry_after = result.retry_after or 0
        # exponential backoff: retry_after + fail_count * 30s (cap 5 мин)
        backoff = min(retry_after + int(user.get("fail_count") or 0) * 30, 300)
        await db.execute(
            """UPDATE presence.users
               SET fail_count = fail_count + 1, last_error = $2,
                   next_retry_at = CASE WHEN $3 > 0 THEN now() + make_interval(secs => $3) ELSE next_retry_at END,
                   status = CASE WHEN fail_count + 1 >= 5 THEN 'error' ELSE status END,
                   updated_at = now()
               WHERE discord_id = $1""",
            discord_id,
            result.error,
            backoff,
        )
        return {"ok": False, "error": result.error, "retry_after": backoff}

    return {"ok": False, "error": "unknown", "retry_after": 0}


async def disable_user(discord_id: str) -> None:
    """Отключить активность: удалить headless-сессию, оставить токены."""
    user = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if user is None:
        return
    session_enc = user["session_token"] or ""
    if session_enc:
        try:
            session_token = crypto.decrypt(session_enc)
            access = await ensure_fresh_token(dict(user))
            if access and session_token:
                await discord_api.headless_delete(access, session_token)
        except Exception:  # noqa: BLE001
            logger.warning("session delete failed for %s", discord_id)
    await db.execute(
        """UPDATE presence.users
           SET enabled = false, session_token = NULL, session_at = NULL,
               status = 'disabled', updated_at = now()
           WHERE discord_id = $1""",
        discord_id,
    )
    await _event(discord_id, user["template_id"], "disable")


async def end_activity(
    discord_id: str,
    expected_session_at: Any = None,
) -> bool:
    """Завершить активность по таймеру Discord (пользователь offline).

    В отличие от disable_user: enabled/template/токены сохраняются —
    при возвращении онлайн worker автоматически опубликует выбранное
    оформление с новым таймером. История установок не трогается.

    Race-safety (P0.5):
    - expected_session_at: атомарный claim срабатывает только если
      session_at не изменился — устаревший snapshot worker'а не
      удалит сессию, опубликованную параллельным /publish;
    - claim-first: session_token очищается в БД ДО headless DELETE —
      свежий publish не может быть затронут удалением старого token;
    - при неудачном DELETE состояние восстанавливается (token/session_at
      возвращаются) — worker повторит teardown на следующем тике;
    - сирота на стороне Discord при падении между claim и delete
      самоустраняется: headless-сессия без heartbeat живёт ~20 минут.

    True — teardown выполнен (или сессии не было); False — claim
    отклонён (состояние изменилось параллельно).
    """
    user = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if user is None:
        return False
    session_enc = user["session_token"] or ""
    session_at = user["session_at"]
    started_at = user["activity_started_at"]

    if not session_enc:
        # Сессии нет — идемпотентно гарантируем статус offline.
        await db.execute(
            """UPDATE presence.users
               SET status = 'offline', updated_at = now()
               WHERE discord_id = $1""",
            discord_id,
        )
        return True

    # Атомарный claim: только если session_at совпадает со snapshot'ом.
    # RETURNING отдаёт закэшированные значения для restore.
    claim = await db.fetch_one(
        """UPDATE presence.users
           SET session_token = NULL, session_at = NULL,
               activity_started_at = NULL,
               status = 'offline', next_retry_at = NULL,
               last_error = 'teardown_pending', updated_at = now()
           WHERE discord_id = $1
             AND session_token IS NOT NULL
             AND session_at IS NOT DISTINCT FROM $2
           RETURNING discord_id""",
        discord_id,
        expected_session_at if expected_session_at is not None else session_at,
    )
    if claim is None:
        return False  # параллельный publish/disable изменил состояние

    deleted = False
    try:
        session_token = crypto.decrypt(session_enc)
        access = await ensure_fresh_token(dict(user))
        if access and session_token:
            deleted = await discord_api.headless_delete(access, session_token)
    except Exception:  # noqa: BLE001
        logger.warning("session delete failed for %s", discord_id)

    if not deleted:
        # Не теряем session_token без механизма retry: возвращаем
        # состояние — worker повторит teardown на следующем тике
        # (ветка offline не зависит от next_retry_at/publish-backoff).
        await db.execute(
            """UPDATE presence.users
               SET session_token = $2, session_at = $3,
                   activity_started_at = $4,
                   status = 'offline', next_retry_at = NULL,
                   last_error = 'teardown_delete_failed', updated_at = now()
               WHERE discord_id = $1""",
            discord_id, session_enc, session_at, started_at,
        )
        return True  # попытка выполнена; retry — следующим тиком

    await db.execute(
        """UPDATE presence.users
           SET status = 'offline', last_error = NULL, updated_at = now()
           WHERE discord_id = $1""",
        discord_id,
    )
    await _event(discord_id, user["template_id"], "offline_end")
    return True


async def delete_user_data(discord_id: str) -> None:
    """Полное удаление: revoke токенов + удаление сессии + удаление записи."""
    user = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if user is not None:
        session_enc = user["session_token"] or ""
        if session_enc:
            try:
                session_token = crypto.decrypt(session_enc)
                access = await ensure_fresh_token(dict(user))
                if access and session_token:
                    await discord_api.headless_delete(access, session_token)
            except Exception:  # noqa: BLE001
                pass
        for enc_field, hint in (("refresh_token", "refresh_token"), ("access_token", "access_token")):
            enc = user[enc_field] or ""
            if enc:
                try:
                    await discord_api.revoke(crypto.decrypt(enc), hint)
                except Exception:  # noqa: BLE001
                    pass
        await _event(discord_id, user["template_id"], "revoke")
    await db.execute("DELETE FROM presence.users WHERE discord_id = $1", discord_id)
    await db.execute("DELETE FROM presence.events WHERE discord_id = $1", discord_id)
    # Data minimization (P1.2): presence-статус удалённого аккаунта
    # не храним — трекер больше не будет его обновлять (EXISTS users).
    await db.execute(
        "DELETE FROM presence.user_presence WHERE discord_id = $1",
        discord_id,
    )


async def _mark_error(discord_id: str, error: str) -> None:
    await db.execute(
        """UPDATE presence.users SET last_error = $2, fail_count = fail_count + 1,
           status = CASE WHEN fail_count + 1 >= 5 THEN 'error' ELSE status END,
           updated_at = now() WHERE discord_id = $1""",
        discord_id,
        error,
    )


async def _event(discord_id: str | None, template_id: str | None, kind: str) -> None:
    try:
        await db.execute(
            "INSERT INTO presence.events (discord_id, template_id, kind) VALUES ($1, $2, $3)",
            discord_id,
            template_id,
            kind,
        )
    except Exception:  # noqa: BLE001
        logger.warning("event insert failed")
