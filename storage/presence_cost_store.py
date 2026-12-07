"""REP-стоимость смены Presence-оформлений: атомарные durable-операции.

Модель (всё в одной транзакции на общем PostgreSQL):

1. `commit_install` — блокирует строку presence.users FOR UPDATE
   (сериализация между ЛЮБЫМИ процессами, не только per-user asyncio
   lock), авторитетно пересчитывает стоимость по свежим
   first_install_used/last_installed_template_id, списывает REP через
   rep_balance_store.spend_in_tx, создаёт shop_operations op со
   статусом 'charged' и атомарно «клеймит» бесплатную первую установку
   (first_install_used=true до publish — повторное использование
   бесплатной установки исключено).

2. Бот вызывает /api/internal/publish с op_id — сервис пишет
   presence.install_ops attempted→confirmed/failed. Это per-op
   доказательство: last_installed_template_id НЕ используется,
   т.к. пользователь мог уже переключиться дальше.

3. `finish_install` — publish ok → settle 'done'; publish fail →
   refund REP (add_rep_once, идемпотентно) + op 'refunded'/'failed' +
   unclaim first_install_used (если не подтверждена другая установка).

4. `recover_stale` — периодический (cog_load + tasks.loop):
   'charged'/'unknown' старше STALE_AFTER:
     install_ops confirmed → settle done (без повторного списания)
     install_ops failed / отсутствует → refund + unclaim
     install_ops attempted → 'unknown', БЕЗ refund — исход publish
       неопределён, авто-возврат запрещён.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from storage import db as dbmod
from storage import shop_purchase_ops_store as ops_store_mod
from storage.rep_balance_store import rep_balance_store
from services.presence_status_policy import INSTALL_COST_REP

logger = logging.getLogger(__name__)

KIND = "presence_template"
STALE_AFTER_SECONDS = 15 * 60

_ops = ops_store_mod.purchase_ops_store


def new_op_id() -> str:
    return _ops.new_op_id()


async def _ensure_ddl(conn) -> None:
    await _ops._ensure_ddl(conn)
    await rep_balance_store._ensure_ddl(conn)


def _payload(row) -> dict[str, Any]:
    payload = row["payload"] if hasattr(row, "keys") else row.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            payload = {}
    return payload or {}


# ---------------------------------------------------------------- commit


async def commit_install(
    *,
    op_id: str,
    guild_id: int,
    user_id: int,
    discord_id: str,
    template_id: str,
    expected_cost: int,
) -> dict[str, Any]:
    """Атомарно: quote → списание REP → op 'charged' → claim free.

    Возвращает:
      charged         — {cost, claimed_first}; publish можно вызывать
      changed         — фактическая цена > expected_cost: состояние
                        изменилось после показа цены, нужно новое
                        подтверждение. Ничего не списано.
      insufficient_rep— не хватает REP (op помечена failed)
      exists          — op_id уже обработан
      not_connected   — пользователя нет в presence.users
      error           — сбой БД
    """
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _ensure_ddl(conn)
            # FOR UPDATE на presence.users — сериализация всех
            # установок пользователя между процессами.
            row = await conn.fetchrow(
                """SELECT first_install_used, last_installed_template_id
                   FROM presence.users WHERE discord_id=$1 FOR UPDATE""",
                discord_id,
            )
            if row is None:
                return {"status": "not_connected"}
            first_used = bool(row["first_install_used"])
            last_tid = row["last_installed_template_id"]
            # Deferred-выбор того же оформления уже оплачен:
            # install_ops 'deferred' = REP списаны, publish отложен
            # presence-gate'ом до online. last_installed_template_id
            # при этом ещё не обновлён — без этой проверки повторная
            # покупка того же pending-шаблона списывала бы REP дважды.
            try:
                pending_same = await conn.fetchval(
                    """SELECT 1 FROM presence.install_ops
                       WHERE discord_id=$1 AND template_id=$2
                         AND status='deferred' LIMIT 1""",
                    discord_id, template_id,
                )
            except Exception:  # noqa: BLE001
                pending_same = None
            cost = (
                0
                if (not first_used) or last_tid == template_id
                or pending_same
                else INSTALL_COST_REP
            )
            if cost > expected_cost:
                return {"status": "changed", "cost": cost}

            ins = await conn.fetchrow(
                """
                INSERT INTO shop_operations
                    (op_id, guild_id, user_id, kind, item_id, price,
                     status, payload)
                VALUES ($1,$2,$3,$4,$5,0,'reserved',$6::jsonb)
                ON CONFLICT (op_id) DO NOTHING
                RETURNING op_id
                """,
                op_id, guild_id, user_id, KIND, template_id,
                json.dumps(
                    {
                        "discord_id": str(discord_id),
                        "rep_amount": cost,
                        "expected_cost": expected_cost,
                    }
                ),
            )
            if ins is None:
                return {"status": "exists"}

            if cost:
                rep_balance = await rep_balance_store._migrate_and_lock(
                    conn, guild_id, user_id
                )
                if rep_balance < cost:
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
                    return {
                        "status": "insufficient_rep",
                        "balance": rep_balance,
                    }
                await rep_balance_store.spend_in_tx(
                    conn, guild_id, user_id, cost
                )

            # Атомарный claim бесплатной первой установки: до publish
            # первый_install_used уже true — параллельная установка
            # увидит cost=3 и не сможет повторно использовать free.
            claimed_first = False
            if not first_used:
                await conn.execute(
                    """UPDATE presence.users SET first_install_used = true,
                           updated_at = now() WHERE discord_id=$1""",
                    discord_id,
                )
                claimed_first = True

            await conn.execute(
                """
                UPDATE shop_operations
                SET status='charged', updated_at=now(),
                    payload = payload || $2::jsonb
                WHERE op_id=$1
                """,
                op_id,
                json.dumps(
                    {
                        "charged_at": time.time(),
                        "rep_amount": cost,
                        "claimed_first": claimed_first,
                    }
                ),
            )
            return {
                "status": "charged",
                "cost": cost,
                "claimed_first": claimed_first,
            }


# ---------------------------------------------------------------- finish


async def settle(op_id: str, template_id: str) -> None:
    """Publish подтверждён (install_ops confirmed) — операция done."""
    await _ops.set_status(
        op_id, "done", payload={"installed_template_id": template_id}
    )


async def _unclaim_first_install(discord_id: str) -> None:
    """Откат claim'а первой установки после неудачного publish.

    Не трогаем, если за это время подтверждена ДРУГАЯ установка —
    тогда first_install_used=true установлен легитимно.
    """
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE presence.users SET first_install_used = false,
                   updated_at = now()
               WHERE discord_id=$1 AND first_install_used = true
                 AND NOT EXISTS (
                     SELECT 1 FROM presence.install_ops
                     WHERE discord_id=$1
                       AND status IN ('confirmed','deferred'))""",
            discord_id,
        )


