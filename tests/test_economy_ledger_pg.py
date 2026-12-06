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
        # Drop ledger-family tables (with append-only triggers)
        # BEFORE cleanup — the guard must reject runtime
        # UPDATE/DELETE/TRUNCATE, so tests reset structurally.
        for t in ("economy_ledger", "economy_ops",
                  "economy_cutover_epochs"):
            await conn.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
        for t in ("user_balance", "user_bank", "user_decay_marks",
                  "admin_finance_ops", "match_coin_grants"):
            await conn.execute(f"DELETE FROM {t}")
        await el.ensure_schema(conn)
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
    # Sender legs: explicit fee leg + transfer-out leg.
    fee_leg = [r for r in out_rows if r["op_type"] == "fee"]
    out_leg = [r for r in out_rows if r["op_type"] == "transfer"]
    assert len(fee_leg) == 1 and fee_leg[0]["amount"] == -fee
    assert len(out_leg) == 1 and out_leg[0]["amount"] == -1000
    # before/after chain on sender account.
    assert fee_leg[0]["balance_before"] == 10000
    assert fee_leg[0]["balance_after"] == 10000 - fee
    assert out_leg[0]["balance_before"] == 10000 - fee
    assert out_leg[0]["balance_after"] == 10000 - 1000 - fee
    # Per-leg unique operation_ids, shared tx_id.
    op_ids = {r["operation_id"] for r in out_rows + in_rows}
    assert len(op_ids) == len(out_rows) + len(in_rows)
    tx_ids = {r["tx_id"] for r in out_rows + in_rows
              if r["tx_id"] is not None}
    assert len(tx_ids) == 1
    assert in_rows[-1]["amount"] == 1000
    assert in_rows[-1]["op_type"] == "transfer"
    assert in_rows[-1]["source"] == \
        "user_balance_store.transfer_balance"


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
    assert counts["wallet"] == 2 and counts["bank"] == 1
    assert counts["epoch_id"].startswith("epoch:")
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
    for acct in ("wallet", "bank"):
        assert rec[acct]["discrepancies"] == []
        assert rec[acct]["sequence_breaks"] == []
        assert rec[acct]["coverage_gaps"] == []
        assert rec[acct]["ledger_only"] == []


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
               for d in rec["wallet"]["discrepancies"])


@pytest.mark.asyncio
async def test_bank_store_atomic_and_journaled(pg_pool):
    await _seed(pg_pool, U, 0, bank=0)
    await user_bank_store.add_to_bank(G, U, 500)
    await user_bank_store.subtract_from_bank(G, U, 200)
    assert await user_bank_store.get_bank_balance(G, U) == 300
    rows = await _ledger_rows(pg_pool, U, account="bank")
    # bankopen opening (0->0) precedes the deltas.
    assert [int(r["amount"]) for r in rows] == [0, 500, -200]
    assert rows[1]["balance_after"] - rows[1]["balance_before"] == 500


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


# ---------------------------------------------------------------------------
# Track B hardening tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_append_only_guard_blocks_update_delete(pg_pool):
    """Runtime UPDATE/DELETE on economy_ledger must be rejected by
    the DB-level trigger installed by ensure_schema."""
    await _seed(pg_pool, U, 100)
    await user_balance_store.add_balance(G, U, 10)
    async with pg_pool.acquire() as conn:
        with pytest.raises(asyncpg.exceptions.RaiseError,
                           match="append-only"):
            await conn.execute(
                "UPDATE economy_ledger SET amount=0"
                " WHERE guild_id=$1", G)
        with pytest.raises(asyncpg.exceptions.RaiseError,
                           match="append-only"):
            await conn.execute(
                "DELETE FROM economy_ledger WHERE guild_id=$1", G)
        with pytest.raises(asyncpg.exceptions.RaiseError,
                           match="append-only"):
            await conn.execute("TRUNCATE economy_ledger")


@pytest.mark.asyncio
async def test_concurrent_first_bank_deposits(pg_pool):
    """ensure-row + FOR UPDATE: parallel first deposits on a fresh
    bank account must not lose updates."""
    from storage.user_bank_store import user_bank_store as ubs
    await asyncio.gather(
        ubs.add_to_bank(G, 7001, 100),
        ubs.add_to_bank(G, 7001, 200),
        ubs.add_to_bank(G, 7001, 300),
    )
    assert await ubs.get_bank_balance(G, 7001) == 600
    rows = await _ledger_rows(pg_pool, 7001, account="bank")
    assert sum(int(r["amount"]) for r in rows) == 600


