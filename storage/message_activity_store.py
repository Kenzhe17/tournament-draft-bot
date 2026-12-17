"""Дневные счётчики сообщений для рейтинговой карточки D8 (PostgreSQL).

Таблица panel_message_daily(guild_id, user_id, day, count) —
недельный рейтинг «сообщения» читает реальную агрегацию, без
подмены другими метриками. day — календарная дата Asia/Almaty,
как у banner_voice_daily.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date

from storage.db import get_pool

logger = logging.getLogger(__name__)

_DDL_LOCK_KEY = 0x50414E454C4D53  # "PANELMS"

_DDL = """
CREATE TABLE IF NOT EXISTS panel_message_daily (
    guild_id BIGINT NOT NULL,
    user_id  BIGINT NOT NULL,
    day      DATE   NOT NULL,
    count    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, day)
);
"""


class MessageActivityStore:
    _ready = False
    _lock = asyncio.Lock()

    async def _ensure(self) -> None:
        if self._ready:
            return
        async with self._lock:
            if self._ready:
                return
            pool = await get_pool()
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute(
                    "SELECT pg_advisory_xact_lock($1)", _DDL_LOCK_KEY
                )
                await conn.execute(_DDL)
            self._ready = True

    async def add_batch(
        self, guild_id: int, day: date, rows: list[tuple[int, int]]
    ) -> None:
        """rows = [(user_id, count), ...] — только положительные."""
        rows = [(uid, c) for uid, c in rows if c > 0]
        if not rows:
            return
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO panel_message_daily
                    (guild_id, user_id, day, count)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (guild_id, user_id, day)
                DO UPDATE SET count =
                    panel_message_daily.count + EXCLUDED.count
                """,
                [(guild_id, uid, day, c) for uid, c in rows],
            )

    async def weekly_leaderboard(
        self, guild_id: int, week_start: date, limit: int = 10,
        offset: int = 0,
    ) -> tuple[list[tuple[int, int]], int]:
        """(user_id, messages) топ за неделю + всего участников.

        Возвращает (rows, total) — total для пагинации.
        """
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT user_id, SUM(count)::int AS total
                FROM panel_message_daily
                WHERE guild_id = $1 AND day >= $2 AND count > 0
                GROUP BY user_id
                ORDER BY total DESC, user_id ASC
                LIMIT $3 OFFSET $4
                """,
                guild_id, week_start, limit, offset,
            )
            total = await conn.fetchval(
                """
                SELECT COUNT(*) FROM (
                    SELECT user_id FROM panel_message_daily
                    WHERE guild_id = $1 AND day >= $2 AND count > 0
                    GROUP BY user_id
                ) t
                """,
                guild_id, week_start,
            )
        return (
            [(int(r["user_id"]), int(r["total"])) for r in rows],
            int(total or 0),
        )

    async def weekly_rank(
        self, guild_id: int, week_start: date, user_id: int
    ) -> tuple[int, int] | None:
        """(rank, score) пользователя за неделю или None, если его
        нет в рейтинге. Порядок тот же, что у weekly_leaderboard:
        total DESC, user_id ASC."""
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                WITH totals AS (
                    SELECT user_id, SUM(count)::int AS total
                    FROM panel_message_daily
                    WHERE guild_id = $1 AND day >= $2 AND count > 0
                    GROUP BY user_id
                )
                SELECT u.total,
                    (SELECT COUNT(*) FROM totals t
                     WHERE t.total > u.total
                        OR (t.total = u.total AND t.user_id < u.user_id)
                    ) + 1 AS rank
                FROM totals u WHERE u.user_id = $3
                """,
                guild_id, week_start, user_id,
            )
        if row is None:
            return None
        return int(row["rank"]), int(row["total"])


message_activity_store = MessageActivityStore()
