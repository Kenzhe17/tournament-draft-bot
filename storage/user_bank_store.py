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

    async def set_bank_balance(
        self, guild_id: int, user_id: int, balance: int, *,
        ledger: Optional[dict] = None,
    ) -> None:
        """Установить баланс в сейфе (tx + FOR UPDATE + ledger)."""
        if self._db_mode:
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    # ensure-row -> FOR UPDATE: конкурентные первые
                    # операции не теряют обновления (upsert сам по себе
                    # не защищает read-modify-write).
                    await conn.execute(
                        "INSERT INTO user_bank (guild_id, user_id,"
                        " bank_balance) VALUES ($1,$2,0)"
                        " ON CONFLICT (guild_id, user_id) DO NOTHING",
                        guild_id, user_id)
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
                        spec = dict(ledger or {})
                        spec.setdefault("operation_id", el.new_operation_id())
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
        if self._db_mode:
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO user_bank (guild_id, user_id,"
                        " bank_balance) VALUES ($1,$2,0)"
                        " ON CONFLICT (guild_id, user_id) DO NOTHING",
                        guild_id, user_id)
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
                        spec = dict(ledger or {})
                        spec.setdefault("operation_id", el.new_operation_id())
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
        if self._db_mode:
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO user_bank (guild_id, user_id,"
                        " bank_balance) VALUES ($1,$2,0)"
                        " ON CONFLICT (guild_id, user_id) DO NOTHING",
                        guild_id, user_id)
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
                        spec = dict(ledger or {})
                        spec.setdefault("operation_id", el.new_operation_id())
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


# Глобальный экземпляр хранилища
user_bank_store = UserBankStore()
