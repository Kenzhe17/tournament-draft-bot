"""Real-PostgreSQL tests: economy_ledger instrumentation of the
economy bridge / arcade escrow-settle-refund-claim paths (Batch 4).

pgserver provides an isolated PostgreSQL; handlers are invoked
directly with aiohttp-request stand-ins. Verifies wager/payout/
refund/pending-claim legs, mint journaling, replay silence and
nominal-vs-actual distinction (overflow stays unjournaled until
claimed).
"""

from __future__ import annotations

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage import economy_ledger as el

G = 777000111
U1, U2 = 888000001, 888000002


class Req:
    def __init__(self, body=None, query=None, token="tok"):
        self._body = body
        self.query = query or {}
        self.headers = {"X-Bridge-Token": token}
        self.remote = "127.0.0.1"

    async def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_arcade")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def bridge_env(pg_uri, monkeypatch):
    import services.economy_bridge as bridge
    monkeypatch.setenv("ECONOMY_BRIDGE_TOKEN", "tok")
    monkeypatch.setenv("ECONOMY_BRIDGE_WRITES_ENABLED", "true")
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=6)
    prev_url = dbmod.DATABASE_URL
    prev_pool = dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_balance (
                guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
                balance BIGINT NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id))""")
        await conn.execute(bridge._SCHEMA)
        for t in ("economy_ledger", "economy_ops",
                  "economy_cutover_epochs"):
            await conn.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
        for t in ("user_balance", "arcade_escrow", "arcade_ledger",
                  "arcade_pending_credit"):
            await conn.execute(f"DELETE FROM {t}")
        await el.ensure_schema(conn)
    try:
        yield bridge, pool
    finally:
        dbmod._pool = prev_pool
        dbmod.DATABASE_URL = prev_url
        await pool.close()


async def _fund(pool, user, amount):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,$2,$3) ON CONFLICT (guild_id,user_id)"
            " DO UPDATE SET balance=$3", G, user, amount)


async def _bal(pool, user):
    async with pool.acquire() as conn:
        return int(await conn.fetchval(
            "SELECT balance FROM user_balance WHERE guild_id=$1"
            " AND user_id=$2", G, user))


async def _econ(pool, prefix):
    async with pool.acquire() as conn:
        return await conn.fetch(
            "SELECT operation_id, user_id, account, amount,"
            " balance_before, balance_after, op_type, source"
            " FROM economy_ledger WHERE operation_id LIKE $1"
            " ORDER BY entry_id", f"{prefix}%")


def _stakes(users=(U1, U2), amount=100):
    return [{"user_id": str(u), "amount": amount} for u in users]


def _q():
    return {"guild_id": str(G)}


@pytest.mark.asyncio
async def test_escrow_settle_refund_legs(bridge_env):
    bridge, pool = bridge_env
    await _fund(pool, U1, 1000)
    await _fund(pool, U2, 1000)
    op = "arc-op-1"
    r = await bridge.escrow(Req({"op_id": op, "stakes": _stakes()}, _q()))
    assert r.status == 200
    # Hold legs: wager -100 each.
    holds = await _econ(pool, f"arcade:{op}:hold:")
    assert len(holds) == 2
    assert all(h["amount"] == -100 and h["op_type"] == "wager"
               for h in holds)
    assert await _bal(pool, U1) == 900
    assert await _bal(pool, U2) == 900
    # Settle: U1 gets 250, U2 gets 0? distribution must cover pool 200
    # -> payouts must sum to held (200).
    body = {"op_id": op, "payouts": [
        {"user_id": str(U1), "amount": 200}]}
    r2 = await bridge.settle(Req(body, _q()))
    assert r2.status == 200
    pays = await _econ(pool, f"arcade:{op}:payout:")
    assert len(pays) == 1 and pays[0]["amount"] == 200
    assert pays[0]["op_type"] == "payout"
    assert pays[0]["user_id"] == U1
    assert await _bal(pool, U1) == 1100
    assert await _bal(pool, U2) == 900
    # Replay settle — no new ledger rows.
    n0 = await pool.fetchval("SELECT COUNT(*) FROM economy_ledger")
    r3 = await bridge.settle(Req(body, _q()))
    assert r3.status == 200
    n1 = await pool.fetchval("SELECT COUNT(*) FROM economy_ledger")
    assert n1 == n0


@pytest.mark.asyncio
async def test_escrow_refund_legs(bridge_env):
    bridge, pool = bridge_env
    await _fund(pool, U1, 500)
    await _fund(pool, U2, 500)
    op = "arc-op-2"
    await bridge.escrow(Req({"op_id": op, "stakes": _stakes()}, _q()))
    assert await _bal(pool, U1) == 400
    r = await bridge.refund(Req({"op_id": op}, _q()))
    assert r.status == 200
    refs = await _econ(pool, f"arcade:{op}:refund:")
    assert len(refs) == 2
    assert all(x["amount"] == 100 and x["op_type"] == "refund"
               for x in refs)
    assert await _bal(pool, U1) == 500
    assert await _bal(pool, U2) == 500
    # Conservation: wager+refund sums cancel per user.
    for u in (U1, U2):
        async with pool.acquire() as conn:
            s = await conn.fetchval(
                "SELECT COALESCE(SUM(amount),0) FROM economy_ledger"
                " WHERE guild_id=$1 AND user_id=$2", G, u)
        assert s == 0


@pytest.mark.asyncio
async def test_overflow_pending_then_claim_journals(bridge_env,
                                                    monkeypatch):
    """Nominal overflow is NOT journaled at settle; the later
    claim_pending credit IS — actual-vs-nominal distinction."""
    bridge, pool = bridge_env
    from storage.user_balance_store import _max_balance
    cap = _max_balance()
    await _fund(pool, U1, cap - 50)   # room for only 50 of 200
    await _fund(pool, U2, 1000)
    op = "arc-op-3"
    await bridge.escrow(Req({"op_id": op, "stakes": _stakes()}, _q()))
    # settle: U1 requested 200, only 50 fits -> overflow 150 pending.
    body = {"op_id": op, "payouts": [
        {"user_id": str(U1), "amount": 200}]}
    r = await bridge.settle(Req(body, _q()))
    assert r.status == 200
    pays = await _econ(pool, f"arcade:{op}:payout:")
    # before = cap-150 (cap-50 minus 100 hold); +200 -> cap, actual 150.
    assert len(pays) == 1 and pays[0]["amount"] == 150
    async with pool.acquire() as conn:
        pend = await conn.fetchval(
            "SELECT amount FROM arcade_pending_credit"
            " WHERE op_id=$1 AND user_id=$2", op, U1)
    assert pend == 50
    # Raise cap so the pending claim can pay out fully.
    monkeypatch.setattr(
        "services.economy_bridge._max_balance", lambda: cap * 2)
    r2 = await bridge.claim_pending(Req({"op_id": op}, _q()))
    assert r2.status == 200
    claims = await _econ(pool, f"arcade:claim:{op}:")
    assert len(claims) == 1 and claims[0]["amount"] == 50
    assert claims[0]["op_type"] == "payout"
    # Total journaled for U1 == actual balance delta.
    async with pool.acquire() as conn:
        s = await conn.fetchval(
            "SELECT COALESCE(SUM(amount),0) FROM economy_ledger"
            " WHERE guild_id=$1 AND user_id=$2", G, U1)
        bal = await conn.fetchval(
            "SELECT balance FROM user_balance WHERE guild_id=$1"
            " AND user_id=$2", G, U1)
    # hold -100 + settle +150 + claim +50 = +100; bal = cap-50+100
    assert s == bal - (cap - 50)
    assert bal == cap + 50


@pytest.mark.asyncio
async def test_settle_never_reduces_balance_at_or_above_cap(bridge_env):
    """Credit conservation: a positive payout must never reduce an
    existing wallet balance. At/above MAX_BALANCE the credited amount
    is 0 and the full nominal payout becomes pending overflow."""
    bridge, pool = bridge_env
    from storage.user_balance_store import _max_balance
    cap = _max_balance()

    # At cap: after the 100 hold U1 sits exactly at cap -> 0 credited.
    await _fund(pool, U1, cap + 100)
    await _fund(pool, U2, 1000)
    op_at = "arc-op-atcap"
    await bridge.escrow(Req({"op_id": op_at, "stakes": _stakes()}, _q()))
    r = await bridge.settle(Req(
        {"op_id": op_at,
         "payouts": [{"user_id": str(U1), "amount": 200}]}, _q()))
    assert r.status == 200
    assert await _bal(pool, U1) == cap  # unchanged by payout
    assert await _econ(pool, f"arcade:{op_at}:payout:") == []
    async with pool.acquire() as conn:
        pend = await conn.fetchval(
            "SELECT amount FROM arcade_pending_credit"
            " WHERE op_id=$1 AND user_id=$2", op_at, U1)
    assert pend == 200

    # Above cap (cap-exempt): same guarantee.
    await _fund(pool, U1, cap + 5000)
    op_over = "arc-op-overcap"
    await bridge.escrow(Req({"op_id": op_over, "stakes": _stakes()}, _q()))
    r = await bridge.settle(Req(
        {"op_id": op_over,
         "payouts": [{"user_id": str(U1), "amount": 200}]}, _q()))
    assert r.status == 200
    # hold -100 then payout +0 -> balance = cap + 4900, never reduced.
    assert await _bal(pool, U1) == cap + 4900
    assert await _econ(pool, f"arcade:{op_over}:payout:") == []
