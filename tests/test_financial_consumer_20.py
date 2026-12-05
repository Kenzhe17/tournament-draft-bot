"""SESSION 20 — Final Financial Consumer Contract.

Real PostgreSQL (pgserver). Покрывает caller-side контракт
``shop_purchase_ops_store.set_status_verified`` и его потребителей:

- verified-переход возвращает запрошенный статус ТОЛЬКО при
  подтверждённом commit; terminal-guard/потерянный ответ/PG-down
  дают фактический статус или None — никогда не «успех».
- ``_recover_purchase_op`` не возвращает "done" и не считает
  операцию завершённой при неподтверждённом done-переходе
  (false-success prevention); закоммиченные гранты сохраняются.
- ``recover_pending`` считает resolved только подтверждённые
  терминальные исходы.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage.shop_purchase_ops_store import purchase_ops_store
from services import shop_purchase_service as svc

G = 999000001
U = 999000002

_SHOP_OPS_DDL = """CREATE TABLE IF NOT EXISTS shop_operations (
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
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"""


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    srv = pgserver.get_server(
        str(tmp_path_factory.mktemp("pgdata_consumer")))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=8)
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        await conn.execute(_SHOP_OPS_DDL)
        await conn.execute("DELETE FROM shop_operations")
    yield pool
    dbmod._pool = None
    dbmod.DATABASE_URL = prev_url
    await pool.close()


async def _mk_op(pool, op_id, status="charged", kind="purchase",
                 payload=None, price=100):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO shop_operations (op_id, guild_id, user_id,"
            " kind, item_id, price, status, payload)"
            " VALUES ($1,$2,$3,$4,'item1',$5,$6,$7::jsonb)",
            op_id, G, U, kind, price, status,
            __import__("json").dumps(payload or {}))


async def _status(pool, op_id):
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT status FROM shop_operations WHERE op_id=$1",
            op_id)


@pytest.fixture
def store(pg_pool):
    purchase_ops_store._ddl_done = False
    return purchase_ops_store


# ---------------------------------------------------------------------------
# set_status_verified — store-level contract
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_verified_success_returns_requested(store, pg_pool):
    await _mk_op(pg_pool, "v1", status="charged")
    st = await store.set_status_verified("v1", "done",
                                         payload={"granted": ["i"]})
    assert st == "done"
    assert await _status(pg_pool, "v1") == "done"


@pytest.mark.asyncio
async def test_verified_terminal_guard_returns_actual(store, pg_pool):
    """done→charged отклонён guard'ом: verified возвращает
    ФАКТИЧЕСКИЙ статус 'done', а не запрошенный 'charged'."""
    await _mk_op(pg_pool, "v2", status="done", kind="sell")
    st = await store.set_status_verified("v2", "charged")
    assert st == "done"
    assert await _status(pg_pool, "v2") == "done"


@pytest.mark.asyncio
async def test_verified_missing_op_returns_none(store, pg_pool):
    st = await store.set_status_verified("nope", "done")
    assert st is None


@pytest.mark.asyncio
async def test_verified_pg_down_ignores_stale_json(store, pg_pool,
                                                    monkeypatch):
    """PG down + JSON-копия с целевым статусом → None: JSON не
    authority, unconfirmed ≠ success."""
    prev_use_db = store._use_db
    prev_json = dict(store._json_ops)
    store._use_db = True
    store._json_ops = {"v3": {"op_id": "v3", "status": "done"}}
    store._save_json = lambda: None  # type: ignore[assignment]
    try:
        async def _boom():
            raise RuntimeError("PG down")
        monkeypatch.setattr(store, "_pool", _boom)
        st = await store.set_status_verified("v3", "done")
        assert st is None
    finally:
        store._use_db = prev_use_db
        store._json_ops = prev_json


@pytest.mark.asyncio
async def test_verified_lost_response_commit_confirmed(store, pg_pool,
                                                        monkeypatch):
    """UPDATE закоммитился, ответ потерян → strict re-read видит
    done → verified возвращает 'done' (не ложный None)."""
    await _mk_op(pg_pool, "v4", status="charged")
    real = store.set_status

    async def _flaky(op_id, status, payload=None):
        await real(op_id, status, payload=payload)
        return False  # ответ «потерян»

    monkeypatch.setattr(store, "set_status", _flaky)
    st = await store.set_status_verified("v4", "done")
    assert st == "done"
    assert await _status(pg_pool, "v4") == "done"


# ---------------------------------------------------------------------------
# _recover_purchase_op — false-success prevention
# ---------------------------------------------------------------------------

@pytest.fixture
def owned_all(monkeypatch):
    monkeypatch.setattr(svc, "owned_item_ids",
                        lambda g, u: {"item1"})


@pytest.mark.asyncio
async def test_recover_purchase_done_confirmed(store, pg_pool,
                                               owned_all):
    await _mk_op(pg_pool, "r1", status="charged",
                 payload={"components": ["item1"]})
    op = {"op_id": "r1", "guild_id": G, "user_id": U,
          "item_id": "item1", "price": 100, "status": "charged",
          "payload": {"components": ["item1"]}}
    out = await svc._recover_purchase_op(op, None)
    assert out == "done"
    assert await _status(pg_pool, "r1") == "done"


@pytest.mark.asyncio
async def test_recover_purchase_unconfirmed_done_not_success(
        store, pg_pool, owned_all, monkeypatch):
    """done-запись не подтверждена → recovery возвращает
    'charged' (НЕ 'done'), статус в БД остаётся charged —
    грант/списание сохранены, повторный sweep доведёт операцию."""
    await _mk_op(pg_pool, "r2", status="charged",
                 payload={"components": ["item1"]})

    async def _fail(op_id, status, payload=None):
        return False

    monkeypatch.setattr(store, "set_status", _fail)
    op = {"op_id": "r2", "guild_id": G, "user_id": U,
          "item_id": "item1", "price": 100, "status": "charged",
          "payload": {"components": ["item1"]}}
    out = await svc._recover_purchase_op(op, None)
    assert out == "charged"
    assert await _status(pg_pool, "r2") == "charged"


@pytest.mark.asyncio
async def test_recover_purchase_lost_response_still_done(
        store, pg_pool, owned_all, monkeypatch):
    """Потерянный ответ после commit → verified подтверждает
    done → recovery возвращает 'done'."""
    await _mk_op(pg_pool, "r3", status="charged",
                 payload={"components": ["item1"]})
    real = store.set_status

    async def _flaky(op_id, status, payload=None):
        await real(op_id, status, payload=payload)
        return False

    monkeypatch.setattr(store, "set_status", _flaky)
    op = {"op_id": "r3", "guild_id": G, "user_id": U,
          "item_id": "item1", "price": 100, "status": "charged",
          "payload": {"components": ["item1"]}}
    out = await svc._recover_purchase_op(op, None)
    assert out == "done"


# ---------------------------------------------------------------------------
# recover_pending — счётчик только подтверждённых исходов
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_recover_pending_reserved_unconfirmed_not_counted(
        store, pg_pool, monkeypatch):
    """reserved→failed не подтверждён → resolved не растёт,
    операция остаётся reserved для следующего sweep."""
    await _mk_op(pg_pool, "p1", status="reserved", kind="purchase")

    async def _fail(op_id, status, payload=None):
        return False

    monkeypatch.setattr(store, "set_status", _fail)
    n = await svc.recover_pending(bot=None)
    assert n == 0
    assert await _status(pg_pool, "p1") == "reserved"


@pytest.mark.asyncio
async def test_recover_pending_reserved_confirmed_counted(
        store, pg_pool):
    await _mk_op(pg_pool, "p2", status="reserved", kind="purchase")
    n = await svc.recover_pending(bot=None)
    assert n == 1
    assert await _status(pg_pool, "p2") == "failed"
