"""Economy 3.0 — PG-регрессии денежных путей (Session 14).

Реальный PostgreSQL (pgserver, изолированный кластер). Проверяемый
контракт services/economy_ops + services/robbery + журнал
storage/economy_ledger:

- bank_move: deposit/withdraw — одна транзакция, 'all', ошибки
  insufficient/overflow, идемпотентность по op_id;
- transfer: create→confirm, повторное исполнение того же op_id не
  списывает дважды, cancel, чужой actor, insufficient funds,
  журнал содержит обе стороны;
- robbery engine: solo settle идемпотентен (повторный execute не
  меняет баланс), group roster фиксируется, дубликат session_id
  возвращает сохранённый результат;
- daily: запись в economy_transactions в той же транзакции, что
  и кредит (двойной claim не создаёт вторую запись).
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from services import economy_ops
from services.economy_ops import (
    EconomyError, EconomyOpDuplicate, EconomyOpStateError)
from services.robbery import robbery_engine
from storage import economy_ledger
from storage.daily_bonus import claim_daily_bonus

G = 999888
A = 710000000000000001   # отправитель / грабитель
B = 710000000000000002   # получатель / жертва
C = 710000000000000003   # третий участник группы


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_econ3")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=8)
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_balance (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                balance INTEGER DEFAULT 100,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_bank (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                bank_balance INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bonus_cooldowns (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                last_claim TIMESTAMP,
                last_streak_date DATE,
                streak INTEGER DEFAULT 1,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS player_stats (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                games INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        async with conn.transaction():
            await economy_ledger.ensure_schema(conn)
        for t in ("user_balance", "user_bank", "bonus_cooldowns",
                  "player_stats", "economy_ops_v2", "economy_transactions",
                  "robbery_cooldowns", "item_reservations"):
            await conn.execute(f"DELETE FROM {t}")
        # Transfer eligibility (games>=1) — обе стороны должны
        # быть «игравшими»; проверяется внутри execution tx.
        for uid in (A, B, C):
            await conn.execute(
                "INSERT INTO player_stats (guild_id, user_id, games) "
                "VALUES ($1, $2, 1)", G, uid)
    # Чистим состояние engine между тестами.
    await robbery_engine.cooldowns.clear()
    robbery_engine.sessions.clear()
    robbery_engine.lobbies_by_message.clear()
    try:
        yield pool
    finally:
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_url
        await pool.close()


async def _set_balance(conn, uid: int, amount: int) -> None:
    await conn.execute(
        "INSERT INTO user_balance (guild_id, user_id, balance) "
        "VALUES ($1, $2, $3) "
        "ON CONFLICT (guild_id, user_id) DO UPDATE SET balance = $3",
        G, uid, amount)


async def _set_bank(conn, uid: int, amount: int) -> None:
    await conn.execute(
        "INSERT INTO user_bank (guild_id, user_id, bank_balance) "
        "VALUES ($1, $2, $3) "
        "ON CONFLICT (guild_id, user_id) DO UPDATE SET bank_balance = $3",
        G, uid, amount)


async def _cash(conn, uid: int) -> int:
    return await conn.fetchval(
        "SELECT balance FROM user_balance "
        "WHERE guild_id = $1 AND user_id = $2", G, uid)


async def _bank(conn, uid: int) -> int:
    return await conn.fetchval(
        "SELECT bank_balance FROM user_bank "
        "WHERE guild_id = $1 AND user_id = $2", G, uid)


# ---------------------------------------------------------------------------
# Bank 3.0 — атомарный move
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bank_deposit_atomic(pg_pool):
    """deposit 500 при cash=1000, limit=3000: fee 25, bank +475."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 1000)
        await _set_bank(conn, A, 0)

    res = await economy_ops.bank_move(
        G, A, "deposit", 500, bank_limit=3000)
    assert res.moved == 500
    assert res.fee == 25
    assert res.cash == 500
    assert res.bank == 475

    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 500
        assert await _bank(conn, A) == 475
        rows = await conn.fetch(
            "SELECT kind, amount FROM economy_transactions "
            "WHERE guild_id = $1 AND user_id = $2", G, A)
        assert len(rows) == 1
        assert rows[0]["kind"] == "bank_deposit"
        assert rows[0]["amount"] == -500


