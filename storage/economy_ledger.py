"""Durable economy operation ledger (Economy 3.0, Session 14).

Additive schema — две таблицы, создаются лениво (CREATE TABLE IF NOT
EXISTS) внутри той же транзакции, что и финансовая операция:

- ``economy_ops`` — durable operation record. ``op_id`` PRIMARY KEY
  даёт идемпотентность: повторное исполнение с тем же op_id
  (double-click, retry, рестарт между commit и ответом) возвращает
  сохранённый результат и НЕ меняет баланс второй раз.
  ``status``: ``pending`` → ``done`` | ``failed`` | ``cancelled``.
- ``economy_transactions`` — append-only журнал движений монет.
  Одна строка на пользователя на операцию: ``amount`` — знаковое
  изменение ``user_balance`` (наличные), ``meta`` JSONB хранит
  контекст (bank_delta, fee, counterparty, детали).

Это НЕ второй баланс и не замена ``user_balance``/``user_bank`` —
только журнал и якорь идемпотентности. Исторические записи не
реконструируются: журнал содержит только фактически выполненные
операции после введения.
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

# SESSION 20C P0: candidate operation state machine lives in
# ``economy_ops_v2`` — the bare name ``economy_ops`` is reserved
# for the PRODUCTION idempotency registry (op_id, kind,
# fingerprint, result, created_at; append-only triggers). The two
# schemas are incompatible; sharing a namespace would corrupt
# either engine's guarantees on a merged database.
OPS_DDL = """
CREATE TABLE IF NOT EXISTS economy_ops_v2 (
    op_id TEXT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    kind TEXT NOT NULL,
    actor_id BIGINT NOT NULL DEFAULT 0,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'pending',
    result JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    settled_at TIMESTAMPTZ
)
"""

# Идемпотентная классификация существующего ``economy_ops`` перед
# созданием v2 (выполняется внутри ensure_schema tx):
# - candidate state machine (есть status/payload, нет fingerprint)
#   → RENAME в economy_ops_v2, данные сохранены;
# - production registry (есть fingerprint) → не трогаем;
# - v2 уже существует И economy_ops всё ещё candidate-shaped →
#   конфликт namespace, fail closed;
# - неизвестная схема → fail closed (unknown ≠ empty).
# SESSION 20C/FINAL-20 D: строгая классификация схемы.
# Кандидатная сигнатура — ПОЛНЫЙ набор колонок state machine
# (partial/hybrid → unknown → fail closed). Production registry
# определяется по fingerprint-колонке при отсутствии status.
# Существующий economy_ops_v2 валидируется тем же набором.
# rename использует IF EXISTS — конкурентный init сериализуется
# блокировкой отношения, второй участник no-op'ит.
OPS_NAMESPACE_MIGRATION_DDL = """
DO $$
DECLARE
    rel_kind "char";
    cols text[];
    v2_cols text[];
    v2_rel "char";
    is_candidate boolean;
    is_production boolean;
    v2_exists boolean;
BEGIN
    SELECT c.relkind INTO rel_kind
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relname = 'economy_ops'
      AND n.nspname = current_schema();
    SELECT array_agg(column_name ORDER BY column_name)
    INTO cols
    FROM information_schema.columns
    WHERE table_schema = current_schema()
      AND table_name = 'economy_ops';
    is_candidate := cols IS NOT NULL
        AND cols = string_to_array(
            'actor_id,created_at,guild_id,kind,op_id,payload,'
            'result,settled_at,status', ',');
    is_production := cols IS NOT NULL
        AND 'fingerprint' = ANY(cols)
        AND NOT ('status' = ANY(cols));
    SELECT c.relkind INTO v2_rel
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relname = 'economy_ops_v2'
      AND n.nspname = current_schema();
    SELECT array_agg(column_name ORDER BY column_name)
    INTO v2_cols
    FROM information_schema.columns
    WHERE table_schema = current_schema()
      AND table_name = 'economy_ops_v2';
    v2_exists := v2_rel IS NOT NULL;
    IF v2_exists THEN
        IF v2_rel NOT IN ('r', 'p') THEN
            RAISE EXCEPTION
                'economy_ops_v2 exists but is not a table '
                '(relkind=%) — fail closed', v2_rel;
        END IF;
        IF v2_cols IS DISTINCT FROM string_to_array(
                'actor_id,created_at,guild_id,kind,op_id,payload,'
                'result,settled_at,status', ',') THEN
            RAISE EXCEPTION
                'economy_ops_v2 has unexpected schema % — '
                'fail closed', v2_cols;
        END IF;
    END IF;
    IF rel_kind IS NULL THEN
        RETURN;  -- economy_ops нет — v2 создаётся ниже
    END IF;
    IF rel_kind NOT IN ('r', 'p') THEN
        RAISE EXCEPTION
            'economy_ops exists but is not a table (relkind=%) — '
            'fail closed', rel_kind;
    END IF;
    IF is_candidate THEN
        IF v2_exists THEN
            RAISE EXCEPTION
                'economy_ops (candidate schema) and economy_ops_v2 '
                'both exist — namespace conflict, fail closed';
        END IF;
        ALTER TABLE IF EXISTS economy_ops
            RENAME TO economy_ops_v2;
    ELSIF is_production THEN
        -- production idempotency registry — сохранить нетронутым
        NULL;
    ELSE
        RAISE EXCEPTION
            'economy_ops has unknown/partial/hybrid schema % — '
            'fail closed', cols;
    END IF;
