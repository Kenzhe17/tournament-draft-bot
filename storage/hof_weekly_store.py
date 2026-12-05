"""Hall of Fame 5.0 — durable weekly results, winner history, coin events.

Additive PostgreSQL schema (CREATE TABLE IF NOT EXISTS, lazy — как
``economy_ledger``). Не изменяет финансовую власть: таблицы — только
tracking/результаты.

Таблицы:

- ``hof_weekly_results`` — финализированный результат одного
  (guild, period, category): единственный победитель, метрика,
  состояние доставки. PK (guild_id, period_key, category) —
  детерминированная идемпотентная финализация: повторный прогон
  не создаёт второго результата.
- ``hof_weekly_wins`` — durable winner history / бейджи.
  UNIQUE(guild_id, user_id, category, period_key) — победа
  засчитывается ровно один раз; запись переживает истечение
  временной роли.
- ``hof_coin_events`` — forward-tracking контракт для источников
  заработка монет, которые не покрываются ``economy_transactions``
  и ``match_coin_grants`` (выплаты ставок, blackjack и т.п.).
  UNIQUE(guild_id, source, ref_id, user_id) — идемпотентность
  по источнику операции.
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

RESULTS_DDL = """
CREATE TABLE IF NOT EXISTS hof_weekly_results (
    guild_id BIGINT NOT NULL,
    period_key TEXT NOT NULL,
    category TEXT NOT NULL,
    winner_user_id BIGINT,
    winner_name TEXT NOT NULL DEFAULT '',
    metric_value BIGINT NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    badge_key TEXT NOT NULL DEFAULT '',
    role_id BIGINT,
    badge_state TEXT NOT NULL DEFAULT 'pending',
    role_state TEXT NOT NULL DEFAULT 'pending',
    delivery JSONB NOT NULL DEFAULT '{}'::jsonb,
    finalized_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, period_key, category)
)
"""

WINS_DDL = """
CREATE TABLE IF NOT EXISTS hof_weekly_wins (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    category TEXT NOT NULL,
    period_key TEXT NOT NULL,
    title TEXT NOT NULL,
    badge_key TEXT NOT NULL,
    metric_value BIGINT NOT NULL DEFAULT 0,
    awarded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, user_id, category, period_key)
)
"""

COIN_EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS hof_coin_events (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    amount INTEGER NOT NULL,
    source TEXT NOT NULL,
    ref_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, source, ref_id, user_id)
)
"""

WINS_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS hof_weekly_wins_user_idx
    ON hof_weekly_wins (guild_id, user_id, awarded_at DESC)
"""

COIN_EVENTS_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS hof_coin_events_period_idx
    ON hof_coin_events (guild_id, user_id, created_at)
"""

async def ensure_schema(conn) -> None:
    """Создать таблицы HoF 5.0 (идемпотентно).

    Проверка — authoritative per-connection (to_regclass), а не
    кэш по DATABASE_URL: тестовые/ops-контуры могут переключать
    физическую БД при неизменном config.DATABASE_URL."""
    row = await conn.fetchrow(
        "SELECT to_regclass('hof_weekly_results') AS r, "
        "to_regclass('hof_weekly_wins') AS w, "
        "to_regclass('hof_coin_events') AS c"
    )
    if row and row["r"] and row["w"] and row["c"]:
        return
    for ddl in (
        RESULTS_DDL, WINS_DDL, COIN_EVENTS_DDL,
        WINS_INDEX_DDL, COIN_EVENTS_INDEX_DDL,
    ):
        await conn.execute(ddl)


async def record_coin_event(
    conn,
    *,
    guild_id: int,
    user_id: int,
    amount: int,
    source: str,
    ref_id: str,
) -> bool:
    """Зафиксировать подтверждённый заработок монет (forward-tracking).

    Вызывается ВНУТРИ транзакции начисления — атомарно с финансовой
    операцией. ``amount`` — только положительная честно заработанная
    сумма (net profit для ставок/blackjack). Идемпотентно по
    (guild, source, ref_id, user_id). False — дубликат/невалидно.
    """
    if int(amount) <= 0 or int(user_id) <= 0:
        return False
    res = await conn.execute(
        """
        INSERT INTO hof_coin_events
            (guild_id, user_id, amount, source, ref_id)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (guild_id, source, ref_id, user_id) DO NOTHING
        """,
        int(guild_id), int(user_id), int(amount),
        str(source), str(ref_id),
    )
    # asyncpg: 'INSERT 0 1' — вставлено; 'INSERT 0 0' — конфликт.
    return str(res).endswith(" 1")


