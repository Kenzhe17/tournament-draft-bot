"""Фоновый worker: heartbeat сессий, рефреш токенов, invite-статистика."""

from __future__ import annotations

import asyncio
import logging
import time

from . import catalog, db, discord_api, presence
from .config import SETTINGS

logger = logging.getLogger(__name__)

TICK_SECONDS = 60
INVITE_POLL_SECONDS = 300

# Discord-session timer: реальный статус из gateway (бот пишет в
# presence.user_presence). 'invisible' бот маппит в 'offline' —
# обхода невидимости нет. heartbeat/токены/рестарты таймер не трогают.
ONLINE_STATUSES = ("online", "idle", "dnd")
OFFLINE_GRACE_SECONDS = 60
SESSION_REFRESH_SECONDS = 14 * 60
TOKEN_REFRESH_MARGIN_SECONDS = 10 * 60
# Если presence-трекер молчит дольше — данные недостоверны:
# не публикуем и не завершаем сессии (fail-safe, без флаппинга).
TRACKER_STALE_SECONDS = 600

_task: asyncio.Task | None = None
_stop = asyncio.Event()


async def _refresh_invite_link() -> str | None:
    """Определить актуальную ссылку-приглашение: settings → vanity → env."""
    saved = await db.kv_get("invite_url")
    if saved:
        return str(saved)
    vanity = await discord_api.guild_vanity(SETTINGS.guild_id)
    if vanity:
        await db.kv_set("invite_url", vanity)
        return vanity
    return SETTINGS.invite_url or None


async def _poll_invite_uses() -> None:
    """Отслеживать uses инвайта для метрики конверсии."""
    invite_url = await _refresh_invite_link()
    if not invite_url:
        return
    code = invite_url.rstrip("/").rsplit("/", 1)[-1]
    uses = await discord_api.invite_uses(code)
    if uses is None:
        return
    prev = await db.kv_get("invite_uses")
    prev_uses = int((prev or {}).get("uses", uses))
    joins = max(0, uses - prev_uses)
    await db.kv_set("invite_uses", {"uses": uses, "code": code})
    if joins:
        # кумулятивный счётчик вступлений по инвайт-ссылке (оценка, не per-user)
        total = await db.kv_get("invite_joins_total", 0)
        await db.kv_set("invite_joins_total", int(total) + joins)


async def _tick() -> None:
    await db.kv_set("worker_last_tick", {"at": time.time()})
    if SETTINGS.kill_switch or await db.kv_get("kill_switch", False):
        return
    # гигиена: просроченные oauth-состояния
    try:
        await db.execute(
            "DELETE FROM presence.oauth_states WHERE expires_at < now() - interval '1 hour'"
        )
        await db.execute(
            "DELETE FROM presence.link_sessions WHERE expires_at < now() - interval '1 hour'"
        )
    except Exception:  # noqa: BLE001
        pass
    now = time.time()
    tracker_alive = await _tracker_alive()
    rows = await db.fetch_all(
        """SELECT u.*, p.status AS presence_status,
                  p.online_since, p.updated_at AS presence_seen_at
           FROM presence.users u
           LEFT JOIN presence.user_presence p
             ON p.discord_id = u.discord_id
           WHERE u.enabled = true
             AND u.status <> 'disabled'
             AND (u.next_retry_at IS NULL OR u.next_retry_at < now())
           ORDER BY u.session_at NULLS FIRST
           LIMIT 200"""
    )
    sem = asyncio.Semaphore(8)

    async def _one(row) -> None:
        async with sem:
            try:
                await _handle_user(dict(row), tracker_alive)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "presence tick failed for %s", row["discord_id"])

    await asyncio.gather(*(_one(r) for r in rows))


async def _tracker_alive() -> bool:
    """Бот-трекер присутствия жив? kv-метка, обновляется событиями
    и периодическим sync-loop'ом (один цикл на всех, не per-user)."""
    try:
        seen = await db.kv_get("presence_tracker_alive")
        ts = float((seen or {}).get("at", 0) or 0)
        return bool(ts) and (time.time() - ts) < TRACKER_STALE_SECONDS
    except Exception:  # noqa: BLE001
        return False