async def _install_op_row(op_id: str):
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        try:
            return await conn.fetchrow(
                "SELECT status, template_id FROM presence.install_ops "
                "WHERE op_id=$1",
                op_id,
            )
        except Exception:  # noqa: BLE001
            return None


async def fail_install(
    *,
    op_id: str,
    guild_id: int,
    user_id: int,
    discord_id: str,
    cost: int,
    claimed_first: bool,
) -> None:
    """Publish не удался: refund REP (идемпотентно) + unclaim + статус.

    Исключение: install_ops 'confirmed' — publish фактически прошёл
    на сервере, а ответ потерялся (timeout/обрыв). REP не возвращаем,
    операция завершается как done.
    """
    try:
        iop = await _install_op_row(op_id)
        # 'deferred' — publish отложен presence-gate'ом (offline/
        # недостоверный статус): выбор сохранён, worker опубликует
        # при online. Подтверждённая операция — REP не возвращаем.
        if iop is not None and iop["status"] in ("confirmed", "deferred"):
            await settle(op_id, iop["template_id"])
            return
        if cost:
            await refund(op_id, guild_id, user_id, cost)
        else:
            await _ops.set_status(
                op_id, "failed", payload={"reason": "publish_failed"}
            )
        if claimed_first:
            await _unclaim_first_install(discord_id)
    except Exception:  # noqa: BLE001
        logger.exception("presence install fail-handling failed op=%s", op_id)


