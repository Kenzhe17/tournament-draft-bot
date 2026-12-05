"""Хранилище баланса банковского сейфа пользователей.

Ledger 1.0: все DB-мутации выполняются в одной транзакции с
SELECT ... FOR UPDATE и пишут строку economy_ledger (account='bank')
в той же транзакции — read-modify-write гонки исключены, журнал и
баланс коммитятся атомарно. JSON-fallback (single-process dev)
остаётся без журнала.
"""

import os
import json
from pathlib import Path
from typing import Optional

from config import DATA_DIR
from storage.db import get_pool
from storage.json_atomic import atomic_write_json
from storage import economy_ledger as el


async def _ensure_bank_row(conn, guild_id: int, user_id: int, *,
                           open_op_id: str | None = None) -> bool:
    """Create the user_bank row if missing — THE single creation path.

    Returns True iff this call created the row. When `open_op_id` is
    given, creation is journaled as an 'opening' 0->0 baseline entry
    in the same transaction — every creation path must pass it so no
    bank account can appear without provable zero-baseline history.
    """
    ins = await conn.fetchrow(
        "INSERT INTO user_bank (guild_id, user_id, bank_balance)"
        " VALUES ($1, $2, 0)"
        " ON CONFLICT (guild_id, user_id) DO NOTHING"
        " RETURNING guild_id",
        guild_id, user_id)
    if ins is not None and open_op_id:
        await el.record(
            conn, operation_id=f"{open_op_id}:bankopen",
            tx_id=f"tx:{open_op_id}", guild_id=guild_id,
            user_id=user_id, account="bank", amount=0,
            balance_before=0, balance_after=0, op_type="opening",
            source="user_bank_store.ensure_account")
    return ins is not None