async def _session_start(row: dict) -> float | None:
    """Начало онлайн-сессии → epoch для elapsed-таймера активности."""
    online_since = row.get("online_since")
    if online_since is None:
        return None
    try:
        return online_since.timestamp()
    except Exception:  # noqa: BLE001
        return None


def _timer_mismatch(row: dict) -> bool:
    """Опубликованный таймер не соответствует текущему online_since —
    нужна републикация (возврат после offline, пропущенное событие)."""
    tpl = catalog.get(row.get("template_id") or "")
    if tpl is None or getattr(tpl, "timer", "none") != "elapsed":
        return False
    started = row.get("activity_started_at")
    online_since = row.get("online_since")
    if started is None or online_since is None:
        return False
    # float→datetime roundtrip даёт суб-микросекундный дрейф —
    # сравниваем с секундным допуском, иначе репаблиш каждый тик.
    return abs((started - online_since).total_seconds()) > 1.0


async def _handle_user(row: dict, tracker_alive: bool) -> None:
    """Один пользователь за тик: publish / teardown / пропуск."""
    if not tracker_alive:
        return
    pstatus = row.get("presence_status")
    session_enc = row.get("session_token") or ""
    has_session = bool(session_enc)

    if pstatus in ONLINE_STATUSES:
        session_at = row.get("session_at")
        token_exp = row.get("token_expires_at")
        exp_ts = token_exp.timestamp() if token_exp else 0
        needs_publish = (
            not has_session
            or session_at is None
            or (time.time() - session_at.timestamp()) > SESSION_REFRESH_SECONDS
            or exp_ts - time.time() < TOKEN_REFRESH_MARGIN_SECONDS
            or _timer_mismatch(row)
        )
        if needs_publish:
            await presence.publish_user(
                row, SETTINGS.public_url, record=False,
                invite_url=await _refresh_invite_link(),
                session_start=await _session_start(row),
            )
        return

    if pstatus == "offline" and has_session:
        seen_at = row.get("presence_seen_at")
        if seen_at is None:
            return
        offline_for = time.time() - seen_at.timestamp()
        if offline_for > OFFLINE_GRACE_SECONDS:
            await presence.end_activity(row["discord_id"])


async def _loop() -> None:
    last_invite = 0.0
    try:
        await _restore_400_users()
    except Exception:  # noqa: BLE001
        logger.exception("restore_400_users failed")
    while not _stop.is_set():
        try:
            await _tick()
        except Exception:  # noqa: BLE001
            logger.exception("worker tick failed")
        if time.time() - last_invite > INVITE_POLL_SECONDS:
            last_invite = time.time()
            try:
                await _poll_invite_uses()
            except Exception:  # noqa: BLE001
                logger.exception("invite poll failed")
        try:
            await asyncio.wait_for(_stop.wait(), timeout=TICK_SECONDS)
        except asyncio.TimeoutError:
            pass


async def _restore_400_users() -> None:
    """Снять 24ч-блокировку у пользователей, отклонённых Discord 400.

    400 были вызваны багом payload на нашей стороне — после исправления
    payload публикация должна восстановиться автоматически, без повторной
    авторизации. Только enabled=true (согласие сохранено) и с выбранным
    шаблоном. При повторном 400 пользователь снова паркуется на сутки.
    """
    res = await db.execute(
        """UPDATE presence.users
           SET status = 'pending', fail_count = 0, next_retry_at = NULL,
               updated_at = now()
           WHERE enabled = true
             AND status = 'error'
             AND template_id IS NOT NULL
             AND last_error LIKE 'http\\_400%'""",
    )
    if res == "UPDATE 0":
        return
    logger.info("presence worker: restored %s user(s) parked by http_400", res)


def start() -> None:
    global _task
    if _task is None or _task.done():
        _stop.clear()
        _task = asyncio.create_task(_loop())
        logger.info("presence worker started")


async def stop() -> None:
    _stop.set()
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
