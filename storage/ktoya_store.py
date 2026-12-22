"""Whoami-lite (/ктоя) — PostgreSQL: атомарный кулдаун 3 часа.

Таблица ``ktoya_cooldowns`` (guild_id, user_id, last_use) —
отдельная от whoami_* (та система не используется минимальным
runtime). Claim — одна UPSERT-транзакция с row-lock: параллельные
вызовы не обходят кулдаун. ``refund_claim`` возвращает кулдаун
только при подтверждённом отказе публикации (timestamp-guard).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

from storage.db import get_pool

logger = logging.getLogger(__name__)

COOLDOWN = timedelta(hours=3)

_DDL = """
CREATE TABLE IF NOT EXISTS ktoya_cooldowns (
    guild_id BIGINT NOT NULL,
    user_id  BIGINT NOT NULL,
    last_use TIMESTAMP NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
"""

_ready = False
_lock = asyncio.Lock()


async def _ensure() -> None:
    global _ready
    if _ready:
        return
    async with _lock:
        if _ready:
            return
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.execute(_DDL)
        _ready = True


async def claim(guild_id: int, user_id: int) -> dict[str, Any]:
    """Атомарно занять кулдаун.

    ``{"claimed_at": datetime}`` — кулдаун наш, ответ можно
    публиковать (при подтверждённом отказе — ``refund_claim``).
    ``{"cooldown_until": datetime}`` — кулдаун активен.
    """
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        now = datetime.now()
        cutoff = now - COOLDOWN
        claimed = await conn.fetchrow(
            """
                INSERT INTO ktoya_cooldowns
                    (guild_id, user_id, last_use)
                VALUES ($1, $2, $3)
                ON CONFLICT (guild_id, user_id) DO UPDATE
                    SET last_use = EXCLUDED.last_use
                WHERE ktoya_cooldowns.last_use < $4
                RETURNING last_use
                """,
            guild_id, user_id, now, cutoff,
        )
        if claimed is None:
            row = await conn.fetchrow(
                "SELECT last_use FROM ktoya_cooldowns"
                " WHERE guild_id = $1 AND user_id = $2",
                guild_id, user_id,
            )
            last_use = row["last_use"] if row else now
            return {"cooldown_until": last_use + COOLDOWN}
    return {"claimed_at": claimed["last_use"]}


async def refund_claim(guild_id: int, user_id: int,
                       claimed_at: datetime) -> bool:
    """Вернуть кулдаун после ПОДТВЕРЖДЁННОГО отказа публикации.

    Удаляет строку только если last_use — ровно наш claim.
    Неоднозначный исход (timeout/5xx) — refund НЕ вызывать.
    """
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        res = await conn.execute(
            "DELETE FROM ktoya_cooldowns"
            " WHERE guild_id = $1 AND user_id = $2 AND last_use = $3",
            guild_id, user_id, claimed_at,
        )
    return res.endswith("1")