END $$;
"""

TX_DDL = """
CREATE TABLE IF NOT EXISTS economy_transactions (
    id BIGSERIAL PRIMARY KEY,
    op_id TEXT NOT NULL,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    kind TEXT NOT NULL,
    amount INTEGER NOT NULL,
    counterparty_id BIGINT,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

TX_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS economy_transactions_user_idx
    ON economy_transactions (guild_id, user_id, id DESC)
"""

# Durable cooldown ограблений (Crime 3.0 hardening): проверка и
# установка выполняются внутри settlement-транзакции под row lock —
# сериализовано между конкурентными сессиями, переживает рестарт.
# marker = fail_time + COOLDOWN (семантика legacy: активен пока
# now < marker + COOLDOWN). scope: 'solo' | 'group' — раздельные
# buckets, как в legacy.
COOLDOWN_DDL = """
CREATE TABLE IF NOT EXISTS robbery_cooldowns (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    scope TEXT NOT NULL,
    marker TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, user_id, scope)
)
"""

# Durable item reservations (P0.3): резерв предмета под конкретную
# финансовую операцию (robbery/sell/gift — контракт с SESSION 15).
# status: reserved → committed | released | review.
# Частичный UNIQUE-индекс по status IN ('reserved','review')
# запрещает одновременное участие одного предмета в двух
# конфликтующих операциях (на уровне БД, не только asyncio).
ITEM_RESERVATIONS_DDL = """
CREATE TABLE IF NOT EXISTS item_reservations (
    op_id TEXT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'reserved',
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    iid TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

ITEM_RESERVATIONS_INDEX_DDL = """
CREATE UNIQUE INDEX IF NOT EXISTS item_reservations_active_idx
    ON item_reservations (guild_id, user_id, item_id)
    WHERE status IN ('reserved', 'review')
"""

# Wave II: multi-item reservations — одна логическая операция
# (bundle, gift sender+recipient, case) может держать НЕСКОЛЬКО
# резервов. ``rid`` — явная identity резерва; ``op_id`` остаётся
# parent-operation linkage. Additive: существующие строки
# получают rid = op_id (один резерв на op — прежняя семантика).
ITEM_RESERVATIONS_V2_DDL = """
ALTER TABLE item_reservations
    ADD COLUMN IF NOT EXISTS rid TEXT,
    ADD COLUMN IF NOT EXISTS iid TEXT
"""

ITEM_RESERVATIONS_V2_BACKFILL_DDL = """
UPDATE item_reservations SET rid = op_id WHERE rid IS NULL
"""

ITEM_RESERVATIONS_V2_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS item_reservations_op_idx
    ON item_reservations (op_id)
"""

# Перенос PK op_id → rid (multi-item reservations). Идемпотентно:
# DROP CONSTRAINT IF EXISTS + ADD PRIMARY KEY на уже-PK-колонке
# безопасен не является — поэтому выполняется только когда
# текущий PK ещё на op_id (проверяется через pg_constraint).
ITEM_RESERVATIONS_V2_PK_DDL = """
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE t.relname = 'item_reservations'
          AND c.contype = 'p'
          AND pg_get_constraintdef(c.oid) LIKE '%(op_id)%'
    ) THEN
        ALTER TABLE item_reservations DROP CONSTRAINT item_reservations_pkey;
        ALTER TABLE item_reservations ALTER COLUMN rid SET NOT NULL;
        ALTER TABLE item_reservations ADD PRIMARY KEY (rid);
    END IF;
