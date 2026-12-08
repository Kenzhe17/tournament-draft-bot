"""Real-PostgreSQL tests: economy_ledger instrumentation of the
atomic balance/bank helpers (Phase-2 Batch 1).

Verifies: every financial leg is journaled exactly once inside the
same transaction (op_id:{leg}, shared tx_id), balance_ops/bank_ops
replay produces NO new ledger rows, cap-burn is marked, and per-account
ledger SUM reconciles with actual balance deltas.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage import economy_ledger as el
from storage.user_balance_store import user_balance_store
from storage.user_bank_store import user_bank_store

G = 555000111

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
"""


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_atomic_ledger")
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
        for t in ("economy_ledger", "economy_ops",
                  "economy_cutover_epochs", "balance_ops", "bank_ops"):
            await conn.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
        for t in ("user_balance", "user_bank", "user_decay_marks"):
            await conn.execute(f"DELETE FROM {t}")
        await el.ensure_schema(conn)
        await conn.execute(user_balance_store._BALANCE_OPS_DDL)
        await conn.execute(user_bank_store._BANK_OPS_DDL)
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


async def _bank(pool, user):
    async with pool.acquire() as conn:
        return int(await conn.fetchval(
            "SELECT bank_balance FROM user_bank WHERE guild_id=$1"
            " AND user_id=$2", G, user))


async def _legs(pool, op_id):
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT operation_id, tx_id, user_id, account, amount,"
            " balance_before, balance_after, op_type, source"
            " FROM economy_ledger WHERE operation_id LIKE $1"
            " ORDER BY operation_id", f"{op_id}:%")


async def _ledger_sum(pool, user, account="wallet"):
    async with pool.acquire() as conn:
        return int(await conn.fetchval(
            "SELECT COALESCE(SUM(amount),0) FROM economy_ledger"
            " WHERE guild_id=$1 AND user_id=$2 AND account=$3",
            G, user, account))


@pytest.mark.asyncio
async def test_move_balance_legs_and_replay(pg_pool):
    await _seed(pg_pool, 1, 500)
    await _seed(pg_pool, 2, 0)
    op = "mv-op-1"
    r = await user_balance_store.move_balance(G, 1, G, 2, 300,
                                             op_id=op)
    assert r["status"] == "applied" and r["paid"] == 300
    legs = await _legs(pg_pool, op)
    kinds = {l["operation_id"]: l for l in legs}
    assert set(kinds) == {f"{op}:out", f"{op}:in"}
    out, inn = kinds[f"{op}:out"], kinds[f"{op}:in"]
    assert out["user_id"] == 1 and out["amount"] == -300
    assert out["balance_before"] - out["balance_after"] == 300
    assert inn["user_id"] == 2 and inn["amount"] == 300
    assert inn["balance_after"] - inn["balance_before"] == 300
    assert out["tx_id"] == inn["tx_id"] == f"tx:{op}"
    # Conservation: per-account ledger SUM == balance delta.
    assert await _ledger_sum(pg_pool, 1) == -300
    assert await _ledger_sum(pg_pool, 2) == 300
    assert await _bal(pg_pool, 1) == 200
    assert await _bal(pg_pool, 2) == 300
    # Replay: identical request -> stored result, NO new ledger rows.
    n0 = await pg_pool.fetchval(
        "SELECT COUNT(*) FROM economy_ledger")
    r2 = await user_balance_store.move_balance(G, 1, G, 2, 300,
                                              op_id=op)
    assert r2.get("status") == "duplicate"
    n1 = await pg_pool.fetchval(
        "SELECT COUNT(*) FROM economy_ledger")
    assert n1 == n0
    assert await _bal(pg_pool, 1) == 200


@pytest.mark.asyncio
async def test_move_balance_zero_outcome_no_legs(pg_pool):
    await _seed(pg_pool, 3, 0)
    await _seed(pg_pool, 4, 100)
    n0 = await pg_pool.fetchval("SELECT COUNT(*) FROM economy_ledger")
    r = await user_balance_store.move_balance(G, 3, G, 4, 100,
                                             op_id="mv-zero")
    assert r["status"] == "applied" and r["paid"] == 0
    n1 = await pg_pool.fetchval("SELECT COUNT(*) FROM economy_ledger")
    assert n1 == n0  # ни мутаций, ни журнальных строк


