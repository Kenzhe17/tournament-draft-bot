"""Economy 3.0 — атомарные денежные операции (Session 14).

Все операции здесь работают на ОДНОМ соединении PostgreSQL внутри
одной транзакции: проверка → списание → начисление → журнал →
фиксация op. Частичного выполнения не существует — сбой любой
части откатывает всё.

Инварианты (наследованы из user_balance_store, не изменены):
- баланс не бывает отрицательным и не превышает
  HARD_BALANCE_LIMIT (CHECK в БД — последний рубеж);
- не-гарантированные кредиты ограничены _max_balance() /
  SAFE_BALANCE_CAP (blackjack payout guarantee);
- decay применяется по тем же правилам, что и в
  UserBalanceStore (user_decay_marks внутри той же tx).

JSON-fallback (без PG): операции отклоняются ошибкой — финансовая
операция без транзакционной БД не выполняется «наполовину».
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from storage.economy_ledger import (
    begin_op,
    ensure_schema,
    finish_op,
    get_op,
    record_tx,
)

logger = logging.getLogger(__name__)

MIN_TRANSFER_AMOUNT = 100  # действующий минимум /economy pay
TRANSFER_FEE_PERCENT = 0.1  # действующая комиссия 10% — не изменена
BANK_DEPOSIT_FEE_PERCENT = 0.05  # действующая комиссия депозита


class EconomyError(ValueError):
    """Ожидаемая ошибка финансовой операции (понятная пользователю)."""


class EconomyOpDuplicate(Exception):
    """op_id уже исполнен — повторный вызов не должен менять баланс.

    ``result`` — сохранённый результат первой операции.
    """

    def __init__(self, result: dict[str, Any]):
        super().__init__("duplicate economy op")
        self.result = result


class EconomyOpStateError(Exception):
    """Операция в недопустимом статусе (cancelled/failed/чужая)."""


def new_op_id(prefix: str) -> str:
    # Разделитель "_": op_id встраивается в custom_id кнопок
    # подтверждения (views/economy_view.py, шаблон T_OP) — ":" там
    # запрещён.
    return f"{prefix}_{uuid.uuid4().hex}"


# ---------------------------------------------------------------------------
# Низкоуровневые helpers — те же примитивы, что в UserBalanceStore,
# но на переданном conn (одна транзакция на всю операцию).
# ---------------------------------------------------------------------------

async def _cash_balance(conn, guild_id: int, user_id: int) -> int:
    """Баланс с decay внутри tx. Строка уже должна быть залочена."""
    from storage.user_balance_store import UserBalanceStore

    await UserBalanceStore._ensure_row(conn, guild_id, user_id)
    row = await conn.fetchrow(
        "SELECT balance FROM user_balance "
        "WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
        guild_id, user_id,
    )
    return await UserBalanceStore._apply_decay(
        conn, guild_id, user_id, row["balance"])


async def _set_cash(conn, guild_id: int, user_id: int, balance: int) -> None:
    await conn.execute(
        "UPDATE user_balance SET balance = $1 "
        "WHERE guild_id = $2 AND user_id = $3",
        balance, guild_id, user_id,
    )


async def _credit_cash(
    conn, guild_id: int, user_id: int, amount: int
) -> tuple[int, int]:
    """Начислить с cap-правилами UserBalanceStore.add_balance.

    Возвращает (начислено_фактически, новый_баланс).
    """
    from storage.user_balance_store import (
        UserBalanceStore, _max_balance)

    balance = await _cash_balance(conn, guild_id, user_id)
    add = min(amount, max(0, _max_balance() - balance))
    new_balance = balance + add
    await _set_cash(conn, guild_id, user_id, new_balance)
    return add, new_balance


async def _bank_balance(conn, guild_id: int, user_id: int) -> int:
    await conn.execute(
        """
        INSERT INTO user_bank (guild_id, user_id, bank_balance)
        VALUES ($1, $2, 0)
        ON CONFLICT (guild_id, user_id) DO NOTHING
        """,
        guild_id, user_id,
    )
    row = await conn.fetchrow(
        "SELECT bank_balance FROM user_bank "
        "WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
        guild_id, user_id,
    )
    return int(row["bank_balance"]) if row else 0


async def _set_bank(
    conn, guild_id: int, user_id: int, balance: int
) -> None:
    await conn.execute(
        "UPDATE user_bank SET bank_balance = $1 "
        "WHERE guild_id = $2 AND user_id = $3",
        balance, guild_id, user_id,
    )


async def _pool():
    from storage.db import get_pool

    return await get_pool()


# ---------------------------------------------------------------------------
# Банк 3.0 — атомарный move wallet <-> bank
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BankMoveResult:
    op_id: str
    direction: str          # "deposit" | "withdraw"
    requested: int
    moved: int              # deposit: сколько ушло из кошелька;
                            # withdraw: сколько зачислено на кошелёк
    fee: int
    cash: int
    bank: int
    bank_limit: int


async def bank_move(
    guild_id: int,
    user_id: int,
    direction: str,
    amount: int | None,
    *,
    bank_limit: int,
    op_id: str | None = None,
) -> BankMoveResult:
    """Атомарно переместить монеты кошелёк <-> сейф.

    ``amount=None`` — 'all' (весь доступный остаток соответствующей
    стороны). ``bank_limit`` — лимит сейфа по уровню игрока
    (вычисляется вызывающим из player_stats, как раньше).

    Правила сохранены без изменений: депозит — комиссия 5% (ceil),
    зачисляется min(запрошенное, свободное место); снятие — без
    комиссии, не более остатка сейфа.
    """
    if direction not in ("deposit", "withdraw"):
        raise EconomyError("Неизвестная операция банка.")

    op_id = op_id or new_op_id("bank")
    pool = await _pool()
    async with pool.acquire() as conn:
        # DDL в autocommit ДО транзакции: закоммиченные таблицы
        # не откатятся вместе с операцией, а CREATE INDEX внутри
        # tx deadlock'ил бы конкурентные INSERT'ы.
        await ensure_schema(conn)
        async with conn.transaction():
            fresh = await begin_op(
                conn, op_id, guild_id=guild_id, kind=f"bank_{direction}",
                actor_id=user_id,
                payload={"direction": direction,
                         "amount": amount, "bank_limit": bank_limit},
            )
            if not fresh:
                existing = await get_op(conn, op_id)
                if existing is None:
                    raise EconomyOpStateError(
                        f"bank op {op_id} missing after conflict")
                # F1 (PR #97 divergent-op-id): done-оп с тем же
                # op_id — duplicate ТОЛЬКО при полном совпадении
                # идентичности запроса. Чужие параметры под тем же
                # идентификатором → fail closed, без повторного
                # финансового эффекта.
                _verify_bank_op_identity(
                    existing, guild_id=guild_id, user_id=user_id,
                    direction=direction, amount=amount,
                    bank_limit=bank_limit)
                if existing["status"] == "done":
                    raise EconomyOpDuplicate(existing["result"] or {})
                raise EconomyOpStateError(
                    f"bank op {op_id} status={existing['status']}")

            if direction == "deposit":
                result = await _bank_deposit_tx(
                    conn, guild_id, user_id, amount, bank_limit)
            else:
                result = await _bank_withdraw_tx(
                    conn, guild_id, user_id, amount, bank_limit)

            await record_tx(
                conn, op_id=op_id, guild_id=guild_id, user_id=user_id,
                kind=f"bank_{direction}",
                amount=result.cash_delta,
                meta={
                    "direction": direction,
                    "requested": result.requested,
                    "moved": result.moved,
                    "fee": result.fee,
                    "bank_delta": result.bank_delta,
                    "bank_limit": result.bank_limit,
                },
            )
            payload = {
                "op_id": op_id,
                "direction": direction,
                "requested": result.requested,
                "moved": result.moved,
                "fee": result.fee,
                "cash": result.cash,
                "bank": result.bank,
                "bank_limit": result.bank_limit,
            }
            await finish_op(
                conn, op_id, status="done", result=payload)
            return BankMoveResult(**payload)


def _verify_bank_op_identity(
    op: dict, *, guild_id: int, user_id: int, direction: str,
    amount: int | None, bank_limit: int,
) -> None:
    """F1: полная проверка идентичности повторного bank_op.

    Сверяет guild, actor, kind, direction, requested amount и
    bank_limit с сохранённым payload. Любое расхождение →
    EconomyOpStateError (fail closed) — divergent reuse того же
    op_id никогда не возвращает чужой результат и не выполняет
    вторую финансовую операцию.
    """
    from storage.economy_ledger import _jsonb

    if int(op.get("guild_id") or 0) != int(guild_id):
        raise EconomyOpStateError("bank op из другого сервера.")
    if int(op.get("actor_id") or 0) != int(user_id):
        raise EconomyOpStateError("bank op другого пользователя.")
    expected_kind = f"bank_{direction}"
    if op.get("kind") != expected_kind:
        raise EconomyOpStateError("bank op другого вида.")
    payload = _jsonb(op.get("payload"))
    if payload.get("direction") != direction:
        raise EconomyOpStateError("bank op другого направления.")
    if payload.get("amount") != amount:
        raise EconomyOpStateError("bank op с другой суммой.")
    if payload.get("bank_limit") != bank_limit:
        raise EconomyOpStateError("bank op с другим лимитом.")


@dataclass
class _MoveOutcome:
    requested: int
    moved: int
    fee: int
    cash_delta: int      # знаковое изменение user_balance
    bank_delta: int      # знаковое изменение user_bank
    cash: int
    bank: int
    bank_limit: int


async def _bank_deposit_tx(
    conn, guild_id: int, user_id: int,
    amount: int | None, bank_limit: int,
) -> _MoveOutcome:
    cash = await _cash_balance(conn, guild_id, user_id)
    bank = await _bank_balance(conn, guild_id, user_id)

    if amount is None:  # 'all'
        requested = cash
    else:
        requested = int(amount)
    if requested <= 0:
        raise EconomyError("Сумма должна быть больше нуля.")
    if requested > cash:
        raise EconomyError(
            "Недостаточно средств: на руках нет запрошенной суммы.")

    space_left = bank_limit - bank
    if space_left <= 0:
        raise EconomyError(
            "Сейф переполнен: лимит исчерпан, повысьте уровень.")

    actual = min(requested, space_left)
    fee = (actual * 5 + 99) // 100  # ceil(5%) — как было
    net = actual - fee

    await _set_cash(conn, guild_id, user_id, cash - actual)
    await _set_bank(conn, guild_id, user_id, bank + net)

    return _MoveOutcome(
        requested=requested, moved=actual, fee=fee,
        cash_delta=-actual, bank_delta=net,
        cash=cash - actual, bank=bank + net, bank_limit=bank_limit)


async def _bank_withdraw_tx(
    conn, guild_id: int, user_id: int,
    amount: int | None, bank_limit: int,
) -> _MoveOutcome:
    bank = await _bank_balance(conn, guild_id, user_id)
    cash = await _cash_balance(conn, guild_id, user_id)

    if bank <= 0:
        raise EconomyError("В сейфе нет средств для вывода.")
    requested = bank if amount is None else int(amount)
    if requested <= 0:
        raise EconomyError("Сумма должна быть больше нуля.")
    if requested > bank:
        raise EconomyError("В сейфе нет запрошенной суммы.")

    # Кредит на кошелёк — с cap-правилами add_balance (не может
    # обрезать уже превышающий cap баланс). Сейф уменьшается на
    # фактически зачисленную сумму — иначе cap-clip сжигал бы
    # монеты (списание полное, кредит урезан).
    balance = await _cash_balance(conn, guild_id, user_id)
    from storage.user_balance_store import _max_balance
    cap = _max_balance()
    if balance >= cap:
        new_cash = balance + requested
    else:
        new_cash = min(balance + requested, cap)
    credited = new_cash - balance
    if credited <= 0:
        raise EconomyError(
            "Кошелёк переполнен: зачисление невозможно, "
            "освободите место.")
    await _set_cash(conn, guild_id, user_id, new_cash)
    await _set_bank(conn, guild_id, user_id, bank - credited)

    return _MoveOutcome(
        requested=requested, moved=credited, fee=0,
        cash_delta=credited, bank_delta=-credited,
        cash=new_cash, bank=bank - credited, bank_limit=bank_limit)


# ---------------------------------------------------------------------------
# Переводы — pending op + идемпотентное исполнение
# ---------------------------------------------------------------------------

async def create_transfer_op(
    *,
    guild_id: int,
    from_user: int,
    to_user: int,
    amount: int,
) -> str:
    """Создать pending-операцию перевода (карточка подтверждения).

    Возвращает op_id для custom_id кнопки подтверждения.
    """
    fee = int(amount * TRANSFER_FEE_PERCENT)
    op_id = new_op_id("pay")
    pool = await _pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        async with conn.transaction():
            await begin_op(
                conn, op_id, guild_id=guild_id, kind="transfer",
                actor_id=from_user,
                payload={
                    "from_user": from_user, "to_user": to_user,
                    "amount": amount, "fee": fee,
                },
            )
    return op_id


async def cancel_transfer_op(
    op_id: str, *, actor_id: int, guild_id: int,
) -> bool:
    pool = await _pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM economy_ops_v2 WHERE op_id = $1 FOR UPDATE",
                op_id)
            if row is None or row["kind"] != "transfer":
                return False
            if int(row["guild_id"]) != int(guild_id):
                return False
            if int(row["actor_id"]) != int(actor_id):
                return False
            if row["status"] != "pending":
                return False
            await finish_op(conn, op_id, status="cancelled")
            return True


@dataclass(frozen=True)
class TransferResult:
    op_id: str
    amount: int
    fee: int
    total_deducted: int
    from_balance: int
    to_balance: int
    receiver_credit: int = 0  # фактически зачислено (≤ amount)


async def execute_transfer_op(
    op_id: str,
    *,
    guild_id: int,
    actor_id: int,
) -> TransferResult:
    """Исполнить pending-перевод атомарно и идемпотентно.

    Проверки перед settlement (все — внутри tx на авторитетном
    состоянии): op существует, kind=transfer, actor/guild совпадают,
    status=pending, параметры не подменены. Балансовые правила —
    те же, что у UserBalanceStore.transfer_balance (decay, cap,
    SAFE_BALANCE_CAP, self-transfer запрещён).

    Повторный вызов с тем же op_id возвращает сохранённый
    TransferResult через EconomyOpDuplicate — баланс не меняется.
    """
    pool = await _pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        async with conn.transaction():
            op = await conn.fetchrow(
                "SELECT * FROM economy_ops_v2 WHERE op_id = $1 FOR UPDATE",
                op_id)
            if op is None or op["kind"] != "transfer":
                raise EconomyOpStateError("Операция не найдена.")
            if int(op["guild_id"]) != int(guild_id):
                raise EconomyOpStateError("Операция из другого сервера.")
            if int(op["actor_id"]) != int(actor_id):
                raise EconomyOpStateError(
                    "Подтвердить перевод может только отправитель.")
            if op["status"] == "done":
                from storage.economy_ledger import _jsonb
                stored = _jsonb(op["result"])
                raise EconomyOpDuplicate({
                    "op_id": op_id,
                    "amount": int(stored.get("amount", 0)),
                    "fee": int(stored.get("fee", 0)),
                    "total_deducted": int(
                        stored.get("total_deducted", 0)),
                    "from_balance": int(
                        stored.get("from_balance", 0)),
                    "to_balance": int(stored.get("to_balance", 0)),
                    "receiver_credit": int(
                        stored.get("receiver_credit", 0)),
                })
            if op["status"] != "pending":
                raise EconomyOpStateError(
                    f"Операция уже {op['status']}.")

            from storage.economy_ledger import _jsonb
            payload = _jsonb(op["payload"])
            from_user = int(payload.get("from_user") or 0)
            to_user = int(payload.get("to_user") or 0)
            amount = int(payload.get("amount") or 0)
            fee = int(payload.get("fee") or 0)
            total = amount + fee

            if from_user != actor_id:
                raise EconomyOpStateError("Нарушение параметров операции.")
            if to_user == from_user:
                raise EconomyError("Нельзя передать монеты самому себе.")
            if amount < MIN_TRANSFER_AMOUNT:
                raise EconomyError(
                    f"Минимальная сумма перевода: {MIN_TRANSFER_AMOUNT}.")

            # Авторитетная eligibility-проверка внутри execution
            # contract: действующая политика — обе стороны должны
            # иметь >= 1 завершённую игру (player_stats.games).
            # Недоступность таблицы → ошибка → tx rollback → op
            # остаётся pending (fail-closed, не «успех без проверки»).
            for uid in (from_user, to_user):
                games = await conn.fetchval(
                    "SELECT games FROM player_stats "
                    "WHERE guild_id = $1 AND user_id = $2",
                    guild_id, uid)
                if games is None or int(games) < 1:
                    raise EconomyError(
                        "Перевод доступен только игрокам "
                        "с завершёнными играми.")

            # Lock order: оба user_balance FOR UPDATE в стабильном
            # порядке user_id — без deadlock при встречных переводах.
            first, second = sorted(
                [(guild_id, from_user), (guild_id, to_user)],
                key=lambda t: t[1])
            for g, u in (first, second):
                await _cash_balance(conn, g, u)

            sender_balance = await _cash_balance(conn, guild_id, from_user)
            if sender_balance < total:
                raise EconomyError(
                    "Недостаточно средств для перевода "
                    f"(нужно {total} с учётом комиссии {fee}).")

            receiver_balance = await _cash_balance(conn, guild_id, to_user)
            from storage.user_balance_store import _max_balance, SAFE_BALANCE_CAP
            cap = _max_balance()
            if receiver_balance >= cap:
                receiver_new = receiver_balance + amount
            else:
                receiver_new = min(receiver_balance + amount, cap)
            if receiver_new > SAFE_BALANCE_CAP:
                raise EconomyError(
                    "Перевод отклонён: получатель достигнет лимита "
                    "баланса.")

            await _set_cash(
                conn, guild_id, from_user, sender_balance - total)
            await _set_cash(
                conn, guild_id, to_user, receiver_new)

            # Фактически зачисленная получателю сумма (может быть
            # меньше amount при cap-clip) — журнал и receipt
            # обязаны показывать реальное движение, а не запрошенное.
            receiver_credit = receiver_new - receiver_balance

            result = {
                "op_id": op_id,
                "amount": amount,
                "fee": fee,
                "total_deducted": total,
                "from_balance": sender_balance - total,
                "to_balance": receiver_new,
                "to_user": to_user,
                "receiver_credit": receiver_credit,
            }
            await record_tx(
                conn, op_id=op_id, guild_id=guild_id,
                user_id=from_user, kind="transfer", amount=-total,
                counterparty_id=to_user,
                meta={"fee": fee, "amount": amount})
            await record_tx(
                conn, op_id=op_id, guild_id=guild_id,
                user_id=to_user, kind="transfer",
                amount=receiver_credit,
                counterparty_id=from_user,
                meta={"fee": fee, "gross_amount": amount,
                      "cap_clipped": receiver_credit != amount})
            await finish_op(conn, op_id, status="done", result=result)
            return TransferResult(**{k: result[k] for k in (
                "op_id", "amount", "fee", "total_deducted",
                "from_balance", "to_balance", "receiver_credit")})
