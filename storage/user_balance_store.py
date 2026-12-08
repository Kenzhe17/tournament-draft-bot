"""User balance store for betting system."""

from __future__ import annotations

import json
import uuid
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

from config import DATA_DIR, MAX_BALANCE  # noqa: E402 — единый путь из config
from storage.json_atomic import atomic_write_json
BALANCE_FILE = DATA_DIR / "user_balance.json"
DECAY_FILE = DATA_DIR / "decay_tracking.json"
DECAY_THRESHOLD = 10000  # Balance above this gets decayed
DECAY_PERCENT = 0.05  # 5% decay per day

# Технические потолки баланса (user_balance.balance — INTEGER,
# max 2 147 483 647). Инвариант для blackjack-выплат:
#   balance ≤ SAFE_BALANCE_CAP после любого НЕ-гарантированного
#   кредита (transfer, admin, daily, shop, arcade — все ограничены
#   здесь), а ставка принимается только если balance + stake ≤
#   SAFE_BALANCE_CAP → гарантированная выплата (≤2×stake) всегда
#   помещается в HARD_BALANCE_LIMIT. CHECK-ограничение в БД —
#   последний рубеж от переполнения колонки.
SAFE_BALANCE_CAP = 2_000_000_000
HARD_BALANCE_LIMIT = 2_100_000_000  # < INTEGER max 2 147 483 647


def _max_balance() -> int:
    """Dynamic cap (economy.max_balance) → config fallback.

    Эффективный потолок любого НЕ-гарантированного кредита
    ограничен SAFE_BALANCE_CAP: CHECK-ограничение БД и так не
    даёт balance > HARD_BALANCE_LIMIT, а blackjack-гарантия
    (balance + obligation ≤ HARD) доказуема только пока
    не-гарантированные кредиты ≤ SAFE_CAP. Значения
    economy.max_balance выше SAFE_CAP ранее приводили к
    CHECK-violation вместо понятного clamping — теперь это
    безопасный потолок. Гарантированные blackjack-выплаты
    (cap_exempt) этот лимит не используют.
    """
    try:
        from services.settings_service import settings_service
        return min(int(settings_service.peek(None, "economy.max_balance")),
                   SAFE_BALANCE_CAP)
    except Exception:  # noqa: BLE001
        return min(MAX_BALANCE, SAFE_BALANCE_CAP)


async def _payout_obligation(conn, guild_id: int, user_id: int) -> int:
    """Обязательство будущей гарантированной выплаты blackjack:
    2×stake активной платной раздачи (0 — если её нет).

    Одна активная раздача на (guild,user) — частичный UNIQUE INDEX
    blackjack_one_active, поэтому obligation ≤ 2×BET_MAX = 20 000.
    Возвращает 0, если таблица ещё не создана (миграция не применена)
    или соединение не asyncpg-совместимо (тестовые fake'ы без
    fetchval — в реальном PG любая ошибка запроса и так абортит tx).
    """
    try:
        exists = await conn.fetchval(
            "SELECT to_regclass('blackjack_rounds') IS NOT NULL")
        if not exists:
            return 0
        return int(await conn.fetchval(
            "SELECT COALESCE(SUM(stake),0)*2 FROM blackjack_rounds "
            "WHERE guild_id=$1 AND user_id=$2 "
            "AND status='active' AND stake>0",
            guild_id, user_id) or 0)
    except AttributeError:
        return 0


