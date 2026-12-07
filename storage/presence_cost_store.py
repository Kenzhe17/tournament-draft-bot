"""REP-стоимость смены Presence-оформлений: durable-операции и возвраты.

Журнал — существующий `shop_operations` (kind='presence_template',
rep_amount в payload) — тот же источник истины, что и REP-покупки.
Списание REP — через rep_balance_store.spend_in_tx внутри одной
транзакции с переводом операции reserved→charged: либо всё, либо
ничего. Возвраты идемпотентны через rep_balance_store.add_rep_once
с grant_key `presencerefund:{op_id}`.

Строка 'charged' старше STALE_AFTER без settle — признак падения
между списанием и publish: recover_stale() возвращает REP один раз.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from storage import db as dbmod
from storage import shop_purchase_ops_store as ops_store_mod
from storage.rep_balance_store import rep_balance_store

logger = logging.getLogger(__name__)

KIND = "presence_template"
STALE_AFTER_SECONDS = 15 * 60

_ops = ops_store_mod.purchase_ops_store


def new_op_id() -> str:
    return _ops.new_op_id()


async def _ensure_ddl(conn) -> None:
    await _ops._ensure_ddl(conn)
    await rep_balance_store._ensure_ddl(conn)


async def create_op(
    op_id: str,
    guild_id: int,
    user_id: int,
    discord_id: str,
    template_id: str,
    rep_amount: int,
) -> None:
    """Операция reserved — идемпотентно по op_id."""
    await _ops.create(
        op_id,
        guild_id,
        user_id,
        KIND,
        template_id,
        0,
        payload={"discord_id": str(discord_id), "rep_amount": int(rep_amount)},
        rep_amount=rep_amount,
    )


async def charge_rep(
    op_id: str, guild_id: int, user_id: int, rep_amount: int
) -> str:
    """Атомарно списать REP и перевести op reserved→charged.

    «charged» / «insufficient_rep» / «exists» (op уже charged/done —
    повторная обработка, двойного списания нет) / «missing» / «error».
    """
    if rep_amount <= 0:
        return "charged"
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _ensure_ddl(conn)
            op_row = await conn.fetchrow(
                "SELECT status FROM shop_operations WHERE op_id=$1 FOR UPDATE",
                op_id,
            )
            if op_row is None:
                return "missing"
            if op_row["status"] != "reserved":
                return "exists"
            rep_balance = await rep_balance_store._migrate_and_lock(
                conn, guild_id, user_id
            )
            if rep_balance < rep_amount:
                await conn.execute(
                    """
                    UPDATE shop_operations
                    SET status='failed', updated_at=now(),
                        payload = payload ||
                            '{"reason":"insufficient_rep"}'::jsonb
                    WHERE op_id=$1
                    """,
                    op_id,
                )
                return "insufficient_rep"
            await rep_balance_store.spend_in_tx(
                conn, guild_id, user_id, rep_amount
            )
            await conn.execute(
                """
                UPDATE shop_operations
                SET status='charged', updated_at=now(),
                    payload = payload || $2::jsonb
                WHERE op_id=$1
                """,
                op_id,
                json.dumps({"charged_at": time.time()}),
            )
            return "charged"


async def settle(op_id: str, template_id: str) -> None:
    """Publish подтверждён — операция завершена."""
    await _ops.set_status(
        op_id, "done", payload={"installed_template_id": template_id}
    )


async def refund(op_id: str, guild_id: int, user_id: int, rep_amount: int) -> int:
    """Идемпотентный возврат REP за неудавшуюся установку.

    Возвращает фактически возвращённую сумму (0 при повторе).
    """
    if rep_amount <= 0:
        return 0
    repaid = await rep_balance_store.add_rep_once(
        guild_id, user_id, rep_amount, f"presencerefund:{op_id}"
    )
    if repaid:
        await _ops.set_status(
            op_id, "refunded",
            payload={"refund_rep": int(repaid), "reason": "publish_failed"},
        )
    return int(repaid or 0)


async def recover_stale() -> int:
    """Вернуть REP по charged-операциям, брошенным при падении.

    'charged' старше STALE_AFTER без 'done'/'refunded' — процесс
    умер между списанием и publish-исходом. add_rep_once делает
    возврат идемпотентным: повторный запуск безопасен.
    """
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await _ensure_ddl(conn)
        rows = await conn.fetch(
            """
            SELECT op_id, guild_id, user_id, item_id, payload
            FROM shop_operations
            WHERE kind=$1 AND status='charged'
              AND updated_at < now() - ($2 || ' seconds')::interval
            """,
            KIND,
            str(STALE_AFTER_SECONDS),
        )
    restored = 0
    settled = 0
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {}
        payload = payload or {}
        rep_amount = int(payload.get("rep_amount") or 0)
        discord_id = str(payload.get("discord_id") or "")
        try:
            # Тот же Postgres: если установка реально прошла до падения
            # процесса — закрываем операцию, REP не возвращаем.
            if discord_id:
                installed = None
                try:
                    pool = await dbmod.get_pool()
                    async with pool.acquire() as conn:
                        installed = await conn.fetchrow(
                            """SELECT last_installed_template_id
                               FROM presence.users WHERE discord_id=$1""",
                            discord_id,
                        )
                except Exception:  # noqa: BLE001
                    installed = None
                if (
                    installed is not None
                    and installed["last_installed_template_id"] == row["item_id"]
                ):
                    await _ops.set_status(
                        row["op_id"], "done",
                        payload={"installed_template_id": row["item_id"],
                                 "recovered": True},
                    )
                    settled += 1
                    continue
            repaid = await refund(
                row["op_id"], row["guild_id"], row["user_id"], rep_amount
            )
            restored += 1 if repaid else 0
        except Exception:  # noqa: BLE001
            logger.exception("presence rep recovery failed op=%s", row["op_id"])
    if restored or settled:
        logger.info(
            "presence rep recovery: %s refunded, %s settled", restored, settled
        )
    return restored
