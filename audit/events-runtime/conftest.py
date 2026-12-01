"""Session 26 — независимый аудит runtime-механик spontaneous events.

Изоляция от реальных data/ (как tests/conftest.py) + pgserver
для проверок на настоящем PostgreSQL.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault(
    "DATA_DIR", tempfile.mkdtemp(prefix="audit-events-runtime-"))

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")


@pytest.fixture(scope="session")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_audit_events")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri, monkeypatch):
    """Изолированный PG-пул с чистыми event-таблицами."""
    import storage.db as dbmod
    from storage import event_store as es
    from storage import event_reward_store as ers
    from storage import event_content_store as ecs

    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=8)
    prev = dbmod._pool
    dbmod._pool = pool
    for ddl in (es.DDL, es.INDEX_DDL, es.CHANNEL_DDL,
                es.CHANNEL_ALTER_DDL, es.EVENT_ALTER_DDL,
                ers.DDL, ers.INDEX_DDL, ers.ALTER_DDL,
                ers.ITEM_MARK_DDL):
        async with pool.acquire() as conn:
            await conn.execute(ddl)
    for stmt in ecs.DDL_STATEMENTS:
        async with pool.acquire() as conn:
            await conn.execute(stmt)
    monkeypatch.setattr(es.event_store, "_ddl_done", False)
    monkeypatch.setattr(ers.event_reward_store, "_ddl_done", False)
    try:
        yield pool
    finally:
        async with pool.acquire() as conn:
            for t in ("spontaneous_events", "event_channel_state",
                      "event_rewards", "event_item_marks",
                      "event_content_entries", "event_content_catalog",
                      "event_content_cycle_state",
                      "event_content_draws",
                      "event_content_reservations"):
                try:
                    await conn.execute(f"DELETE FROM {t}")
                except Exception:
                    pass
        dbmod._pool = prev
        await pool.close()