@pytest.mark.asyncio
async def test_reciprocal_transfers_no_deadlock(pg_pool):
    """A->B and B->A concurrently: deterministic lock order — both
    complete, conservation holds."""
    await _seed(pg_pool, U, 5000)
    await _seed(pg_pool, U2, 5000)
    await asyncio.gather(
        user_balance_store.transfer_balance(
            G, U, G, U2, 1000, fee_percent=0.0,
            ledger={"operation_id": "rcp:a"}),
        user_balance_store.transfer_balance(
            G, U2, G, U, 700, fee_percent=0.0,
            ledger={"operation_id": "rcp:b"}),
    )
    assert await _bal(pg_pool, U) == 5000 - 1000 + 700
    assert await _bal(pg_pool, U2) == 5000 - 700 + 1000


@pytest.mark.asyncio
async def test_transfer_explicit_op_id_legs(pg_pool):
    """Business op id -> per-leg operation_ids + shared tx_id."""
    await _seed(pg_pool, U, 5000)
    await _seed(pg_pool, U2, 0)
    await user_balance_store.transfer_balance(
        G, U, G, U2, 500, fee_percent=0.0,
        ledger={"operation_id": "pay-op-1", "tx_id": "pay-tx-1"})
    rows = await _ledger_rows(pg_pool, U)
    in_rows = await _ledger_rows(pg_pool, U2)
    assert [r["operation_id"] for r in rows] == ["pay-op-1:out"]
    assert [r["operation_id"] for r in in_rows] == ["pay-op-1:in"]
    assert all(r["tx_id"] == "pay-tx-1"
               for r in rows + in_rows)


@pytest.mark.asyncio
async def test_snapshot_retry_after_balance_change(pg_pool):
    """Re-running snapshot after balances moved: no conflict, no
    duplicate history; new accounts get their opening entry."""
    await _seed(pg_pool, U, 700)
    async with pg_pool.acquire() as conn:
        c1 = await el.snapshot_opening_balances(conn, guild_id=G)
    assert c1["wallet"] == 1
    await user_balance_store.add_balance(G, U, 100)
    # New account created AFTER first snapshot.
    await user_balance_store.get_balance(G, 7002)
    async with pg_pool.acquire() as conn:
        c2 = await el.snapshot_opening_balances(conn, guild_id=G)
        total_open = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger"
            " WHERE op_type='opening'")
    # U skipped (already has opening); 7002 gets one.
    assert c2["wallet"] == 1 and total_open == 2
    async with pg_pool.acquire() as conn:
        c3 = await el.snapshot_opening_balances(conn, guild_id=G)
    assert c3["wallet"] == 0 and c3["bank"] == 0


@pytest.mark.asyncio
async def test_new_account_reconciliation_no_opening(pg_pool):
    """Account created post-cutover (mint entry, no opening) must
    reconcile via mint baseline — not a coverage gap."""
    await _seed(pg_pool, U, 100)
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
    await user_balance_store.get_balance(G, 7003)
    await user_balance_store.add_balance(G, 7003, 50)
    async with pg_pool.acquire() as conn:
        rec = await el.reconciliation(conn, guild_id=G)
    w = rec["wallet"]
    assert w["discrepancies"] == [] and w["coverage_gaps"] == []
    assert w["sequence_breaks"] == []


@pytest.mark.asyncio
async def test_reset_and_recreated_account_reconciliation(pg_pool):
    """reset burns to 0 + row deleted; recreation mints again with a
    NEW operation_id — reconciliation stays consistent."""
    await user_balance_store.get_balance(G, 7004)  # mint 0->100
    await user_balance_store.add_balance(G, 7004, 400)  # 500
    await user_balance_store.reset_user(G, 7004)
    await user_balance_store.get_balance(G, 7004)  # recreate -> mint#2
    await user_balance_store.add_balance(G, 7004, 25)
    async with pg_pool.acquire() as conn:
        rec = await el.reconciliation(conn, guild_id=G)
        rows = await conn.fetch(
            "SELECT operation_id, op_type, amount FROM economy_ledger"
            " WHERE guild_id=$1 AND user_id=$2 AND account='wallet'"
            " ORDER BY entry_id", G, 7004)
    w = rec["wallet"]
    assert w["discrepancies"] == [] and w["coverage_gaps"] == []
    assert w["sequence_breaks"] == []
    mints = [r for r in rows if r["op_type"] == "mint"]
    assert len(mints) == 2
    assert mints[0]["operation_id"] != mints[1]["operation_id"]