class DecayTracker:
    """Track daily decay for users."""

    def __init__(self) -> None:
        self._last_decay_date: str = ""
        self._processed_users: set[str] = set()  # "guild_id:user_id"
        self.load()

    def load(self) -> None:
        """Load decay tracking from file."""
        if not DECAY_FILE.exists():
            return

        try:
            with open(DECAY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                self._last_decay_date = data.get("last_decay_date", "")
                self._processed_users = set(data.get("processed_users", []))
        except (json.JSONDecodeError, KeyError):
            self._last_decay_date = ""
            self._processed_users = set()

    def save(self) -> None:
        """Save decay tracking to file."""
        data = {
            "last_decay_date": self._last_decay_date,
            "processed_users": list(self._processed_users)
        }
        atomic_write_json(DECAY_FILE, data)

    def should_apply_decay(self, guild_id: int, user_id: int) -> bool:
        """Check if decay should be applied for this user today."""
        today = date.today().isoformat()
        key = f"{guild_id}:{user_id}"

        # If it's a new day, reset processed users
        if self._last_decay_date != today:
            self._last_decay_date = today
            self._processed_users = set()
            self.save()

        return key not in self._processed_users

    def mark_processed(self, guild_id: int, user_id: int) -> None:
        """Mark user as processed for today's decay."""
        key = f"{guild_id}:{user_id}"
        self._processed_users.add(key)
        self.save()


decay_tracker = DecayTracker()


async def _journal(conn, *, guild_id, user_id, account, amount,
                   before, after, method, ledger):
    """Append economy_ledger row inside the caller's transaction.

    `ledger` — optional caller-supplied spec (operation_id, op_type,
    source, entity_id, actor_id, reason, tx_id, metadata). Defaults:
    fresh operation_id (non-retryable one-shot) + op_type='adjust'.
    """
    from storage import economy_ledger as el
    spec = dict(ledger or {})
    spec.setdefault("operation_id", el.new_operation_id())
    spec.setdefault("op_type", "adjust")
    spec.setdefault("source", f"user_balance_store.{method}")
    await el.record(
        conn, guild_id=guild_id, user_id=user_id, account=account,
        amount=amount, balance_before=before, balance_after=after,
        **spec)


async def _atomic_leg(conn, *, op_id, leg, guild_id, user_id, account,
                      amount, before, after, op_type, source,
                      entity_id=None, metadata=None):
    """Journal one leg of an atomic balance op inside its transaction.

    operation_id = f"{op_id}:{leg}" — unique per leg, stable for the
    business op; balance_ops/bank_ops replay returns BEFORE any leg
    is written, so each leg is journaled exactly once. tx_id groups
    all legs of the op. amount sign: debits negative, credits positive;
    burn markers use amount=0 with before==after (cap_burn metadata).
    """
    from storage import economy_ledger as el
    await el.record(
        conn, operation_id=f"{op_id}:{leg}",
        tx_id=f"tx:{op_id}", guild_id=guild_id, user_id=user_id,
        account=account, amount=amount,
        balance_before=before, balance_after=after,
        op_type=op_type, source=source,
        entity_id=entity_id, metadata=metadata)


# DB-backed decay marks: INSERT внутри той же транзакции, что и
# изменение баланса → откат откатывает и отметку (нет «пропущенного»
# decay из-за rollback), а UNIQUE(guild,user,day) делает decay
# корректным при нескольких процессах бота. Файловый decay_tracker
# остаётся только для JSON-fallback (single-process dev).
_DECAY_DDL = """
CREATE TABLE IF NOT EXISTS user_decay_marks (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    day DATE NOT NULL,
    PRIMARY KEY (guild_id, user_id, day)
)
"""
async def _ensure_decay_marks(conn) -> None:
    # Без кэша-флага: CREATE TABLE внутри откатившейся tx не
    # закоммитился бы, а флаг «уже создано» остался бы — следующий
    # INSERT упал бы на отсутствующей таблице. Выполняется только
    # для балансов выше DECAY_THRESHOLD — редкий путь.
    await conn.execute(_DECAY_DDL)


class UserBalanceStore:
    """Store for managing user coin balances."""

    def __init__(self) -> None:
        self._use_db = True  # Использовать PostgreSQL
        self._balances: dict[str, int] = {}  # Key: "guild_id:user_id", Value: balance
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.load()

    def load(self) -> None:
        """Загрузить балансы из файла."""
        if not BALANCE_FILE.exists():
            return

        try:
            with open(BALANCE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                self._balances = {k: int(v) for k, v in data.items()}
        except (json.JSONDecodeError, KeyError, ValueError):
            self._balances = {}

    def save(self) -> None:
        """Сохранить балансы в файл."""
        atomic_write_json(BALANCE_FILE, self._balances)

    def enable_db(self) -> None:
        """Enable database storage."""
        self._use_db = True

    @staticmethod
    async def _ensure_row(conn, guild_id: int, user_id: int) -> None:
        """Гарантировать существование строки баланса (дефолт 100).

        Первое создание аккаунта журналируется как mint 0->100 в
        economy_ledger В ТОЙ ЖЕ транзакции. op_id уникален для каждого
        (пере)создания: reset удаляет строку, повторный _ensure_row
        пишет новый mint — sequence в reconciliation остаётся
        непрерывным. Конкурентные первые INSERT сериализуются
        UNIQUE(guild_id,user_id) — двойной mint невозможен.
        """
        row = await conn.fetchrow(
            """
            INSERT INTO user_balance (guild_id, user_id, balance)
            VALUES ($1, $2, 100)
            ON CONFLICT (guild_id, user_id) DO NOTHING
            RETURNING user_id
            """,
            guild_id, user_id
        )
        if row is None:
            return
        from storage import economy_ledger as el
        # Редкий путь (создание аккаунта): таблицы может не быть на
        # экзотическом pool — self-heal один раз, без DDL в hot path.
        if not await conn.fetchval(
                "SELECT to_regclass('economy_ledger') IS NOT NULL"):
            await el.ensure_schema(conn)
        # Порядковый номер создания — уникален на аккаунт.
        seq = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger"
            " WHERE operation_id LIKE $1",
            f"mint:{guild_id}:{user_id}:wallet:%",
        )
        await _journal(
            conn, guild_id=guild_id, user_id=user_id, account="wallet",
            amount=100, before=0, after=100, method="_ensure_row",
            ledger={
                "operation_id":
                    f"mint:{guild_id}:{user_id}:wallet:{seq}",
                "op_type": "mint",
                "reason": "initial balance",
            })

    @staticmethod
    async def _apply_decay(conn, guild_id: int, user_id: int, balance: int) -> int:
        """Применить дневной decay к балансу внутри транзакции.

        Отметка user_decay_marks пишется в ТОЙ ЖЕ транзакции —
        rollback не оставляет «фантомный» processed-флаг, повторный
        decay за день исключён UNIQUE-ограничением даже при
        нескольких процессах. Возвращает актуальный баланс;
        при decay UPDATE уже выполнен.
        """
        if balance <= DECAY_THRESHOLD:
            return balance
        # Legacy-гейт (файловый трекер): тесты и JSON-fallback
        # опираются на should_apply_decay; mark_processed здесь
        # НЕ вызывается — авторитетная отметка «decay применён сегодня»
        # живёт в user_decay_marks ВНУТРИ транзакции.
        if not decay_tracker.should_apply_decay(guild_id, user_id):
            return balance
        await _ensure_decay_marks(conn)
        marked = await conn.fetchrow(
            """INSERT INTO user_decay_marks (guild_id, user_id, day)
               VALUES ($1, $2, $3)
               ON CONFLICT (guild_id, user_id, day) DO NOTHING
               RETURNING guild_id""",
            guild_id, user_id, date.today(),
        )
        if marked is None:
            return balance
        decay_amount = int(balance * DECAY_PERCENT)
        before = balance
        balance -= decay_amount
        await conn.execute(
            "UPDATE user_balance SET balance = $1 WHERE guild_id = $2 AND user_id = $3",
            balance, guild_id, user_id
        )
        await _journal(
            conn, guild_id=guild_id, user_id=user_id, account="wallet",
            amount=-decay_amount, before=before, after=balance,
            method="_apply_decay",
            ledger={
                "operation_id":
                    f"decay:{guild_id}:{user_id}:{date.today().isoformat()}",
                "op_type": "decay",
                "reason": "daily decay",
            })
        return balance

    async def get_balance(self, guild_id: int, user_id: int) -> int:
        """Get user balance."""
        key = f"{guild_id}:{user_id}"

        if self._use_db:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await self._ensure_row(conn, guild_id, user_id)
                    row = await conn.fetchrow(
                        "SELECT balance FROM user_balance WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                        guild_id, user_id
                    )
                    return await self._apply_decay(conn, guild_id, user_id, row["balance"])
        else:
            if key not in self._balances:
                self._balances[key] = 100
            balance = self._balances[key]

            # Apply daily decay if needed
            if balance > DECAY_THRESHOLD and decay_tracker.should_apply_decay(guild_id, user_id):
                decay_amount = int(balance * DECAY_PERCENT)
                self._balances[key] = balance - decay_amount
                self.save()
                decay_tracker.mark_processed(guild_id, user_id)
                balance = self._balances[key]

            return balance

    async def add_balance(self, guild_id: int, user_id: int, amount: int,
                          *, ledger: dict | None = None) -> int:
        """Add coins to user balance. Returns new balance."""
        if amount < 0:
            raise ValueError("Amount must be positive")

        key = f"{guild_id}:{user_id}"

        if self._use_db:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    # Одна транзакция: decay → cap → начисление.
                    # SELECT ... FOR UPDATE сериализует конкурентные
                    # операции над одним балансом.
                    await self._ensure_row(conn, guild_id, user_id)
                    row = await conn.fetchrow(
                        "SELECT balance FROM user_balance WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                        guild_id, user_id
                    )
                    balance = await self._apply_decay(
                        conn, guild_id, user_id, row["balance"]
                    )
                    add = min(amount, max(0, _max_balance() - balance))
                    new_balance = balance + add
                    await conn.execute(
                        "UPDATE user_balance SET balance = $1 WHERE guild_id = $2 AND user_id = $3",
                        new_balance, guild_id, user_id
                    )
                    if add:
                        await _journal(
                            conn, guild_id=guild_id, user_id=user_id,
                            account="wallet", amount=add, before=balance,
                            after=new_balance, method="add_balance",
                            ledger=ledger)
                    return new_balance
        else:
            if key not in self._balances:
                self._balances[key] = 100
            self._balances[key] = min(self._balances[key] + amount, _max_balance())
            self.save()
            return self._balances[key]

    async def deduct_balance(self, guild_id: int, user_id: int, amount: int,
                             *, ledger: dict | None = None) -> int:
        """Списать монеты (админ-операции). Пол не ниже 0.

        Возвращает фактически списанную сумму. Транзакция с
        SELECT ... FOR UPDATE — конкурентно-безопасно, без обхода
        бизнес-логики (decay применяется так же, как в add_balance).
        """
        if amount <= 0:
            raise ValueError("Amount must be positive")
        key = f"{guild_id}:{user_id}"

        if self._use_db:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await self._ensure_row(conn, guild_id, user_id)
                    row = await conn.fetchrow(
                        "SELECT balance FROM user_balance WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                        guild_id, user_id
                    )
                    balance = await self._apply_decay(
                        conn, guild_id, user_id, row["balance"]
                    )
                    taken = min(amount, balance)
                    await conn.execute(
                        "UPDATE user_balance SET balance = $1 WHERE guild_id = $2 AND user_id = $3",
                        balance - taken, guild_id, user_id
                    )
                    if taken:
                        await _journal(
                            conn, guild_id=guild_id, user_id=user_id,
                            account="wallet", amount=-taken, before=balance,
                            after=balance - taken, method="deduct_balance",
                            ledger=ledger)
                    return taken
        else:
            if key not in self._balances:
                self._balances[key] = 100
            taken = min(amount, self._balances[key])
            self._balances[key] -= taken
            self.save()
            return taken

    # Админ-корректировки: операция и изменение баланса — одна
    # транзакция; op_id UNIQUE защищает от повторного исполнения
    # (retry после сбоя, дублированный action request).
    _FINANCE_DDL = """
    CREATE TABLE IF NOT EXISTS admin_finance_ops (
        op_id TEXT PRIMARY KEY,
        guild_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        amount INTEGER NOT NULL,
        applied INTEGER NOT NULL,
        new_balance INTEGER NOT NULL,
        actor_id BIGINT NOT NULL DEFAULT 0,
        reason TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """

    async def admin_adjust(
        self, guild_id: int, user_id: int, amount: int,
        op_id: str, *, actor_id: int = 0, reason: str = "",
    ) -> dict:
        """Атомарная админ-корректировка с идемпотентностью.

        Возвращает {"status": "applied"|"duplicate", ...}.
        """
        if amount == 0:
            raise ValueError("amount must be non-zero")
        if self._use_db:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(self._FINANCE_DDL)
                    row = await conn.fetchrow(
                        """
                        INSERT INTO admin_finance_ops
                            (op_id, guild_id, user_id, amount, applied,
                             new_balance, actor_id, reason)
                        VALUES ($1,$2,$3,$4,0,0,$5,$6)
                        ON CONFLICT (op_id) DO NOTHING
                        RETURNING op_id
                        """,
                        op_id, guild_id, user_id, amount,
                        actor_id, reason[:500])
                    if row is None:
                        prev = await conn.fetchrow(
                            "SELECT applied, new_balance FROM"
                            " admin_finance_ops WHERE op_id=$1", op_id)
                        return {"status": "duplicate",
                                "applied": prev["applied"],
                                "new_balance": prev["new_balance"]}
                    await self._ensure_row(conn, guild_id, user_id)
                    bal_row = await conn.fetchrow(
                        "SELECT balance FROM user_balance"
                        " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                        guild_id, user_id)
                    balance = await self._apply_decay(
                        conn, guild_id, user_id, bal_row["balance"])
                    if amount > 0:
                        applied = min(amount,
                                      max(0, _max_balance() - balance))
                    else:
                        applied = -min(-amount, balance)
                    new_balance = balance + applied
                    await conn.execute(
                        "UPDATE user_balance SET balance=$1"
                        " WHERE guild_id=$2 AND user_id=$3",
                        new_balance, guild_id, user_id)
                    await conn.execute(
                        "UPDATE admin_finance_ops SET applied=$2,"
                        " new_balance=$3 WHERE op_id=$1",
                        op_id, applied, new_balance)
                    if applied:
                        await _journal(
                            conn, guild_id=guild_id, user_id=user_id,
                            account="wallet", amount=applied,
                            before=balance, after=new_balance,
                            method="admin_adjust",
                            ledger={
                                "operation_id": f"adminadj:{op_id}",
                                "op_type": "adjust",
                                "actor_id": actor_id,
                                "reason": reason,
                            })
                    return {"status": "applied", "applied": applied,
                            "new_balance": new_balance}
        # non-DB fallback: in-memory + файл ops не поддерживается —
        # возвращаем applied без дедупликации (dev-режим).
        if amount > 0:
            new_balance = await self.add_balance(
                guild_id, user_id, amount)
            applied = amount
        else:
            taken = await self.deduct_balance(
                guild_id, user_id, -amount)
            applied = -taken
            new_balance = await self.get_balance(guild_id, user_id)
        return {"status": "applied", "applied": applied,
                "new_balance": new_balance}

    # Идемпотентные награды за матч: одна строка гранта на
    # (match_id, user_id). Грант и начисление баланса — в одной
    # транзакции: либо оба, либо ни одного. Повторный вызов с тем же
    # match_id возвращает ранее выданную сумму БЕЗ повторного
    # начисления — покрывает падение процесса между грантами
    # разных игроков и повторную финализацию.
    _GRANT_DDL = """
    CREATE TABLE IF NOT EXISTS match_coin_grants (
        match_id TEXT NOT NULL,
        guild_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        amount INTEGER NOT NULL,
        granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (match_id, user_id)
    )
    """

    async def add_balance_once(
        self, guild_id: int, user_id: int, amount: int, match_id: str
    ) -> int:
        """Идемпотентное начисление монет за матч.

        Возвращает фактически зачисленную сумму для статистики
        (total_earnings): при первом вызове — amount с учётом cap
        MAX_BALANCE, при повторном — та же зафиксированная сумма.
        Баланс изменяется только при первом вызове.
        """
        if amount <= 0:
            return 0

        if self._use_db:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(self._GRANT_DDL)
                    row = await conn.fetchrow(
                        """
                        INSERT INTO match_coin_grants
                            (match_id, guild_id, user_id, amount)
                        VALUES ($1, $2, $3, $4)
                        ON CONFLICT (match_id, user_id) DO NOTHING
                        RETURNING amount
                        """,
                        match_id, guild_id, user_id, amount,
                    )
                    if row is None:
                        # Грант уже выдан — возвращаем зафиксированную
                        # сумму, баланс не трогаем.
                        existing = await conn.fetchrow(
                            "SELECT amount FROM match_coin_grants "
                            "WHERE match_id = $1 AND user_id = $2",
                            match_id, user_id,
                        )
                        return int(existing["amount"]) if existing else 0

                    # Новый грант — начислить баланс в той же транзакции.
                    await self._ensure_row(conn, guild_id, user_id)
                    bal = await conn.fetchrow(
                        "SELECT balance FROM user_balance "
                        "WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                        guild_id, user_id,
                    )
                    balance = await self._apply_decay(
                        conn, guild_id, user_id, bal["balance"]
                    )
                    # Фактически зачисленная сумма может быть меньше
                    # amount при достижении MAX_BALANCE — фиксируем её
                    # в гранте, чтобы total_earnings и повторные
                    # вызовы учитывали реальное начисление.
                    add = min(amount, max(0, _max_balance() - balance))
                    await conn.execute(
                        "UPDATE user_balance SET balance = $1 "
                        "WHERE guild_id = $2 AND user_id = $3",
                        balance + add, guild_id, user_id,
                    )
                    await conn.execute(
                        "UPDATE match_coin_grants SET amount = $1 "
                        "WHERE match_id = $2 AND user_id = $3",
                        add, match_id, user_id,
                    )
                    if add:
                        await _journal(
                            conn, guild_id=guild_id, user_id=user_id,
                            account="wallet", amount=add, before=balance,
                            after=balance + add, method="add_balance_once",
                            ledger={
                                "operation_id":
                                    f"matchgrant:{match_id}:{user_id}",
                                "op_type": "grant",
                                "entity_id": match_id,
                            })
                    return add

        # JSON-режим: PG нет — фолбэк на обычное начисление
        # (защита только in-memory processed-флагом).
        await self.add_balance(guild_id, user_id, amount)
        return amount

    async def subtract_balance(self, guild_id: int, user_id: int, amount: int,
                               *, ledger: dict | None = None) -> int:
        """Subtract coins from user balance. Returns new balance.

        Проверка достаточности и списание выполняются атомарно
        в одной транзакции под блокировкой строки (FOR UPDATE) —
        двойное списание и отрицательный баланс исключены.
        """
        if amount < 0:
            raise ValueError("Amount must be positive")

        key = f"{guild_id}:{user_id}"

        if self._use_db:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await self._ensure_row(conn, guild_id, user_id)
                    row = await conn.fetchrow(
                        "SELECT balance FROM user_balance WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                        guild_id, user_id
                    )
                    balance = await self._apply_decay(
                        conn, guild_id, user_id, row["balance"]
                    )
                    if balance < amount:
                        raise ValueError("Insufficient balance")
                    new_balance = balance - amount
                    await conn.execute(
                        "UPDATE user_balance SET balance = $1 WHERE guild_id = $2 AND user_id = $3",
                        new_balance, guild_id, user_id
                    )
                    await _journal(
                        conn, guild_id=guild_id, user_id=user_id,
                        account="wallet", amount=-amount, before=balance,
                        after=new_balance, method="subtract_balance",
                        ledger=ledger)
                    return new_balance
        else:
            if key not in self._balances:
                self._balances[key] = 100
            balance = self._balances[key]
            # Decay — как в get_balance (сохраняем старую семантику)
            if balance > DECAY_THRESHOLD and decay_tracker.should_apply_decay(guild_id, user_id):
                decay_amount = int(balance * DECAY_PERCENT)
                balance -= decay_amount
                self._balances[key] = balance
                self.save()
                decay_tracker.mark_processed(guild_id, user_id)
            if balance < amount:
                raise ValueError("Insufficient balance")
            self._balances[key] = balance - amount
            self.save()
            return self._balances[key]

    async def set_balance(self, guild_id: int, user_id: int, balance: int,
                          *, ledger: dict | None = None) -> int:
        """Set user balance to specific value."""
        if balance < 0:
            raise ValueError("Balance cannot be negative")
        if balance > HARD_BALANCE_LIMIT:
            raise ValueError(
                f"Balance cannot exceed hard limit {HARD_BALANCE_LIMIT}")

        key = f"{guild_id}:{user_id}"

        if self._use_db:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn, conn.transaction():
                await self._ensure_row(conn, guild_id, user_id)
                # Гарантия выплат blackjack: set_balance не имеет права
                # выставить баланс так, чтобы будущая settlement-выплата
                # (≤ 2×stake активной платной раздачи, cap-exempt) уперлась
                # в HARD_BALANCE_LIMIT → BalanceOverflow и зависшая
                # раздача. Row-lock на user_balance сериализует с
                # blackjack debit/credit: новый bet не может
                # закоммититься, пока мы держим блокировку.
                bal_row = await conn.fetchrow(
                    "SELECT balance FROM user_balance "
                    "WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                    guild_id, user_id)
                before = int(bal_row["balance"])
                obligation = await _payout_obligation(
                    conn, guild_id, user_id)
                if balance + obligation > HARD_BALANCE_LIMIT:
                    raise ValueError(
                        "Balance cannot exceed hard limit "
                        f"{HARD_BALANCE_LIMIT} with active payout "
                        f"obligation {obligation}")
                await conn.execute(
                    """
                    UPDATE user_balance SET balance = $3
                    WHERE guild_id = $1 AND user_id = $2
                    """,
                    guild_id, user_id, balance
                )
                if balance != before:
                    await _journal(
                        conn, guild_id=guild_id, user_id=user_id,
                        account="wallet", amount=balance - before,
                        before=before, after=balance,
                        method="set_balance", ledger=ledger)
                return balance
        else:
            self._balances[key] = balance
            self.save()
            return balance

    async def transfer_balance(self, from_guild: int, from_user: int, to_guild: int, to_user: int, amount: int, fee_percent: float = 0.1, *, ledger: dict | None = None) -> dict:
        """Transfer coins from one user to another with fee.
        
        Args:
            from_guild: Sender's guild ID
            from_user: Sender's user ID
            to_guild: Receiver's guild ID
            to_user: Receiver's user ID
            amount: Amount to transfer (before fee)
            fee_percent: Fee percentage (default 0.1 = 10%)
            
        Returns:
            Dict with transfer details: {
                'amount': amount,
                'fee': fee_amount,
                'total_deducted': total,
                'from_balance': sender_new_balance,
                'to_balance': receiver_new_balance
            }
        """
        if amount < 0:
            raise ValueError("Amount must be positive")
        
        if from_user == to_user:
            raise ValueError("Cannot transfer to yourself")
        
        fee = int(amount * fee_percent)
        total = amount + fee

        if self._use_db:
            # Атомарный перевод: одна транзакция, обе строки под
            # FOR UPDATE в ДЕТЕРМИНИРОВАННОМ порядке (guild,user) —
            # встречные переводы не дедлочатся. Списание и начисление
            # либо обе, либо ни одной.
            from storage.db import get_pool
            from storage import economy_ledger as el
            pool = await get_pool()
            spec = dict(ledger or {})
            business_op = spec.get("operation_id")
            base_op = business_op or f"transfer:{uuid.uuid4().hex}"
            tx_id = spec.get("tx_id") or (
                f"tx:{business_op}" if business_op
                else f"tx:{uuid.uuid4().hex}")
            a_key = (from_guild, from_user)
            b_key = (to_guild, to_user)
            lock_order = sorted({a_key, b_key})
            async with pool.acquire() as conn:
                async with conn.transaction():
                    # Business idempotency: резервируем op_id ДО
                    # финансовых мутаций. Replay -> сохранённый
                    # результат без новых движений; divergent -> fail.
                    if business_op:
                        replay = await el.reserve_op(
                            conn, business_op, "transfer",
                            {"from": [from_guild, from_user],
                             "to": [to_guild, to_user],
                             "amount": amount,
                             "fee_percent": fee_percent})
                        if replay is not None:
                            return replay
                    bals: dict = {}
                    for g, u in lock_order:
                        await self._ensure_row(conn, g, u)
                        row = await conn.fetchrow(
                            "SELECT balance FROM user_balance WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                            g, u
                        )
                        bals[(g, u)] = await self._apply_decay(
                            conn, g, u, row["balance"])
                    sender_balance = bals[a_key]
                    if sender_balance < total:
                        raise ValueError(
                            f"Insufficient balance. Need {total} but have {sender_balance}"
                        )
                    receiver_balance = bals[b_key]
                    # Cap применяется только к доходу «сверх потолка».
                    # Баланс, уже превышающий MAX_BALANCE (cap-exempt
                    # выплаты blackjack и т.п.), не должен обрезаться —
                    # иначе перевод молча сжигал бы чужие выигрыши.
                    cap = _max_balance()
                    if receiver_balance >= cap:
                        receiver_new = receiver_balance + amount
                    else:
                        receiver_new = min(
                            receiver_balance + amount, cap)
                    # Гарантия выплат blackjack: перевод не имеет
                    # права вытолкнуть баланс за SAFE_BALANCE_CAP —
                    # иначе активная раздача не смогла бы исполнить
                    # обещанную выплату. Отклоняем перевод целиком
                    # (tx rollback — средства не списаны).
                    if receiver_new > SAFE_BALANCE_CAP:
                        raise ValueError(
                            "Transfer rejected: receiver balance cap "
                            f"{SAFE_BALANCE_CAP} would be exceeded "
                            f"({receiver_balance} + {amount})"
                        )
                    sender_new = sender_balance - total
                    await conn.execute(
                        "UPDATE user_balance SET balance = $1 WHERE guild_id = $2 AND user_id = $3",
                        sender_new, from_guild, from_user
                    )
                    await conn.execute(
                        "UPDATE user_balance SET balance = $1 WHERE guild_id = $2 AND user_id = $3",
                        receiver_new, to_guild, to_user
                    )
                    credited = receiver_new - receiver_balance
                    cap_burn = amount - credited
                    # Журнал: у каждой leg — уникальный operation_id,
                    # общий tx_id. Комиссия — отдельная fee-нога,
                    # cap-burn зафиксирован в metadata (средства не
                    # существуют как строка баланса — это сгорание
                    # «запрошено vs зачислено»).
                    if fee:
                        await el.record(
                            conn, operation_id=f"{base_op}:fee",
                            tx_id=tx_id, guild_id=from_guild,
                            user_id=from_user, account="wallet",
                            amount=-fee, balance_before=sender_balance,
                            balance_after=sender_balance - fee,
                            op_type="fee",
                            source="user_balance_store.transfer_balance",
                            entity_id=f"{to_guild}:{to_user}",
                            metadata={"transfer_amount": amount})
                    await el.record(
                        conn, operation_id=f"{base_op}:out",
                        tx_id=tx_id, guild_id=from_guild,
                        user_id=from_user, account="wallet",
                        amount=-amount,
                        balance_before=sender_balance - fee,
                        balance_after=sender_new,
                        op_type="transfer",
                        source="user_balance_store.transfer_balance",
                        entity_id=f"{to_guild}:{to_user}",
                        metadata={"fee": fee, "sent": amount})
                    if credited:
                        await el.record(
                            conn, operation_id=f"{base_op}:in",
                            tx_id=tx_id, guild_id=to_guild,
                            user_id=to_user, account="wallet",
                            amount=credited,
                            balance_before=receiver_balance,
                            balance_after=receiver_new,
                            op_type="transfer",
                            source="user_balance_store.transfer_balance",
                            entity_id=f"{from_guild}:{from_user}",
                            metadata={"requested": amount,
                                      "cap_burn": cap_burn})
                    elif cap_burn:
                        # Полное сгорание при cap — фиксируем явной
                        # burn-строкой на отправителе, чтобы SUM по
                        # tx_id показывал консервацию.
                        await el.record(
                            conn, operation_id=f"{base_op}:burn",
                            tx_id=tx_id, guild_id=from_guild,
                            user_id=from_user, account="wallet",
                            amount=0, balance_before=sender_new,
                            balance_after=sender_new,
                            op_type="burn",
                            source="user_balance_store.transfer_balance",
                            entity_id=f"{to_guild}:{to_user}",
                            metadata={"cap_burn": cap_burn,
                                      "counterpart": "receiver"})

                    result = {
                        'amount': amount,
                        'credited': credited,
                        'fee': fee,
                        'total_deducted': total,
                        'from_balance': sender_new,
                        'to_balance': receiver_new,
                    }
                    if business_op:
                        await el.complete_op(conn, business_op, result)
                    return result

        # JSON fallback: однопроцессный asyncio — проверки и записи
        # в async-методах без внутренних await атомарны для event loop.
        sender_balance = await self.get_balance(from_guild, from_user)
        if sender_balance < total:
            raise ValueError(f"Insufficient balance. Need {total} but have {sender_balance}")

        await self.subtract_balance(from_guild, from_user, total)
        await self.add_balance(to_guild, to_user, amount)

        sender_new_balance = await self.get_balance(from_guild, from_user)
        receiver_new_balance = await self.get_balance(to_guild, to_user)

        return {
            'amount': amount,
            'fee': fee,
            'total_deducted': total,
            'from_balance': sender_new_balance,
            'to_balance': receiver_new_balance
        }

    # ------------------------------------------------------------------
    # Atomic multi-account moves (robbery / group operations)
    #
    # Все операции: одна транзакция, детерминированный lock-order
    # (сортировка по (guild_id, user_id)), decay внутри tx, списание
    # фактически доступной суммы, идемпотентность по op_id через
    # balance_ops (replay возвращает сохранённый результат).
    # ------------------------------------------------------------------

    _BALANCE_OPS_DDL = """
    CREATE TABLE IF NOT EXISTS balance_ops (
        op_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        guild_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        request JSONB,
        result JSONB NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    ALTER TABLE balance_ops
        ADD COLUMN IF NOT EXISTS request JSONB
    """

    @staticmethod
    def _norm_request(request: dict) -> dict:
        """JSON-нормализация fingerprint (tuple -> list и т.п.)."""
        return json.loads(json.dumps(request, default=list))

    @classmethod
    async def _op_begin(cls, conn, op_id: str, kind: str,
                        guild_id: int, user_id: int,
                        request: dict):
        """Зарезервировать бизнес-op_id ДО финансовых мутаций.

        Возвращает None — op новый, транзакция продолжается.
        Возвращает dict — replay: запрос идентичен (kind, owner,
        fingerprint) -> сохранённый результат со status='duplicate',
        НИКАКИХ новых мутаций. Расходящийся reuse op_id ->
        RuntimeError (fail closed).
        """
        req = cls._norm_request(request)
        ins = await conn.fetchrow(
            """
            INSERT INTO balance_ops
                (op_id, kind, guild_id, user_id, request, result)
            VALUES ($1,$2,$3,$4,$5::jsonb,'{}'::jsonb)
            ON CONFLICT (op_id) DO NOTHING RETURNING op_id
            """, op_id, kind, guild_id, user_id, json.dumps(req))
        if ins is not None:
            return None
        row = await conn.fetchrow(
            "SELECT kind, guild_id, user_id, request, result"
            " FROM balance_ops WHERE op_id=$1", op_id)
        if row is None:
            return None  # конфликт откачен — считаем op новым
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
                f"balance_ops divergent op_id reuse: {op_id}")
        return {**(res or {}), "status": "duplicate"}

    @staticmethod
    async def _op_store(conn, op_id: str, result: dict) -> None:
        # Placeholder-строка уже вставлена в начале tx — UPDATE результата.
        await conn.execute(
            "UPDATE balance_ops SET result=$2::jsonb WHERE op_id=$1",
            op_id, json.dumps(result))

    @staticmethod
    async def _lock_balances(conn, accounts: list[tuple[int, int]]):
        """ensure_row + SELECT ... FOR UPDATE в детерминированном
        порядке (сортировка) — защита от deadlock при встречных
        переводах и групповых операциях."""
        out = {}
        for g, u in sorted(set(accounts)):
            await UserBalanceStore._ensure_row(conn, g, u)
            row = await conn.fetchrow(
                "SELECT balance FROM user_balance"
                " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                g, u)
            bal = await UserBalanceStore._apply_decay(conn, g, u,
                                                   row["balance"])
            out[(g, u)] = bal
        return out

    @staticmethod
    async def _credit_capped(conn, guild_id: int, user_id: int,
                             amount: int) -> tuple[int, int]:
        """Начислить с cap policy transfer_balance. Возвращает
        (credited, new_balance)."""
        cap = _max_balance()
        row = await conn.fetchrow(
            "SELECT balance FROM user_balance"
            " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
            guild_id, user_id)
        bal = await UserBalanceStore._apply_decay(
            conn, guild_id, user_id, row["balance"])
        if amount <= 0:
            # Легитимный zero-value исход (жертва/группа без средств):
            # без исключений и без SAFE_BALANCE_CAP-проверки —
            # баланс не меняется, возвращаем фактический.
            return 0, bal
        if bal >= cap:
            new = bal + amount
        else:
            new = min(bal + amount, cap)
        if new > SAFE_BALANCE_CAP:
            raise ValueError(
                "credit rejected: SAFE_BALANCE_CAP would be exceeded")
        await conn.execute(
            "UPDATE user_balance SET balance=$1"
            " WHERE guild_id=$2 AND user_id=$3",
            new, guild_id, user_id)
        return new - bal, new

    @staticmethod
    async def _debit_locked(conn, guild_id: int, user_id: int,
                            amount: int, bal: int) -> tuple[int, int]:
        """Списать min(amount, bal) с уже залоченной строки.
        Возвращает (taken, new_balance)."""
        taken = min(amount, bal)
        await conn.execute(
            "UPDATE user_balance SET balance=$1"
            " WHERE guild_id=$2 AND user_id=$3",
            bal - taken, guild_id, user_id)
        return taken, bal - taken

    async def move_balance(
        self, from_guild: int, from_user: int,
        to_guild: int, to_user: int, amount: int, *,
        op_id: str | None = None,
    ) -> dict:
        """Атомарный перевод min(amount, фактический баланс).

        В отличие от transfer_balance НЕ падает при недостатке
        средств — списывает сколько есть (нужно для ограблений).
        Начисляется ровно фактически списанная сумма.
        amount=0 — легитимный zero-value outcome (paid=0,
        credited=0), без исключений и без обращения к БД.
        """
        if not isinstance(amount, int) or isinstance(amount, bool) \
                or amount < 0:
            raise ValueError("Amount must be a non-negative int")
        if amount == 0:
            return {"status": "applied", "requested": 0,
                    "paid": 0, "credited": 0,
                    "from_balance": None, "to_balance": None}
        if from_user == to_user and from_guild == to_guild:
            raise ValueError("Cannot transfer to yourself")
        if self._use_db:
            from storage.db import get_pool
            import uuid as _uuid
            op_id = op_id or f"move:{_uuid.uuid4().hex}"
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    replay = await self._op_begin(
                        conn, op_id, "move", from_guild, from_user,
                        {"from": [from_guild, from_user],
                         "to": [to_guild, to_user],
                         "amount": amount})
                    if replay is not None:
                        return replay
                    bals = await self._lock_balances(conn, [
                        (from_guild, from_user), (to_guild, to_user)])
                    taken, from_new = await self._debit_locked(
                        conn, from_guild, from_user, amount,
                        bals[(from_guild, from_user)])
                    credited, to_new = await self._credit_capped(
                        conn, to_guild, to_user, taken)
                    to_before = to_new - credited
                    src = "user_balance_store.move_balance"
                    ent = f"{to_guild}:{to_user}"
                    if taken:
                        await _atomic_leg(
                            conn, op_id=op_id, leg="out",
                            guild_id=from_guild, user_id=from_user,
                            account="wallet", amount=-taken,
                            before=bals[(from_guild, from_user)],
                            after=from_new, op_type="transfer",
                            source=src, entity_id=ent,
                            metadata={"requested": amount})
                    if credited:
                        await _atomic_leg(
                            conn, op_id=op_id, leg="in",
                            guild_id=to_guild, user_id=to_user,
                            account="wallet", amount=credited,
                            before=to_before, after=to_new,
                            op_type="transfer", source=src,
                            entity_id=f"{from_guild}:{from_user}",
                            metadata={"requested": taken})
                    burn = taken - credited
                    if burn:
                        await _atomic_leg(
                            conn, op_id=op_id, leg="burn",
                            guild_id=to_guild, user_id=to_user,
                            account="wallet", amount=0,
                            before=to_new, after=to_new,
                            op_type="burn", source=src,
                            entity_id=f"{from_guild}:{from_user}",
                            metadata={"cap_burn": burn})
                    result = {
                        "status": "applied", "requested": amount,
                        "paid": taken, "credited": credited,
                        "from_balance": from_new, "to_balance": to_new,
                    }
                    await self._op_store(conn, op_id, result)
                    return result
        # JSON fallback — best effort, без атомарности между аккаунтами
        fb = await self.get_balance(from_guild, from_user)
        taken = min(amount, fb)
        if taken <= 0:
            return {"status": "applied", "requested": amount,
                    "paid": 0, "credited": 0,
                    "from_balance": fb, "to_balance": None}
        await self.subtract_balance(from_guild, from_user, taken)
        await self.add_balance(to_guild, to_user, taken)
        return {"status": "applied", "requested": amount,
                "paid": taken, "credited": taken,
                "from_balance": await self.get_balance(
                    from_guild, from_user),
                "to_balance": await self.get_balance(
                    to_guild, to_user)}

    async def distribute_balance(
        self, from_guild: int, from_user: int,
        legs: list[tuple[int, int, int]], *,
        op_id: str | None = None,
    ) -> dict:
        """Атомарно: один отправитель -> N получателей.

        legs = [(guild_id, user_id, amount), ...]. Списывается
        min(Σamount, баланс); распределение пропорционально запрошенным
        долям (floor), остаток сгорает — как в старой групповой
        механике (loot // n каждому)."""
        if not legs:
            raise ValueError("legs required")
        # Валидация каждой ноги ДО ветвления по режиму БД.
        for g, u, a in legs:
            if not isinstance(a, int) or isinstance(a, bool) or a < 0:
                raise ValueError("leg amount must be a non-negative int")
        total = sum(a for _, _, a in legs)
        if total == 0:
            # Все ноги по нулю — легитимный zero-value outcome.
            return {"status": "applied", "requested": 0, "paid": 0,
                    "from_balance": None,
                    "legs": [{"to": [g, u], "requested": a,
                              "credited": 0}
                             for g, u, a in legs]}
        if self._use_db:
            from storage.db import get_pool
            import uuid as _uuid
            op_id = op_id or f"dist:{_uuid.uuid4().hex}"
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    replay = await self._op_begin(
                        conn, op_id, "distribute", from_guild, from_user,
                        {"from": [from_guild, from_user],
                         "legs": [[g, u, a] for g, u, a in legs]})
                    if replay is not None:
                        return replay
                    accounts = [(from_guild, from_user)] + [
                        (g, u) for g, u, _ in legs]
                    bals = await self._lock_balances(conn, accounts)
                    paid, from_new = await self._debit_locked(
                        conn, from_guild, from_user, total,
                        bals[(from_guild, from_user)])
                    out_legs = []
                    src = "user_balance_store.distribute_balance"
                    if paid:
                        await _atomic_leg(
                            conn, op_id=op_id, leg="out",
                            guild_id=from_guild, user_id=from_user,
                            account="wallet", amount=-paid,
                            before=bals[(from_guild, from_user)],
                            after=from_new, op_type="payout",
                            source=src,
                            metadata={"requested": total})
                    for i, (g, u, amt) in enumerate(legs):
                        share = amt * paid // total if total else 0
                        if share <= 0:
                            out_legs.append({"to": [g, u],
                                             "requested": amt,
                                             "credited": 0})
                            continue
                        credited, new_bal = await self._credit_capped(
                            conn, g, u, share)
                        leg_before = new_bal - credited
                        if credited:
                            await _atomic_leg(
                                conn, op_id=op_id, leg=f"leg:{i}",
                                guild_id=g, user_id=u,
                                account="wallet", amount=credited,
                                before=leg_before, after=new_bal,
                                op_type="payout", source=src,
                                entity_id=f"{from_guild}:{from_user}",
                                metadata={"requested": amt,
                                          "share": share})
                        burn = share - credited
                        if burn:
                            await _atomic_leg(
                                conn, op_id=op_id, leg=f"burn:{i}",
                                guild_id=g, user_id=u,
                                account="wallet", amount=0,
                                before=new_bal, after=new_bal,
                                op_type="burn", source=src,
                                entity_id=f"{from_guild}:{from_user}",
                                metadata={"cap_burn": burn})
                        out_legs.append({"to": [g, u],
                                         "requested": amt,
                                         "credited": credited,
                                         "balance": new_bal})
                    result = {"status": "applied", "requested": total,
                              "paid": paid, "from_balance": from_new,
                              "legs": out_legs}
                    await self._op_store(conn, op_id, result)
                    return result
        # JSON fallback
        fb = await self.get_balance(from_guild, from_user)
        paid = min(total, fb)
        results = []
        for g, u, amt in legs:
            share = amt * paid // total
            if share > 0:
                await self.add_balance(g, u, share)
            results.append({"to": [g, u], "requested": amt,
                            "credited": share})
        await self.subtract_balance(from_guild, from_user, paid)
        return {"status": "applied", "requested": total, "paid": paid,
                "legs": results}

    async def collect_balance(
        self, froms: list[tuple[int, int]],
        to_guild: int, to_user: int, amount_each: int, *,
        target: int | None = None, op_id: str | None = None,
    ) -> dict:
        """Атомарно: N отправителей -> один получатель.

        Каждый отправитель платит min(amount_each, баланс, остаток
        target). target=None -> собрать сколько можно (полный сбор).
        """
        if amount_each <= 0:
            raise ValueError("Amount must be positive")
        if self._use_db:
            from storage.db import get_pool
            import uuid as _uuid
            op_id = op_id or f"collect:{_uuid.uuid4().hex}"
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    first = froms[0] if froms else (to_guild, to_user)
                    replay = await self._op_begin(
                        conn, op_id, "collect", first[0], first[1],
                        {"froms": [[g, u] for g, u in froms],
                         "to": [to_guild, to_user],
                         "each": amount_each, "target": target})
                    if replay is not None:
                        return replay
                    accounts = [(g, u) for g, u in froms] + [
                        (to_guild, to_user)]
                    bals = await self._lock_balances(conn, accounts)
                    remaining = target
                    collected = 0
                    details = []
                    src = "user_balance_store.collect_balance"
                    for g, u in sorted(set(froms)):
                        if remaining is not None and remaining <= 0:
                            break
                        cap_each = amount_each if remaining is None \
                            else min(amount_each, remaining)
                        before = bals[(g, u)]
                        taken, new_bal = await self._debit_locked(
                            conn, g, u, cap_each, before)
                        bals[(g, u)] = new_bal
                        if taken:
                            await _atomic_leg(
                                conn, op_id=op_id,
                                leg=f"from:{g}:{u}",
                                guild_id=g, user_id=u,
                                account="wallet", amount=-taken,
                                before=before, after=new_bal,
                                op_type="transfer", source=src,
                                entity_id=f"{to_guild}:{to_user}")
                        collected += taken
                        if remaining is not None:
                            remaining -= taken
                        details.append({"from": [g, u], "paid": taken})
                    credited, to_new = await self._credit_capped(
                        conn, to_guild, to_user, collected)
                    to_before = to_new - credited
                    if credited:
                        await _atomic_leg(
                            conn, op_id=op_id, leg="in",
                            guild_id=to_guild, user_id=to_user,
                            account="wallet", amount=credited,
                            before=to_before, after=to_new,
                            op_type="transfer", source=src,
                            entity_id="collect")
                    burn = collected - credited
                    if burn:
                        await _atomic_leg(
                            conn, op_id=op_id, leg="burn",
                            guild_id=to_guild, user_id=to_user,
                            account="wallet", amount=0,
                            before=to_new, after=to_new,
                            op_type="burn", source=src,
                            entity_id="collect",
                            metadata={"cap_burn": burn})
                    result = {"status": "applied",
                              "requested_each": amount_each,
                              "collected": collected,
                              "credited": credited,
                              "to_balance": to_new,
                              "details": details}
                    await self._op_store(conn, op_id, result)
                    return result
        # JSON fallback
        collected = 0
        details = []
        for g, u in froms:
            fb = await self.get_balance(g, u)
            pay = min(amount_each, fb)
            if pay > 0:
                await self.subtract_balance(g, u, pay)
                collected += pay
            details.append({"from": [g, u], "paid": pay})
        if collected > 0:
            await self.add_balance(to_guild, to_user, collected)
        return {"status": "applied", "requested_each": amount_each,
                "collected": collected, "details": details}

    async def collect_penalty(
        self, froms: list[tuple[int, int]],
        to_guild: int, to_user: int,
        base_each: int, total_target: int, *,
        op_id: str | None = None,
    ) -> dict:
        """Двухпроходный групповой штраф в ОДНОЙ транзакции.

        Проход 1: base_each с каждого платёжеспособного.
        Проход 2: дефицит (total_target - collected1) — каждый платит
        min(остаток, баланс, ещё-нужное), детерминированный порядок.
        Идентично прежней паре collect_balance-вызовов, но один
        business op_id и один commit — частичный сбор невозможен.
        Нулевые значения возвращают applied-результат без ошибок.
        """
        if base_each < 0 or total_target < 0:
            raise ValueError("Amounts must be non-negative")
        if self._use_db:
            from storage.db import get_pool
            import uuid as _uuid
            op_id = op_id or f"cpen:{_uuid.uuid4().hex}"
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    first = froms[0] if froms else (to_guild, to_user)
                    replay = await self._op_begin(
                        conn, op_id, "collect_penalty",
                        first[0], first[1],
                        {"froms": [[g, u] for g, u in froms],
                         "to": [to_guild, to_user],
                         "base_each": base_each,
                         "total_target": total_target})
                    if replay is not None:
                        return replay
                    accounts = [(g, u) for g, u in froms] + [
                        (to_guild, to_user)]
                    bals = await self._lock_balances(conn, accounts)
                    collected = 0
                    details = []
                    ordered = sorted(set(froms))
                    src = "user_balance_store.collect_penalty"
                    ent = f"{to_guild}:{to_user}"

                    async def _pen_debit(g, u, want, ptag):
                        nonlocal collected
                        before = bals[(g, u)]
                        taken, new_bal = await self._debit_locked(
                            conn, g, u, want, before)
                        bals[(g, u)] = new_bal
                        collected += taken
                        if taken:
                            await _atomic_leg(
                                conn, op_id=op_id, leg=f"{ptag}:{g}:{u}",
                                guild_id=g, user_id=u,
                                account="wallet", amount=-taken,
                                before=before, after=new_bal,
                                op_type="transfer", source=src,
                                entity_id=ent)
                        return taken

                    # Проход 1: base_each с каждого.
                    if base_each > 0:
                        for g, u in ordered:
                            taken = await _pen_debit(g, u, base_each, "p1")
                            details.append({"from": [g, u],
                                            "paid": taken})
                    # Проход 2: дефицит до total_target.
                    deficit = total_target - collected
                    if deficit > 0:
                        remaining = deficit
                        for g, u in ordered:
                            if remaining <= 0:
                                break
                            cap_each = min(deficit, remaining)
                            taken = await _pen_debit(g, u, cap_each, "p2")
                            remaining -= taken
                            if taken:
                                details.append({"from": [g, u],
                                                "paid": taken,
                                                "pass": 2})
                    credited, to_new = await self._credit_capped(
                        conn, to_guild, to_user, collected)
                    to_before = to_new - credited
                    if credited:
                        await _atomic_leg(
                            conn, op_id=op_id, leg="in",
                            guild_id=to_guild, user_id=to_user,
                            account="wallet", amount=credited,
                            before=to_before, after=to_new,
                            op_type="transfer", source=src,
                            entity_id="penalty")
                    burn = collected - credited
                    if burn:
                        await _atomic_leg(
                            conn, op_id=op_id, leg="burn",
                            guild_id=to_guild, user_id=to_user,
                            account="wallet", amount=0,
                            before=to_new, after=to_new,
                            op_type="burn", source=src,
                            entity_id="penalty",
                            metadata={"cap_burn": burn})
                    result = {"status": "applied",
                              "base_each": base_each,
                              "total_target": total_target,
                              "collected": collected,
                              "credited": credited,
                              "to_balance": to_new,
                              "details": details}
                    await self._op_store(conn, op_id, result)
                    return result
        # JSON fallback — та же двухпроходная семантика без tx.
        collected = 0
        details = []
        for g, u in sorted(set(froms)):
            fb = await self.get_balance(g, u)
            pay = min(base_each, fb)
            if pay > 0:
                await self.subtract_balance(g, u, pay)
                collected += pay
            details.append({"from": [g, u], "paid": pay})
        deficit = total_target - collected
        if deficit > 0:
            for g, u in sorted(set(froms)):
                if deficit <= 0:
                    break
                fb = await self.get_balance(g, u)
                pay = min(deficit, fb)
                if pay > 0:
                    await self.subtract_balance(g, u, pay)
                    collected += pay
                    deficit -= pay
        if collected > 0:
            await self.add_balance(to_guild, to_user, collected)
        return {"status": "applied", "base_each": base_each,
                "total_target": total_target, "collected": collected,
                "details": details}

    async def credit_fanout(
        self, legs: list[tuple[int, int, int]], *,
        op_id: str | None = None,
    ) -> dict:
        """Атомарный mint N получателям (продажа предмета -> доли).

        legs = [(guild_id, user_id, amount), ...]; amount >= 0.
        Каждая нога зачисляется cap-aware НЕЗАВИСИМО (это эмиссия,
        не перевод — пропорционального деления нет). Одна транзакция,
        детерминированный lock-order, balance_ops идемпотентность.
        Нулевые суммы — легитимный исход (applied, credited=0),
        исключений нет.
        """
        for g, u, a in legs:
            if not isinstance(a, int) or isinstance(a, bool) or a < 0:
                raise ValueError("leg amount must be a non-negative int")
        if self._use_db:
            from storage.db import get_pool
            import uuid as _uuid
            op_id = op_id or f"fanout:{_uuid.uuid4().hex}"
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    owner = legs[0][:2] if legs else (0, 0)
                    replay = await self._op_begin(
                        conn, op_id, "fanout",
                        owner[0], owner[1],
                        {"legs": [[g, u, a] for g, u, a in legs]})
                    if replay is not None:
                        return replay
                    accounts = [(g, u) for g, u, _ in legs]
                    bals = await self._lock_balances(conn, accounts)
                    out_legs = []
                    src = "user_balance_store.credit_fanout"
                    for i, (g, u, amt) in enumerate(legs):
                        if amt <= 0:
                            out_legs.append({"to": [g, u],
                                             "requested": amt,
                                             "credited": 0})
                            continue
                        credited, new_bal = await self._credit_capped(
                            conn, g, u, amt)
                        bals[(g, u)] = new_bal
                        leg_before = new_bal - credited
                        if credited:
                            await _atomic_leg(
                                conn, op_id=op_id, leg=f"leg:{i}",
                                guild_id=g, user_id=u,
                                account="wallet", amount=credited,
                                before=leg_before, after=new_bal,
                                op_type="payout", source=src,
                                metadata={"requested": amt})
                        burn = amt - credited
                        if burn:
                            await _atomic_leg(
                                conn, op_id=op_id, leg=f"burn:{i}",
                                guild_id=g, user_id=u,
                                account="wallet", amount=0,
                                before=new_bal, after=new_bal,
                                op_type="burn", source=src,
                                metadata={"cap_burn": burn})
                        out_legs.append({"to": [g, u],
                                         "requested": amt,
                                         "credited": credited,
                                         "balance": new_bal})
                    result = {"status": "applied", "legs": out_legs}
                    await self._op_store(conn, op_id, result)
                    return result
        # JSON fallback
        out_legs = []
        for g, u, amt in legs:
            if amt > 0:
                await self.add_balance(g, u, amt)
            out_legs.append({"to": [g, u], "requested": amt,
                             "credited": amt if amt > 0 else 0})
        return {"status": "applied", "legs": out_legs}

    async def reset_user(self, guild_id: int, user_id: int,
                         *, ledger: dict | None = None) -> None:
        """Reset user balance to default (100 coins)."""
        if self._use_db:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        "SELECT balance FROM user_balance"
                        " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                        guild_id, user_id)
                    before = int(row["balance"]) if row else 0
                    await conn.execute(
                        "DELETE FROM user_balance WHERE guild_id = $1 AND user_id = $2",
                        guild_id, user_id
                    )
                    await _journal(
                        conn, guild_id=guild_id, user_id=user_id,
                        account="wallet", amount=-before, before=before,
                        after=0, method="reset_user",
                        ledger={**(ledger or {}), "op_type": "reset"})
        else:
            key = f"{guild_id}:{user_id}"
            if key in self._balances:
                del self._balances[key]
                self.save()


user_balance_store = UserBalanceStore()
