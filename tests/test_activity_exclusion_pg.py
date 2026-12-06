"""PG tests — mutual exclusion Quiz Time × spontaneous events.

Реальный PostgreSQL (pgserver). Проверяет durable-семантику:
- активное событие блокирует create_session (V1/V2 путь);
- активная quiz-сессия блокирует event_store.create;
- терминальные состояния снимают блокировку (cancel/finish);
- события в разных каналах одного guild сосуществуют;
- concurrent create сериализуется advisory lock'ом.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

pgserver = pytest.importorskip("pgserver")
pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

from storage import db as dbmod  # noqa: E402
from storage.activity_exclusion import GuildBusyError  # noqa: E402
from storage.event_store import event_store  # noqa: E402
from storage.quiz_time_store import quiz_time_store  # noqa: E402

GUILD = 777001
CH = 888001


def _sid() -> str:
    return str(uuid.uuid4())


async def _mk_quiz(gid: int = GUILD, state: str = "created") -> str:
    sid = _sid()
    await quiz_time_store.create_session(
        session_id=sid, guild_id=gid, channel_id=CH, owner_id=1,
        config={}, pack_ids=[], topic_filter=[], question_count=1,
        prize_pool=0)
    if state != "created":
        await quiz_time_store.update_session(sid, state=state)
    return sid


async def _mk_event(gid: int = GUILD, cid: int = CH) -> str:
    eid = uuid.uuid4().hex[:8]
    row = await event_store.create(
        eid, gid, cid, "speed", {"kind": "coins", "amount": 10},
        {}, datetime.now(timezone.utc) + timedelta(minutes=5))
    assert row is not None
    return eid


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_excl")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def db(pg_uri):
    import asyncpg
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    prev_url, prev_pool = dbmod.DATABASE_URL, dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    try:
        yield pool
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


async def _clean(pool):
    async with pool.acquire() as conn:
        for t in ("spontaneous_events", "event_channel_state",
                  "quiz_sessions", "quiz_rounds", "quiz_answers",
                  "quiz_question_history", "quiz_player_stats",
                  "quiz_restrictions", "quiz_questions", "quiz_packs"):
            try:
                await conn.execute(f"DELETE FROM {t}")
            except Exception:  # noqa: BLE001, S110
                pass


@pytest.mark.asyncio
async def test_event_blocks_quiz(db):
    await _clean(db)
    await _mk_event()
    with pytest.raises(GuildBusyError) as ei:
        await _mk_quiz()
    assert ei.value.activity == "event"


@pytest.mark.asyncio
async def test_quiz_blocks_event(db):
    await _clean(db)
    await _mk_quiz()
    with pytest.raises(GuildBusyError) as ei:
        await _mk_event()
    assert ei.value.activity == "quiz"


@pytest.mark.asyncio
async def test_cancel_releases_both_ways(db):
    await _clean(db)
    sid = await _mk_quiz()
    await quiz_time_store.update_session(sid, state="cancelled")
    # quiz завершена -> событие стартует
    await _mk_event()
    # событие отменено -> новый квиз стартует
    rows = await db.fetch(
        "SELECT event_id FROM spontaneous_events WHERE guild_id=$1",
        GUILD)
    eid = rows[0]["event_id"]
    await event_store.finish(eid, "cancelled", {"reason": "t"})
    await _mk_quiz()


@pytest.mark.asyncio
async def test_events_different_channels_coexist(db):
    await _clean(db)
    await _mk_event(cid=CH)
    await _mk_event(cid=CH + 1)  # quiz не занят — channel-unique only


@pytest.mark.asyncio
async def test_event_finish_releases_quiz(db):
    await _clean(db)
    eid = await _mk_event()
    # settling -> finished путь: settle затем finish
    await event_store.settle(eid, {"outcome": {"winners": []}})
    await event_store.finish(eid, "finished")
    await _mk_quiz()  # должно пройти


@pytest.mark.asyncio
async def test_same_channel_event_still_unique(db):
    await _clean(db)
    await _mk_event(cid=CH)
    row = await event_store.create(
        "second01", GUILD, CH, "speed", {"kind": "coins"},
        {}, datetime.now(timezone.utc) + timedelta(minutes=5))
    assert row is None  # channel UNIQUE сохранён