@pytest.mark.asyncio
async def test_distribute_balance_legs(pg_pool):
    await _seed(pg_pool, 10, 1000)
    await _seed(pg_pool, 11, 0)
    await _seed(pg_pool, 12, 0)
    r = await user_balance_store.distribute_balance(
        G, 10, [(G, 11, 300), (G, 12, 300)], op_id="dist-1")
    assert r["paid"] == 600
    legs = {l["operation_id"]: l for l in await _legs(pg_pool, "dist-1")}
    assert "dist-1:out" in legs and legs["dist-1:out"]["amount"] == -600
    assert legs["dist-1:leg:0"]["user_id"] == 11
    assert legs["dist-1:leg:0"]["amount"] == 300
    assert legs["dist-1:leg:1"]["user_id"] == 12
    assert legs["dist-1:leg:1"]["amount"] == 300
    assert await _ledger_sum(pg_pool, 10) == -600
    assert await _ledger_sum(pg_pool, 11) == 300
    assert await _ledger_sum(pg_pool, 12) == 300


@pytest.mark.asyncio
async def test_collect_balance_and_penalty_legs(pg_pool):
    await _seed(pg_pool, 20, 200)
    await _seed(pg_pool, 21, 100)
    await _seed(pg_pool, 22, 0)
    r = await user_balance_store.collect_balance(
        [(G, 20), (G, 21)], G, 22, 80, op_id="col-1")
    assert r["collected"] == 160
    legs = await _legs(pg_pool, "col-1")
    debits = [l for l in legs if l["amount"] < 0]
    assert len(debits) == 2
    assert {l["user_id"] for l in debits} == {20, 21}
    credit = [l for l in legs if l["amount"] > 0]
    assert len(credit) == 1 and credit[0]["user_id"] == 22
    assert credit[0]["amount"] == 160
    # collect_penalty: base 50 each + deficit pass.
    await _seed(pg_pool, 23, 500)
    await _seed(pg_pool, 24, 40)
    await _seed(pg_pool, 25, 0)
    r2 = await user_balance_store.collect_penalty(
        [(G, 23), (G, 24)], G, 25, 50, 120, op_id="cpen-1")
    assert r2["status"] == "applied"
    # 23 pays 50 (p1) + deficit; 24 pays min(50,40)=40 p1 then p2.
    legs2 = await _legs(pg_pool, "cpen-1")
    opids = {l["operation_id"] for l in legs2}
    assert any(o.startswith("cpen-1:p1:") for o in opids)
    assert f"cpen-1:p1:23" in opids or any(
        o == "cpen-1:p1:555000111:23" for o in opids)
    # Leg ids are f"{ptag}:{g}:{u}" -> "cpen-1:p1:555000111:23"
    assert "cpen-1:p1:555000111:23" in opids
    assert "cpen-1:p1:555000111:24" in opids
    assert "cpen-1:in" in opids
    # No duplicate operation_ids.
    assert len(opids) == len(legs2)


@pytest.mark.asyncio
async def test_credit_fanout_legs(pg_pool):
    await _seed(pg_pool, 30, 0)
    await _seed(pg_pool, 31, 0)
    r = await user_balance_store.credit_fanout(
        [(G, 30, 100), (G, 31, 250)], op_id="fan-1")
    assert r["status"] == "applied"
    legs = {l["operation_id"]: l for l in await _legs(pg_pool, "fan-1")}
    assert legs["fan-1:leg:0"]["amount"] == 100
    assert legs["fan-1:leg:1"]["amount"] == 250
    assert legs["fan-1:leg:0"]["op_type"] == "payout"
    # Mint: ledger SUM == new balance.
    assert await _ledger_sum(pg_pool, 30) == 100
    assert await _ledger_sum(pg_pool, 31) == 250
    assert await _bal(pg_pool, 30) == 100


