"""Real-PostgreSQL tests for Economy Ledger 1.0.

pgserver даёт изолированный PostgreSQL; все проверки идут через
независимые connections — настоящие транзакции и row locks.
Покрытие: журналирование мутаций баланса, идемпотентность op_id,
атомарность ledger+balance, transfer legs, opening snapshot,
reconciliation, cap-aware amounts.
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage import economy_ledger as el
from storage.user_balance_store import user_balance_store
from storage.user_bank_store import user_bank_store

G, U, U2 = 1196165488565289012, 1001, 1002

_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_balance (
    guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
    balance INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id));
CREATE TABLE IF NOT EXISTS user_bank (
    guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
    bank_balance INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id));
CREATE TABLE IF NOT EXISTS user_decay_marks (
    guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL, day DATE NOT NULL,
    PRIMARY KEY (guild_id, user_id, day));
CREATE TABLE IF NOT EXISTS admin_finance_ops (
    op_id TEXT PRIMARY KEY,
    guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
    amount INTEGER NOT NULL, applied INTEGER NOT NULL,
    new_balance INTEGER NOT NULL,
    actor_id BIGINT NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS match_coin_grants (
    match_id TEXT NOT NULL, guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL, amount INTEGER NOT NULL,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (match_id, user_id));
"""


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_ledger")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=4, max_size=8)
    prev_url = dbmod.DATABASE_URL
    prev_pool = dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    user_balance_store._use_db = True
    user_bank_store._db_mode = True
    async with pool.acquire() as conn:
        await conn.execute(_SCHEMA)
        await el.ensure_schema(conn)
        for t in ("user_balance", "user_bank", "user_decay_marks",
                  "admin_finance_ops", "match_coin_grants",
                  "economy_ledger"):
            await conn.execute(f"DELETE FROM {t}")
    try:
        yield pool
    finally:
        dbmod._pool = prev_pool
        dbmod.DATABASE_URL = prev_url
        await pool.close()


async def _seed(pool, user, amount, bank=0):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,$2,$3) ON CONFLICT (guild_id,user_id)"
            " DO UPDATE SET balance=$3", G, user, amount)
        if bank:
            await conn.execute(
                "INSERT INTO user_bank (guild_id,user_id,bank_balance)"
                " VALUES ($1,$2,$3) ON CONFLICT (guild_id,user_id)"
                " DO UPDATE SET bank_balance=$3", G, user, bank)


async def _bal(pool, user):
    async with pool.acquire() as conn:
        return int(await conn.fetchval(
            "SELECT balance FROM user_balance WHERE guild_id=$1"
            " AND user_id=$2", G, user))


async def _ledger_rows(pool, user, account="wallet"):
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT * FROM economy_ledger WHERE guild_id=$1"
            " AND user_id=$2 AND account=$3 ORDER BY entry_id",
            G, user, account)


@pytest.mark.asyncio
async def test_add_balance_journals_actual_delta(pg_pool):
    await _seed(pg_pool, U, 1000)
    new = await user_balance_store.add_balance(
        G, U, 250, ledger={"op_type": "mint", "source": "test"})
    assert new == 1250
    rows = await _ledger_rows(pg_pool, U)
    assert len(rows) == 1
    r = rows[0]
    assert r["amount"] == 250 and r["balance_before"] == 1000
    assert r["balance_after"] == 1250 and r["op_type"] == "mint"
    assert r["balance_after"] - r["balance_before"] == r["amount"]


@pytest.mark.asyncio
async def test_cap_credits_actual_not_nominal(pg_pool, monkeypatch):
    import storage.user_balance_store as ubs
    monkeypatch.setattr(ubs, "_max_balance", lambda: 1000)
    await _seed(pg_pool, U, 950)
    await user_balance_store.add_balance(G, U, 500)
    rows = await _ledger_rows(pg_pool, U)
    assert rows[-1]["amount"] == 50  # capped, not 500
    assert await _bal(pg_pool, U) == 1000


@pytest.mark.asyncio
async def test_admin_adjust_idempotent_single_ledger_row(pg_pool):
    await _seed(pg_pool, U, 100)
    r1 = await user_balance_store.admin_adjust(
        G, U, 300, "adj-op-1", actor_id=7, reason="t")
    r2 = await user_balance_store.admin_adjust(
        G, U, 300, "adj-op-1", actor_id=7, reason="t")
    assert r1["status"] == "applied" and r2["status"] == "duplicate"
    assert await _bal(pg_pool, U) == 400
    rows = [r for r in await _ledger_rows(pg_pool, U)
            if r["operation_id"] == "adminadj:adj-op-1"]
    assert len(rows) == 1 and rows[0]["amount"] == 300


