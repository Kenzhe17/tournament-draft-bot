"""Хранилище браков r!z3 (PostgreSQL).

marriages — реестр заключённых браков: упорядоченная пара
(user_a < user_b), дата заключения. Используется для уведомления
(дедупликация) и аудита. Не трогает player_stats.spouse_id —
бизнес-логика брака остаётся в player_stats_store.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from storage.db import get_pool

logger = logging.getLogger(__name__)

_DDL = """
CREATE TABLE IF NOT EXISTS marriages (
    guild_id  BIGINT NOT NULL,
    user_a    BIGINT NOT NULL,
    user_b    BIGINT NOT NULL,
    married_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, user_a, user_b)
);
"""

# Pending-предложения руки и сердца (Social 3.0): не более одного
# активного предложения на участника в пределах guild. Хранится по
# строке на КАЖДОГО участника пары — это даёт атомарную взаимную
# блокировку через PRIMARY KEY (guild_id, user_id): конкурентные
# предложения A→B и C→B не могут пройти одновременно.
_PROPOSAL_DDL = """
CREATE TABLE IF NOT EXISTS marriage_proposals (
    guild_id   BIGINT NOT NULL,
    user_id    BIGINT NOT NULL,
    peer_id    BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
"""


class MarriageStore:
    _ready = False

    async def _ensure(self) -> None:
        if self._ready:
            return
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.execute(_DDL)
            await conn.execute(_PROPOSAL_DDL)
        self._ready = True

    @staticmethod
    def _pair(a: int, b: int) -> tuple[int, int]:
        return (a, b) if a < b else (b, a)

    async def record_marriage(
        self, guild_id: int, user_a: int, user_b: int
    ) -> tuple[bool, datetime | None]:
        """Записать/обновить брак. Возвращает (is_new, married_at).

        Вызывается только после успешного try_marry (оба супруга были
        свободны), поэтому каждый вызов — новое заключение: при повторном
        браке той же пары married_at обновляется на текущую дату.
        """
        await self._ensure()
        a, b = self._pair(user_a, user_b)
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO marriages (guild_id, user_a, user_b)
                VALUES ($1,$2,$3)
                ON CONFLICT (guild_id, user_a, user_b)
                DO UPDATE SET married_at = now()
                RETURNING married_at
                """,
                guild_id, a, b,
            )
            return True, row["married_at"] if row else None

    async def list_active(self, guild_id: int) -> list[dict]:
        """Действующие браки: пары, у которых spouse_id всё ещё указывает
        друг на друга (разведённые пары отфильтровываются).
        Сортировка: самые долгие браки первыми (married_at ASC).
        """
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT m.user_a, m.user_b, m.married_at
                FROM marriages m
                JOIN player_stats sa
                  ON sa.guild_id = m.guild_id AND sa.user_id = m.user_a
                 AND sa.spouse_id = m.user_b
                JOIN player_stats sb
                  ON sb.guild_id = m.guild_id AND sb.user_id = m.user_b
                 AND sb.spouse_id = m.user_a
                WHERE m.guild_id = $1
                ORDER BY m.married_at ASC
                """,
                guild_id,
            )
        return [dict(r) for r in rows]

    async def get_marriage(
        self, guild_id: int, user_a: int, user_b: int
    ) -> datetime | None:
        await self._ensure()
        a, b = self._pair(user_a, user_b)
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT married_at FROM marriages "
                "WHERE guild_id=$1 AND user_a=$2 AND user_b=$3",
                guild_id, a, b,
            )
        return row["married_at"] if row else None

    # ------------------------------------------------------------------
    # Pending-предложения (Social 3.0)
    # ------------------------------------------------------------------

    async def try_claim_proposal(
        self, guild_id: int, proposer_id: int, target_id: int,
        ttl_seconds: int = 300,
    ) -> bool:
        """Атомарно зарезервировать pending-предание пары.

        True — у обоих участников не было активного предложения
        (включая встречное) и слот занят. False — хотя бы у одного
        уже есть pending (или гонка проиграна).
        Истёкшие предложения обоих участников удаляются в той же
        транзакции — рестарт/таймаут не блокируют новые попытки.
        """
        await self._ensure()
        pool = await get_pool()
        try:
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        """
                        DELETE FROM marriage_proposals
                        WHERE guild_id=$1 AND expires_at <= now()
                          AND user_id IN ($2, $3)
                        """,
                        guild_id, proposer_id, target_id,
                    )
                    # Встречное предложение (target -> proposer) живёт
                    # в тех же двух строках — конфликт PK поймает его.
                    r1 = await conn.execute(
                        """
                        INSERT INTO marriage_proposals
                            (guild_id, user_id, peer_id, expires_at)
                        VALUES ($1, $2, $3, now() + ($4 || ' seconds')::interval)
                        ON CONFLICT (guild_id, user_id) DO NOTHING
                        """,
                        guild_id, proposer_id, target_id, str(ttl_seconds),
                    )
                    r2 = await conn.execute(
                        """
                        INSERT INTO marriage_proposals
                            (guild_id, user_id, peer_id, expires_at)
                        VALUES ($1, $2, $3, now() + ($4 || ' seconds')::interval)
                        ON CONFLICT (guild_id, user_id) DO NOTHING
                        """,
                        guild_id, target_id, proposer_id, str(ttl_seconds),
                    )
                    if r1 != "INSERT 0 1" or r2 != "INSERT 0 1":
                        raise _ProposalRejected
        except _ProposalRejected:
            return False
        return True

    async def resolve_proposal(
        self, guild_id: int, user_a: int, user_b: int
    ) -> None:
        """Снять pending-предложение пары (accept/decline/timeout)."""
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                DELETE FROM marriage_proposals
                WHERE guild_id=$1 AND user_id IN ($2, $3)
                """,
                guild_id, user_a, user_b,
            )

    async def proposal_peer(
        self, guild_id: int, user_id: int
    ) -> int | None:
        """Peer активного предложения пользователя (или None).

        Истёкшие строки возвращают None — ленивый sweep не требуется,
        expires_at проверяется на чтении.
        """
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT peer_id FROM marriage_proposals
                WHERE guild_id=$1 AND user_id=$2 AND expires_at > now()
                """,
                guild_id, user_id,
            )
        return int(row["peer_id"]) if row else None


class _ProposalRejected(Exception):
    pass


marriage_store = MarriageStore()
