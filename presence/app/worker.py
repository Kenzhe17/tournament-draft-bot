"""Фоновый worker: heartbeat сессий, рефреш токенов, invite-статистика."""

from __future__ import annotations

import asyncio
import logging
import time

from . import (catalog, db, discord_api, editor_autoswitch,
               editor_images, editor_publisher, presence)
from .config import SETTINGS

logger = logging.getLogger(__name__)

TICK_SECONDS = 60
INVITE_POLL_SECONDS = 300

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
    # Зачистка клонов изображений после неудачного copy пресета
    # (6.5): durable-очередь, идемпотентно, bounded backoff.
    # Независима от kill-switch — это гигиена хранилища, не publish.
    try:
        await editor_images.sweep_image_cleanup()
    except Exception:  # noqa: BLE001
        logger.exception("editor image cleanup sweep failed")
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
    rows = await db.fetch_all(
        """SELECT * FROM presence.users
           WHERE enabled = true
             AND status <> 'disabled'
             AND (next_retry_at IS NULL OR next_retry_at < now())
             AND (status <> 'error' OR next_retry_at < now())
             AND (session_at IS NULL
                  OR session_at < now() - interval '14 minutes'
                  OR token_expires_at < now() + interval '10 minutes'
                  OR next_retry_at < now())
             AND paused_at IS NULL
           ORDER BY session_at NULLS FIRST
           LIMIT 200"""
    )

    # Циклические progress-таймеры: сессия свежая, но окно трека
    # заканчивается — републикуем, чтобы Discord-bar перешёл на
    # следующий цикл (0:00→…→3:30→0:00). Порог d-(TICK+30) гарантирует
    # минимум одну публикацию за цикл; ранняя републикация безвредна —
    # build_activity пересчитывает окно от стабильного якоря.
    progress_rows = await db.fetch_all(
        """SELECT * FROM presence.users
           WHERE enabled = true
             AND status <> 'disabled'
             AND paused_at IS NULL
             AND session_at IS NOT NULL
             AND (next_retry_at IS NULL OR next_retry_at < now())
             AND (status <> 'error' OR next_retry_at < now())"""
    )
    # Custom Presence (editor): активные строки подавляют template
    # lifecycle для того же discord_id — шаблон сохраняется в
    # users.template_id, но не публикуется, пока custom "владеет"
    # присутствием. 'failed' custom шаблон НЕ подавляет: публикация
    # шаблона и retry custom идут независимо, последний успех побеждает.
    try:
        custom_active = {
            r["discord_id"]
            for r in await db.fetch_all(
                """SELECT discord_id FROM presence.editor_presence
                   WHERE state = ANY($1::text[])""",
                list(editor_publisher.CUSTOM_SUPPRESS_STATES),
            )
        }
    except Exception:  # noqa: BLE001
        logger.exception("editor_presence suppress query failed")
        custom_active = set()
    if custom_active:
        rows = [r for r in rows if r["discord_id"] not in custom_active]

    # Custom heartbeat: due-строки editor_presence. heartbeat_presence
    # сам берёт advisory lock, перепроверяет due, делает access re-check
    # и репаблишит через editor_publisher.
    try:
        custom_rows = await db.fetch_all(
            """SELECT discord_id FROM presence.editor_presence
               WHERE (state = 'active'
                      AND (session_at IS NULL
                           OR session_at < now() - interval '14 minutes'
                           OR (next_retry_at IS NOT NULL
                               AND next_retry_at < now())))
                  OR (state = 'failed'
                      AND (next_retry_at IS NULL OR next_retry_at < now()))
                  OR state = 'paused_offline'
                  OR (state = 'publishing'
                      AND updated_at < now() - interval '10 minutes')
               ORDER BY session_at NULLS FIRST
               LIMIT 200"""
        )
    except Exception:  # noqa: BLE001
        logger.exception("editor_presence due query failed")
        custom_rows = []

    seen = {r["discord_id"] for r in rows}
    now_ts = time.time()
    for r in progress_rows:
        if (
            r["discord_id"] in seen
            or r["discord_id"] in custom_active
            or r["session_at"] is None
        ):
            continue
        tpl = catalog.get(r.get("template_id"))
        if tpl.timer != "progress" or not tpl.timer_duration_secs:
            continue
        dur = float(tpl.timer_duration_secs)
        if dur <= TICK_SECONDS + 30:
            continue
        session_ts = (
            r["session_at"].timestamp()
            if hasattr(r["session_at"], "timestamp")
            else float(r["session_at"]))
        if now_ts - session_ts >= dur - (TICK_SECONDS + 30):
            rows.append(r)

    sem = asyncio.Semaphore(8)

    async def _one(row) -> None:
        async with sem:
            try:
                # Template publish под общим advisory lock —
                # сериализуется с custom apply/stop/heartbeat и
                # internal publish. Под замком перепроверяем suppress
                # и свежесть строки: custom мог быть применён или
                # пользователь ушёл на паузу после выборки.
                discord_id = row["discord_id"]
                lock_key = f"presence-publish:{discord_id}"
                pool = db.pool()
                async with pool.acquire() as conn:
                    await conn.execute(
                        "SELECT pg_advisory_lock(hashtext($1)::bigint)",
                        lock_key,
                    )
                    try:
                        custom_state = await conn.fetchval(
                            "SELECT state FROM presence.editor_presence "
                            "WHERE discord_id = $1",
                            discord_id,
                        )
                        if custom_state in editor_publisher.CUSTOM_SUPPRESS_STATES:
                            return
                        fresh = await conn.fetchrow(
                            "SELECT * FROM presence.users WHERE discord_id = $1",
                            discord_id,
                        )
                        if (
                            fresh is None
                            or not fresh["enabled"]
                            or fresh["status"] == "disabled"
                            or fresh["paused_at"] is not None
                        ):
                            return
                        await presence.publish_user(
                            dict(fresh), SETTINGS.public_url, record=False,
                            invite_url=await _refresh_invite_link(),
                        )
                    finally:
                        await conn.execute(
                            "SELECT pg_advisory_unlock(hashtext($1)::bigint)",
                            lock_key,
                        )
            except Exception:  # noqa: BLE001
                logger.exception("publish failed for %s", row["discord_id"])

    # Auto-switch Presets: до heartbeat — если пресет сменился,
    # heartbeat в этом же тике увидит свежую session_at и не будет
    # репаблишить устаревший конфиг второй раз.
    try:
        auto_ids = await editor_autoswitch.due_discord_ids()
    except Exception:  # noqa: BLE001
        logger.exception("autoswitch due query failed")
        auto_ids = []

    try:
        custom_invite = (
            await _refresh_invite_link() if (custom_rows or auto_ids) else None
        )
    except Exception:  # noqa: BLE001
        logger.exception("invite refresh for custom presence failed")
        custom_invite = None

    async def _auto_one(discord_id: str) -> None:
        async with sem:
            try:
                await editor_autoswitch.maybe_switch(discord_id, custom_invite)
            except Exception:  # noqa: BLE001
                logger.exception("autoswitch failed for %s", discord_id)

    if auto_ids:
        await asyncio.gather(*(_auto_one(d) for d in auto_ids))

    async def _custom_one(row) -> None:
        async with sem:
            try:
                await editor_publisher.heartbeat_presence(
                    row["discord_id"], custom_invite
                )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "custom presence heartbeat failed for %s", row["discord_id"]
                )

    await asyncio.gather(
        *(_one(r) for r in rows),
        *(_custom_one(r) for r in custom_rows),
    )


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
