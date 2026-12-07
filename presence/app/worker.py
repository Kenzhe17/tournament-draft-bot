"""Фоновый worker: heartbeat сессий, рефреш токенов, invite-статистика.

Discord-session timer: worker действует только по реальному
online-статусу из presence.user_presence (пишет бот-трекер).
Offline >60с завершает активность; возврат онлайн репаблишит
выбранное оформление с таймером от online_since.
"""

from __future__ import annotations

import asyncio
import logging
import time

from . import catalog, db, discord_api, presence
from .config import SETTINGS

logger = logging.getLogger(__name__)

TICK_SECONDS = 60
INVITE_POLL_SECONDS = 300
BATCH_LIMIT = 200          # пользователей за один fetch
TICK_BUDGET_SECONDS = 50.0  # мягкий deadline на обработку actionable-очереди
HANDLE_CONCURRENCY = 4     # advisory-lock conns + query conns ≤ pool size

# Discord-session timer: реальный статус из gateway (бот пишет в
# presence.user_presence). 'invisible' бот маппит в 'offline' —
# обхода невидимости нет. heartbeat/токены/рестарты таймер не трогают.
ONLINE_STATUSES = ("online", "idle", "dnd")
OFFLINE_GRACE_SECONDS = 60
SESSION_REFRESH_SECONDS = 14 * 60
TOKEN_REFRESH_MARGIN_SECONDS = 10 * 60
# Если presence-трекер нездоров/молчит дольше — данные недостоверны:
# не публикуем и не завершаем сессии (fail-safe, без флаппинга).
TRACKER_STALE_SECONDS = 600

_task: asyncio.Task | None = None
_stop = asyncio.Event()

# Actionable rows only (P0.2): offline/unknown пользователи без сессий
# и online-пользователи со свежей сессией НЕ попадают в выборку —
# starvation исключён по построению. Publish-backoff (next_retry_at)
# применяется ТОЛЬКО к publish-ветке: teardown им не блокируется.
_ACTIONABLE_SQL = """
SELECT u.*, p.status AS presence_status,
       p.online_since, p.offline_since,
       p.updated_at AS presence_seen_at
FROM presence.users u
LEFT JOIN presence.user_presence p
  ON p.discord_id = u.discord_id
WHERE u.enabled = true
  AND u.status <> 'disabled'
  AND (
    (p.status IN ('online','idle','dnd') AND (
        u.session_token IS NULL
        OR u.session_at IS NULL
        OR u.session_at < now() - interval '14 minutes'
        OR u.token_expires_at < now() + interval '10 minutes'
        OR (u.template_id IS NOT NULL
            AND u.last_installed_template_id IS DISTINCT FROM u.template_id)
        OR (p.online_since IS NOT NULL AND (
            u.activity_started_at IS NULL
            OR abs(extract(epoch from
                   (u.activity_started_at - p.online_since))) > 1))))
    OR (p.status = 'offline' AND u.session_token IS NOT NULL
        AND COALESCE(p.offline_since, p.updated_at)
            < now() - interval '60 seconds')
  )
  AND (
    (p.status = 'offline' AND u.session_token IS NOT NULL
        AND COALESCE(p.offline_since, p.updated_at)
            < now() - interval '60 seconds')
    OR (p.status IN ('online','idle','dnd')
        AND (u.next_retry_at IS NULL OR u.next_retry_at < now()))
  )
"""

_ACTIONABLE_ORDER = (
    "ORDER BY u.session_at ASC NULLS FIRST, u.discord_id LIMIT $1"
)

_FRESH_ROW_SQL = """
SELECT u.*, p.status AS presence_status,
       p.online_since, p.offline_since,
       p.updated_at AS presence_seen_at
FROM presence.users u
LEFT JOIN presence.user_presence p
  ON p.discord_id = u.discord_id
WHERE u.discord_id = $1
  AND u.enabled = true
  AND u.status <> 'disabled'
"""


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


