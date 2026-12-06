"""PG tests for Auto Content Engine publish/rollback/anti-repeat."""
from __future__ import annotations

from datetime import date
import random

import pytest

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

from services.content_engine.config import EngineConfig  # noqa: E402
from services.content_engine.engine import ContentEngine  # noqa: E402
from services.content_engine.providers import BundledFactsProvider  # noqa: E402
from storage.event_content_store import (  # noqa: E402
    CatalogValidationError, EventContentStore)


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_content_engine")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def store(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=3)
    s = EventContentStore(pool)
    await s.ensure_schema()
    async with pool.acquire() as conn:
        for t in ("content_engine_seen", "content_engine_runs",
                  "event_content_catalog_versions",
                  "event_content_reservations",
                  "event_content_draws", "event_content_cycle_state",
                  "event_content_entries", "event_content_catalog"):
            await conn.execute(f"DELETE FROM {t}")
    yield s
    await pool.close()


def _engine(store):
    return ContentEngine(
        store=store,
        config=EngineConfig(allow_fixture_media=True),
        provider=BundledFactsProvider())


async def _active_entries(store, game="movie_frame"):
    async with await store._acquire() as conn:
        return await store._fetch_all_entries(conn, game)


async def _active_ids(store, game="movie_frame"):
    rows = await _active_entries(store, game)
    return {str(e.get("id")) for e in rows}


@pytest.mark.asyncio
async def test_publish_rollback_and_seen_pg(store):
    eng = _engine(store)
    day1 = await eng.run_daily(date(2026, 12, 10))
    assert day1["games"]["movie_frame"]["status"] == "published"
    v1 = "ace-2026-12-10-movie_frame"
    ids_v1 = await _active_ids(store)
    assert len(ids_v1) == 30
    picked = await store.pick(
        "movie_frame", guild_id="g1", event_id="ev1",
        rng=random.Random(0))
    assert picked and str(picked.get("id")) in ids_v1

    day2 = await eng.run_daily(date(2026, 12, 11))
    assert day2["games"]["movie_frame"]["status"] == "published"
    v2 = "ace-2026-12-11-movie_frame"
    active2 = await _active_entries(store)
    active2_ids = {str(e.get("id")) for e in active2}
    new2_ids = {
        str(e.get("id")) for e in active2
        if str(e.get("run_key") or "").startswith("daily-2026-12-11")}
    assert 15 <= len(new2_ids) <= 30
    assert ids_v1.issubset(active2_ids)
    assert ids_v1.isdisjoint(new2_ids)

    versions = await store.catalog_versions("movie_frame")
    by_ver = {v["version"]: v["status"] for v in versions}
    assert by_ver[v1] == "archived"
    assert by_ver[v2] == "published"

    seen = await store.seen_work_ids("movie_frame", days=30)
    assert seen
    fps = await store.seen_entries("movie_frame", days=30)
    assert fps

    rolled = await store.activate_version(
        "movie_frame", v1, actor="test")
    assert rolled["entries"] == 30
    assert await _active_ids(store) == ids_v1

    with pytest.raises(CatalogValidationError):
        await store.publish_version(
            "movie_frame", "bad", [{"id": "bad"}], actor="test")
    assert await _active_ids(store) == ids_v1