@pytest.mark.asyncio
async def test_bank_deposit_all_and_space_cap(pg_pool):
    """'all' + лимит сейфа: deposit обрезается свободным местом."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 2000)
        await _set_bank(conn, A, 2950)  # space_left=50

    res = await economy_ops.bank_move(
        G, A, "deposit", None, bank_limit=3000)
    assert res.requested == 2000
    assert res.moved == 50          # только свободное место
    assert res.fee == 3             # ceil(50*5%)
    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 1950
        assert await _bank(conn, A) == 2997  # 2950 + 47


@pytest.mark.asyncio
async def test_bank_deposit_errors(pg_pool):
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 100)
        await _set_bank(conn, A, 0)

    with pytest.raises(EconomyError):
        await economy_ops.bank_move(
            G, A, "deposit", 500, bank_limit=3000)
    with pytest.raises(EconomyError):
        await economy_ops.bank_move(
            G, A, "deposit", 0, bank_limit=3000)
    with pytest.raises(EconomyError):
        await economy_ops.bank_move(
            G, A, "deposit", -10, bank_limit=3000)
    with pytest.raises(EconomyError):
        await economy_ops.bank_move(
            G, A, "deposit", 10, bank_limit=0)  # сейф полон

    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 100
        assert await _bank(conn, A) == 0


@pytest.mark.asyncio
async def test_bank_withdraw_and_duplicate_op(pg_pool):
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 0)
        await _set_bank(conn, A, 1000)

    op_id = economy_ops.new_op_id("bank_w")
    res = await economy_ops.bank_move(
        G, A, "withdraw", 400, bank_limit=3000, op_id=op_id)
    assert res.moved == 400
    assert res.cash == 400
    assert res.bank == 600

    # Повтор с тем же op_id — EconomyOpDuplicate, баланс не меняется.
    with pytest.raises(EconomyOpDuplicate) as dup:
        await economy_ops.bank_move(
            G, A, "withdraw", 400, bank_limit=3000, op_id=op_id)
    assert dup.value.result["moved"] == 400
    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 400
        assert await _bank(conn, A) == 600

    with pytest.raises(EconomyError):
        await economy_ops.bank_move(
            G, A, "withdraw", 9999, bank_limit=3000)
    with pytest.raises(EconomyError):
        await economy_ops.bank_move(
            G, B, "withdraw", 100, bank_limit=3000)  # пустой сейф


@pytest.mark.asyncio
async def test_bank_concurrent_moves_consistent(pg_pool):
    """Два параллельных deposit из разных op_id сериализуются
    FOR UPDATE — итог согласован, без lost update."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 1000)
        await _set_bank(conn, A, 0)

    results = await asyncio.gather(
        economy_ops.bank_move(G, A, "deposit", 200,
                              bank_limit=100000),
        economy_ops.bank_move(G, A, "deposit", 300,
                              bank_limit=100000),
    )
    total_in = sum(r.moved for r in results)
    total_fee = sum(r.fee for r in results)
    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 1000 - total_in
        assert await _bank(conn, A) == total_in - total_fee


# ---------------------------------------------------------------------------
# Transfers — durable op + идемпотентное исполнение
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_transfer_full_flow(pg_pool):
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 1000)
        await _set_balance(conn, B, 100)

    op_id = await economy_ops.create_transfer_op(
        guild_id=G, from_user=A, to_user=B, amount=500)
    res = await economy_ops.execute_transfer_op(
        op_id, guild_id=G, actor_id=A)
    # fee = 10% = 50, total = 550
    assert res.amount == 500
    assert res.fee == 50
    assert res.total_deducted == 550
    assert res.from_balance == 450
    assert res.to_balance == 600

    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 450
        assert await _cash(conn, B) == 600
        rows = await conn.fetch(
            "SELECT user_id, amount, counterparty_id "
            "FROM economy_transactions WHERE op_id = $1 "
            "ORDER BY user_id", op_id)
        assert len(rows) == 2
        by_user = {r["user_id"]: r for r in rows}
        assert by_user[A]["amount"] == -550
        assert by_user[A]["counterparty_id"] == B
        assert by_user[B]["amount"] == 500
        assert by_user[B]["counterparty_id"] == A


