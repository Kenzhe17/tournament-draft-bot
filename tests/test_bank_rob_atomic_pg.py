"""Real-PostgreSQL tests for Track A hotfix: atomic bank & robbery.

pgserver, независимые connections — настоящие tx/locks.
Покрытие: валидация сумм, конкурентные первые депозиты,
crash/rollback, rob с конкурентной тратой жертвы, встречные
переводы без deadlock, идемпотентность op_id.
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage.user_balance_store import user_balance_store
from storage.user_bank_store import user_bank_store

G, U, V = 1196165488565289012, 2001, 2002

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
    op_id TEXT PRIMARY KEY, guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL, amount INTEGER NOT NULL,
    applied INTEGER NOT NULL, new_balance INTEGER NOT NULL,
    actor_id BIGINT NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS match_coin_grants (
    match_id TEXT NOT NULL, guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL, amount INTEGER NOT NULL,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (match_id, user_id));
"""


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_bankrob")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=6, max_size=10)
    prev_url = dbmod.DATABASE_URL
    prev_pool = dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    user_balance_store._use_db = True
    user_bank_store._db_mode = True
    async with pool.acquire() as conn:
        await conn.execute(_SCHEMA)
        await conn.execute(user_balance_store._BALANCE_OPS_DDL)
        await conn.execute(user_bank_store._BANK_OPS_DDL)
        for t in ("user_balance", "user_bank", "user_decay_marks",
                  "admin_finance_ops", "match_coin_grants",
                  "balance_ops", "bank_ops"):
            await conn.execute(f"DELETE FROM {t}")
    try:
        yield pool
    finally:
        dbmod._pool = prev_pool
        dbmod.DATABASE_URL = prev_url
        await pool.close()


async def _seed(pool, user, cash=0, bank=0):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,$2,$3) ON CONFLICT (guild_id,user_id)"
            " DO UPDATE SET balance=$3", G, user, cash)
        if bank:
            await conn.execute(
                "INSERT INTO user_bank (guild_id,user_id,bank_balance)"
                " VALUES ($1,$2,$3) ON CONFLICT (guild_id,user_id)"
                " DO UPDATE SET bank_balance=$3", G, user, bank)


async def _cash(pool, user):
    async with pool.acquire() as conn:
        return int(await conn.fetchval(
            "SELECT balance FROM user_balance WHERE guild_id=$1"
            " AND user_id=$2", G, user))


async def _bank(pool, user):
    async with pool.acquire() as conn:
        return int(await conn.fetchval(
            "SELECT bank_balance FROM user_bank WHERE guild_id=$1"
            " AND user_id=$2", G, user) or 0)


# ---------------------------------------------------------------- bank

@pytest.mark.asyncio
async def test_bank_rejects_nonpositive_amounts(pg_pool):
    await _seed(pg_pool, U, cash=1000)
    for bad in (0, -100):
        with pytest.raises(ValueError):
            await user_bank_store.deposit_to_bank(
                G, U, bad, bank_limit=100000, op_id=f"d{bad}")
        with pytest.raises(ValueError):
            await user_bank_store.withdraw_from_bank(
                G, U, bad, op_id=f"w{bad}")
    assert await _cash(pg_pool, U) == 1000
    assert await _bank(pg_pool, U) == 0


@pytest.mark.asyncio
async def test_deposit_atomic_and_fee(pg_pool):
    await _seed(pg_pool, U, cash=1000)
    res = await user_bank_store.deposit_to_bank(
        G, U, 100, bank_limit=100000, op_id="dep-1")
    # fee = ceil(100*0.05)=5, net=95
    assert res["fee"] == 5 and res["net"] == 95
    assert await _cash(pg_pool, U) == 900
    assert await _bank(pg_pool, U) == 95


@pytest.mark.asyncio
async def test_deposit_idempotent_replay(pg_pool):
    await _seed(pg_pool, U, cash=1000)
    r1 = await user_bank_store.deposit_to_bank(
        G, U, 100, bank_limit=100000, op_id="dep-dup")
    r2 = await user_bank_store.deposit_to_bank(
        G, U, 100, bank_limit=100000, op_id="dep-dup")
    assert r1["status"] == "applied" and r2["status"] == "duplicate"
    assert await _cash(pg_pool, U) == 900
    assert await _bank(pg_pool, U) == 95


