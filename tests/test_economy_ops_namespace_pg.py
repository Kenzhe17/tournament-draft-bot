"""SESSION 20C P0 — economy_ops namespace collision.

Candidate state machine → ``economy_ops_v2``; bare ``economy_ops``
reserved for the production idempotency registry. Schema
classification before upgrade; unknown schema fails closed;
existing candidate ops preserved via rename.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage import economy_ledger

G = 555444


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    srv = pgserver.get_server(
        str(tmp_path_factory.mktemp("pgdata_ns")))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    prev = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        for t in ("economy_ops", "economy_ops_v2",
                  "economy_transactions"):
            await conn.execute(f"DROP TABLE IF EXISTS {t}")
        economy_ledger._ddl_ready_url = None
    yield pool
    dbmod._pool = None
    dbmod.DATABASE_URL = prev
    await pool.close()


async def _tables(conn) -> set[str]:
    rows = await conn.fetch(
        "SELECT tablename FROM pg_tables WHERE schemaname='public'")
    return {r["tablename"] for r in rows}


@pytest.mark.asyncio
async def test_fresh_init_creates_v2_only(pool):
    async with pool.acquire() as conn:
        await economy_ledger.ensure_schema(conn)
        tables = await _tables(conn)
    assert "economy_ops_v2" in tables
    assert "economy_ops" not in tables


@pytest.mark.asyncio
async def test_legacy_candidate_ops_renamed_preserving_rows(pool):
    """Representative previous-candidate schema: economy_ops with
    status/payload → renamed to v2, rows intact."""
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE economy_ops (
                op_id TEXT PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                kind TEXT NOT NULL,
                actor_id BIGINT NOT NULL DEFAULT 0,
                payload JSONB NOT NULL DEFAULT '{}'::jsonb,
                status TEXT NOT NULL DEFAULT 'pending',
                result JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                settled_at TIMESTAMPTZ
            )""")
        await conn.execute(
            "INSERT INTO economy_ops (op_id, guild_id, kind,"
            " status) VALUES ('legacy1',$1,'robbery','item_pending')",
            G)
        economy_ledger._ddl_ready_url = None
        await economy_ledger.ensure_schema(conn)
        tables = await _tables(conn)
        assert "economy_ops" not in tables
        assert "economy_ops_v2" in tables
        row = await conn.fetchrow(
            "SELECT status, kind FROM economy_ops_v2"
            " WHERE op_id='legacy1'")
        assert row["status"] == "item_pending"
        assert row["kind"] == "robbery"
        # begin_op/finish_op work against v2
        assert await economy_ledger.begin_op(
            conn, "new1", guild_id=G, kind="bank_deposit")
        await economy_ledger.finish_op(
            conn, "new1", status="done", result={"ok": 1})


@pytest.mark.asyncio
async def test_production_registry_untouched(pool):
    """Production-shape economy_ops (fingerprint) is preserved;
    candidate v2 created alongside — no destructive conversion."""
    async with pool.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS economy_ops_v2")
        await conn.execute("""
            CREATE TABLE economy_ops (
                op_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                fingerprint JSONB NOT NULL,
                result JSONB,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )""")
        await conn.execute(
            "INSERT INTO economy_ops (op_id, kind, fingerprint)"
            " VALUES ('prod1','bankdep','{}'::jsonb)")
        economy_ledger._ddl_ready_url = None
        await economy_ledger.ensure_schema(conn)
        tables = await _tables(conn)
        assert "economy_ops" in tables       # production registry kept
        assert "economy_ops_v2" in tables    # candidate engine created
        prod = await conn.fetchrow(
            "SELECT kind FROM economy_ops WHERE op_id='prod1'")
        assert prod["kind"] == "bankdep"
        # candidate ops go to v2, not the production registry
        assert await economy_ledger.begin_op(
            conn, "cand1", guild_id=G, kind="transfer")
        n = await conn.fetchval(
            "SELECT count(*) FROM economy_ops WHERE op_id='cand1'")
        assert n == 0
        n2 = await conn.fetchval(
            "SELECT count(*) FROM economy_ops_v2 WHERE op_id='cand1'")
        assert n2 == 1


@pytest.mark.asyncio
async def test_unknown_schema_fails_closed(pool):
    """economy_ops exists with neither candidate nor production
    markers → ensure_schema raises; nothing created/dropped."""
    async with pool.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS economy_ops_v2")
        await conn.execute("DROP TABLE IF EXISTS economy_ops")
        await conn.execute("""
            CREATE TABLE economy_ops (
                op_id TEXT PRIMARY KEY,
                weird_col TEXT
            )""")
        economy_ledger._ddl_ready_url = None
        with pytest.raises(Exception):  # noqa: BLE001
            await economy_ledger.ensure_schema(conn)
        # economy_ops preserved untouched; v2 not created by failed tx
        weird = await conn.fetchval(
            "SELECT weird_col FROM economy_ops LIMIT 1")
        assert weird is None