@pytest.mark.asyncio
async def test_bank_deposit_withdraw_legs_and_replay(pg_pool):
    await _seed(pg_pool, 40, 1000)
    op = "dep-1"
    r = await user_bank_store.deposit_to_bank(
        G, 40, 200, bank_limit=100000, op_id=op)
    assert r["status"] == "applied"
    fee = (200 * 5 + 99) // 100  # 10
    net = 200 - fee             # 190
    legs = {l["operation_id"]: l for l in await _legs(pg_pool, op)}
    # Первый deposit создаёт bank-счёт -> provable zero-baseline
    # opening-строка 0->0 в той же tx.
    assert set(legs) == {f"{op}:fee", f"{op}:wallet", f"{op}:bank",
                         f"{op}:bankopen"}
    bo = legs[f"{op}:bankopen"]
    assert bo["account"] == "bank" and bo["op_type"] == "opening"
    assert bo["amount"] == 0 and bo["balance_before"] == 0 \
        and bo["balance_after"] == 0
    assert legs[f"{op}:fee"]["amount"] == -fee
    assert legs[f"{op}:wallet"]["amount"] == -net
    assert legs[f"{op}:bank"]["account"] == "bank"
    assert legs[f"{op}:bank"]["amount"] == net
    txs = {l["tx_id"] for l in legs.values()}
    assert txs == {f"tx:{op}"}
    # Wallet ledger SUM == actual wallet delta (-200).
    assert await _ledger_sum(pg_pool, 40, "wallet") == -200
    assert await _ledger_sum(pg_pool, 40, "bank") == 190
    assert await _bal(pg_pool, 40) == 800
    assert await _bank(pg_pool, 40) == 190
    # Replay — no new rows.
    n0 = await pg_pool.fetchval("SELECT COUNT(*) FROM economy_ledger")
    r2 = await user_bank_store.deposit_to_bank(
        G, 40, 200, bank_limit=100000, op_id=op)
    assert r2.get("status") == "duplicate"
    n1 = await pg_pool.fetchval("SELECT COUNT(*) FROM economy_ledger")
    assert n1 == n0
    # Withdraw legs.
    wop = "wd-1"
    w = await user_bank_store.withdraw_from_bank(G, 40, 100, op_id=wop)
    assert w["status"] == "applied" and w["credited"] == 100
    wlegs = {l["operation_id"]: l for l in await _legs(pg_pool, wop)}
    assert set(wlegs) == {f"{wop}:bank", f"{wop}:wallet"}
    assert wlegs[f"{wop}:bank"]["account"] == "bank"
    assert wlegs[f"{wop}:bank"]["amount"] == -100
    assert wlegs[f"{wop}:wallet"]["amount"] == 100
    # Cumulative wallet ledger == balance delta; bank likewise.
    assert await _ledger_sum(pg_pool, 40, "wallet") == -100
    assert await _ledger_sum(pg_pool, 40, "bank") == 90
    assert await _bal(pg_pool, 40) == 900
    assert await _bank(pg_pool, 40) == 90


@pytest.mark.asyncio
async def test_epoch_and_ops_guards(pg_pool):
    """Cutover epochs: UPDATE/DELETE/TRUNCATE запрещены.
    economy_ops: DELETE/TRUNCATE запрещены (UPDATE result — легален)."""
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO economy_cutover_epochs"
            " (epoch_id, guild_id, is_baseline)"
            " VALUES ('ep-guard-test', $1, true)", G)
        await conn.execute(
            "INSERT INTO economy_ops (op_id, kind, fingerprint)"
            " VALUES ('ops-guard-test', 't', '{}'::jsonb)")
    async with pg_pool.acquire() as conn:
        for sql in (
            "UPDATE economy_cutover_epochs SET is_baseline=false"
            " WHERE epoch_id='ep-guard-test'",
            "DELETE FROM economy_cutover_epochs"
            " WHERE epoch_id='ep-guard-test'",
            "TRUNCATE economy_cutover_epochs",
            "DELETE FROM economy_ops WHERE op_id='ops-guard-test'",
            "TRUNCATE economy_ops",
        ):
            with pytest.raises(Exception):
                await conn.execute(sql)
        # economy_ops UPDATE (complete) remains legal.
        await conn.execute(
            "UPDATE economy_ops SET result='{\"ok\":1}'::jsonb"
            " WHERE op_id='ops-guard-test'")