@pytest.mark.asyncio
async def test_concurrent_first_deposits_new_account(pg_pool):
    """Два одновременных deposit на НОВЫЙ аккаунт — оба сериализуются,
    баланс корректен, bank_ops не теряется."""
    await _seed(pg_pool, U, cash=10000)  # bank row отсутствует
    results = await asyncio.gather(
        user_bank_store.deposit_to_bank(
            G, U, 100, bank_limit=100000, op_id="cdep1"),
        user_bank_store.deposit_to_bank(
            G, U, 200, bank_limit=100000, op_id="cdep2"),
        return_exceptions=True,
    )
    assert not any(isinstance(r, Exception) for r in results), results
    assert await _cash(pg_pool, U) == 10000 - 100 - 200
    # net: 95 + 190 = 285
    assert await _bank(pg_pool, U) == 285


@pytest.mark.asyncio
async def test_deposit_rollback_on_bank_limit(pg_pool):
    await _seed(pg_pool, U, cash=1000, bank=99990)
    with pytest.raises(ValueError, match="limit"):
        await user_bank_store.deposit_to_bank(
            G, U, 100, bank_limit=100000, op_id="deplim")
    # wallet НЕ списан — атомарный rollback
    assert await _cash(pg_pool, U) == 1000
    assert await _bank(pg_pool, U) == 99990


@pytest.mark.asyncio
async def test_withdraw_conserves_at_cap(pg_pool, monkeypatch):
    """Wallet у cap: withdraw зачисляет фактическую сумму,
    bank списывает ровно credited — без потери/инфляции."""
    import storage.user_balance_store as ubs
    monkeypatch.setattr(ubs, "_max_balance", lambda: 1000)
    await _seed(pg_pool, U, cash=999, bank=500)
    res = await user_bank_store.withdraw_from_bank(
        G, U, 500, op_id="wdcap")
    # cap=1000, cash=999 -> credited=1, bank -= 1 (не 500!)
    assert res["credited"] == 1
    assert await _cash(pg_pool, U) == 1000
    assert await _bank(pg_pool, U) == 499
    # Баланс уже >= cap — cap-exempt ветка (как transfer_balance):
    # полное зачисление, bank списывает ровно credited.
    res2 = await user_bank_store.withdraw_from_bank(
        G, U, 100, op_id="wdcap2")
    assert res2["credited"] == 100
    assert await _cash(pg_pool, U) == 1100
    assert await _bank(pg_pool, U) == 399


@pytest.mark.asyncio
async def test_withdraw_normal(pg_pool):
    await _seed(pg_pool, U, cash=10, bank=500)
    res = await user_bank_store.withdraw_from_bank(
        G, U, 200, op_id="wd1")
    assert res["credited"] == 200
    assert await _cash(pg_pool, U) == 210
    assert await _bank(pg_pool, U) == 300


@pytest.mark.asyncio
async def test_withdraw_insufficient_bank_rollback(pg_pool):
    await _seed(pg_pool, U, cash=10, bank=100)
    with pytest.raises(ValueError):
        await user_bank_store.withdraw_from_bank(
            G, U, 500, op_id="wdx")
    assert await _cash(pg_pool, U) == 10
    assert await _bank(pg_pool, U) == 100


# ---------------------------------------------------------------- rob

@pytest.mark.asyncio
async def test_move_balance_clamps_to_actual(pg_pool):
    """Жертва потратила средства после расчёта potential:
    списывается фактический баланс, грабителю — ровно он."""
    await _seed(pg_pool, U, cash=1000)   # robber
    await _seed(pg_pool, V, cash=300)    # victim
    res = await user_balance_store.move_balance(
        G, V, G, U, 700, op_id="rob1")
    assert res["paid"] == 300  # не 700
    assert await _cash(pg_pool, V) == 0
    # robber cap policy: 1000+300 (под cap)
    assert await _cash(pg_pool, U) == 1300


@pytest.mark.asyncio
async def test_move_balance_idempotent(pg_pool):
    await _seed(pg_pool, U, cash=0)
    await _seed(pg_pool, V, cash=500)
    r1 = await user_balance_store.move_balance(
        G, V, G, U, 200, op_id="robdup")
    r2 = await user_balance_store.move_balance(
        G, V, G, U, 200, op_id="robdup")
    assert r1["status"] == "applied" and r2["status"] == "duplicate"
    assert await _cash(pg_pool, U) == 200
    assert await _cash(pg_pool, V) == 300


@pytest.mark.asyncio
async def test_rob_concurrent_victim_spend(pg_pool):
    """Жертва одновременно тратит — rob всё равно атомарен,
    никакой инфляции: sum(deltas) == 0."""
    await _seed(pg_pool, U, cash=0)
    await _seed(pg_pool, V, cash=1000)
    rob = user_balance_store.move_balance(
        G, V, G, U, 800, op_id="robrace")
    spend = user_balance_store.subtract_balance(G, V, 900)
    r_rob, r_spend = await asyncio.gather(rob, spend,
                                          return_exceptions=True)
    # Спенд легально «сжигает» монеты — точную сумму не предсказать,
    # но инварианты обязательны: грабителю — не больше запрошенного,
    # жертва не уходит в минус, инфляции нет (U+V <= 1000).
    u_final = await _cash(pg_pool, U)
    v_final = await _cash(pg_pool, V)
    assert 0 <= v_final
    assert u_final <= 800
    assert u_final + v_final <= 1000
    if not isinstance(r_rob, Exception):
        assert u_final == r_rob["paid"]  # начислено == списано