@pytest.mark.asyncio
async def test_ledger_failure_rolls_back_transfer_legs(pg_pool,
                                                       monkeypatch):
    """Failure on ANY leg aborts the whole transfer — no partial
    financial movement."""
    await _seed(pg_pool, U, 5000)
    await _seed(pg_pool, U2, 0)
    import storage.economy_ledger as elmod
    real_record = elmod.record

    async def _fail_on_in(conn, **kw):
        if kw.get("operation_id", "").endswith(":in"):
            raise RuntimeError("simulated ledger failure")
        return await real_record(conn, **kw)

    monkeypatch.setattr(elmod, "record", _fail_on_in)
    with pytest.raises(RuntimeError, match="simulated"):
        await user_balance_store.transfer_balance(
            G, U, G, U2, 1000, fee_percent=0.0)
    assert await _bal(pg_pool, U) == 5000
    assert await _bal(pg_pool, U2) == 0


@pytest.mark.asyncio
async def test_decay_vs_credit_race_conservation(pg_pool):
    """Concurrent get_balance (decay path) and add_balance on a
    large balance: journal reconstruction stays consistent."""
    from storage.user_balance_store import DECAY_THRESHOLD
    await _seed(pg_pool, U, DECAY_THRESHOLD + 5000)
    await asyncio.gather(
        user_balance_store.get_balance(G, U),
        user_balance_store.add_balance(G, U, 100),
        user_balance_store.get_balance(G, U),
    )
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
        rec = await el.reconciliation(conn, guild_id=G)
    assert rec["wallet"]["discrepancies"] == []
    assert rec["wallet"]["sequence_breaks"] == []


@pytest.mark.asyncio
async def test_snapshot_concurrent_with_writes(pg_pool):
    """Snapshot FOR UPDATE serializes against concurrent mutations —
    reconciliation afterwards is clean."""
    await _seed(pg_pool, U, 300)
    await asyncio.gather(
        user_balance_store.add_balance(G, U, 10),
        user_balance_store.add_balance(G, U, 10),
        user_balance_store.add_balance(G, U, 10),
    )
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
        await user_balance_store.add_balance(G, U, 5)
        rec = await el.reconciliation(conn, guild_id=G)
    assert rec["wallet"]["discrepancies"] == []
    assert rec["wallet"]["sequence_breaks"] == []


# ------------------------------------------------------- rev2 hardening

@pytest.mark.asyncio
async def test_reserve_op_replay_and_divergent(pg_pool):
    """economy_ops: identical replay returns stored result with zero
    new mutations; divergent reuse fails closed."""
    await _seed(pg_pool, U, 5000)
    await _seed(pg_pool, U2, 0)
    kw = dict(fee_percent=0.0,
              ledger={"operation_id": "biz-1"})
    r1 = await user_balance_store.transfer_balance(
        G, U, G, U2, 500, **kw)
    assert r1["total_deducted"] == 500
    bal_u, bal_u2 = await _bal(pg_pool, U), await _bal(pg_pool, U2)
    # Identical replay -> stored result, NO new mutation.
    r2 = await user_balance_store.transfer_balance(
        G, U, G, U2, 500, **kw)
    assert r2.get("replayed") is True
    assert r2["total_deducted"] == r1["total_deducted"]
    assert await _bal(pg_pool, U) == bal_u
    assert await _bal(pg_pool, U2) == bal_u2
    # Divergent reuse (different amount) -> fail closed.
    with pytest.raises(RuntimeError, match="divergent"):
        await user_balance_store.transfer_balance(
            G, U, G, U2, 700, fee_percent=0.0,
            ledger={"operation_id": "biz-1"})
    assert await _bal(pg_pool, U) == bal_u


