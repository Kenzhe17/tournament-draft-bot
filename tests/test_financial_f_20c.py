"""SESSION 20C — bounded financial residuals F1/F2/F3.

Real PostgreSQL (pgserver). Покрывает:

- F1: ``bank_move`` duplicate-op identity — тот же op_id с
  расходящимися параметрами (amount/direction/bank_limit/
  guild/actor) → fail closed, без повторного финансового эффекта
  (production PR #97 divergent-op-id guarantee).
- F2: ``_complete_item_leg`` — отклонённый CAS-переход резерва
  (released/foreign) не считается committed: escrow не
  оплачивается, op → review/item_pending.
- F3: ``shop_purchase_ops_store.set_status`` — при неоднозначном
  PG-write JSON-фолбэк НЕ мутирует параллельную копию; возврат
  False = исход не подтверждён.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from services import economy_ops
from services.economy_ops import (
    EconomyOpDuplicate, EconomyOpStateError, bank_move)
from storage import economy_ledger, item_reservations
from storage.shop_purchase_ops_store import purchase_ops_store

G = 888666
G2 = 888667
A = 750000000000000001
B = 750000000000000002


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    srv = pgserver.get_server(
        str(tmp_path_factory.mktemp("pgdata_20c")))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=8)
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        for ddl in (
            """CREATE TABLE IF NOT EXISTS user_balance (
                guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
                balance INTEGER DEFAULT 100,
                PRIMARY KEY (guild_id, user_id))""",
            """CREATE TABLE IF NOT EXISTS user_bank (
                guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
                bank_balance INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id))""",
            """CREATE TABLE IF NOT EXISTS player_stats (
                guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                games INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id))""",
        ):
            await conn.execute(ddl)
        async with conn.transaction():
            await economy_ledger.ensure_schema(conn)
        for t in ("user_balance", "user_bank", "player_stats",
                  "economy_ops_v2", "economy_transactions",
                  "item_reservations"):
            await conn.execute(f"DELETE FROM {t}")
    yield pool
    dbmod._pool = None
    dbmod.DATABASE_URL = prev_url
    await pool.close()


async def _fund(conn, guild, user, cash=100000, bank=0):
    await conn.execute(
        "INSERT INTO user_balance (guild_id, user_id, balance)"
        " VALUES ($1,$2,$3) ON CONFLICT (guild_id,user_id)"
        " DO UPDATE SET balance=$3", guild, user, cash)
    await conn.execute(
        "INSERT INTO user_bank (guild_id, user_id, bank_balance)"
        " VALUES ($1,$2,$3) ON CONFLICT (guild_id,user_id)"
        " DO UPDATE SET bank_balance=$3", guild, user, bank)


async def _balances(conn, guild, user):
    cash = await conn.fetchval(
        "SELECT balance FROM user_balance"
        " WHERE guild_id=$1 AND user_id=$2", guild, user)
    bank = await conn.fetchval(
        "SELECT bank_balance FROM user_bank"
        " WHERE guild_id=$1 AND user_id=$2", guild, user)
    return cash, bank


# ---------------------------------------------------------------------------
# F1 — bank_move divergent-op-id
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bank_move_same_params_idempotent(pg_pool):
    """Повтор с идентичными параметрами → EconomyOpDuplicate с
    сохранённым результатом; баланс не меняется второй раз."""
    async with pg_pool.acquire() as conn:
        await _fund(conn, G, A)
    first = await bank_move(G, A, "deposit", 1000,
                            bank_limit=5000, op_id="f1same")
    assert first.moved == 1000
    async with pg_pool.acquire() as conn:
        cash1, bank1 = await _balances(conn, G, A)
    with pytest.raises(EconomyOpDuplicate) as ei:
        await bank_move(G, A, "deposit", 1000,
                        bank_limit=5000, op_id="f1same")
    assert ei.value.result["op_id"] == "f1same"
    async with pg_pool.acquire() as conn:
        cash2, bank2 = await _balances(conn, G, A)
    assert (cash1, bank1) == (cash2, bank2)


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [
    {"amount": 500},                    # другая сумма
    {"amount": None},                   # 'all' вместо суммы
    {"direction": "withdraw"},          # другое направление
    {"bank_limit": 9000},               # другой лимит
])
async def test_bank_move_divergent_params_fail_closed(pg_pool, kwargs):
    """Тот же op_id с ЛЮБЫМ расходящимся параметром →
    EconomyOpStateError. Чужой результат не возвращается,
    вторая финансовая операция не выполняется."""
    async with pg_pool.acquire() as conn:
        await _fund(conn, G, A)
    await bank_move(G, A, "deposit", 2000,
                    bank_limit=5000, op_id="f1div")
    async with pg_pool.acquire() as conn:
        cash1, bank1 = await _balances(conn, G, A)
    direction = kwargs.get("direction", "deposit")
    amount = kwargs.get("amount", 2000)
    bank_limit = kwargs.get("bank_limit", 5000)
    with pytest.raises(EconomyOpStateError):
        await bank_move(G, A, direction, amount,
                        bank_limit=bank_limit, op_id="f1div")
    async with pg_pool.acquire() as conn:
        cash2, bank2 = await _balances(conn, G, A)
    assert (cash1, bank1) == (cash2, bank2)


@pytest.mark.asyncio
async def test_bank_move_divergent_actor_and_guild(pg_pool):
    """op_id другого actor/guild под тем же идентификатором →
    fail closed (cross-actor replay запрещён)."""
    async with pg_pool.acquire() as conn:
        await _fund(conn, G, A)
        await _fund(conn, G, B)
        await _fund(conn, G2, A)
    await bank_move(G, A, "deposit", 1500,
                    bank_limit=5000, op_id="f1actor")
    async with pg_pool.acquire() as conn:
        cash_a, _ = await _balances(conn, G, A)
        cash_b, _ = await _balances(conn, G, B)
    with pytest.raises(EconomyOpStateError):
        await bank_move(G, B, "deposit", 1500,
                        bank_limit=5000, op_id="f1actor")
    with pytest.raises(EconomyOpStateError):
        await bank_move(G2, A, "deposit", 1500,
                        bank_limit=5000, op_id="f1actor")
    async with pg_pool.acquire() as conn:
        cash_a2, _ = await _balances(conn, G, A)
        cash_b2, _ = await _balances(conn, G, B)
    assert cash_a == cash_a2 and cash_b == cash_b2


# ---------------------------------------------------------------------------
# F2 — reservation transition outcome consumed
# ---------------------------------------------------------------------------

async def _mk_item_pending_op(pool, *, item_id="f2_icon",
                              victim=B, guild=G):
    """item_pending op + reservation reserved (как в 20B suite)."""
    from models.shop_item import PlayerCosmetic
    from storage.shop_store import inventory_store as _inv
    op_id = f"f2rob:{item_id}"
    cosmetic_payload = {}
    for c in _inv.get_player_inventory(guild, victim):
        if c.item_id == item_id:
            cosmetic_payload = (
                c.to_dict() if hasattr(c, "to_dict") else {})
            break
    async with pool.acquire() as conn:
        async with conn.transaction():
            await economy_ledger.begin_op(
                conn, op_id, guild_id=guild, kind="robbery",
                actor_id=A,
                payload={"rob_kind": "solo", "victim_id": victim,
                         "leader_id": A, "members": [A]})
            await economy_ledger.finish_op(
                conn, op_id, status="item_pending",
                result={"ok": True, "item_id": item_id,
                        "victim_id": victim})
            await item_reservations.reserve(
                conn, op_id=f"{op_id}:item", guild_id=guild,
                user_id=victim, item_id=item_id, kind="robbery",
                payload={"session_id": op_id,
                         "cosmetic": cosmetic_payload})
    return op_id


@pytest.mark.asyncio
async def test_item_leg_released_reservation_not_paid(pg_pool):
    """Reservation перешёл в терминальный 'released' до recovery:
    committed-переход отклонён guard'ом (0 строк) → НЕ оплачивать
    escrow; op → item_pending + item_review, резерв остаётся
    released."""
    from models.shop_item import PlayerCosmetic
    from services.robbery import recover_pending_robberies
    from storage.shop_store import inventory_store

    inventory_store.add_cosmetic(
        PlayerCosmetic(guild_id=G, user_id=B, item_id="f2_icon"))
    op_id = await _mk_item_pending_op(pg_pool)

    # Stale/concurrent worker освободил резерв до нашего recovery.
    async with pg_pool.acquire() as conn:
        n = await item_reservations.set_status(
            conn, f"{op_id}:item", "released")
        assert n == 1

    await recover_pending_robberies()

    async with pg_pool.acquire() as conn:
        res = await item_reservations.get(conn, f"{op_id}:item")
        assert res["status"] == "released"      # не перезаписан
        op = await conn.fetchrow(
            "SELECT status, result FROM economy_ops_v2"
            " WHERE op_id=$1", op_id)
        result = op["result"]
        if isinstance(result, str):
            import json as _json
            result = _json.loads(result)
        result = result or {}
        assert op["status"] == "item_pending"
        assert result.get("item_review") is True
        assert result.get("item_removed") is False
        # Никаких grant-записей за item_reward.
        grants = await conn.fetchval(
            "SELECT count(*) FROM economy_transactions"
            " WHERE op_id=$1 AND kind LIKE 'robitem%'", op_id)
        assert grants == 0


# ---------------------------------------------------------------------------
# F3 — no JSON fallback after ambiguous PG write
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_set_status_pg_failure_no_json_mutation(pg_pool,
                                                      monkeypatch,
                                                      tmp_path):
    """PG недоступен во время set_status: JSON-фолбэк НЕ пишет
    параллельную копию; возвращается False (неподтверждённый
    исход), JSON-запись сохраняет прежний статус."""
    store = purchase_ops_store
    prev_use_db = store._use_db
    store._use_db = True
    prev_json = dict(store._json_ops)
    prev_ddl = store._ddl_done
    store._json_ops = {}
    store._ddl_done = False
    store._save_json = lambda: None  # type: ignore[assignment]
    try:
        op_id = "f3op1"
        store._json_ops[op_id] = {
            "op_id": op_id, "guild_id": G, "user_id": A,
            "kind": "sell", "item_id": "x", "price": 10,
            "status": "reserved", "payload": {},
            "created_at": 0.0, "updated_at": 0.0,
        }

        async def _boom():
            raise RuntimeError("PG down")
        monkeypatch.setattr(store, "_pool", _boom)

        ok = await store.set_status(op_id, "charged",
                                    payload={"x": 1})
        assert ok is False
        # JSON-копия НЕ мутирована — нет расходящегося authority.
        assert store._json_ops[op_id]["status"] == "reserved"
        assert "x" not in store._json_ops[op_id]["payload"]
    finally:
        store._use_db = prev_use_db
        store._json_ops = prev_json
        store._ddl_done = prev_ddl


@pytest.mark.asyncio
async def test_set_status_json_mode_still_works(pg_pool):
    """JSON-режим (PG выключен конфигурацией, не сбоем) —
    set_status работает как раньше и возвращает True."""
    store = purchase_ops_store
    prev_use_db = store._use_db
    prev_json = dict(store._json_ops)
    prev_save = store._save_json
    store._use_db = False
    store._json_ops = {}
    store._save_json = lambda: None  # type: ignore[assignment]
    try:
        op_id = "f3json1"
        store._json_ops[op_id] = {
            "op_id": op_id, "guild_id": G, "user_id": A,
            "kind": "sell", "item_id": "x", "price": 10,
            "status": "reserved", "payload": {},
            "created_at": 0.0, "updated_at": 0.0,
        }
        assert await store.set_status(op_id, "charged") is True
        assert store._json_ops[op_id]["status"] == "charged"
        assert await store.set_status("missing", "done") is False
    finally:
        store._use_db = prev_use_db
        store._json_ops = prev_json
        store._save_json = prev_save


# ---------------------------------------------------------------------------
# FINAL-20 A — set_status truthfulness
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_set_status_rejected_transition_returns_false(pg_pool):
    """UPDATE RETURNING пуст (terminal guard) → False, НЕ True.
    done→charged отклонён; статус остаётся done."""
    store = purchase_ops_store
    async with pg_pool.acquire() as conn:
        await conn.execute(
            """CREATE TABLE IF NOT EXISTS shop_operations (
                op_id TEXT PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                kind TEXT NOT NULL,
                item_id TEXT,
                price INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'reserved',
                payload JSONB NOT NULL DEFAULT '{}'::jsonb,
                result JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
        await conn.execute(
            "INSERT INTO shop_operations (op_id, guild_id,"
            " user_id, kind, status) VALUES ('a1',$1,$2,'sell',"
            " 'done')", G, A)
    store._ddl_done = False
    ok = await store.set_status("a1", "charged")
    assert ok is False
    async with pg_pool.acquire() as conn:
        st = await conn.fetchval(
            "SELECT status FROM shop_operations WHERE op_id='a1'")
    assert st == "done"


@pytest.mark.asyncio
async def test_set_status_missing_op_returns_false(pg_pool):
    store = purchase_ops_store
    store._ddl_done = False
    ok = await store.set_status("nonexistent", "done")
    assert ok is False


@pytest.mark.asyncio
async def test_set_status_pg_down_ignores_stale_json(pg_pool,
                                                     monkeypatch):
    """PG недоступен + JSON-копия «подтверждает» целевой статус →
    всё равно False: JSON не является authority для PG-операций."""
    store = purchase_ops_store
    prev_use_db = store._use_db
    prev_json = dict(store._json_ops)
    store._use_db = True
    store._json_ops = {
        "a2": {"op_id": "a2", "status": "charged",
               "payload": {"k": "v"}},
    }
    store._save_json = lambda: None  # type: ignore[assignment]
    try:
        async def _boom():
            raise RuntimeError("PG down")
        monkeypatch.setattr(store, "_pool", _boom)
        ok = await store.set_status("a2", "charged",
                                    payload={"k": "v"})
        assert ok is False
    finally:
        store._use_db = prev_use_db
        store._json_ops = prev_json


@pytest.mark.asyncio
async def test_set_status_lost_response_verified_committed(
        pg_pool, monkeypatch):
    """UPDATE закоммитился, ответ потерян → строгий PG re-read
    подтверждает → True (не ложный отказ, не JSON)."""
    store = purchase_ops_store
    async with pg_pool.acquire() as conn:
        await conn.execute(
            """CREATE TABLE IF NOT EXISTS shop_operations (
                op_id TEXT PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                kind TEXT NOT NULL,
                item_id TEXT,
                price INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'reserved',
                payload JSONB NOT NULL DEFAULT '{}'::jsonb,
                result JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
        await conn.execute(
            "INSERT INTO shop_operations (op_id, guild_id,"
            " user_id, kind, status) VALUES ('a3',$1,$2,'sell',"
            " 'reserved')", G, A)
    store._ddl_done = False

    real_pool = await store._pool()

    class _FlakyConn:
        def __init__(self, c):
            self._c = c

        async def fetchrow(self, q, *a):
            r = await self._c.fetchrow(q, *a)
            if "UPDATE shop_operations" in q:
                raise OSError("lost response after commit")
            return r

        def __getattr__(self, n):
            return getattr(self._c, n)

    class _FlakyAcquire:
        def __init__(self, cm):
            self._cm = cm

        async def __aenter__(self):
            return _FlakyConn(await self._cm.__aenter__())

        async def __aexit__(self, *a):
            return await self._cm.__aexit__(*a)

    class _FlakyPool:
        def acquire(self):
            return _FlakyAcquire(real_pool.acquire())

    async def _flaky_pool():
        return _FlakyPool()

    monkeypatch.setattr(store, "_pool", _flaky_pool)
    ok = await store.set_status("a3", "charged")
    assert ok is True
    async with pg_pool.acquire() as conn:
        st = await conn.fetchval(
            "SELECT status FROM shop_operations WHERE op_id='a3'")
    assert st == "charged"


# ---------------------------------------------------------------------------
# FINAL-20 E — foreign/identity reservation cannot authorize leg
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_item_leg_foreign_reservation_not_actionable(pg_pool):
    """Reservation с ЧУЖИМ guild/user — released/foreign не
    авторизует удаление и escrow: op → item_review."""
    from models.shop_item import PlayerCosmetic
    from services.robbery import recover_pending_robberies
    from storage.shop_store import inventory_store

    inventory_store.add_cosmetic(
        PlayerCosmetic(guild_id=G, user_id=B, item_id="fgn_icon"))
    op_id = await _mk_item_pending_op(pg_pool, item_id="fgn_icon")

    # Подменяем резерв: чужой user_id (foreign identity).
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "UPDATE item_reservations SET user_id=$1 "
            "WHERE op_id=$2", 999999, f"{op_id}:item")

    await recover_pending_robberies()

    async with pg_pool.acquire() as conn:
        op = await conn.fetchrow(
            "SELECT status, result FROM economy_ops_v2"
            " WHERE op_id=$1", op_id)
        result = op["result"]
        if isinstance(result, str):
            import json as _j
            result = _j.loads(result)
        assert op["status"] == "item_pending"
        assert (result or {}).get("item_review") is True
    # Предмет НЕ изъят — foreign reserve не авторизует мутацию.
    assert any(c.item_id == "fgn_icon"
               for c in inventory_store.get_player_inventory(G, B))
