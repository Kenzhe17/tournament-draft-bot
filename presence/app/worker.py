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
MAX_INFLIGHT = HANDLE_CONCURRENCY * BATCH_LIMIT  # предохранитель очереди
SHUTDOWN_DRAIN_SECONDS = 10.0  # контролируемое завершение при stop()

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

# Глобальный lifecycle semaphore + реестр незавершённых обработчиков.
# Semaphore живёт на уровне worker (не тика): задачи, «пережившие»
# deadline, продолжают удерживать слот — следующий тик не может
# превысить HANDLE_CONCURRENCY и насытить DB pool. Создаётся лениво
# per-loop: pytest-функции и рестарты получают чистый semaphore.
_sem_holder: tuple[asyncio.AbstractEventLoop, int, asyncio.Semaphore] | None = None
# discord_id → Task: повторная постановка того же пользователя
# невозможна, пока предыдущая обработка не завершилась.
_inflight: dict[str, asyncio.Task] = {}
# Обработчики, не уложившиеся в deadline тика, и счётчик их
# фактических завершений — метрика post-deadline работы.
# Храним сами Task (не id()): id может быть переиспользован.
_past_deadline: set[asyncio.Task] = set()
_late_completed = 0


def _lifecycle_sem() -> asyncio.Semaphore:
    global _sem_holder
    loop = asyncio.get_running_loop()
    if (
        _sem_holder is None
        or _sem_holder[0] is not loop
        or _sem_holder[1] != HANDLE_CONCURRENCY
    ):
        _sem_holder = (
            loop, HANDLE_CONCURRENCY, asyncio.Semaphore(HANDLE_CONCURRENCY)
        )
    return _sem_holder[2]


async def _run_one(
    discord_id: str, tracker_alive: bool, invite_url: str | None,
    stats: dict,
) -> None:
    async with _lifecycle_sem():
        try:
            action = await _handle_user(
                discord_id, tracker_alive, invite_url)
        except Exception:  # noqa: BLE001
            logger.exception("presence tick failed for %s", discord_id)
            stats["errors"] += 1
            return
        stats[action] = stats.get(action, 0) + 1


def _schedule(
    discord_id: str, tracker_alive: bool, invite_url: str | None,
    stats: dict,
) -> bool:
    """Поставить обработку пользователя, если её ещё нет в полёте.

    Возвращает False, если задача уже зарегистрирована (in-flight)
    или реестр достиг предохранителя — строка остаётся actionable
    и будет подобрана следующим тиком.
    """
    existing = _inflight.get(discord_id)
    if existing is not None:
        if not existing.done():
            return False
        _inflight.pop(discord_id, None)
    if len(_inflight) >= MAX_INFLIGHT:
        return False
    task = asyncio.create_task(
        _run_one(discord_id, tracker_alive, invite_url, stats))
    _inflight[discord_id] = task

    def _done(t: asyncio.Task) -> None:
        global _late_completed
        _inflight.pop(discord_id, None)
        if t in _past_deadline:
            _past_deadline.discard(t)
            if not t.cancelled() and t.exception() is None:
                _late_completed += 1

    task.add_done_callback(_done)
    return True

# Actionable rows only (P0.2): offline/unknown пользователи без сессий
# и online-пользователи со свежей сессией НЕ попадают в выборку —
# starvation исключён по построению. Publish-backoff (next_retry_at)
# применяется ТОЛЬКО к publish-ветке: teardown им не блокируется.
#
# Feature flag PRESENCE_TIMER_*: scoped-пользователи (timer_mode
# all/allowlist) обрабатываются по presence-логике; остальные —
# по legacy heartbeat-семантике (рефреш каждые 14 мин независимо
# от Discord-статуса, без teardown). $3 = scoped ids, $4 = scoped_all.
_SCOPED_IDS = "($4::boolean OR u.discord_id = ANY($3::text[]))"