@pytest.mark.asyncio
async def test_reserve_op_concurrent_replay(pg_pool):
    """Concurrent identical business ops: exactly one applies,
    the other replays the stored result — no double spend."""
    await _seed(pg_pool, U, 5000)
    await _seed(pg_pool, U2, 0)
    kw = dict(fee_percent=0.0,
              ledger={"operation_id": "biz-race"})
    r1, r2 = await asyncio.gather(
        user_balance_store.transfer_balance(G, U, G, U2, 400, **kw),
        user_balance_store.transfer_balance(G, U, G, U2, 400, **kw),
    )
    # One applied, one replayed (order irrelevant).
    kinds = sorted("replay" if r.get("replayed") else "new"
                   for r in (r1, r2))
    assert kinds == ["new", "replay"]
    assert await _bal(pg_pool, U) == 4600
    assert await _bal(pg_pool, U2) == 400


@pytest.mark.asyncio
async def test_snapshot_epoch_recorded(pg_pool):
    """Each snapshot run writes an immutable epoch row in the same
    tx; opening entries carry the epoch in metadata."""
    await _seed(pg_pool, U, 100)
    async with pg_pool.acquire() as conn:
        counts = await el.snapshot_opening_balances(conn, guild_id=G)
        epoch = counts["epoch_id"]
        er = await conn.fetchrow(
            "SELECT * FROM economy_cutover_epochs WHERE epoch_id=$1",
            epoch)
        meta = await conn.fetchval(
            "SELECT metadata->>'epoch' FROM economy_ledger"
            " WHERE op_type='opening' LIMIT 1")
    assert er is not None and int(er["wallet_count"]) >= 1
    assert meta == epoch


@pytest.mark.asyncio
async def test_reconciliation_repeatable_read(pg_pool):
    """reconciliation() on a bare conn wraps itself in REPEATABLE
    READ — consistent snapshot across ledger+balance reads."""
    await _seed(pg_pool, U, 100)
    await user_balance_store.add_balance(G, U, 50)
    async with pg_pool.acquire() as conn:
        # Outside tx -> wrapper opens repeatable_read itself.
        rec = await el.reconciliation(conn, guild_id=G)
    # Mint-baseline account: no opening, mint 0->100 + add 50.
    assert rec["wallet"]["discrepancies"] == []
    assert rec["wallet"]["sequence_breaks"] == []


# ------------------------------------------------- cutover rev3

@pytest.mark.asyncio
async def test_snapshot_baseline_epoch_immutable(pg_pool):
    """Первый snapshot создаёт единственный is_baseline epoch;
    повторные прогоны — supplemental audit rows, openings всегда
    тегируются исходным baseline — новый watermark невозможен."""
    await _seed(pg_pool, U, 700)
    async with pg_pool.acquire() as conn:
        c1 = await el.snapshot_opening_balances(conn, guild_id=G)
    assert c1["is_baseline"] is True
    base_epoch = c1["epoch_id"]
    assert c1["run_epoch_id"] == base_epoch
    # Баланс меняется + появляется новый аккаунт.
    await user_balance_store.add_balance(G, U, 100)
    await user_balance_store.get_balance(G, 7101)
    async with pg_pool.acquire() as conn:
        c2 = await el.snapshot_opening_balances(conn, guild_id=G)
        n_base = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_cutover_epochs"
            " WHERE is_baseline AND guild_id=$1", G)
        epochs = await conn.fetch(
            "SELECT epoch_id, is_baseline FROM economy_cutover_epochs"
            " WHERE guild_id=$1 ORDER BY created_at", G)
        meta = await conn.fetch(
            "SELECT DISTINCT metadata->>'epoch' AS e"
            " FROM economy_ledger WHERE op_type='opening'")
    assert c2["is_baseline"] is False
    assert c2["epoch_id"] == base_epoch       # исходный baseline
    assert c2["run_epoch_id"] != base_epoch   # новый audit row
    assert n_base == 1
    assert sum(1 for e in epochs if e["is_baseline"]) == 1
    assert {r["e"] for r in meta} == {base_epoch}


@pytest.mark.asyncio
async def test_snapshot_rejects_in_transaction_conn(pg_pool):
    """Caller-owned tx запрещён: snapshot сам владеет REPEATABLE
    READ транзакцией — иначе уровень изоляции не гарантирован."""
    await _seed(pg_pool, U, 10)
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            with pytest.raises(RuntimeError, match="owns its"):
                await el.snapshot_opening_balances(conn, guild_id=G)