async def refund(op_id: str, guild_id: int, user_id: int, rep_amount: int) -> int:
    """Идемпотентный возврат REP за неудавшуюся установку."""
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


# ---------------------------------------------------------------- recovery


async def _install_op_status(op_id: str) -> str | None:
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        try:
            return await conn.fetchval(
                "SELECT status FROM presence.install_ops WHERE op_id=$1",
                op_id,
            )
        except Exception:  # noqa: BLE001
            return None


async def recover_stale() -> dict[str, int]:
    """Периодическое восстановление брошенных операций.

    'charged'/'unknown' старше STALE_AFTER — процесс умер между
    списанием и publish-исходом. Решение ТОЛЬКО по per-op доказательству
    presence.install_ops, никогда по last_installed_template_id:

      confirmed → settle done (publish прошёл — REP не возвращаем)
      failed / нет строки → refund + unclaim (publish не состоялся)
      attempted → 'unknown' без refund — исход неопределён
    """
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await _ensure_ddl(conn)
        rows = await conn.fetch(
            """
            SELECT op_id, guild_id, user_id, item_id, payload
            FROM shop_operations
            WHERE kind=$1 AND status IN ('charged','unknown')
              AND updated_at < now() - ($2 || ' seconds')::interval
            """,
            KIND,
            str(STALE_AFTER_SECONDS),
        )
    stats = {"settled": 0, "refunded": 0, "unknown": 0, "errors": 0}
    for row in rows:
        payload = _payload(row)
        rep_amount = int(payload.get("rep_amount") or 0)
        discord_id = str(payload.get("discord_id") or "")
        claimed_first = bool(payload.get("claimed_first"))
        try:
            op_status = await _install_op_status(row["op_id"])
            if op_status in ("confirmed", "deferred"):
                # confirmed — publish прошёл; deferred — выбор
                # сохранён, активность опубликуется worker'ом при
                # online. В обоих случаях REP не возвращаем.
                await _ops.set_status(
                    row["op_id"], "done",
                    payload={"installed_template_id": row["item_id"],
                             "recovered": True},
                )
                stats["settled"] += 1
            elif op_status == "attempted":
                # Publish мог пройти, ответ потерян — авто-refund
                # запрещён до выяснения результата.
                await _ops.set_status(
                    row["op_id"], "unknown",
                    payload={"reason": "publish_outcome_unknown"},
                )
                logger.warning(
                    "presence rep recovery: op=%s outcome unknown "
                    "(install_ops attempted) — manual review",
                    row["op_id"],
                )
                stats["unknown"] += 1
            else:
                # 'failed' или install_ops отсутствует — publish
                # точно не подтверждён: возврат безопасен.
                if rep_amount:
                    repaid = await rep_balance_store.add_rep_once(
                        int(row["guild_id"]),
                        int(row["user_id"]),
                        rep_amount,
                        f"presencerefund:{row['op_id']}",
                    )
                    stats["refunded"] += 1 if repaid else 0
                    await _ops.set_status(
                        row["op_id"], "refunded",
                        payload={"reason": "recovery_no_confirm"},
                    )
                else:
                    await _ops.set_status(
                        row["op_id"], "failed",
                        payload={"reason": "recovery_no_confirm"},
                    )
                if claimed_first and discord_id:
                    await _unclaim_first_install(discord_id)
        except Exception:  # noqa: BLE001
            stats["errors"] += 1
            logger.exception(
                "presence rep recovery failed op=%s", row["op_id"]
            )
    if any(stats.values()):
        logger.info("presence rep recovery: %s", stats)
    return stats


