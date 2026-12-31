"""Публикация Rich Presence через headless sessions."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from . import catalog, crypto, db, discord_api

logger = logging.getLogger(__name__)

# Heartbeat: сессия живёт 20 минут, обновляем каждые ~14.
SESSION_TTL_SECONDS = 20 * 60
HEARTBEAT_EVERY = 14 * 60
TOKEN_REFRESH_MARGIN = 300  # обновлять access token за 5 минут до истечения


def build_activity(user: Any, public_url: str, invite_url: str | None,
                   start_ts: float | None = None,
                   now: float | None = None) -> dict[str, Any]:
    """Rich Presence активность.

    Все ссылки ведут напрямую на инвайт сервера — без /go-редиректов,
    click-tracking и Discord ID пользователя в URL.
    """
    tpl = catalog.get(user["template_id"])
    link = invite_url or None
    assets: dict[str, Any] = {
        "large_image": f"{public_url}/assets/{tpl.image_file}",
    }
    if tpl.image_text:
        assets["large_text"] = tpl.image_text[:128]
    if tpl.small_image_file:
        assets["small_image"] = f"{public_url}/assets/{tpl.small_image_file}"
        if tpl.small_image_text:
            assets["small_text"] = tpl.small_image_text[:128]
    activity: dict[str, Any] = {
        "name": tpl.activity_name[:128],
        "type": tpl.activity_type,
        "application_id": "",
        "platform": tpl.platform or "desktop",
        "assets": assets,
    }
    # buttons — массив объектов {label,url}: единственный формат,
    # который Discord headless-sessions реально принимает (200 OK
    # в проде). Документированные array[string]+metadata.button_urls
    # отклоняются с 50035 Invalid Form Body (fields=activities).
    # Discord требует 1–2 кнопки: пустой список не передаём вообще.
    # Все URL — инвайт сервера (политика замены ссылок Miwa).
    if link and tpl.button_labels:
        activity["buttons"] = [
            {"label": label[:32], "url": link}
            for label in tpl.button_labels
        ][:2]
    if link:
        activity["details_url"] = link
    if tpl.details:
        activity["details"] = tpl.details[:128]
    if tpl.state:
        activity["state"] = tpl.state[:128]
        if link:
            activity["state_url"] = link
    if tpl.party_max:
        activity["party"] = {
            "id": str(user.get("discord_id") or ""),
            "size": {
                "current": int(tpl.party_current or 1),
                "max": int(tpl.party_max),
            },
        }
    # POC шлёт start строкой миллисекунд — Discord валидирует тип.
    # start_ts — стабильный старт из БД: heartbeat не обнуляет
    # счётчик минут у пользователя.
    base = start_ts or time.time()
    if tpl.timer == "elapsed":
        # offset — смещение Miwa-шаблонов: таймер стартует
        # «уже отсчитавшим» offset минут.
        activity["timestamps"] = {
            "start": str(int((base - tpl.timer_offset_mins * 60) * 1000))
        }
    elif tpl.timer == "progress" and tpl.timer_duration_secs:
        # Discord-native progress bar, циклический: окно [cycle_start,
        # cycle_end] — текущий цикл трека относительно стабильного
        # якоря base (timer_started_at + паузы). При каждой републикации
        # окно пересчитывается, поэтому бар никогда не «застывает» на
        # конце — позиция внутри цикла сохраняется (0:00→3:30→0:00).
        # Worker републикует progress-пользователей чаще одного цикла.
        dur = float(tpl.timer_duration_secs)
        now_ts = now if now is not None else time.time()
        elapsed = max(0.0, now_ts - base)
        cycle_start = now_ts - (elapsed % dur)
        activity["timestamps"] = {
            "start": str(int(cycle_start * 1000)),
            "end": str(int((cycle_start + dur) * 1000)),
        }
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


async def publish_user(user: dict[str, Any], public_url: str, record: bool = True, invite_url: str | None = None) -> dict[str, Any]:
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

    # Elapsed-таймер: минуты копятся только пока пользователь онлайн.
    # Базовый старт переиспользуем, пока installed шаблон не менялся;
    # effective start сдвигается вперёд на сумму оффлайн-пауз
    # (завершённых + текущей) — Discord показывает online-время.
    timer_started = user.get("timer_started_at")
    same_template = (
        timer_started is not None
        and user.get("last_installed_template_id")
        == user.get("template_id"))
    if same_template:
        base_ts = timer_started.timestamp()
    else:
        base_ts = time.time()
    # Паузы прошлого шаблона не должны влиять на новый таймер:
    # компенсация применяется только при неизменном шаблоне
    # (в БД paused_* при этом обнуляются тем же UPDATE).
    paused_total = 0
    if same_template:
        paused_total = int(user.get("paused_seconds") or 0)
        paused_at = user.get("paused_at")
        if paused_at is not None:
            paused_at_ts = (
                paused_at.timestamp() if hasattr(paused_at, "timestamp")
                else float(paused_at))
            paused_total += max(0, int(time.time() - paused_at_ts))
    start_ts = base_ts + paused_total
    timer_started_dt = datetime.fromtimestamp(base_ts, tz=timezone.utc)

    activity = _with_app_id(
        build_activity(user, public_url, invite_url, start_ts=start_ts))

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
                       first_install_used = true,
                       timer_started_at = $4,
                       -- Смена шаблона = новый отсчёт: обнуляем
                       -- накопленные оффлайн-паузы.
                       paused_seconds = CASE
                           WHEN $3::text IS NOT NULL
                                AND $3::text IS DISTINCT FROM last_installed_template_id
                           THEN 0 ELSE paused_seconds END,
                       paused_at = CASE
                           WHEN $3::text IS NOT NULL
                                AND $3::text IS DISTINCT FROM last_installed_template_id
                           THEN NULL ELSE paused_at END,
                       last_installed_template_id =
                           COALESCE($3, last_installed_template_id)
                   WHERE discord_id = $1""",
                discord_id,
                crypto.encrypt(result.session_token or session_token or ""),
                user.get("template_id"),
                timer_started_dt,
            )
            if record:
                await _event(discord_id, user["template_id"], "publish")
            return {"ok": True, "error": None, "retry_after": 0}

        if result.unauthorized and not refreshed:
            # access token мог протухнуть между проверкой и запросом — форс-рефреш.
            # 50014 pode ser também o session token do payload: sessão
            # headless expirada dá o mesmo invalid-token. Zera ela —
            # a próxima tentativa cria uma sessão nova.
            refreshed = True
            session_token = None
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


async def drop_session(user: dict[str, Any]) -> None:
    """Удалить headless-сессию, не меняя enabled/template/status.

    Используется оффлайн-паузой: активность пропадает, а при возврате
    онлайн worker/endpoint публикует сессию заново.
    """
    discord_id = user["discord_id"]
    session_enc = user.get("session_token") or ""
    session_token = None
    if session_enc:
        try:
            session_token = crypto.decrypt(session_enc)
        except RuntimeError:
            session_token = None
    access = await ensure_fresh_token(dict(user))
    if access and session_token:
        try:
            await discord_api.headless_delete(access, session_token)
        except Exception:  # noqa: BLE001
            logger.warning("session delete failed for %s", discord_id)
    await db.execute(
        """UPDATE presence.users
           SET session_token = NULL, session_at = NULL, updated_at = now()
           WHERE discord_id = $1""",
        discord_id,
    )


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
               timer_started_at = NULL, paused_seconds = 0, paused_at = NULL,
               status = 'disabled', updated_at = now()
           WHERE discord_id = $1""",
        discord_id,
    )
    await _event(discord_id, user["template_id"], "disable")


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