@pytest.mark.asyncio
async def test_snapshot_crash_midway_rolls_back_all(pg_pool,
                                                    monkeypatch):
    """Сбой посередине snapshot: ни одной opening-записи, ни epoch
    row — всё в одной tx. После восстановления прогон чистый."""
    await _seed(pg_pool, U, 500)
    await _seed(pg_pool, U2, 300)
    real_record = el.record
    calls = {"n": 0}

    async def flaky(conn, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("crash mid-snapshot")
        return await real_record(conn, **kw)

    monkeypatch.setattr(el, "record", flaky)
    async with pg_pool.acquire() as conn:
        with pytest.raises(RuntimeError, match="mid-snapshot"):
            await el.snapshot_opening_balances(conn, guild_id=G)
        n_open = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger"
            " WHERE op_type='opening'")
        n_ep = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_cutover_epochs")
    assert n_open == 0 and n_ep == 0
    monkeypatch.setattr(el, "record", real_record)
    async with pg_pool.acquire() as conn:
        c = await el.snapshot_opening_balances(conn, guild_id=G)
    assert c["wallet"] == 2 and c["is_baseline"] is True


@pytest.mark.asyncio
async def test_snapshot_concurrent_with_financial_writes(pg_pool):
    """Snapshot и финансовые мутации на независимых connections:
    RR snapshot либо видит мутацию целиком, либо нет — reconciliation
    после прогона чистая (нет discrepancies/sequence_breaks)."""
    users = [7100 + i for i in range(12)]
    for u in users:
        await _seed(pg_pool, u, 100 + u % 7)

    async def writer():
        for u in users:
            await user_balance_store.add_balance(G, u, 5)
            await user_balance_store.subtract_balance(G, u, 2)

    async def snap():
        async with pg_pool.acquire() as conn:
            return await el.snapshot_opening_balances(conn, guild_id=G)

    _, s1, s2 = await asyncio.gather(writer(), snap(), snap())
    assert s1["wallet"] >= 0 and s2["wallet"] >= 0
    async with pg_pool.acquire() as conn:
        rec = await el.reconciliation(conn, guild_id=G)
    w_rec = rec["wallet"]
    assert w_rec["discrepancies"] == []
    assert w_rec["sequence_breaks"] == []
    # Каждый аккаунт имеет согласованный баланс: opening + journal
    # == фактический баланс (coverage_gap допустим только для
    # аккаунтов без opening — здесь все покрыты snapshot'ом).
    async with pg_pool.acquire() as conn:
        bad = await conn.fetch(
            "SELECT user_id FROM user_balance b"
            " WHERE guild_id=$1 AND NOT EXISTS ("
            "   SELECT 1 FROM economy_ledger l"
            "   WHERE l.guild_id=b.guild_id AND l.user_id=b.user_id"
            "   AND l.account='wallet')", G)
    assert bad == []


@pytest.mark.asyncio
async def test_supplemental_opening_blocked_for_unjournaled(pg_pool):
    """P0: a post-cutover account whose balance is NOT explained by
    journaled entries must NOT receive a supplemental opening — the
    opening would launder unjournaled movements into the baseline."""
    await _seed(pg_pool, U, 100)
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
    # Uninstrumented creation AFTER baseline: direct INSERT, no ledger.
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,$2,$3)", G, 8001, 500)
        counts = await el.snapshot_opening_balances(conn, guild_id=G)
    assert f"{G}:8001:wallet" in counts["deferred"]
    assert counts["wallet"] == 0
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger"
            " WHERE op_type='opening' AND user_id=8001")
    assert n == 0


@pytest.mark.asyncio
async def test_supplemental_opening_for_fully_journaled(pg_pool):
    """Post-cutover account created AND moved only via instrumented
    paths: chain reconciles -> supplemental opening is honest."""
    await _seed(pg_pool, U, 100)
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
    await user_balance_store.get_balance(G, 8002)   # mint 0->100
    await user_balance_store.add_balance(G, 8002, 50)
    await user_balance_store.subtract_balance(G, 8002, 30)
    async with pg_pool.acquire() as conn:
        counts = await el.snapshot_opening_balances(conn, guild_id=G)
        meta = await conn.fetchval(
            "SELECT metadata->>'supplemental' FROM economy_ledger"
            " WHERE op_type='opening' AND user_id=8002")
    assert counts["wallet"] == 1
    assert f"{G}:8002:wallet" not in counts["deferred"]
    assert meta == "true"