async def record_coin_event_standalone(
    *,
    guild_id: int,
    user_id: int,
    amount: int,
    source: str,
    ref_id: str,
) -> bool:
    """Вне-транзакционный вариант record_coin_event (JSON-fallback пути)."""
    if int(amount) <= 0 or int(user_id) <= 0:
        return False
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        return await record_coin_event(
            conn, guild_id=guild_id, user_id=user_id, amount=amount,
            source=source, ref_id=ref_id,
        )


async def get_weekly_result(
    guild_id: int, period_key: str, category: str
) -> dict[str, Any] | None:
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        row = await conn.fetchrow(
            "SELECT * FROM hof_weekly_results "
            "WHERE guild_id=$1 AND period_key=$2 AND category=$3",
            int(guild_id), str(period_key), str(category),
        )
    return dict(row) if row else None


async def list_period_results(
    guild_id: int, period_key: str
) -> list[dict[str, Any]]:
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        rows = await conn.fetch(
            "SELECT * FROM hof_weekly_results "
            "WHERE guild_id=$1 AND period_key=$2 ORDER BY category",
            int(guild_id), str(period_key),
        )
    return [dict(r) for r in rows]


async def upsert_weekly_result(
    guild_id: int,
    period_key: str,
    category: str,
    *,
    winner_user_id: int | None,
    winner_name: str,
    metric_value: int,
    title: str,
    badge_key: str,
    role_id: int | None = None,
) -> bool:
    """Записать финализированный результат. True — новая запись.

    PK-конфликт = результат уже финализирован → False, данные
    существующей записи НЕ перезаписываются (winner immutable).
    """
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        res = await conn.execute(
            """
            INSERT INTO hof_weekly_results
                (guild_id, period_key, category, winner_user_id,
                 winner_name, metric_value, title, badge_key, role_id)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
            ON CONFLICT (guild_id, period_key, category) DO NOTHING
            """,
            int(guild_id), str(period_key), str(category),
            int(winner_user_id) if winner_user_id else None,
            str(winner_name or ""), int(metric_value),
            str(title), str(badge_key),
            int(role_id) if role_id else None,
        )
    return str(res).endswith(" 1")


async def record_weekly_win(
    guild_id: int,
    user_id: int,
    category: str,
    period_key: str,
    *,
    title: str,
    badge_key: str,
    metric_value: int,
) -> bool:
    """Дurable winner history / badge. Идемпотентно."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        res = await conn.execute(
            """
            INSERT INTO hof_weekly_wins
                (guild_id, user_id, category, period_key,
                 title, badge_key, metric_value)
            VALUES ($1,$2,$3,$4,$5,$6,$7)
            ON CONFLICT (guild_id, user_id, category, period_key)
            DO NOTHING
            """,
            int(guild_id), int(user_id), str(category),
            str(period_key), str(title), str(badge_key),
            int(metric_value),
        )
    return str(res).endswith(" 1")


async def user_hof_wins(
    guild_id: int, user_id: int, *, limit: int = 20
) -> list[dict[str, Any]]:
    """История побед пользователя (новые первыми)."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        rows = await conn.fetch(
            """
            SELECT category, period_key, title, badge_key,
                   metric_value, awarded_at
            FROM hof_weekly_wins
            WHERE guild_id=$1 AND user_id=$2
            ORDER BY awarded_at DESC, id DESC
            LIMIT $3
            """,
            int(guild_id), int(user_id), int(limit),
        )
    return [dict(r) for r in rows]


