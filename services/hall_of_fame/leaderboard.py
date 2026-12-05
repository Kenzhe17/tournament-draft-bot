"""Hall of Fame 5.0 — authoritative all-time leaderboard queries.

Исправляет дефект money-лидерборда: страница выбирается ПО
СОРТИРОВАННОЙ МЕТРИКЕ (фактический wallet balance) до пагинации,
а не по total_earnings с последующей пересортировкой страницы.

- ``balance_leaderboard`` — реальный wallet balance (user_balance),
  guild-scoped, детерминированный tie-break (balance DESC,
  user_id ASC), корректный total count.
- ``balance_rank`` — позиция пользователя по той же метрике.
- ``ult_rank`` — позиция в ult_elo_ratings (solo).

Отсутств balance-строки = дефолтный баланс 100 (семантика
``user_balance_store._ensure_row``), а не «ноль» и не «нет данных».
"""

from __future__ import annotations

from typing import Any

MIN_REAL_USER_ID = 1_000_000


async def _table_exists(conn, name: str) -> bool:
    return bool(await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
        "WHERE table_schema='public' AND table_name=$1)", name))


async def balance_leaderboard(
    guild_id: int, page: int = 1, per_page: int = 10
) -> tuple[list[dict[str, Any]], int]:
    """Страница wallet-balance рейтинга + полное число участников."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        if not await _table_exists(conn, "user_balance"):
            return [], 0
        total = int(await conn.fetchval(
            "SELECT COUNT(*) FROM user_balance "
            "WHERE guild_id=$1 AND user_id >= $2",
            int(guild_id), MIN_REAL_USER_ID,
        ) or 0)
        rows = await conn.fetch(
            """
            SELECT ub.user_id, ub.balance,
                   COALESCE(ps.name, '') AS name
            FROM user_balance ub
            LEFT JOIN player_stats ps
              ON ps.guild_id = ub.guild_id AND ps.user_id = ub.user_id
            WHERE ub.guild_id = $1 AND ub.user_id >= $2
            ORDER BY ub.balance DESC, ub.user_id ASC
            LIMIT $3 OFFSET $4
            """,
            int(guild_id), MIN_REAL_USER_ID,
            int(per_page), (int(page) - 1) * int(per_page),
        )
    entries = [
        {
            "user_id": int(r["user_id"]),
            "name": str(r["name"] or ""),
            "balance": int(r["balance"] or 0),
        }
        for r in rows
    ]
    return entries, total


async def balance_rank(guild_id: int, user_id: int) -> dict[str, Any] | None:
    """Позиция и значение пользователя в wallet-рейтинге."""
    from storage.db import get_pool
    from storage.user_balance_store import user_balance_store

    pool = await get_pool()
    async with pool.acquire() as conn:
        if not await _table_exists(conn, "user_balance"):
            return None
        balance = await user_balance_store.get_balance(
            int(guild_id), int(user_id)
        )
        rank = await conn.fetchval(
            """
            SELECT COUNT(*) + 1 FROM user_balance
            WHERE guild_id=$1 AND user_id >= $2 AND (
                balance > $3 OR (balance = $3 AND user_id < $4)
            )
            """,
            int(guild_id), MIN_REAL_USER_ID, int(balance), int(user_id),
        )
        name = await conn.fetchval(
            "SELECT name FROM player_stats WHERE guild_id=$1 AND user_id=$2",
            int(guild_id), int(user_id),
        )
    if rank is None:
        return None
    return {
        "rank": int(rank), "metric": int(balance),
        "name": str(name or ""),
    }


async def ult_rank(user_id: int) -> dict[str, Any] | None:
    """Позиция в Ultimatum Solo ELO (ult_elo_ratings, глобальная)."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        if not await _table_exists(conn, "ult_elo_ratings"):
            return None
        row = await conn.fetchrow(
            "SELECT elo, rated_matches, wins FROM ult_elo_ratings "
            "WHERE discord_id=$1 AND format='solo'",
            int(user_id),
        )
        if row is None:
            return None
        elo = int(row["elo"] or 0)
        rank = await conn.fetchval(
            """
            SELECT COUNT(*) + 1 FROM ult_elo_ratings
            WHERE format='solo' AND discord_id >= $2 AND (
                elo > $1 OR (elo = $1 AND discord_id < $3)
            )
            """,
            elo, MIN_REAL_USER_ID, int(user_id),
        )
    if rank is None:
        return None
    return {
        "rank": int(rank), "metric": elo,
        "sub": (f"{int(row['rated_matches'] or 0)} матчей · "
                f"{int(row['wins'] or 0)} побед"),
        "name": "",
    }