@pytest.mark.asyncio
async def test_transfer_two_legs_shared_tx_conserved(pg_pool):
    await _seed(pg_pool, U, 10000)
    await _seed(pg_pool, U2, 0)
    res = await user_balance_store.transfer_balance(G, U, G, U2, 1000)
    fee = res["fee"]
    assert await _bal(pg_pool, U) == 10000 - 1000 - fee
    assert await _bal(pg_pool, U2) == 1000
    out_rows = await _ledger_rows(pg_pool, U)
    in_rows = await _ledger_rows(pg_pool, U2)
    assert out_rows[-1]["amount"] == -(1000 + fee)
    assert in_rows[-1]["amount"] == 1000
    assert out_rows[-1]["tx_id"] == in_rows[-1]["tx_id"]
    assert out_rows[-1]["op_type"] == "transfer"


@pytest.mark.asyncio
async def test_ledger_failure_rolls_back_balance(pg_pool):
    """Ledger write failure inside tx must abort the balance change."""
    await _seed(pg_pool, U, 500)

    async def _bad_tx():
        async with pg_pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "UPDATE user_balance SET balance=900"
                    " WHERE guild_id=$1 AND user_id=$2", G, U)
                await el.record(
                    conn, operation_id="bad-op", guild_id=G, user_id=U,
                    account="wallet", amount=400, balance_before=500,
                    balance_after=900, op_type="not_a_type",
                    source="test")
    with pytest.raises(ValueError):
        await _bad_tx()
    assert await _bal(pg_pool, U) == 500  # rolled back


@pytest.mark.asyncio
async def test_divergent_operation_id_rejected(pg_pool):
    await _seed(pg_pool, U, 100)
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE user_balance SET balance=150"
                " WHERE guild_id=$1 AND user_id=$2", G, U)
            await el.record(
                conn, operation_id="dup-op", guild_id=G, user_id=U,
                account="wallet", amount=50, balance_before=100,
                balance_after=150, op_type="adjust", source="t1")
    async def _div_tx():
        async with pg_pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "UPDATE user_balance SET balance=200"
                    " WHERE guild_id=$1 AND user_id=$2", G, U)
                await el.record(
                    conn, operation_id="dup-op", guild_id=G, user_id=U,
                    account="wallet", amount=50, balance_before=150,
                    balance_after=200, op_type="adjust", source="t2")
    with pytest.raises(RuntimeError, match="collision"):
        await _div_tx()


@pytest.mark.asyncio
async def test_opening_snapshot_and_reconciliation(pg_pool):
    await _seed(pg_pool, U, 700, bank=300)
    await _seed(pg_pool, U2, 50)
    async with pg_pool.acquire() as conn:
        counts = await el.snapshot_opening_balances(conn, guild_id=G)
    assert counts == {"wallet": 2, "bank": 1}
    # Idempotent: second snapshot writes nothing new.
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
        rows = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger WHERE op_type='opening'")
    assert rows == 3
    # Post-snapshot ops reconcile cleanly.
    await user_balance_store.add_balance(G, U, 100)
    await user_bank_store.add_to_bank(G, U, 40)
    async with pg_pool.acquire() as conn:
        rec = await el.reconciliation(conn, guild_id=G)
    assert rec["wallet"] == [] and rec["bank"] == []


@pytest.mark.asyncio
async def test_uninstrumented_write_detected_by_reconciliation(pg_pool):
    await _seed(pg_pool, U2, 50)
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
    # Direct SQL bypassing the ledger — reconciliation must flag it.
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "UPDATE user_balance SET balance=77"
            " WHERE guild_id=$1 AND user_id=$2", G, U2)
    async with pg_pool.acquire() as conn:
        rec = await el.reconciliation(conn, guild_id=G)
    assert any(d["user_id"] == U2 and d["diff"] == 27
               for d in rec["wallet"])


@pytest.mark.asyncio
async def test_bank_store_atomic_and_journaled(pg_pool):
    await _seed(pg_pool, U, 0, bank=0)
    await user_bank_store.add_to_bank(G, U, 500)
    await user_bank_store.subtract_from_bank(G, U, 200)
    assert await user_bank_store.get_bank_balance(G, U) == 300
    rows = await _ledger_rows(pg_pool, U, account="bank")
    assert [int(r["amount"]) for r in rows] == [500, -200]
    assert rows[0]["balance_after"] - rows[0]["balance_before"] == 500


@pytest.mark.asyncio
async def test_concurrent_debits_serialize(pg_pool):
    await _seed(pg_pool, U, 1000)
    results = await asyncio.gather(
        user_balance_store.subtract_balance(G, U, 400),
        user_balance_store.subtract_balance(G, U, 400),
        user_balance_store.subtract_balance(G, U, 400),
        return_exceptions=True,
    )
    # Exactly two succeed (1000 - 800 = 200 left); one raises.
    assert sum(1 for r in results if isinstance(r, ValueError)) == 1
    assert await _bal(pg_pool, U) == 200
    rows = await _ledger_rows(pg_pool, U)
    assert sum(int(r["amount"]) for r in rows) == -800
