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
    guild_id    BIGINT NOT NULL,
    user_id     BIGINT NOT NULL,
    peer_id     BIGINT NOT NULL,
    proposal_id TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
"""

# Additive-миграция: токен предложения для точных accept/decline/
# timeout/release. Старые строки без токена снимаются в _ensure.
_PROPOSAL_ID_DDL = """
ALTER TABLE marriage_proposals
    ADD COLUMN IF NOT EXISTS proposal_id TEXT;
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
            await conn.execute(_PROPOSAL_ID_DDL)
            # Legacy-строки без proposal_id не могут быть адресованы
            # токеном — снимаем их, чтобы не блокировать слоты
            # до естественного истечения TTL.
            await conn.execute(
                "DELETE FROM marriage_proposals WHERE proposal_id IS NULL"
            )
        self._ready = True

    @staticmethod
    def _pair(a: int, b: int) -> tuple[int, int]:
        return (a, b) if a < b else (b, a)

    async def record_marriage(
        self, guild_id: int, user_a: int, user_b: int
    ) -> tuple[bool, datetime | None]:
        """Записать брак. Возвращает (is_new, married_at).

        is_new=True только при первой записи пары; повторный вызов
        возвращает существующую запись без изменений (история
        сохраняется, married_at не перезаписывается). Реальное
        заключение/повторное заключение после развода идёт через
        ``accept_proposal``.
        """
        await self._ensure()
        a, b = self._pair(user_a, user_b)
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO marriages (guild_id, user_a, user_b)
                VALUES ($1,$2,$3)
                ON CONFLICT (guild_id, user_a, user_b) DO NOTHING
                RETURNING married_at
                """,
                guild_id, a, b,
            )
            if row is not None:
                return True, row["married_at"]
            # Запись уже существовала — не новое заключение.
            row = await conn.fetchrow(
                "SELECT married_at FROM marriages "
                "WHERE guild_id=$1 AND user_a=$2 AND user_b=$3",
                guild_id, a, b,
            )
            return False, row["married_at"] if row else None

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
    ) -> str | None:
        """Атомарно зарезервировать pending-предложение пары.

        Возвращает ``proposal_id`` (uuid-токен) при успехе или
        ``None`` при конфликте/гонке. Оба участника получают строки
        с ОДНИМ proposal_id — accept/decline/timeout/release
        адресуются токеном и не могут задеть чужой резерв.

        Deadlock-free: строки вставляются в порядке user_id —
        встречные предложения A→B и B→A сериализуются на первой
        (меньшей) строке, а не блокируют друг друга.
        """
        await self._ensure()
        import uuid

        proposal_id = uuid.uuid4().hex
        pool = await get_pool()
        first, second = sorted((proposer_id, target_id))
        # peer каждого — другой участник независимо от порядка вставки.
        rows = (
            (first, second),
            (second, first),
        )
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
                    for uid, peer in rows:
                        r = await conn.execute(
                            """
                            INSERT INTO marriage_proposals
                                (guild_id, user_id, peer_id,
                                 proposal_id, expires_at)
                            VALUES ($1, $2, $3, $4,
                                    now() + ($5 || ' seconds')::interval)
                            ON CONFLICT (guild_id, user_id) DO NOTHING
                            """,
                            guild_id, uid, peer, proposal_id,
                            str(ttl_seconds),
                        )
                        if r != "INSERT 0 1":
                            raise _ProposalRejected
        except _ProposalRejected:
            return None
        return proposal_id

    async def _proposal_rows(
        self, conn, guild_id: int, proposal_id: str,
    ) -> list:
        return await conn.fetch(
            """
            SELECT user_id, peer_id, expires_at
            FROM marriage_proposals
            WHERE guild_id=$1 AND proposal_id=$2
            FOR UPDATE
            """,
            guild_id, proposal_id,
        )

    @staticmethod
    def _proposal_valid(
        rows: list, accepter_id: int
    ) -> tuple[int, int] | None:
        """Проверить пару резервов: ровно 2 строки, взаимные peer,
        не истекли, accepter — участник. → (user_a, user_b) или None."""
        if len(rows) != 2:
            return None
        a, b = int(rows[0]["user_id"]), int(rows[1]["user_id"])
        if {a, b} != {int(rows[0]["peer_id"]), int(rows[1]["peer_id"])}:
            return None
        peers = {int(r["user_id"]): int(r["peer_id"]) for r in rows}
        if peers.get(a) != b or peers.get(b) != a:
            return None
        if accepter_id not in (a, b):
            return None
        # expires_at уже проверен на уровне SQL? — проверяем явно,
        # т.к. FOR UPDATE не фильтрует истёкшие строки.
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        for r in rows:
            exp = r["expires_at"]
            if exp is not None and exp <= now:
                return None
        return (a, b)

    async def release_proposal(
        self, guild_id: int, proposal_id: str
    ) -> int:
        """Снять резерв по токену (timeout/failed/send-error)."""
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            res = await conn.execute(
                """
                DELETE FROM marriage_proposals
                WHERE guild_id=$1 AND proposal_id=$2
                """,
                guild_id, proposal_id,
            )
        try:
            return int(res.split()[-1])
        except (ValueError, IndexError):
            return 0

    async def decline_proposal(
        self, guild_id: int, proposal_id: str, actor_id: int
    ) -> str:
        """Отклонить конкретное предложение. → 'declined'|'invalid'.

        Fail-closed: БД-ошибка пробрасывается наверх (исключение),
        отсутствие/истечение/чужой токен → 'invalid' без удаления.
        """
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                rows = await self._proposal_rows(conn, guild_id, proposal_id)
                pair = self._proposal_valid(rows, actor_id)
                if pair is None:
                    return "invalid"
                await conn.execute(
                    """
                    DELETE FROM marriage_proposals
                    WHERE guild_id=$1 AND proposal_id=$2
                    """,
                    guild_id, proposal_id,
                )
        return "declined"

    async def accept_proposal(
        self, guild_id: int, proposal_id: str, accepter_id: int
    ) -> tuple[str, object, bool]:
        """Атомарно принять предложение. → (status, married_at, is_new).

        status: 'accepted' | 'invalid' | 'busy'.

        Одна транзакция: лок резервов → проверка TTL/пары/адресата →
        снятие резерва → FOR UPDATE блокировка player_stats в
        стабильном порядке user_id → проверка spouse_id=0 →
        UPDATE обоих → INSERT marriages (дедупликация истории).
        DB-ошибка → исключение (fail-closed, ничего не закоммичено).
        """
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                rows = await self._proposal_rows(conn, guild_id, proposal_id)
                pair = self._proposal_valid(rows, accepter_id)
                if pair is None:
                    return ("invalid", None, False)
                a, b = pair
                # Снимаем резерв ДО проверки брачного состояния:
                # при 'busy' предложение всё равно мертво.
                await conn.execute(
                    """
                    DELETE FROM marriage_proposals
                    WHERE guild_id=$1 AND proposal_id=$2
                    """,
                    guild_id, proposal_id,
                )
                # Стабильный порядок блокировок — защита от deadlock
                # встречных accept'ов.
                stats_rows = await conn.fetch(
                    """
                    SELECT user_id, spouse_id FROM player_stats
                    WHERE guild_id=$1 AND user_id IN ($2, $3)
                    ORDER BY user_id
                    FOR UPDATE
                    """,
                    guild_id, a, b,
                )
                if len(stats_rows) != 2:
                    return ("busy", None, False)
                spouses = {int(r["user_id"]): int(r["spouse_id"] or 0)
                           for r in stats_rows}
                if spouses.get(a) or spouses.get(b):
                    return ("busy", None, False)
                await conn.execute(
                    "UPDATE player_stats SET spouse_id=$3 "
                    "WHERE guild_id=$1 AND user_id=$2",
                    guild_id, a, b,
                )
                await conn.execute(
                    "UPDATE player_stats SET spouse_id=$3 "
                    "WHERE guild_id=$1 AND user_id=$2",
                    guild_id, b, a,
                )
                x, y = self._pair(a, b)
                ins = await conn.fetchrow(
                    """
                    INSERT INTO marriages (guild_id, user_a, user_b)
                    VALUES ($1,$2,$3)
                    ON CONFLICT (guild_id, user_a, user_b) DO NOTHING
                    RETURNING married_at
                    """,
                    guild_id, x, y,
                )
                if ins is not None:
                    return ("accepted", ins["married_at"], True)
                # Уже была запись (повторное заключение после развода
                # обновляет дату; чистый дубликат — нет).
                upd = await conn.fetchrow(
                    """
                    UPDATE marriages SET married_at = now()
                    WHERE guild_id=$1 AND user_a=$2 AND user_b=$3
                    RETURNING married_at
                    """,
                    guild_id, x, y,
                )
                # Повторная обработка того же предложения невозможна
                # (резерв снят), поэтому is_new=False только когда
                # запись существовала ДО этого accept — здесь UPDATE
                # всегда «новое заключение» после развода.
                return ("accepted", upd["married_at"] if upd else None, True)

    async def try_divorce_versioned(
        self, guild_id: int, user_a: int, user_b: int,
        expected_married_at,
    ) -> str:
        """Развод с проверкой версии союза. → 'divorced'|'stale'|'invalid'.

        ``expected_married_at`` — married_at, показанный
        пользователю при открытии подтверждения. Если фактическая
        запись брака новее (развод+повторный брак) — 'stale',
        подтверждение устаревшей карточки не расторгает новый союз.
        """
        await self._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    SELECT married_at FROM marriages
                    WHERE guild_id=$1 AND user_a=$2 AND user_b=$3
                    FOR UPDATE
                    """,
                    guild_id, *self._pair(user_a, user_b),
                )
                if expected_married_at is not None:
                    if row is None:
                        return "invalid"
                    actual = row["married_at"]
                    # Сравнение с точностью до микросекунд PG.
                    if actual != expected_married_at:
                        return "stale"
                r1 = await conn.execute(
                    "UPDATE player_stats SET spouse_id=0 "
                    "WHERE guild_id=$1 AND user_id=$2 AND spouse_id=$3",
                    guild_id, user_a, user_b)
                r2 = await conn.execute(
                    "UPDATE player_stats SET spouse_id=0 "
                    "WHERE guild_id=$1 AND user_id=$2 AND spouse_id=$3",
                    guild_id, user_b, user_a)
                if r1 != "UPDATE 1" or r2 != "UPDATE 1":
                    return "stale"
        return "divorced"

    async def resolve_proposal(
        self, guild_id: int, user_a: int, user_b: int
    ) -> None:
        """Снять pending-предложение пары (legacy path, accept/decline).

        DEPRECATED для новых flows — используется только
        fallback-совместимостью; новые вызовы адресуются
        proposal_id через release_proposal/decline_proposal.
        """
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