class UserBankStore:
    """Хранилище баланса банковского сейфа."""

    def __init__(self):
        self._db_mode = bool(os.getenv("DATABASE_URL"))
        self._data_file = DATA_DIR / "user_bank.json"
        self._data = {}

        if not self._db_mode:
            self._load_from_file()

    def _load_from_file(self) -> None:
        """Загрузить данные из JSON файла."""
        if self._data_file.exists():
            try:
                with open(self._data_file, "r", encoding="utf-8") as f:
                    self._data = json.load(f)
            except (json.JSONDecodeError, IOError):
                self._data = {}

    def _save_to_file(self) -> None:
        """Сохранить данные в JSON файл."""
        self._data_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._data_file, self._data)

    def _get_key(self, guild_id: int, user_id: int) -> str:
        """Получить ключ для хранения."""
        return f"{guild_id}:{user_id}"

    async def get_bank_balance(self, guild_id: int, user_id: int) -> int:
        """Получить баланс в сейфе."""
        if self._db_mode:
            pool = await get_pool()
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT bank_balance FROM user_bank WHERE guild_id = $1 AND user_id = $2",
                    guild_id, user_id
                )
                return row["bank_balance"] if row else 0
        else:
            key = self._get_key(guild_id, user_id)
            return self._data.get(key, 0)

    @staticmethod
    def _check_balance(balance: int) -> None:
        """Валидация до выбора ветки БД/JSON — общая для всех путей."""
        if not isinstance(balance, int) or isinstance(balance, bool) \
                or balance < 0:
            raise ValueError("balance must be a non-negative integer")

    @staticmethod
    def _check_amount(amount: int) -> None:
        if not isinstance(amount, int) or isinstance(amount, bool) \
                or amount <= 0:
            raise ValueError("amount must be a positive integer")

    async def set_bank_balance(
        self, guild_id: int, user_id: int, balance: int, *,
        ledger: Optional[dict] = None,
    ) -> None:
        """Установить баланс в сейфе (tx + FOR UPDATE + ledger)."""
        self._check_balance(balance)
        if self._db_mode:
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    spec = dict(ledger or {})
                    spec.setdefault("operation_id",
                                    el.new_operation_id())
                    # ensure-row -> FOR UPDATE: конкурентные первые
                    # операции не теряют обновления (upsert сам по себе
                    # не защищает read-modify-write).
                    await _ensure_bank_row(
                        conn, guild_id, user_id,
                        open_op_id=spec["operation_id"])
                    row = await conn.fetchrow(
                        "SELECT bank_balance FROM user_bank"
                        " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                        guild_id, user_id)
                    before = int(row["bank_balance"])
                    await conn.execute(
                        """
                        INSERT INTO user_bank (guild_id, user_id, bank_balance)
                        VALUES ($1, $2, $3)
                        ON CONFLICT (guild_id, user_id) DO UPDATE SET bank_balance = $3
                        """,
                        guild_id, user_id, balance
                    )
                    if balance != before:
                        spec.setdefault("op_type", "adjust")
                        spec.setdefault("source", "user_bank_store.set")
                        await el.record(
                            conn, guild_id=guild_id, user_id=user_id,
                            account="bank", amount=balance - before,
                            balance_before=before, balance_after=balance,
                            **spec)
        else:
            key = self._get_key(guild_id, user_id)
            self._data[key] = balance
            self._save_to_file()

    async def add_to_bank(
        self, guild_id: int, user_id: int, amount: int, *,
        ledger: Optional[dict] = None,
    ) -> int:
        """Добавить монеты в сейф. Возвращает новый баланс."""
        self._check_amount(amount)
        if self._db_mode:
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    spec = dict(ledger or {})
                    spec.setdefault("operation_id",
                                    el.new_operation_id())
                    await _ensure_bank_row(
                        conn, guild_id, user_id,
                        open_op_id=spec["operation_id"])
                    row = await conn.fetchrow(
                        "SELECT bank_balance FROM user_bank"
                        " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                        guild_id, user_id)
                    before = int(row["bank_balance"])
                    after = before + amount
                    await conn.execute(
                        """
                        INSERT INTO user_bank (guild_id, user_id, bank_balance)
                        VALUES ($1, $2, $3)
                        ON CONFLICT (guild_id, user_id) DO UPDATE SET bank_balance = $3
                        """,
                        guild_id, user_id, after
                    )
                    if amount:
                        spec.setdefault("op_type", "adjust")
                        spec.setdefault("source", "user_bank_store.add")
                        await el.record(
                            conn, guild_id=guild_id, user_id=user_id,
                            account="bank", amount=amount,
                            balance_before=before, balance_after=after,
                            **spec)
                    return after
        current = await self.get_bank_balance(guild_id, user_id)
        new = current + amount
        await self.set_bank_balance(guild_id, user_id, new)
        return new

    async def subtract_from_bank(
        self, guild_id: int, user_id: int, amount: int, *,
        ledger: Optional[dict] = None,
    ) -> int:
        """Вычесть монеты из сейфа. Возвращает новый баланс."""
        self._check_amount(amount)
        if self._db_mode:
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    spec = dict(ledger or {})
                    spec.setdefault("operation_id",
                                    el.new_operation_id())
                    await _ensure_bank_row(
                        conn, guild_id, user_id,
                        open_op_id=spec["operation_id"])
                    row = await conn.fetchrow(
                        "SELECT bank_balance FROM user_bank"
                        " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                        guild_id, user_id)
                    before = int(row["bank_balance"])
                    after = max(0, before - amount)
                    await conn.execute(
                        """
                        INSERT INTO user_bank (guild_id, user_id, bank_balance)
                        VALUES ($1, $2, $3)
                        ON CONFLICT (guild_id, user_id) DO UPDATE SET bank_balance = $3
                        """,
                        guild_id, user_id, after
                    )
                    delta = after - before
                    if delta:
                        spec.setdefault("op_type", "adjust")
                        spec.setdefault("source", "user_bank_store.sub")
                        await el.record(
                            conn, guild_id=guild_id, user_id=user_id,
                            account="bank", amount=delta,
                            balance_before=before, balance_after=after,
                            **spec)
                    return after
        current = await self.get_bank_balance(guild_id, user_id)
        new = max(0, current - amount)
        await self.set_bank_balance(guild_id, user_id, new)
        return new


    # ------------------------------------------------------------------
    # Атомарные операции кошелёк <-> сейф (Track A hotfix)
    #
    # Одна PG-транзакция на обе ноги. Детерминированный lock-order:
    # ВСЕГДА сначала user_balance, затем user_bank — deadlock между
    # deposit/withdraw одного игрока исключён. Валидация сумм на
    # уровне storage (amount > 0, лимит сейфа, wallet cap).
    # Идемпотентность: bank_ops(op_id) — replay возвращает результат.
    # ------------------------------------------------------------------

    _BANK_OPS_DDL = """
    CREATE TABLE IF NOT EXISTS bank_ops (
        op_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        guild_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        request JSONB,
        result JSONB NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    ALTER TABLE bank_ops
        ADD COLUMN IF NOT EXISTS request JSONB
    """

    @classmethod
    async def _op_begin(cls, conn, op_id: str, kind: str,
                        guild_id: int, user_id: int,
                        request: dict):
        """Зарезервировать op_id до мутаций. None — op новый;
        dict — идентичный replay (status='duplicate', без новых
        мутаций); расходящийся reuse -> RuntimeError (fail closed).
        Проверяются kind, guild, user И fingerprint запроса."""
        req = json.loads(json.dumps(request, default=list))
        ins = await conn.fetchrow(
            """
            INSERT INTO bank_ops
                (op_id, kind, guild_id, user_id, request, result)
            VALUES ($1,$2,$3,$4,$5::jsonb,'{}'::jsonb)
            ON CONFLICT (op_id) DO NOTHING RETURNING op_id
            """, op_id, kind, guild_id, user_id, json.dumps(req))
        if ins is not None:
            return None
        row = await conn.fetchrow(
            "SELECT kind, guild_id, user_id, request, result"
            " FROM bank_ops WHERE op_id=$1", op_id)
        if row is None:
            return None
        prev_req = row["request"]
        if isinstance(prev_req, str):
            prev_req = json.loads(prev_req)
        prev_req = prev_req or {}
        res = row["result"]
        if isinstance(res, str):
            res = json.loads(res)
        same = (
            row["kind"] == kind
            and int(row["guild_id"]) == int(guild_id)
            and int(row["user_id"]) == int(user_id)
            and prev_req == req
        )
        if not same:
            raise RuntimeError(
                f"bank_ops divergent op_id reuse: {op_id}")
        return {**(res or {}), "status": "duplicate"}

    @staticmethod
    async def _op_store(conn, op_id: str, result: dict) -> None:
        # Placeholder-строка уже вставлена в начале tx — UPDATE результата.
        await conn.execute(
            "UPDATE bank_ops SET result=$2::jsonb WHERE op_id=$1",
            op_id, json.dumps(result))

    @staticmethod
    async def _lock_wallet(conn, guild_id: int, user_id: int) -> int:
        """ensure_row + FOR UPDATE + decay -> актуальный баланс."""
        from storage.user_balance_store import (
            user_balance_store, _max_balance)
        await user_balance_store._ensure_row(conn, guild_id, user_id)
        row = await conn.fetchrow(
            "SELECT balance FROM user_balance"
            " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
            guild_id, user_id)
        return await user_balance_store._apply_decay(
            conn, guild_id, user_id, row["balance"])

    @staticmethod
    async def _lock_bank(conn, guild_id: int, user_id: int, *,
                         open_op_id: str | None = None) -> int:
        # Единый creation path: ensure + zero-baseline journaling.
        await _ensure_bank_row(conn, guild_id, user_id,
                               open_op_id=open_op_id)
        row = await conn.fetchrow(
            "SELECT bank_balance FROM user_bank"
            " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
            guild_id, user_id)
        return int(row["bank_balance"])

    async def deposit_to_bank(
        self, guild_id: int, user_id: int, amount: int, *,
        bank_limit: int, fee_percent: float = 0.05,
        op_id: str | None = None,
    ) -> dict:
        """Атомарный deposit: wallet -amount -> bank +(amount-fee).

        Проверки под блокировкой: amount>0, wallet>=amount,
        bank+net<=bank_limit. Комиссия сохраняет действующую
        (округление вверх, как в /bank deposit)."""
        if self._db_mode:
            if not isinstance(amount, int) or amount <= 0:
                raise ValueError("amount must be a positive integer")
            if bank_limit <= 0:
                raise ValueError("bank_limit must be positive")
            import uuid as _uuid
            from storage.user_balance_store import (
                user_balance_store, _max_balance, SAFE_BALANCE_CAP)
            op_id = op_id or f"bankdep:{_uuid.uuid4().hex}"
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    replay = await self._op_begin(
                        conn, op_id, "deposit", guild_id, user_id,
                        {"amount": amount, "bank_limit": bank_limit,
                         "fee_percent": fee_percent})
                    if replay is not None:
                        return replay
                    # Lock order: wallet FIRST, then bank.
                    cash = await self._lock_wallet(conn, guild_id, user_id)
                    bank = await self._lock_bank(conn, guild_id, user_id,
                                         open_op_id=op_id)
                    if cash < amount:
                        raise ValueError("Insufficient wallet balance")
                    # Комиссия 5% с округлением вверх — как в /bank.
                    fee = (amount * 5 + 99) // 100
                    net = amount - fee
                    if net <= 0:
                        raise ValueError("net deposit must be positive")
                    if bank + net > bank_limit:
                        raise ValueError("Bank limit exceeded")
                    cash_new = cash - amount
                    bank_new = bank + net
                    await conn.execute(
                        "UPDATE user_balance SET balance=$1"
                        " WHERE guild_id=$2 AND user_id=$3",
                        cash_new, guild_id, user_id)
                    await conn.execute(
                        "UPDATE user_bank SET bank_balance=$1"
                        " WHERE guild_id=$2 AND user_id=$3",
                        bank_new, guild_id, user_id)
                    # Ledger legs в той же tx: wallet -amount
                    # (fee + net), bank +net. tx_id группирует legs.
                    await el.record(
                        conn, operation_id=f"{op_id}:fee",
                        tx_id=f"tx:{op_id}", guild_id=guild_id,
                        user_id=user_id, account="wallet",
                        amount=-fee, balance_before=cash,
                        balance_after=cash - fee, op_type="fee",
                        source="user_bank_store.deposit_to_bank",
                        metadata={"deposit_amount": amount})
                    await el.record(
                        conn, operation_id=f"{op_id}:wallet",
                        tx_id=f"tx:{op_id}", guild_id=guild_id,
                        user_id=user_id, account="wallet",
                        amount=-net, balance_before=cash - fee,
                        balance_after=cash_new, op_type="deposit",
                        source="user_bank_store.deposit_to_bank",
                        entity_id="bank")
                    await el.record(
                        conn, operation_id=f"{op_id}:bank",
                        tx_id=f"tx:{op_id}", guild_id=guild_id,
                        user_id=user_id, account="bank",
                        amount=net, balance_before=bank,
                        balance_after=bank_new, op_type="deposit",
                        source="user_bank_store.deposit_to_bank",
                        entity_id="wallet")
                    result = {
                        "status": "applied", "amount": amount,
                        "fee": fee, "net": net,
                        "wallet_after": cash_new, "bank_after": bank_new,
                    }
                    await self._op_store(conn, op_id, result)
                    return result
        # JSON fallback — без атомарности (single-process dev)
        from storage.user_balance_store import user_balance_store
        cash = await user_balance_store.get_balance(guild_id, user_id)
        if cash < amount:
            raise ValueError("Insufficient wallet balance")
        bank = await self.get_bank_balance(guild_id, user_id)
        fee = (amount * 5 + 99) // 100
        net = amount - fee
        if bank + net > bank_limit:
            raise ValueError("Bank limit exceeded")
        await user_balance_store.subtract_balance(guild_id, user_id, amount)
        await self.add_to_bank(guild_id, user_id, net)
        return {"status": "applied", "amount": amount, "fee": fee,
                "net": net}

    async def withdraw_from_bank(
        self, guild_id: int, user_id: int, amount: int, *,
        op_id: str | None = None,
    ) -> dict:
        """Атомарный withdraw: bank -x -> wallet +x (без комиссии).

        При MAX_BALANCE зачисляется только фактически помещающаяся
        сумма — bank списывается ровно на credited (консервация,
        без потери средств)."""
        if self._db_mode:
            if not isinstance(amount, int) or amount <= 0:
                raise ValueError("amount must be a positive integer")
            import uuid as _uuid
            from storage.user_balance_store import (
                user_balance_store, _max_balance, SAFE_BALANCE_CAP)
            op_id = op_id or f"bankwd:{_uuid.uuid4().hex}"
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    replay = await self._op_begin(
                        conn, op_id, "withdraw", guild_id, user_id,
                        {"amount": amount})
                    if replay is not None:
                        return replay
                    # Lock order: wallet FIRST, then bank.
                    cash = await self._lock_wallet(conn, guild_id, user_id)
                    bank = await self._lock_bank(conn, guild_id, user_id,
                                         open_op_id=op_id)
                    if bank < amount:
                        raise ValueError("Insufficient bank balance")
                    cap = _max_balance()
                    if cash >= cap:
                        cash_new = cash + amount
                    else:
                        cash_new = min(cash + amount, cap)
                    if cash_new > SAFE_BALANCE_CAP:
                        raise ValueError("SAFE_BALANCE_CAP exceeded")
                    credited = cash_new - cash
                    if credited <= 0:
                        raise ValueError("Wallet at cap — cannot credit")
                    # Консервация: bank списывается ровно на credited.
                    bank_new = bank - credited
                    await conn.execute(
                        "UPDATE user_balance SET balance=$1"
                        " WHERE guild_id=$2 AND user_id=$3",
                        cash_new, guild_id, user_id)
                    await conn.execute(
                        "UPDATE user_bank SET bank_balance=$1"
                        " WHERE guild_id=$2 AND user_id=$3",
                        bank_new, guild_id, user_id)
                    # Ledger legs: bank -credited, wallet +credited.
                    # Запрошенная сумма свыше credited остаётся в банке
                    # (cap) — burn-строка не нужна, консервация держится.
                    await el.record(
                        conn, operation_id=f"{op_id}:bank",
                        tx_id=f"tx:{op_id}", guild_id=guild_id,
                        user_id=user_id, account="bank",
                        amount=-credited, balance_before=bank,
                        balance_after=bank_new, op_type="withdraw",
                        source="user_bank_store.withdraw_from_bank",
                        entity_id="wallet",
                        metadata={"requested": amount})
                    await el.record(
                        conn, operation_id=f"{op_id}:wallet",
                        tx_id=f"tx:{op_id}", guild_id=guild_id,
                        user_id=user_id, account="wallet",
                        amount=credited, balance_before=cash,
                        balance_after=cash_new, op_type="withdraw",
                        source="user_bank_store.withdraw_from_bank",
                        entity_id="bank",
                        metadata={"requested": amount})
                    result = {
                        "status": "applied", "requested": amount,
                        "credited": credited,
                        "wallet_after": cash_new, "bank_after": bank_new,
                    }
                    await self._op_store(conn, op_id, result)
                    return result
        # JSON fallback
        bank = await self.get_bank_balance(guild_id, user_id)
        if bank < amount:
            raise ValueError("Insufficient bank balance")
        await self.subtract_from_bank(guild_id, user_id, amount)
        await user_balance_store.add_balance(guild_id, user_id, amount)
        return {"status": "applied", "requested": amount,
                "credited": amount}


# Глобальный экземпляр хранилища
user_bank_store = UserBankStore()