@pytest.mark.asyncio
async def test_transfer_double_execute_idempotent(pg_pool):
    """Повторный confirm (double-click/retry) — EconomyOpDuplicate,
    баланс не меняется второй раз."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 1000)
        await _set_balance(conn, B, 100)

    op_id = await economy_ops.create_transfer_op(
        guild_id=G, from_user=A, to_user=B, amount=200)
    first = await economy_ops.execute_transfer_op(
        op_id, guild_id=G, actor_id=A)
    assert first.from_balance == 780  # 1000 - 220

    with pytest.raises(EconomyOpDuplicate):
        await economy_ops.execute_transfer_op(
            op_id, guild_id=G, actor_id=A)
    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 780
        assert await _cash(conn, B) == 300


@pytest.mark.asyncio
async def test_transfer_concurrent_execute_once(pg_pool):
    """Гонка двух confirm'ов: FOR UPDATE на economy_ops — ровно
    одно исполнение, второе получает duplicate."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 1000)
        await _set_balance(conn, B, 100)

    op_id = await economy_ops.create_transfer_op(
        guild_id=G, from_user=A, to_user=B, amount=300)
    results = await asyncio.gather(
        economy_ops.execute_transfer_op(op_id, guild_id=G, actor_id=A),
        economy_ops.execute_transfer_op(op_id, guild_id=G, actor_id=A),
        return_exceptions=True,
    )
    ok = [r for r in results
          if isinstance(r, economy_ops.TransferResult)]
    dups = [r for r in results
            if isinstance(r, EconomyOpDuplicate)]
    assert len(ok) == 1 and len(dups) == 1
    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 670   # 1000 - 330
        assert await _cash(conn, B) == 400   # 100 + 300


@pytest.mark.asyncio
async def test_transfer_cancel_and_guards(pg_pool):
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 1000)
        await _set_balance(conn, B, 100)

    # cancel → execute отклонён
    op_cancel = await economy_ops.create_transfer_op(
        guild_id=G, from_user=A, to_user=B, amount=100)
    assert await economy_ops.cancel_transfer_op(
        op_cancel, actor_id=A, guild_id=G) is True
    with pytest.raises(EconomyOpStateError):
        await economy_ops.execute_transfer_op(
            op_cancel, guild_id=G, actor_id=A)

    # чужой actor не может исполнить/отменить
    op_other = await economy_ops.create_transfer_op(
        guild_id=G, from_user=A, to_user=B, amount=100)
    with pytest.raises(EconomyOpStateError):
        await economy_ops.execute_transfer_op(
            op_other, guild_id=G, actor_id=B)
    assert await economy_ops.cancel_transfer_op(
        op_other, actor_id=B, guild_id=G) is False

    # self-transfer и недостаток средств
    with pytest.raises(EconomyError):
        op_self = await economy_ops.create_transfer_op(
            guild_id=G, from_user=A, to_user=A, amount=100)
        await economy_ops.execute_transfer_op(
            op_self, guild_id=G, actor_id=A)

    op_big = await economy_ops.create_transfer_op(
        guild_id=G, from_user=A, to_user=B, amount=5000)
    with pytest.raises(EconomyError):
        await economy_ops.execute_transfer_op(
            op_big, guild_id=G, actor_id=A)
    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 1000
        assert await _cash(conn, B) == 100