async def _tracker_health() -> dict:
    """kv-маркер трекера: {at, ok, state, ...}. ok отсутствует у старой
    версии cog — трактуем как healthy для плавного rolling deploy."""
    try:
        data = await db.kv_get("presence_tracker_alive")
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _tracker_alive(health: dict) -> bool:
    ts = float(health.get("at", 0) or 0)
    if not ts or (time.time() - ts) >= TRACKER_STALE_SECONDS:
        return False
    return bool(health.get("ok", True))


async def _pending_counts() -> tuple[int, int]:
    """Грубые счётчики очереди для метрик (publish / teardown)."""
    try:
        row = await db.fetch_one(
            """SELECT
                 count(*) FILTER (WHERE p.status IN ('online','idle','dnd')
                     AND u.session_token IS NULL) AS pend_pub,
                 count(*) FILTER (WHERE p.status = 'offline'
                     AND u.session_token IS NOT NULL
                     AND COALESCE(p.offline_since, p.updated_at)
                         < now() - interval '60 seconds') AS pend_teardown
               FROM presence.users u
               LEFT JOIN presence.user_presence p
                 ON p.discord_id = u.discord_id
               WHERE u.enabled = true AND u.status <> 'disabled'"""
        )
        return int(row["pend_pub"] or 0), int(row["pend_teardown"] or 0)
    except Exception:  # noqa: BLE001
        return -1, -1


async def _tick() -> dict:
    await db.kv_set("worker_last_tick", {"at": time.time()})
    stats = {
        "published": 0, "publish_failed": 0, "torn_down": 0,
        "teardown_skipped": 0, "skipped": 0, "errors": 0,
        "rl_429_before": discord_api.RATE_LIMITS["429"],
    }
    if SETTINGS.kill_switch or await db.kv_get("kill_switch", False):
        return stats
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

    health = await _tracker_health()
    tracker_alive = _tracker_alive(health)
    stats["tracker_alive"] = tracker_alive
    stats["tracker_state"] = health.get("state")
    invite_url = await _refresh_invite_link() if tracker_alive else None

    if tracker_alive:
        deadline = time.time() + TICK_BUDGET_SECONDS
        seen: list[str] = []
        sem = asyncio.Semaphore(HANDLE_CONCURRENCY)

        async def _one(discord_id: str) -> None:
            async with sem:
                try:
                    action = await _handle_user(
                        discord_id, tracker_alive, invite_url)
                except Exception:  # noqa: BLE001
                    logger.exception("presence tick failed for %s", discord_id)
                    stats["errors"] += 1
                    return
                stats[action] = stats.get(action, 0) + 1

        # Батчи по BATCH_LIMIT до исчерпания actionable-очереди или
        # deadline: обработанные пользователи покидают выборку
        # (session_at/session_token обновлены), starvation невозможен —
        # ORDER BY детерминирован, seen исключает no-op повторы.
        while time.time() < deadline:
            rows = await db.fetch_all(
                _ACTIONABLE_SQL
                + " AND u.discord_id <> ALL($2::text[]) "
                + _ACTIONABLE_ORDER,
                BATCH_LIMIT, seen,
            )
            if not rows:
                break
            seen.extend(r["discord_id"] for r in rows)
            # asyncio.wait с остатком deadline: медленные ответы
            # Discord (таймауты, массовые 429) не удерживают тик
            # дольше бюджета — незавершённые задачи продолжают
            # работать (advisory lock освобождается в finally),
            # следующий тик их не дублирует (seen/очередь).
            tasks = [asyncio.create_task(_one(r["discord_id"]))
                     for r in rows]
            done, pending = await asyncio.wait(
                tasks, timeout=max(0.1, deadline - time.time())
            )
            if pending:
                logger.info(
                    "presence tick: %s handlers still running past "
                    "deadline (slow Discord?)", len(pending))
                break

    stats["rl_429"] = discord_api.RATE_LIMITS["429"] - stats["rl_429_before"]
    pend_pub, pend_td = await _pending_counts()
    stats["pending_publish"] = pend_pub
    stats["pending_teardown"] = pend_td
    await _record_metrics(stats)
    return stats