async def user_hof_win_counts(
    guild_id: int, user_id: int
) -> dict[str, int]:
    """Количество побед по категориям."""
    from storage import db as _db
    from storage.db import get_pool

    if not _db.DATABASE_URL:
        return {}
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        rows = await conn.fetch(
            """
            SELECT category, COUNT(*) AS cnt
            FROM hof_weekly_wins
            WHERE guild_id=$1 AND user_id=$2
            GROUP BY category
            """,
            int(guild_id), int(user_id),
        )
    return {str(r["category"]): int(r["cnt"]) for r in rows}


async def list_finalized_periods(
    guild_id: int, *, limit: int = 12
) -> list[str]:
    """Периоды с финализированными результатами (новые первыми)."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        rows = await conn.fetch(
            """
            SELECT DISTINCT period_key FROM hof_weekly_results
            WHERE guild_id=$1 ORDER BY period_key DESC LIMIT $2
            """,
            int(guild_id), int(limit),
        )
    return [str(r["period_key"]) for r in rows]


async def update_result_delivery(
    guild_id: int,
    period_key: str,
    category: str,
    *,
    badge_state: str | None = None,
    role_state: str | None = None,
    role_id: int | None = None,
    delivery_patch: dict[str, Any] | None = None,
) -> None:
    """Обновить состояние доставки результата (retry-safe)."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        row = await conn.fetchrow(
            "SELECT delivery FROM hof_weekly_results "
            "WHERE guild_id=$1 AND period_key=$2 AND category=$3",
            int(guild_id), str(period_key), str(category),
        )
        if row is None:
            return
        delivery = row["delivery"]
        if isinstance(delivery, str):
            try:
                delivery = json.loads(delivery)
            except Exception:
                delivery = {}
        delivery = dict(delivery or {})
        if delivery_patch:
            delivery.update(delivery_patch)
        await conn.execute(
            """
            UPDATE hof_weekly_results
            SET badge_state = COALESCE($4, badge_state),
                role_state = COALESCE($5, role_state),
                role_id = COALESCE($7, role_id),
                delivery = $6::jsonb
            WHERE guild_id=$1 AND period_key=$2 AND category=$3
            """,
            int(guild_id), str(period_key), str(category),
            badge_state, role_state,
            json.dumps(delivery, ensure_ascii=False),
            int(role_id) if role_id else None,
        )


async def list_category_winners(
    guild_id: int, category: str, *,
    limit: int = 10, offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Winner history категории: финализированные победы
    (период DESC), пагинированно + полный count."""
    from storage import db as _db
    from storage.db import get_pool

    if not _db.DATABASE_URL:
        return [], 0
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        total = int(await conn.fetchval(
            "SELECT COUNT(*) FROM hof_weekly_results "
            "WHERE guild_id=$1 AND category=$2 "
            "AND winner_user_id IS NOT NULL",
            int(guild_id), str(category),
        ) or 0)
        rows = await conn.fetch(
            """
            SELECT period_key, winner_user_id, winner_name,
                   metric_value, title, badge_key, finalized_at
            FROM hof_weekly_results
            WHERE guild_id=$1 AND category=$2
              AND winner_user_id IS NOT NULL
            ORDER BY period_key DESC, finalized_at DESC
            LIMIT $3 OFFSET $4
            """,
            int(guild_id), str(category), int(limit), int(offset),
        )
    return [dict(r) for r in rows], total


async def finalized_winners_for_rotation(
    guild_id: int, category: str, *, exclude_period: str
) -> list[dict[str, Any]]:
    """Победители категории из ДРУГИХ периодов с ролью — для ротации.

    Используется при выдаче новой временной роли: старые
    держатели того же category-role снимаются.
    """
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        rows = await conn.fetch(
            """
            SELECT winner_user_id, period_key, role_id
            FROM hof_weekly_results
            WHERE guild_id=$1 AND category=$2
              AND period_key <> $3
              AND winner_user_id IS NOT NULL
              AND role_id IS NOT NULL
            ORDER BY period_key DESC
            """,
            int(guild_id), str(category), str(exclude_period),
        )
    return [dict(r) for r in rows]