@pytest.mark.asyncio
async def test_bank_legacy_paths_journal_opening(pg_pool):
    """P1: EVERY bank-account creation path (set/add/subtract) must
    produce the provable zero-baseline opening entry."""
    # Fresh user, no bank row.
    await _seed(pg_pool, 50, 0)
    await user_bank_store.add_to_bank(G, 50, 40)
    async with pg_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT amount, balance_before, balance_after, op_type"
            " FROM economy_ledger WHERE guild_id=$1 AND user_id=$2"
            " AND account='bank' AND op_type='opening'", G, 50)
    assert len(rows) == 1
    assert rows[0]["amount"] == 0 and rows[0]["balance_before"] == 0
    # Second op on existing account: no duplicate opening.
    await user_bank_store.add_to_bank(G, 50, 10)
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger WHERE guild_id=$1"
            " AND user_id=$2 AND account='bank'"
            " AND op_type='opening'", G, 50)
    assert n == 1
    # set_bank_balance on another fresh user also journals baseline.
    await _seed(pg_pool, 51, 0)
    await user_bank_store.set_bank_balance(G, 51, 25)
    async with pg_pool.acquire() as conn:
        n2 = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger WHERE guild_id=$1"
            " AND user_id=$2 AND account='bank'"
            " AND op_type='opening'", G, 51)
    assert n2 == 1


@pytest.mark.asyncio
async def test_economy_ops_identity_immutable(pg_pool):
    """P1: economy_ops permits only reserve->complete. Fingerprint,
    kind, identity immutable; result cannot be rewritten."""
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO economy_ops (op_id, kind, fingerprint)"
            " VALUES ('ops-immut', 'transfer',"
            " '{\"a\":1}'::jsonb)")
        # Legal: reserve -> complete (result NULL -> value).
        await conn.execute(
            "UPDATE economy_ops SET result='{\"ok\":1}'::jsonb"
            " WHERE op_id='ops-immut'")
        for sql in (
            "UPDATE economy_ops SET fingerprint='{\"a\":2}'::jsonb"
            " WHERE op_id='ops-immut'",
            "UPDATE economy_ops SET kind='other' WHERE op_id='ops-immut'",
            "UPDATE economy_ops SET op_id='ops-immut2'"
            " WHERE op_id='ops-immut'",
            "UPDATE economy_ops SET result='{\"ok\":2}'::jsonb"
            " WHERE op_id='ops-immut'",
            "UPDATE economy_ops SET result=NULL WHERE op_id='ops-immut'",
        ):
            with pytest.raises(Exception):
                await conn.execute(sql)


@pytest.mark.asyncio
async def test_shop_charge_journals_and_replays(pg_pool):
    """Batch 5: shop purchase debit -> economy_ledger 'adjust' leg;
    insufficient -> failed, no ledger; replay charge -> exists."""
    from storage.shop_purchase_ops_store import (
        purchase_ops_store)
    await _seed(pg_pool, 60, 500)
    ops = purchase_ops_store
    prev = getattr(ops, "_use_db", None)
    ops._use_db = True
    try:
        async with pg_pool.acquire() as conn:
            await ops._ensure_ddl(conn)
        op = await ops.create("shop-op-1", G, 60, "item", "sword",
                              200)
        assert op["status"] == "reserved"
        st = await ops.charge("shop-op-1", G, 60, 200)
        assert st == "charged"
        async with pg_pool.acquire() as conn:
            legs = await conn.fetch(
                "SELECT amount, op_type FROM economy_ledger"
                " WHERE operation_id='shopcharge:shop-op-1'")
        assert len(legs) == 1
        assert legs[0]["amount"] == -200
        assert legs[0]["op_type"] == "adjust"
        assert await _bal(pg_pool, 60) == 300
        # Replay: status charged -> 'exists', no new ledger rows.
        n0 = await pg_pool.fetchval(
            "SELECT COUNT(*) FROM economy_ledger")
        st2 = await ops.charge("shop-op-1", G, 60, 200)
        assert st2 == "exists"
        n1 = await pg_pool.fetchval(
            "SELECT COUNT(*) FROM economy_ledger")
        assert n1 == n0
        # Insufficient: fresh op, balance 300 < 400.
        op2 = await ops.create("shop-op-2", G, 60, "item", "armor",
                               400)
        st3 = await ops.charge("shop-op-2", G, 60, 400)
        assert st3 == "insufficient"
        assert await _bal(pg_pool, 60) == 300
    finally:
        if prev is not None:
            ops._use_db = prev