_ACTIONABLE_SQL = f"""
SELECT u.*, p.status AS presence_status,
       p.online_since, p.offline_since,
       p.updated_at AS presence_seen_at
FROM presence.users u
LEFT JOIN presence.user_presence p
  ON p.discord_id = u.discord_id
WHERE u.enabled = true
  AND u.status <> 'disabled'
  AND (
    ({_SCOPED_IDS} AND (
        (p.status IN ('online','idle','dnd') AND (
            u.session_token IS NULL
            OR u.session_at IS NULL
            OR u.session_at < now() - interval '14 minutes'
            OR u.token_expires_at < now() + interval '10 minutes'
            OR (u.template_id IS NOT NULL
                AND u.last_installed_template_id
                    IS DISTINCT FROM u.template_id)
            OR (p.online_since IS NOT NULL AND (
                u.activity_started_at IS NULL
                OR abs(extract(epoch from
                       (u.activity_started_at - p.online_since))) > 1))))
        OR (p.status = 'offline' AND u.session_token IS NOT NULL
            AND COALESCE(p.offline_since, p.updated_at)
                < now() - interval '60 seconds')
    ) AND (
        (p.status = 'offline' AND u.session_token IS NOT NULL
            AND COALESCE(p.offline_since, p.updated_at)
                < now() - interval '60 seconds')
        OR (p.status IN ('online','idle','dnd')
            AND (u.next_retry_at IS NULL OR u.next_retry_at < now()))
    ))
    OR
    (NOT {_SCOPED_IDS} AND (
        u.session_at IS NULL
        OR u.session_at < now() - interval '14 minutes'
        OR u.token_expires_at < now() + interval '10 minutes'
        OR u.next_retry_at < now()
    ) AND (u.next_retry_at IS NULL OR u.next_retry_at < now())
      AND (u.status <> 'error' OR u.next_retry_at < now()))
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
    global _late_completed
    await db.kv_set("worker_last_tick", {"at": time.time()})
    stats = {
        "published": 0, "publish_failed": 0, "torn_down": 0,
        "teardown_skipped": 0, "skipped": 0, "errors": 0,
        "inflight": len(_inflight),
        "inflight_skipped": 0,
        "late_completed": _late_completed,
        "rl_429_before": discord_api.RATE_LIMITS["429"],
    }
    _late_completed = 0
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
    invite_url = await _refresh_invite_link()

    if tracker_alive:
        deadline = time.time() + TICK_BUDGET_SECONDS
        seen: list[str] = []
        stats["inflight"] = len(_inflight)

        # Батчи по BATCH_LIMIT до исчерпания actionable-очереди или
        # deadline: обработанные пользователи покидают выборку
        # (session_at/session_token обновлены), starvation невозможен —
        # ORDER BY детерминирован, seen исключает no-op повторы.
        # _schedule не дублирует незавершённые задачи: in-flight
        # обработчики продолжают работать между тиками под общим
        # lifecycle semaphore — concurrency и DB pool ограничены
        # глобально, а не на тик.
        scoped_all = SETTINGS.timer_mode == "all"
        scoped_ids = (
            sorted(SETTINGS.timer_user_ids)
            if SETTINGS.timer_mode == "allowlist" else []
        )
        while time.time() < deadline:
            rows = await db.fetch_all(
                _ACTIONABLE_SQL
                + " AND u.discord_id <> ALL($2::text[]) "
                + _ACTIONABLE_ORDER,
                BATCH_LIMIT, seen, scoped_ids, scoped_all,
            )
            if not rows:
                break
            seen.extend(r["discord_id"] for r in rows)
            batch: list[asyncio.Task] = []
            for r in rows:
                if _schedule(
                    r["discord_id"], tracker_alive, invite_url, stats
                ):
                    batch.append(_inflight[r["discord_id"]])
                else:
                    stats["inflight_skipped"] += 1
            if not batch:
                # Вся выборка уже в полёте — новых задач нет,
                # следующий тик подберёт остаток очереди.
                break
            # asyncio.wait с остатком deadline: медленные ответы
            # Discord (таймауты, массовые 429) не удерживают тик
            # дольше бюджета — незавершённые задачи остаются в
            # _inflight и дорабатывают под semaphore.
            _, pending = await asyncio.wait(
                batch, timeout=max(0.1, deadline - time.time())
            )
            for t in pending:
                _past_deadline.add(t)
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
        for k in ("published", "publish_failed", "torn_down", "errors",
                  "rl_429", "late_completed", "inflight_skipped"):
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
    if online_since is None:
        return False
    if started is None:
        # Elapsed-таймер ещё не инициализирован (напр. scoped-
        # пользователь после миграции): нужна публикация с
        # session_start=online_since, иначе SQL будет выбирать
        # строку каждый тик, а _decide вечно возвращать skipped.
        return True
    # float→datetime roundtrip даёт суб-микросекундный дрейф —
    # сравниваем с секундным допуском, иначе репаблиш каждый тик.
    return abs((started - online_since).total_seconds()) > 1.0


async def _publish(row: dict, invite_url: str | None,
                   session_timer: bool = True) -> str:
    result = await presence.publish_user(
        row, SETTINGS.public_url, record=False,
        invite_url=invite_url,
        session_start=(
            _session_start(row) if session_timer else None
        ),
    )
    if result.get("ok"):
        # Deferred-установка materialized: install_ops 'deferred' →
        # 'confirmed'. Иначе повторная покупка того же шаблона
        # считалась бы новой платной установкой.
        try:
            await db.execute(
                """UPDATE presence.install_ops
                   SET status = 'confirmed',
                       confirmed_at = COALESCE(confirmed_at, now())
                   WHERE discord_id = $1 AND template_id = $2
                     AND status = 'deferred'""",
                row["discord_id"], row.get("template_id"),
            )
        except Exception:  # noqa: BLE001
            logger.debug("install_ops deferred-confirm failed")
    return "published" if result.get("ok") else "publish_failed"


async def _decide_legacy(row: dict, invite_url: str | None) -> str:
    """Прежняя семантика Presence (до Session Timer): heartbeat-
    рефреш enabled-пользователя каждые 14 мин / при протухании
    токена, независимо от Discord-статуса. Никакого teardown —
    активность живёт, пока включена."""
    retry_at = row.get("next_retry_at")
    now = time.time()
    if retry_at is not None and retry_at.timestamp() > now:
        return "skipped"
    session_at = row.get("session_at")
    token_exp = row.get("token_expires_at")
    exp_ts = token_exp.timestamp() if token_exp else 0
    needs_publish = (
        session_at is None
        or (now - session_at.timestamp()) > SESSION_REFRESH_SECONDS
        or exp_ts - now < TOKEN_REFRESH_MARGIN_SECONDS
        or row.get("next_retry_at") is not None
    )
    if needs_publish:
        # session_timer=False: прежняя семантика — start = момент
        # publish, без привязки к online_since.
        return await _publish(row, invite_url, session_timer=False)
    return "skipped"


async def _decide(row: dict, invite_url: str | None) -> str:
    """Решение по свежей строке (внутри advisory lock)."""
    if not SETTINGS.timer_active_for(row["discord_id"]):
        return await _decide_legacy(row, invite_url)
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
    # Tracker health гейтит ТОЛЬКО timer-scoped пользователей:
    # legacy-ветка работает по heartbeat независимо от gateway.
    if not tracker_alive and SETTINGS.timer_active_for(discord_id):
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
    # Контролируемое завершение in-flight обработчиков: они держат
    # advisory lock и коннекты пула — сначала ждём естественного
    # завершения (SHUTDOWN_DRAIN_SECONDS), остаток отменяем;
    # finally в presence.user_lock освобождает блокировку.
    pending = [t for t in list(_inflight.values()) if not t.done()]
    if pending:
        _, still = await asyncio.wait(
            pending, timeout=SHUTDOWN_DRAIN_SECONDS
        )
        for t in still:
            t.cancel()
        if still:
            await asyncio.wait(still, timeout=5.0)
    _inflight.clear()
    _past_deadline.clear()