@pytest.mark.asyncio
async def test_namespace_migration_idempotent(pool):
    """Repeated ensure_schema: second run is a no-op."""
    async with pool.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS economy_ops_v2")
        await conn.execute("DROP TABLE IF EXISTS economy_ops")
        economy_ledger._ddl_ready_url = None
        await economy_ledger.ensure_schema(conn)
        await economy_ledger.ensure_schema(conn)
        tables = await _tables(conn)
        assert "economy_ops_v2" in tables
        assert "economy_ops" not in tables


# ------------------------------------------------------------------
# FINAL-20 D — strict schema classification
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_partial_candidate_schema_fails_closed(pool):
    """economy_ops с status но БЕЗ полного candidate-набора
    (нет payload/actor_id) → partial → fail closed, rename
    не выполняется."""
    async with pool.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS economy_ops_v2")
        await conn.execute("DROP TABLE IF EXISTS economy_ops")
        await conn.execute("""
            CREATE TABLE economy_ops (
                op_id TEXT PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                payload JSONB NOT NULL DEFAULT '{}'::jsonb
            )""")
        economy_ledger._ddl_ready_url = None
        with pytest.raises(Exception):  # noqa: BLE001
            await economy_ledger.ensure_schema(conn)
        # Таблица нетронута, v2 не создана внутри failed tx.
        n = await conn.fetchval(
            "SELECT count(*) FROM information_schema.tables"
            " WHERE table_name='economy_ops_v2'")
        assert n == 0


@pytest.mark.asyncio
async def test_hybrid_schema_fails_closed(pool):
    """status + fingerprint одновременно → hybrid → fail closed."""
    async with pool.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS economy_ops_v2")
        await conn.execute("DROP TABLE IF EXISTS economy_ops")
        await conn.execute("""
            CREATE TABLE economy_ops (
                op_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                fingerprint JSONB NOT NULL,
                status TEXT,
                result JSONB,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )""")
        economy_ledger._ddl_ready_url = None
        with pytest.raises(Exception):  # noqa: BLE001
            await economy_ledger.ensure_schema(conn)


@pytest.mark.asyncio
async def test_malformed_v2_fails_closed(pool):
    """Существующий economy_ops_v2 с чужой схемой → fail closed
    ДО любой миграции/мутации."""
    async with pool.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS economy_ops_v2")
        await conn.execute("DROP TABLE IF EXISTS economy_ops")
        await conn.execute("""
            CREATE TABLE economy_ops_v2 (
                op_id TEXT PRIMARY KEY,
                weird TEXT
            )""")
        economy_ledger._ddl_ready_url = None
        with pytest.raises(Exception):  # noqa: BLE001
            await economy_ledger.ensure_schema(conn)


@pytest.mark.asyncio
async def test_v2_non_table_fails_closed(pool):
    """economy_ops_v2 — view/не-таблица → fail closed."""
    async with pool.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS economy_ops_v2")
        await conn.execute("DROP TABLE IF EXISTS economy_ops")
        await conn.execute("""
            CREATE TABLE economy_ops_v2_base (
                op_id TEXT PRIMARY KEY)""")
        await conn.execute(
            "CREATE VIEW economy_ops_v2 AS SELECT * FROM"
            " economy_ops_v2_base")
        economy_ledger._ddl_ready_url = None
        with pytest.raises(Exception):  # noqa: BLE001
            await economy_ledger.ensure_schema(conn)
        await conn.execute("DROP VIEW IF EXISTS economy_ops_v2")
        await conn.execute(
            "DROP TABLE IF EXISTS economy_ops_v2_base")


@pytest.mark.asyncio
async def test_ddl_cache_recovers_after_rollback(pool):
    """_ddl_ready_url установлен, но tx откатилась (таблиц нет)
    → fast-path проверяет существование и перепрогоняет DDL."""
    import storage.db as _db
    async with pool.acquire() as conn:
        for t in ("economy_ops_v2", "economy_transactions"):
            await conn.execute(f"DROP TABLE IF EXISTS {t}")
        # Имитируем «кэш стоит, таблиц нет».
        economy_ledger._ddl_ready_url = _db.DATABASE_URL
        await economy_ledger.ensure_schema(conn)
        n = await conn.fetchval(
            "SELECT count(*) FROM information_schema.tables"
            " WHERE table_name IN ('economy_ops_v2',"
            " 'economy_transactions')")
        assert n == 2