async def _record_metrics(stats: dict) -> None:
    """Накопительные + последний тик → presence.kv 'presence_metrics'."""
    try:
        prev = await db.kv_get("presence_metrics") or {}
        total = dict(prev.get("total") or {})
        for k in ("published", "publish_failed", "torn_down", "errors", "rl_429"):
            total[k] = int(total.get(k, 0)) + int(stats.get(k, 0))
        await db.kv_set("presence_metrics", {
            "total": total,
            "last": {
                "at": time.time(),
                **{k: v for k, v in stats.items()
                   if k not in ("rl_429_before",)},
            },
        })
    except Exception:  # noqa: BLE001
        logger.debug("presence metrics write failed")


def _session_start(row: dict) -> float | None:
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


async def _publish(row: dict, invite_url: str | None) -> str:
    result = await presence.publish_user(
        row, SETTINGS.public_url, record=False,
        invite_url=invite_url,
        session_start=_session_start(row),
    )
    return "published" if result.get("ok") else "publish_failed"


async def _decide(row: dict, invite_url: str | None) -> str:
    """Решение по свежей строке (внутри advisory lock)."""
    pstatus = row.get("presence_status")
    session_enc = row.get("session_token") or ""
    has_session = bool(session_enc)
    now = time.time()

    if pstatus in ONLINE_STATUSES:
        retry_at = row.get("next_retry_at")
        if retry_at is not None and retry_at.timestamp() > now:
            return "skipped"  # publish-backoff действует и здесь
        session_at = row.get("session_at")
        token_exp = row.get("token_expires_at")
        exp_ts = token_exp.timestamp() if token_exp else 0
        needs_publish = (
            not has_session
            or session_at is None
            or (now - session_at.timestamp()) > SESSION_REFRESH_SECONDS
            or exp_ts - now < TOKEN_REFRESH_MARGIN_SECONDS
            or _timer_mismatch(row)
            # deferred-установка (/publish в оффлайне): шаблон выбран,
            # но Discord-активность ещё не подтверждена — публикуем
            # при достоверном online.
            or (
                row.get("template_id")
                and row.get("last_installed_template_id")
                != row.get("template_id")
            )
        )
        if needs_publish:
            return await _publish(row, invite_url)
        return "skipped"

    if pstatus == "offline" and has_session:
        # Grace считается от offline_since (начало стрика), а не от
        # updated_at — повторные offline-события его не продлевают.
        # Fallback на presence_seen_at для строк до миграции.
        offline_since = row.get("offline_since") or row.get("presence_seen_at")
        if offline_since is None:
            return "skipped"
        if now - offline_since.timestamp() > OFFLINE_GRACE_SECONDS:
            # expected_session_at: guard против гонки с publish —
            # устаревший snapshot не удалит новую сессию.
            res = await presence.end_activity(
                row["discord_id"],
                expected_session_at=row.get("session_at"),
            )
            return "torn_down" if res else "teardown_skipped"
    return "skipped"


async def _handle_user(
    discord_id: str, tracker_alive: bool, invite_url: str | None,
) -> str:
    """Один пользователь за тик под advisory lock.

    Свежая строка читается ВНУТРИ блокировки (ключ совпадает с
    /publish endpoint): устаревший snapshot не опубликует отключённую
    активность, не перезапишет новый шаблон и не удалит новую сессию.
    """
    if not tracker_alive:
        return "skipped"
    # Тот же advisory lock, что у /publish//toggle/disable/revoke —
    # свежая строка внутри блокировки, устаревший snapshot не может
    # опубликовать отключённое или удалить новую сессию.
    async with presence.user_lock(discord_id) as lock_conn:
        row = await lock_conn.fetchrow(_FRESH_ROW_SQL, discord_id)
        if row is None:
            return "skipped"
        return await _decide(dict(row), invite_url)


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