# ---------------------------------------------------------------- owner ops


async def list_unknown(limit: int = 20) -> list[dict[str, Any]]:
    """Неопределённые/застрявшие операции для ручного разбора владельцем.

    'unknown' — publish outcome неизвестен (install_ops attempted);
    'charged' старше STALE_AFTER — ещё не обработаны recovery.
    """
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await _ensure_ddl(conn)
        rows = await conn.fetch(
            """
            SELECT op_id, guild_id, user_id, item_id, status, payload,
                   updated_at
            FROM shop_operations
            WHERE kind=$1 AND (
                status='unknown'
                OR (status='charged'
                    AND updated_at < now() - ($2 || ' seconds')::interval))
            ORDER BY updated_at ASC
            LIMIT $3
            """,
            KIND,
            str(STALE_AFTER_SECONDS),
            int(limit),
        )
    out = []
    for row in rows:
        p = _payload(row)
        iop = None
        discord_id = str(p.get("discord_id") or "")
        if discord_id or row["op_id"]:
            try:
                async with pool.acquire() as conn:
                    iop = await conn.fetchrow(
                        "SELECT status FROM presence.install_ops WHERE op_id=$1",
                        row["op_id"],
                    )
            except Exception:  # noqa: BLE001
                iop = None
        out.append(
            {
                "op_id": row["op_id"],
                "status": row["status"],
                "install_op": iop["status"] if iop else None,
                "discord_id": discord_id,
                "template_id": row["item_id"],
                "rep_amount": int(p.get("rep_amount") or 0),
                "updated_at": row["updated_at"],
            }
        )
    return out


async def resolve_op(
    op_id: str, action: str, *, actor_id: int
) -> dict[str, Any]:
    """Ручное разрешение неопределённой операции владельцем.

    action='refund' — вернуть REP + unclaim (установка не подтверждена).
    action='settle' — закрыть как done (владелец подтвердил установку
    вручную по факту в Discord).
    Автоматические возвраты при 'attempted' по-прежнему запрещены —
    это осознанное действие администратора.
    """
    if action not in ("refund", "settle"):
        raise ValueError("action must be 'refund' or 'settle'")
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await _ensure_ddl(conn)
        row = await conn.fetchrow(
            """SELECT guild_id, user_id, item_id, status, payload
               FROM shop_operations
               WHERE op_id=$1 AND kind=$2 FOR UPDATE""",
            op_id, KIND,
        )
    if row is None:
        return {"ok": False, "reason": "not_found"}
    if row["status"] not in ("unknown", "charged"):
        return {"ok": False, "reason": f"status_{row['status']}"}
    payload = _payload(row)
    rep_amount = int(payload.get("rep_amount") or 0)
    discord_id = str(payload.get("discord_id") or "")
    claimed_first = bool(payload.get("claimed_first"))

    if action == "settle":
        await _ops.set_status(
            op_id, "done",
            payload={
                "installed_template_id": row["item_id"],
                "resolved_by": int(actor_id),
                "resolved": "manual_settle",
            },
        )
        logger.warning(
            "presence rep op %s manually settled by %s", op_id, actor_id
        )
        return {"ok": True, "action": "settle"}

    if rep_amount:
        repaid = await rep_balance_store.add_rep_once(
            int(row["guild_id"]),
            int(row["user_id"]),
            rep_amount,
            f"presencerefund:{op_id}",
        )
    else:
        repaid = 0
    await _ops.set_status(
        op_id, "refunded",
        payload={
            "reason": "manual_refund",
            "resolved_by": int(actor_id),
            "refund_rep": int(repaid or 0),
        },
    )
    if claimed_first and discord_id:
        await _unclaim_first_install(discord_id)
    logger.warning(
        "presence rep op %s manually refunded by %s (rep=%s)",
        op_id, actor_id, repaid,
    )
    return {"ok": True, "action": "refund", "rep_repaid": int(repaid or 0)}