END $$;
"""

# DDL выполняется один раз НА БАЗУ (ключ — DATABASE_URL), а не на
# каждый вызов: CREATE INDEX внутри каждой tx брал бы ShareLock на
# economy_transactions и deadlock'ил конкурентные INSERT'ы
# (RowExclusive vs Share). При смене DATABASE_URL/кластера флаг
# не подходит — DDL прогоняется заново.
_ddl_ready_url: str | None = None


async def ensure_schema(conn) -> None:
    """Создать таблицы, если их нет. Вызывать внутри транзакции —
    откат создания таблицы вместе с операцией безопасен (DDL
    транзакционен в PG)."""
    global _ddl_ready_url
    from storage.db import DATABASE_URL
    url = DATABASE_URL or ""
    if url and _ddl_ready_url == url:
        # FINAL-20 D: кэш мог быть установлен внутри транзакции,
        # которая затем откатилась — таблиц нет, хотя флаг стоит.
        # Дешёвая проверка существования перед fast-path.
        ok = await conn.fetchval(
            "SELECT to_regclass('economy_ops_v2') IS NOT NULL"
            " AND to_regclass('economy_transactions') IS NOT NULL")
        if ok:
            return
        _ddl_ready_url = None
    await conn.execute(OPS_NAMESPACE_MIGRATION_DDL)
    await conn.execute(OPS_DDL)
    await conn.execute(TX_DDL)
    await conn.execute(TX_INDEX_DDL)
    await conn.execute(COOLDOWN_DDL)
    await conn.execute(ITEM_RESERVATIONS_DDL)
    await conn.execute(ITEM_RESERVATIONS_INDEX_DDL)
    # Wave II multi-item reservations (additive migration).
    await conn.execute(ITEM_RESERVATIONS_V2_DDL)
    await conn.execute(ITEM_RESERVATIONS_V2_BACKFILL_DDL)
    await conn.execute(ITEM_RESERVATIONS_V2_PK_DDL)
    await conn.execute(ITEM_RESERVATIONS_V2_INDEX_DDL)
    _ddl_ready_url = url or None


async def begin_op(
    conn,
    op_id: str,
    *,
    guild_id: int,
    kind: str,
    actor_id: int = 0,
    payload: dict[str, Any] | None = None,
    status: str = "pending",
) -> bool:
    """Зарегистрировать операцию. True — op_id новый (вставлен),
    False — уже существует (повтор: вернуть сохранённый результат
    через :func:`get_op`)."""
    await ensure_schema(conn)
    row = await conn.fetchrow(
        """
        INSERT INTO economy_ops_v2
            (op_id, guild_id, kind, actor_id, payload, status)
        VALUES ($1, $2, $3, $4, $5::jsonb, $6)
        ON CONFLICT (op_id) DO NOTHING
        RETURNING op_id
        """,
        op_id, int(guild_id), kind, int(actor_id),
        json.dumps(payload or {}, ensure_ascii=False), status,
    )
    return row is not None


def _jsonb(value: Any) -> Any:
    """asyncpg отдаёт JSONB как str без codec — декодируем."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if value is not None else {}


async def get_op(conn, op_id: str) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        "SELECT * FROM economy_ops_v2 WHERE op_id = $1", op_id)
    if row is None:
        return None
    return {
        "op_id": row["op_id"],
        "guild_id": row["guild_id"],
        "kind": row["kind"],
        "actor_id": row["actor_id"],
        "payload": _jsonb(row["payload"]),
        "status": row["status"],
        "result": _jsonb(row["result"]),
        "created_at": row["created_at"],
        "settled_at": row["settled_at"],
    }


async def finish_op(
    conn,
    op_id: str,
    *,
    status: str,
    result: dict[str, Any] | None = None,
) -> None:
    await conn.execute(
        """
        UPDATE economy_ops_v2
        SET status = $2, result = $3::jsonb, settled_at = now()
        WHERE op_id = $1
        """,
        op_id, status, json.dumps(result or {}, ensure_ascii=False),
    )


async def record_tx(
    conn,
    *,
    op_id: str,
    guild_id: int,
    user_id: int,
    kind: str,
    amount: int,
    counterparty_id: int | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Записать строку журнала внутри текущей транзакции."""
    await conn.execute(
        """
        INSERT INTO economy_transactions
            (op_id, guild_id, user_id, kind, amount,
             counterparty_id, meta)
        VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
        """,
        op_id, int(guild_id), int(user_id), kind, int(amount),
        int(counterparty_id) if counterparty_id is not None else None,
        json.dumps(meta or {}, ensure_ascii=False),
    )


async def user_history(
    guild_id: int,
    user_id: int,
    *,
    limit: int = 10,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Последние записи журнала пользователя (новые первыми)."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        rows = await conn.fetch(
            """
            SELECT id, op_id, kind, amount, counterparty_id, meta,
                   created_at
            FROM economy_transactions
            WHERE guild_id = $1 AND user_id = $2
            ORDER BY id DESC
            LIMIT $3 OFFSET $4
            """,
            int(guild_id), int(user_id), int(limit), int(offset),
        )
    return [
        {
            "id": r["id"],
            "op_id": r["op_id"],
            "kind": r["kind"],
            "amount": r["amount"],
            "counterparty_id": r["counterparty_id"],
            "meta": r["meta"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


async def user_history_count(guild_id: int, user_id: int) -> int:
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        return int(await conn.fetchval(
            "SELECT count(*) FROM economy_transactions "
            "WHERE guild_id = $1 AND user_id = $2",
            int(guild_id), int(user_id)))