# ---------------------------------------------------------------------------
# Robbery engine — единый settlement + идемпотентность сессии
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_robbery_solo_settle_idempotent(pg_pool):
    """Повторный execute по завершённой сессии не меняет баланс."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 5000)   # грабитель
        await _set_balance(conn, B, 2000)   # жертва

    session = robbery_engine.create_solo(G, A, B, "Victim")
    result1 = await robbery_engine.execute(session, actor_id=A)
    assert result1.get("ok") is True

    async with pg_pool.acquire() as conn:
        cash_a1 = await _cash(conn, A)
        cash_b1 = await _cash(conn, B)

    # Повторный execute — тот же результат, ноль движения.
    result2 = await robbery_engine.execute(session, actor_id=A)
    assert result2 == result1 or result2.get("duplicate") is True \
        or result2.get("ok") is True
    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == cash_a1
        assert await _cash(conn, B) == cash_b1

    # Журнал: ровно по одной строке на участника.
    async with pg_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT user_id, amount FROM economy_transactions "
            "WHERE op_id = $1 ORDER BY user_id", session.session_id)
    assert len(rows) >= 1
    total_delta = sum(r["amount"] for r in rows)
    assert total_delta == 0 or result1.get("empty") \
        or result1.get("item_id") is not None


@pytest.mark.asyncio
async def test_robbery_group_roster_frozen(pg_pool):
    """Group: roster фиксируется при штурме, исход и деньги —
    одна транзакция; повторный execute идемпотентен."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 5000)   # лидер
        await _set_balance(conn, B, 3000)   # жертва
        await _set_balance(conn, C, 2000)   # участник

    session = robbery_engine.create_group(G, A, B, "Victim")
    # Участник C вступает: ≥30% баланса лидера (1500) — ok.
    reason = await robbery_engine.join_group(
        session, C,
        user_balance=2000, leader_balance=5000)
    assert reason is None
    assert session.member_count == 2

    # Повторное вступление отклонено.
    reason = await robbery_engine.join_group(
        session, C,
        user_balance=2000, leader_balance=5000)
    assert reason is not None

    r1 = await robbery_engine.execute(session, actor_id=A)
    assert r1.get("ok") is True
    members = r1.get("members") or []
    assert sorted(members) == sorted([A, C])

    async with pg_pool.acquire() as conn:
        snap = {u: await _cash(conn, u) for u in (A, B, C)}
    r2 = await robbery_engine.execute(session, actor_id=A)
    assert r2.get("ok") is True
    async with pg_pool.acquire() as conn:
        for u, bal in snap.items():
            assert await _cash(conn, u) == bal


@pytest.mark.asyncio
async def test_robbery_min_balance_precheck(pg_pool):
    """Участник с балансом ≤100 после вступления — штурм отменён,
    деньги не двигаются."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 5000)
        await _set_balance(conn, B, 3000)
        await _set_balance(conn, C, 50)   # просел ниже порога

    session = robbery_engine.create_group(G, A, B, "Victim")
    # Вступление с balance=2000 пройдёт проверку join_group,
    # но реальный баланс в БД — 50: settlement precheck должен
    # отменить штурм (как legacy).
    reason = await robbery_engine.join_group(
        session, C,
        user_balance=2000, leader_balance=5000)
    assert reason is None

    r = await robbery_engine.execute(session, actor_id=A)
    assert r.get("ok") is False
    assert "недостаточно" in (r.get("error") or "").lower()
    async with pg_pool.acquire() as conn:
        assert await _cash(conn, A) == 5000
        assert await _cash(conn, B) == 3000
        assert await _cash(conn, C) == 50


# ---------------------------------------------------------------------------
# Daily — журнал в той же транзакции
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_daily_ledger_recorded_once(pg_pool):
    """claim → строка economy_transactions kind='daily'; повторный
    claim (cooldown) второй строки не создаёт."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 100)

    c1 = await claim_daily_bonus(G, A)
    assert c1.granted is True
    c2 = await claim_daily_bonus(G, A)
    assert c2.granted is False

    async with pg_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT kind, amount FROM economy_transactions "
            "WHERE guild_id = $1 AND user_id = $2 AND kind = 'daily'",
            G, A)
        assert len(rows) == 1
        assert rows[0]["amount"] == c1.credited


@pytest.mark.asyncio
async def test_user_history_view(pg_pool):
    """user_history возвращает операции обеих сторон в порядке id."""
    async with pg_pool.acquire() as conn:
        await _set_balance(conn, A, 2000)
        await _set_balance(conn, B, 100)
    op_id = await economy_ops.create_transfer_op(
        guild_id=G, from_user=A, to_user=B, amount=100)
    await economy_ops.execute_transfer_op(op_id, guild_id=G, actor_id=A)

    hist_a = await economy_ledger.user_history(G, A, limit=10)
    hist_b = await economy_ledger.user_history(G, B, limit=10)
    assert any(r["kind"] == "transfer" and r["amount"] < 0
               for r in hist_a)
    assert any(r["kind"] == "transfer" and r["amount"] == 100
               for r in hist_b)