@pytest.mark.asyncio
async def test_reciprocal_transfers_no_deadlock(pg_pool):
    """Встречные move_balance A->B и B->A — детерминированный
    lock-order, оба завершаются без deadlock."""
    await _seed(pg_pool, U, cash=1000)
    await _seed(pg_pool, V, cash=1000)
    res = await asyncio.wait_for(asyncio.gather(
        user_balance_store.move_balance(G, U, G, V, 300,
                                        op_id="rt1"),
        user_balance_store.move_balance(G, V, G, U, 300,
                                        op_id="rt2"),
        return_exceptions=True), timeout=30)
    assert not any(isinstance(r, Exception) for r in res), res
    assert await _cash(pg_pool, U) == 1000
    assert await _cash(pg_pool, V) == 1000


@pytest.mark.asyncio
async def test_distribute_and_collect_atomic(pg_pool):
    U2 = 2003
    await _seed(pg_pool, V, cash=1000)   # victim
    await _seed(pg_pool, U, cash=0)
    await _seed(pg_pool, U2, cash=0)
    # distribute: victim -> U, U2 по 100 каждому
    d = await user_balance_store.distribute_balance(
        G, V, [(G, U, 100), (G, U2, 100)], op_id="dist1")
    assert d["paid"] == 200
    assert await _cash(pg_pool, U) == 100
    assert await _cash(pg_pool, U2) == 100
    # collect: U,U2 -> V по 50
    c = await user_balance_store.collect_balance(
        [(G, U), (G, U2)], G, V, 50, op_id="coll1")
    assert c["collected"] == 100
    assert await _cash(pg_pool, V) == 900
    assert await _cash(pg_pool, U) == 50
    assert await _cash(pg_pool, U2) == 50


# ------------------------------------------------------- rev2 hardening

@pytest.mark.asyncio
async def test_legacy_bank_methods_validate_and_atomic(pg_pool):
    """set/add/subtract_from_bank: валидация до ветки БД, атомарные
    DB-пути (ensure+UPDATE в одной tx), отрицательные суммы
    отклоняются."""
    await _seed(pg_pool, U, cash=0, bank=100)
    for bad in (0, -5, 1.5, "10", None, True):
        with pytest.raises(ValueError):
            await user_bank_store.add_to_bank(G, U, bad)
        with pytest.raises(ValueError):
            await user_bank_store.subtract_from_bank(G, U, bad)
    with pytest.raises(ValueError):
        await user_bank_store.set_bank_balance(G, U, -1)
    with pytest.raises(ValueError):
        await user_bank_store.set_bank_balance(G, U, 1.5)
    # Валидные операции — атомарны и корректны.
    await user_bank_store.add_to_bank(G, U, 50)
    await user_bank_store.subtract_from_bank(G, U, 200)  # clamp 0
    assert await _bank(pg_pool, U) == 0
    await user_bank_store.set_bank_balance(G, U, 42)
    assert await _bank(pg_pool, U) == 42


@pytest.mark.asyncio
async def test_divergent_op_id_rejected_balance_ops(pg_pool):
    """Тот же op_id с другим kind/участниками/запросом -> fail closed."""
    await _seed(pg_pool, U, cash=1000)
    await _seed(pg_pool, V, cash=1000)
    await user_balance_store.move_balance(
        G, U, G, V, 100, op_id="dup-op")
    # Идентичный replay — duplicate без новых мутаций.
    bal_u = await _cash(pg_pool, U)
    r = await user_balance_store.move_balance(
        G, U, G, V, 100, op_id="dup-op")
    assert r["status"] == "duplicate"
    assert await _cash(pg_pool, U) == bal_u
    # Дивергентный reuse (другая сумма) -> RuntimeError.
    with pytest.raises(RuntimeError, match="divergent"):
        await user_balance_store.move_balance(
            G, U, G, V, 200, op_id="dup-op")
    # Дивергентный kind -> RuntimeError.
    with pytest.raises(RuntimeError, match="divergent"):
        await user_balance_store.collect_balance(
            [(G, U)], G, V, 50, op_id="dup-op")