@pytest.mark.asyncio
async def test_supplemental_opening_blocked_on_chain_break(pg_pool):
    """Journaled account whose balance was later changed WITHOUT a
    journal entry: chain ends != current -> deferred, not opened."""
    await _seed(pg_pool, U, 100)
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
    await user_balance_store.get_balance(G, 8003)
    await user_balance_store.add_balance(G, 8003, 50)
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "UPDATE user_balance SET balance=999"
            " WHERE guild_id=$1 AND user_id=$2", G, 8003)
        counts = await el.snapshot_opening_balances(conn, guild_id=G)
    assert f"{G}:8003:wallet" in counts["deferred"]


@pytest.mark.asyncio
async def test_supplemental_opening_requires_trusted_origin(pg_pool):
    """P0: unjournaled account creation (50,000) + journaled +100 must
    NOT be legitimated by a supplemental opening. A continuous chain
    starting at an arbitrary balance_before proves no origin."""
    # Baseline epoch first (empty scope).
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
    # Unjournaled creation: direct balance row, no mint entry.
    await _seed(pg_pool, 8001, 50000)
    # Journaled credit +100 -> first entry before=50000, after=50100.
    await user_balance_store.add_balance(G, 8001, 100)
    async with pg_pool.acquire() as conn:
        c = await el.snapshot_opening_balances(conn, guild_id=G)
    assert c["wallet"] == 0
    assert f"{G}:8001:wallet" in c["deferred"]
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger"
            " WHERE op_type='opening' AND user_id=8001")
    assert n == 0


@pytest.mark.asyncio
async def test_supplemental_opening_with_mint_origin(pg_pool):
    """Control: account created through _ensure_row (mint 0->100) has
    provable origin — supplemental opening is allowed."""
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
    await user_balance_store.get_balance(G, 8002)  # mint 0->100
    await user_balance_store.add_balance(G, 8002, 50)
    async with pg_pool.acquire() as conn:
        c = await el.snapshot_opening_balances(conn, guild_id=G)
    assert c["wallet"] == 1
    assert f"{G}:8002:wallet" not in c["deferred"]
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger"
            " WHERE op_type='opening' AND user_id=8002")
    assert n == 1


@pytest.mark.asyncio
async def test_scope_overlap_cannot_bypass_baseline(pg_pool):
    """P0: a guild baseline must not be bypassed by a later GLOBAL
    snapshot — per-account verification follows baseline coverage,
    not the run's own scope."""
    # Guild-scoped baseline for G.
    await _seed(pg_pool, U, 100)
    async with pg_pool.acquire() as conn:
        await el.snapshot_opening_balances(conn, guild_id=G)
    # Untrusted account in G: unjournaled 50k + journaled +100.
    await _seed(pg_pool, 8003, 50000)
    await user_balance_store.add_balance(G, 8003, 100)
    # Global snapshot (guild_id=None) — G accounts are still covered
    # by the guild baseline, so verification must apply.
    async with pg_pool.acquire() as conn:
        c = await el.snapshot_opening_balances(conn)
    assert f"{G}:8003:wallet" in c["deferred"]
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_ledger"
            " WHERE op_type='opening' AND user_id=8003")
    assert n == 0


@pytest.mark.asyncio
async def test_get_pool_serialized_fail_closed(pg_pool, monkeypatch):
    """P0: get_pool must serialize concurrent init, never publish a
    pool before ensure_schema succeeds, and close/reset on failure."""
    import asyncio
    import storage.db as dbmod
    from storage import economy_ledger as el

    # Concurrent first calls return the SAME fully-initialized pool.
    dbmod._pool = None
    pools = await asyncio.gather(dbmod.get_pool(), dbmod.get_pool(),
                                 dbmod.get_pool())
    assert pools[0] is pools[1] is pools[2] is dbmod._pool

    # Schema failure -> exception, no published pool, pool closed.
    orig = el.ensure_schema
    async def _boom(conn=None):
        raise RuntimeError("schema init failed")
    monkeypatch.setattr(el, "ensure_schema", _boom)
    dbmod._pool = None
    try:
        with pytest.raises(RuntimeError, match="schema init failed"):
            await dbmod.get_pool()
        assert dbmod._pool is None
        # Retry after fixing schema succeeds and publishes a pool.
        monkeypatch.setattr(el, "ensure_schema", orig)
        p3 = await dbmod.get_pool()
        assert p3 is dbmod._pool
    finally:
        await dbmod.close_pool()
        dbmod._pool = pg_pool  # restore fixture pool for other tests
