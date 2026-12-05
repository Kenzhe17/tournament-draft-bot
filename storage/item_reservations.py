"""Durable item reservations — контракт целостности предметов
(Economy 3.0 hardening, Session 14; Wave II unified с SESSION 15).

Таблица ``item_reservations`` (additive schema, создаётся через
``economy_ledger.ensure_schema``):

    rid        TEXT PK           — identity конкретного резерва
    op_id      TEXT              — parent operation linkage
                                   (одна логическая операция может
                                   держать НЕСКОЛЬКО резервов —
                                   bundle, gift, case)
    guild_id   BIGINT
    user_id    BIGINT            — текущий владелец предмета
    item_id    TEXT
    iid        TEXT              — ownership generation экземпляра
                                   (Wave II: резерв привязан к
                                   конкретному iid, не «любому
                                   item_id»)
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
- ``review`` — неоднозначное состояние → manual review, предмет
  остаётся заблокированным; автоматический retry запрещён.
- ``released`` — резерв доказанно не привёл к мутации, снят
  безопасно (только когда op терминален failed/cancelled или
  предмет доказанно не тронут).

JSON-инвентарь не транзакционен: порядок как у SESSION 15 sell —
сначала durable резерв + финансовый commit, затем JSON-мутация,
затем confirmation. Краш между шагами закрывается recovery
(``services.robbery.recover_pending_robberies`` + shop ops
recovery). ``pending_item_ops`` (SESSION 15) остаётся
compatible query поверх shop_operations — он НЕ создаёт
независимую систему резервирования: authoritative exclusion —
здесь, в item_reservations.
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ("reserved", "review")
TERMINAL_STATUSES = ("committed", "released")


def _dec(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except (ValueError, TypeError):
            return {}
    return v or {}


def _row_to_dict(row) -> dict[str, Any]:
    return {
        "rid": row["rid"],
        "op_id": row["op_id"],
        "guild_id": row["guild_id"],
        "user_id": row["user_id"],
        "item_id": row["item_id"],
        "iid": row["iid"],
        "kind": row["kind"],
        "status": row["status"],
        "payload": _dec(row["payload"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def reserve(
    conn,
    *,
    op_id: str,
    guild_id: int,
    user_id: int,
    item_id: str,
    kind: str,
    payload: dict[str, Any] | None = None,
    rid: str | None = None,
    iid: str | None = None,
) -> str:
    """Зарезервировать предмет внутри текущей транзакции.

    ``rid`` — identity резерва (default ``{op_id}:{item_id}``);
    ``iid`` — ownership generation экземпляра, если известна.
    Возвращает rid. Бросает ``asyncpg.UniqueViolationError`` при
    конфликте: активный резерв того же предмета (другая
    операция) или тот же rid. Вызывающий код решает — обернуть
    в savepoint.
    """
    rid = rid or f"{op_id}:{item_id}"
    await conn.execute(
        """
        INSERT INTO item_reservations
            (rid, op_id, guild_id, user_id, item_id, iid, kind,
             status, payload)
        VALUES ($1, $2, $3, $4, $5, $6, $7, 'reserved', $8::jsonb)
        """,
        rid, op_id, int(guild_id), int(user_id), item_id,
        iid, kind,
        json.dumps(payload or {}, ensure_ascii=False),
    )
    return rid


async def set_status(
    conn,
    op_id: str,
    status: str,
    *,
    rid: str | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    """Перевести статус резерва(ов); payload мёржится (jsonb ||).

    ``rid`` — конкретный резерв; без rid — ВСЕ резервы op_id
    (single-item семантика). Возвращает число затронутых строк —
    0 означает «переход не подтверждён», вызывающий не должен
    считать операцию завершённой.

    B2 CAS-аудит: терминальные статусы ``committed``/``released``
    защищены guard'ом — stale worker не может перезаписать более
    новый терминальный исход (committed→released и обратно
    блокируются). Same-status merge и переходы из
    reserved/review работают как раньше.
    """
    where = "rid = $1" if rid else "op_id = $1"
    key = rid or op_id
    # $N терминального списка: $3 без payload, $4 с payload.
    term_ph = "$4" if payload else "$3"
    merge = ", payload = payload || $3::jsonb" if payload else ""
    args = (
        (key, status, json.dumps(payload, ensure_ascii=False),
         list(TERMINAL_STATUSES))
        if payload else
        (key, status, list(TERMINAL_STATUSES))
    )
    rows = await conn.fetch(
        f"""
        UPDATE item_reservations
        SET status = $2, updated_at = now(){merge}
        WHERE {where}
          AND (status = $2 OR status <> ALL({term_ph}::text[]))
        RETURNING rid
        """,
        *args,
    )
    return len(rows)


async def get(conn, op_id: str) -> dict[str, Any] | None:
    """Первый резерв операции (совместимость single-item API)."""
    rows = await conn.fetch(
        "SELECT * FROM item_reservations WHERE op_id = $1 "
        "ORDER BY created_at LIMIT 1",
        op_id,
    )
    return _row_to_dict(rows[0]) if rows else None


async def get_all(conn, op_id: str) -> list[dict[str, Any]]:
    """Все резервы операции (multi-item/bundle/gift)."""
    rows = await conn.fetch(
        "SELECT * FROM item_reservations WHERE op_id = $1 "
        "ORDER BY created_at",
        op_id,
    )
    return [_row_to_dict(r) for r in rows]


async def get_by_rid(conn, rid: str) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        "SELECT * FROM item_reservations WHERE rid = $1", rid)
    return _row_to_dict(row) if row else None


async def active_for(
    conn,
    *,
    guild_id: int,
    user_id: int,
    item_ids: set[str] | list[str],
) -> list[dict[str, Any]]:
    """Активные резервы (reserved/review) указанных предметов
    у пользователя — authoritative exclusion check."""
    ids = [str(i) for i in item_ids]
    if not ids:
        return []
    rows = await conn.fetch(
        """
        SELECT * FROM item_reservations
        WHERE guild_id = $1 AND user_id = $2
          AND item_id = ANY($3::text[])
          AND status IN ('reserved', 'review')
        """,
        int(guild_id), int(user_id), ids,
    )
    return [_row_to_dict(r) for r in rows]


async def pending_reviews(limit: int = 200,
                          guild_id: int | None = None
                          ) -> list[dict[str, Any]]:
    """Резервы в статусе review/reserved для recovery-скана.

    ``guild_id=None`` — глобальная выборка (recovery/emergency
    semantics, не менять). Фильтр применяется в SQL ДО LIMIT —
    диагностика одного guild не видит и не «съедает» чужие
    строки лимитом."""
    from storage.db import get_pool
    from storage.economy_ledger import ensure_schema

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        if guild_id is None:
            rows = await conn.fetch(
                """
                SELECT * FROM item_reservations
                WHERE status IN ('reserved', 'review')
                ORDER BY created_at
                LIMIT $1
                """,
                int(limit),
            )
        else:
            rows = await conn.fetch(
                """
                SELECT * FROM item_reservations
                WHERE guild_id = $2
                  AND status IN ('reserved', 'review')
                ORDER BY created_at
                LIMIT $1
                """,
                int(limit), int(guild_id),
            )
    return [_row_to_dict(r) for r in rows]
