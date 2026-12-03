"""Durable item reservations — контракт целостности предметов
(Economy 3.0 hardening, Session 14; совместим с SESSION 15 shop ops).

Таблица ``item_reservations`` (additive schema, создаётся через
``economy_ledger.ensure_schema``):

    op_id      TEXT PK           — id операции-владельца резерва
    guild_id   BIGINT
    user_id    BIGINT            — текущий владелец предмета
    item_id    TEXT
    kind       TEXT              — 'robbery' | 'sell' | 'gift' | ...
    status     TEXT              — reserved → committed | released | review
    payload    JSONB             — snapshot предмета (cosmetic.to_dict),
                                   контекст для recovery/manual review

Гарантии:
- Частичный UNIQUE-индекс ``(guild_id, user_id, item_id) WHERE
  status IN ('reserved','review')`` — один предмет не может
  одновременно участвовать в robbery/sell/gift/equip-операциях
  (DB-level, не asyncio).
- INSERT внутри финансовой tx → резерв фиксируется атомарно
  вместе с движением денег; сбой откатывает резерв.
- ``committed`` — durable mutation receipt: JSON-инвентарь
  (player_inventory.json, owned by InventoryStore/SESSION 15)
  подтверждённо изменён после commit финансовой части.
- ``review`` — неоднозначное состояние (предмет не найден при
  подтверждении и нет доказательства нашей мутации) → manual
  review, предмет остаётся заблокированным для новых операций.

JSON-инвентарь не транзакционен: порядок как у SESSION 15 sell —
сначала durable резерв + финансовый commit, затем JSON-мутация,
затем confirmation. Краш между шагами закрывается recovery
(``services.robbery.recover_pending``).
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ("reserved", "review")


async def reserve(
    conn,
    *,
    op_id: str,
    guild_id: int,
    user_id: int,
    item_id: str,
    kind: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """Зарезервировать предмет внутри текущей транзакции.

    Бросает ``asyncpg.UniqueViolationError`` при конфликте:
    активный резерв того же предмета (другая операция) или тот же
    op_id. Вызывающий код решает — обернуть в savepoint.
    """
    await conn.execute(
        """
        INSERT INTO item_reservations
            (op_id, guild_id, user_id, item_id, kind, status, payload)
        VALUES ($1, $2, $3, $4, $5, 'reserved', $6::jsonb)
        """,
        op_id, int(guild_id), int(user_id), item_id, kind,
        json.dumps(payload or {}, ensure_ascii=False),
    )


async def set_status(
    conn,
    op_id: str,
    status: str,
    *,
    payload: dict[str, Any] | None = None,
) -> None:
    """Перевести статус резерва; payload мёржится (jsonb ||)."""
    if payload:
        await conn.execute(
            """
            UPDATE item_reservations
            SET status = $2, updated_at = now(),
                payload = payload || $3::jsonb
            WHERE op_id = $1
            """,
            op_id, status, json.dumps(payload, ensure_ascii=False),
        )
    else:
        await conn.execute(
            "UPDATE item_reservations SET status = $2, "
            "updated_at = now() WHERE op_id = $1",
            op_id, status,
        )


async def get(conn, op_id: str) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        "SELECT * FROM item_reservations WHERE op_id = $1", op_id)
    if row is None:
        return None
    pl = row["payload"]
    if isinstance(pl, str):
        try:
            pl = json.loads(pl)
        except (ValueError, TypeError):
            pl = {}
    return {
        "op_id": row["op_id"],
        "guild_id": row["guild_id"],
        "user_id": row["user_id"],
        "item_id": row["item_id"],
        "kind": row["kind"],
        "status": row["status"],
        "payload": pl or {},
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def pending_reviews(limit: int = 200) -> list[dict[str, Any]]:
    """Резервы в статусе review/reserved для recovery-скана."""
    from storage.db import get_pool
    from storage.economy_ledger import ensure_schema

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        rows = await conn.fetch(
            """
            SELECT * FROM item_reservations
            WHERE status IN ('reserved', 'review')
            ORDER BY created_at
            LIMIT $1
            """,
            int(limit),
        )
    out = []
    for row in rows:
        pl = row["payload"]
        if isinstance(pl, str):
            try:
                pl = json.loads(pl)
            except (ValueError, TypeError):
                pl = {}
        out.append({
            "op_id": row["op_id"],
            "guild_id": row["guild_id"],
            "user_id": row["user_id"],
            "item_id": row["item_id"],
            "kind": row["kind"],
            "status": row["status"],
            "payload": pl or {},
        })
    return out
