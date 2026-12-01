"""Whoami 2.0 — PostgreSQL: атомарный кулдаун + anti-repeat история.

Таблицы:
- ``whoami_cooldowns`` (guild_id, user_id, last_use) — существующая,
  НЕ мигрируется: действующие кулдауны 3ч сохраняются.
- ``whoami_history`` (guild_id, user_id, entry_id, picked_at) —
  последние ``HISTORY_LIMIT`` ID ответов на пользователя.
  Хранится только окно — старые строки удаляются при каждой записи.

Атомарность: claim кулдауна и запись истории — одна транзакция.
UPSERT ... ON CONFLICT DO UPDATE ... WHERE last_use < cutoff
блокируется row-lock'ом на параллельных вызовах: второй ждущий
транзакция после commit первой перепроверяет WHERE и не проходит —
обхода кулдауна гонкой нет.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from storage.db import get_pool

logger = logging.getLogger(__name__)

COOLDOWN = timedelta(hours=3)
HISTORY_LIMIT = 50

HISTORY_DDL = """
CREATE TABLE IF NOT EXISTS whoami_history (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    entry_id TEXT NOT NULL,
    picked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (guild_id, user_id, entry_id, picked_at)
);
CREATE INDEX IF NOT EXISTS idx_whoami_history_user
    ON whoami_history(guild_id, user_id, picked_at DESC);
"""


async def ensure_schema() -> None:
    """Идемпотентная миграция whoami_history (без трогания
    whoami_cooldowns — существующие кулдауны сохраняются)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(HISTORY_DDL)


async def recent_history(guild_id: int, user_id: int,
                         limit: int = HISTORY_LIMIT
                         ) -> list[tuple[str, Any]]:
    """Последние N (entry_id, picked_at) пользователя — для
    anti-repeat. Читается до выбора, вне claim-транзакции."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT entry_id, picked_at FROM whoami_history
            WHERE guild_id = $1 AND user_id = $2
            ORDER BY picked_at DESC
            LIMIT $3
            """,
            guild_id, user_id, limit,
        )
    return [(r["entry_id"], r["picked_at"]) for r in rows]


async def claim_and_record(guild_id: int, user_id: int,
                           entry_id: str) -> dict[str, Any]:
    """Атомарно занять кулдаун и записать историю.

    Возвращает:
    - ``{"claimed_at": datetime}`` — кулдаун наш, ответ можно
      публиковать. При подтверждённом отказе Discord в публикации
      вызывайте ``refund_claim`` с этим timestamp.
    - ``{"cooldown_until": datetime}`` — кулдаун активен, чужой
      или наш предыдущий; публиковать нельзя.

    При ошибке БД транзакция откатывается целиком: кулдаун не
    «сгорает» без выдачи.
    """
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        now = datetime.now()
        cutoff = now - COOLDOWN
        claimed = await conn.fetchrow(
            """
                INSERT INTO whoami_cooldowns (guild_id, user_id, last_use)
                VALUES ($1, $2, $3)
                ON CONFLICT (guild_id, user_id) DO UPDATE
                    SET last_use = EXCLUDED.last_use
                WHERE whoami_cooldowns.last_use IS NULL
                   OR whoami_cooldowns.last_use < $4
                RETURNING last_use
                """,
            guild_id, user_id, now, cutoff,
        )
        if claimed is None:
            row = await conn.fetchrow(
                "SELECT last_use FROM whoami_cooldowns"
                " WHERE guild_id = $1 AND user_id = $2",
                guild_id, user_id,
            )
            last_use = row["last_use"] if row else now
            return {"cooldown_until": last_use + COOLDOWN}

        await conn.execute(
            """
                INSERT INTO whoami_history
                    (guild_id, user_id, entry_id, picked_at)
                VALUES ($1, $2, $3, $4)
                """,
            guild_id, user_id, entry_id, now,
        )
        # Окно истории — ровно HISTORY_LIMIT записей:
        # удаляем всё старше 50-й по picked_at DESC.
        await conn.execute(
            """
                DELETE FROM whoami_history
                WHERE guild_id = $1 AND user_id = $2
                  AND (picked_at, entry_id) <= (
                    SELECT picked_at, entry_id FROM whoami_history
                    WHERE guild_id = $1 AND user_id = $2
                    ORDER BY picked_at DESC, entry_id DESC
                    OFFSET $3 LIMIT 1
                  )
                """,
            guild_id, user_id, HISTORY_LIMIT,
        )
    # Возвращаем значение ИЗ БД (RETURNING last_use), а не `now` —
    # refund_claim сравнивает по точному timestamp.
    return {"claimed_at": claimed["last_use"]}


async def refund_claim(guild_id: int, user_id: int,
                       claimed_at: datetime) -> bool:
    """Вернуть кулдаун после ПОДТВЕРЖДЁННОГО отказа публикации.

    Удаляет строку кулдауна только если last_use — ровно наш claim
    (timestamp-guard делает refund безопасным при любом раскладе).
    Запись whoami_history НЕ трогаем — anti-repeat продолжает
    работать и для повторной попытки.

    Неоднозначный сетевой исход (timeout/5xx) — refund НЕ вызывать:
    без подтверждения публикации возможен дубль, кулдаун остаётся.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute(
            "DELETE FROM whoami_cooldowns"
            " WHERE guild_id = $1 AND user_id = $2 AND last_use = $3",
            guild_id, user_id, claimed_at,
        )
    # asyncpg возвращает 'DELETE N'
    return res.endswith("1")