@pytest.mark.asyncio
async def test_divergent_op_id_rejected_bank_ops(pg_pool):
    await _seed(pg_pool, U, cash=1000)
    await user_bank_store.deposit_to_bank(
        G, U, 100, bank_limit=5000, op_id="bop1")
    bal = await _bank(pg_pool, U)
    r = await user_bank_store.deposit_to_bank(
        G, U, 100, bank_limit=5000, op_id="bop1")
    assert r["status"] == "duplicate"
    assert await _bank(pg_pool, U) == bal
    with pytest.raises(RuntimeError, match="divergent"):
        await user_bank_store.deposit_to_bank(
            G, U, 200, bank_limit=5000, op_id="bop1")
    with pytest.raises(RuntimeError, match="divergent"):
        await user_bank_store.withdraw_from_bank(
            G, U, 100, op_id="bop1")


@pytest.mark.asyncio
async def test_collect_penalty_single_tx(pg_pool):
    """Двухпроходный штраф — один op_id, один результат; collected
    не превышает target, дефицит добирается со платёжеспособных."""
    U2, U3 = 2004, 2005
    await _seed(pg_pool, U, cash=100)
    await _seed(pg_pool, U2, cash=100)
    await _seed(pg_pool, U3, cash=10)
    await _seed(pg_pool, V, cash=0)
    # base=30 каждому (итого 90), target=200 -> дефицит 110,
    # pass2: каждый платит min(110, bal, remaining).
    r = await user_balance_store.collect_penalty(
        [(G, U), (G, U2), (G, U3)], G, V,
        base_each=30, total_target=200, op_id="cpen1")
    assert r["status"] == "applied"
    assert r["collected"] <= 200
    assert r["credited"] == r["collected"]
    # U,U2: 30 + min(110, 70, remaining); U3: 30 + min(110,0,..)=30
    assert await _cash(pg_pool, U) + await _cash(pg_pool, U2) \
        + await _cash(pg_pool, U3) == 210 - r["collected"]
    assert await _cash(pg_pool, V) == r["collected"]
    # Replay — duplicate, без новых мутаций.
    v = await _cash(pg_pool, V)
    r2 = await user_balance_store.collect_penalty(
        [(G, U), (G, U2), (G, U3)], G, V,
        base_each=30, total_target=200, op_id="cpen1")
    assert r2["status"] == "duplicate"
    assert await _cash(pg_pool, V) == v


@pytest.mark.asyncio
async def test_collect_penalty_zero_value_ok(pg_pool):
    """Нулевой штраф/пустой сбор — applied без исключений."""
    await _seed(pg_pool, U, cash=0)
    await _seed(pg_pool, V, cash=0)
    r = await user_balance_store.collect_penalty(
        [(G, U)], G, V, base_each=0, total_target=0, op_id="cpen0")
    assert r["status"] == "applied" and r["collected"] == 0
    r2 = await user_balance_store.collect_penalty(
        [(G, U)], G, V, base_each=50, total_target=50, op_id="cpen0b")
    assert r2["status"] == "applied" and r2["collected"] == 0


@pytest.mark.asyncio
async def test_credit_fanout_atomic_and_idempotent(pg_pool):
    """Mint fanout: cap-aware ноги, одна tx, replay без дубля."""
    U2 = 2006
    await _seed(pg_pool, U, cash=0)
    await _seed(pg_pool, U2, cash=0)
    await _seed(pg_pool, V, cash=0)
    legs = [(G, U, 100), (G, U2, 0), (G, V, 50)]
    r = await user_balance_store.credit_fanout(legs, op_id="fan1")
    assert r["status"] == "applied"
    credited = {tuple(l["to"]): l["credited"] for l in r["legs"]}
    assert credited[(G, U)] == 100 and credited[(G, V)] == 50
    assert credited[(G, U2)] == 0
    assert await _cash(pg_pool, U) == 100
    assert await _cash(pg_pool, V) == 50
    # Replay identical -> duplicate.
    r2 = await user_balance_store.credit_fanout(legs, op_id="fan1")
    assert r2["status"] == "duplicate"
    assert await _cash(pg_pool, U) == 100
    # Divergent legs -> fail closed.
    with pytest.raises(RuntimeError, match="divergent"):
        await user_balance_store.credit_fanout(
            [(G, U, 999)], op_id="fan1")


@pytest.mark.asyncio
async def test_distribute_rejects_negative_leg(pg_pool):
    await _seed(pg_pool, V, cash=1000)
    with pytest.raises(ValueError):
        await user_balance_store.distribute_balance(
            G, V, [(G, U, 100), (G, 2007, -50)], op_id="distbad")
    with pytest.raises(ValueError):
        await user_balance_store.credit_fanout(
            [(G, U, -1)], op_id="fanbad")
