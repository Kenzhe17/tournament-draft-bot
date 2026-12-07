"""Guild-wide mutual exclusion: Quiz Time (V1/V2) × spontaneous events.

Источник истины — durable session-строки, НЕ in-memory флаги:

- quiz active  ⇔ ``quiz_sessions`` state NOT IN
  ('finished','cancelled','failed')
- event active ⇔ ``spontaneous_events`` state IN ('active','settling')

Гонка «оба стартуют одновременно» закрывается PostgreSQL advisory
xact-lock на guild внутри транзакции создания сессии: обе стороны
берут ОДИН И ТОТ ЖЕ lock, затем проверяют durable-состояние
«противника» и только потом INSERT'ят свою строку. Проверка и
вставка атомарны — одновременный старт невозможен.

Отказ/завершение/краш/экстренная остановка не требуют отдельного
release: терминальное состояние durable-строки само снимает
блокировку. Переживает рестарт бота по построению.
"""

from __future__ import annotations

# Фиксированная область lock'ов mutual exclusion (не пересекается
# с 727001 event_store DDL / 727002+ служебными).
_LOCK_SEED = 727777

# Активные состояния durable-источников.
_QUIZ_TERMINAL = "('finished','cancelled','failed')"
_EVENT_ACTIVE = "('active','settling')"


class GuildBusyError(Exception):
    """Guild уже занят другой активностью (quiz|event)."""

    def __init__(self, activity: str) -> None:
        self.activity = activity
        super().__init__(f"guild_busy:{activity}")


async def lock_guild_tx(conn, guild_id: int) -> None:
    """Xact advisory lock на guild — вызывать ПЕРВЫМ в транзакции
    создания сессии (quiz session / spontaneous event)."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock("
        "hashtextextended($1::text, $2))",
        str(int(guild_id)), _LOCK_SEED)


async def _table_exists(conn, name: str) -> bool:
    return bool(await conn.fetchval(
        "SELECT to_regclass($1) IS NOT NULL", f"public.{name}"))


async def active_quiz(conn, guild_id: int) -> bool:
    """Есть ли активная quiz-сессияguild (durable)."""
    if not await _table_exists(conn, "quiz_sessions"):
        return False
    return bool(await conn.fetchval(
        f"""
        SELECT EXISTS(
            SELECT 1 FROM quiz_sessions
            WHERE guild_id=$1
              AND state NOT IN {_QUIZ_TERMINAL})
        """, int(guild_id)))


async def active_event(conn, guild_id: int) -> bool:
    """Есть ли активное/завершающее спонтанное событие guild."""
    if not await _table_exists(conn, "spontaneous_events"):
        return False
    return bool(await conn.fetchval(
        f"""
        SELECT EXISTS(
            SELECT 1 FROM spontaneous_events
            WHERE guild_id=$1 AND state IN {_EVENT_ACTIVE})
        """, int(guild_id)))


async def conflicting_activity(conn, guild_id: int,
                               ignore: str | None = None
                               ) -> str | None:
    """'quiz'|'event'|None — чем занят guild (durable-проверка).

    ``ignore`` — активность, которую проверяющий сам создаёт
    (напр. 'quiz' при старте квиза: его собственный insert ещё
    не закоммичен, но строка-собратья в этой же tx не видна)."""
    if ignore != "quiz" and await active_quiz(conn, guild_id):
        return "quiz"
    if ignore != "event" and await active_event(conn, guild_id):
        return "event"
    return None


async def check_or_raise(conn, guild_id: int,
                         ignore: str | None = None) -> None:
    """GuildBusyError если guild занят другой активностью."""
    conflict = await conflicting_activity(conn, guild_id,
                                          ignore=ignore)
    if conflict is not None:
        raise GuildBusyError(conflict)


async def guild_busy_reason(guild_id: int) -> str | None:
    """Autocommit-проверка для ранних UX-отказов (без lock).

    Возвращает 'quiz'|'event'|None. Авторитетная проверка —
    check_or_raise внутри транзакции создания."""
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conflicting_activity(conn, guild_id)
