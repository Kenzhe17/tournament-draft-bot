"""PG tests — mutual exclusion Quiz Time × spontaneous events.

Реальный PostgreSQL (pgserver). Проверяет durable-семантику:
- активное событие блокирует create_session (V1/V2 путь);
- активная quiz-сессия блокирует event_store.create;
- терминальные состояния снимают блокировку (cancel/finish);
- события в разных каналах одного guild сосуществуют;
- concurrent create сериализуется advisory lock'ом.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

pgserver = pytest.importorskip("pgserver")
pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

from storage import db as dbmod
from storage.activity_exclusion import GuildBusyError
from storage.event_store import event_store
from storage.quiz_time_store import quiz_time_store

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
        {}, datetime.now(UTC) + timedelta(minutes=5))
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
        {}, datetime.now(UTC) + timedelta(minutes=5))
    assert row is None  # channel UNIQUE сохранён


# ------------------------------------------------- concurrent races

async def _side_effect_counts(pool, gid: int) -> dict[str, int]:
    """DB-следы сайд-эффектов проигравшей операции."""
    async with pool.acquire() as conn:
        out = {}
        for t in ("spontaneous_events", "event_channel_state",
                  "quiz_sessions", "quiz_restrictions",
                  "quiz_player_stats"):
            try:
                out[t] = int(await conn.fetchval(
                    f"SELECT count(*) FROM {t} WHERE guild_id=$1",
                    gid))
            except Exception:  # noqa: BLE001
                out[t] = -1
        return out


@pytest.mark.asyncio
async def test_concurrent_quiz_wins_event_loses(db):
    """Два независимых соединения: quiz-tx держит advisory lock с
    незакоммиченным insert; event_store.create на другом conn
    блокируется на lock, после commit quiz видит строку и
    откатывается — события в БД нет вообще."""
    await _clean(db)
    gid = GUILD + 101
    sid = _sid()
    ready = asyncio.Event()
    proceed = asyncio.Event()
    outcome: dict = {}

    async def quiz_tx():
        async with db.acquire() as conn:
            await quiz_time_store._ensure_ddl(conn)
            async with conn.transaction():
                await quiz_time_store.create_session_tx(
                    conn, session_id=sid, guild_id=gid,
                    channel_id=CH, owner_id=1, config={},
                    pack_ids=[], topic_filter=[], question_count=1,
                    prize_pool=0)
                ready.set()
                await proceed.wait()  # insert виден только нам

    qt = asyncio.create_task(quiz_tx())
    await ready.wait()

    async def event_tx():
        try:
            await event_store.create(
                "raceevt1", gid, CH + 5, "speed",
                {"kind": "coins", "amount": 10}, {},
                datetime.now(UTC) + timedelta(minutes=5))
            outcome["event"] = "created"
        except GuildBusyError as e:
            outcome["event"] = f"busy:{e.activity}"

    et = asyncio.create_task(event_tx())
    await asyncio.sleep(0.4)  # event ждёт advisory lock
    proceed.set()
    await qt
    await et

    assert outcome["event"] == "busy:quiz"
    counts = await _side_effect_counts(db, gid)
    assert counts["spontaneous_events"] == 0
    assert counts["event_channel_state"] == 0
    assert counts["quiz_sessions"] == 1
    assert counts["quiz_restrictions"] == 0
    assert counts["quiz_player_stats"] == 0


@pytest.mark.asyncio
async def test_concurrent_event_wins_quiz_loses(db):
    """Зеркало: event-tx (lock + check + insert, как в
    event_store.create) держит lock незакоммиченной; реальный
    quiz_time_store.create_session блокируется и после commit
    события отклоняется GuildBusyError — quiz-строки нет."""
    await _clean(db)
    gid = GUILD + 102
    ready = asyncio.Event()
    proceed = asyncio.Event()
    outcome: dict = {}

    async def event_tx():
        async with db.acquire() as conn:
            await event_store._ensure_ddl(conn)
            async with conn.transaction():
                from storage import activity_exclusion as _ax
                await _ax.lock_guild_tx(conn, gid)
                await _ax.check_or_raise(conn, gid, ignore="event")
                await conn.execute(
                    """
                    INSERT INTO spontaneous_events
                        (event_id, guild_id, channel_id, game_type,
                         prize, config, state, deadline_at)
                    VALUES ($1,$2,$3,'speed','{}'::jsonb,
                            '{}'::jsonb,'active', now() + interval '5 minutes')
                    """, "raceevt2", gid, CH + 6)
                ready.set()
                await proceed.wait()

    et = asyncio.create_task(event_tx())
    await ready.wait()

    async def quiz_tx():
        try:
            await quiz_time_store.create_session(
                session_id=_sid(), guild_id=gid, channel_id=CH,
                owner_id=1, config={}, pack_ids=[], topic_filter=[],
                question_count=1, prize_pool=0)
            outcome["quiz"] = "created"
        except GuildBusyError as e:
            outcome["quiz"] = f"busy:{e.activity}"

    qt = asyncio.create_task(quiz_tx())
    await asyncio.sleep(0.4)  # quiz ждёт advisory lock
    proceed.set()
    await et
    await qt

    assert outcome["quiz"] == "busy:event"
    counts = await _side_effect_counts(db, gid)
    assert counts["quiz_sessions"] == 0
    assert counts["quiz_restrictions"] == 0
    assert counts["quiz_player_stats"] == 0
    assert counts["spontaneous_events"] == 1


@pytest.mark.asyncio
async def test_restart_recovery_terminal_release(db):
    """«Рестарт»: состояние целиком в durable-строках — новый
    набор соединений видит ту же блокировку; терминальный
    переход (как делает watchdog/emergency_unlock) снимает её."""
    await _clean(db)
    gid = GUILD + 103
    sid = await _mk_quiz(gid=gid)
    # «Процесс перезапущен» — блокировка читается из БД, не из памяти.
    with pytest.raises(GuildBusyError):
        await _mk_event(gid=gid)
    await quiz_time_store.update_session(sid, state="failed")
    await _mk_event(gid=gid)  # после терминального state — ок


@pytest.mark.asyncio
async def test_category_quiz_still_excluded(db):
    """Category-фильтр живёт в plan-building (host), exclusion —
    в create_session_tx: тематический квиз блокируется событием
    так же, как обычный (V2 selection tx — тот же create_session_tx)."""
    await _clean(db)
    gid = GUILD + 104
    await _mk_event(gid=gid)
    with pytest.raises(GuildBusyError) as ei:
        # V2-style: create_session_tx внутри явной tx (как
        # selection-путь host.start)
        async with db.acquire() as conn, conn.transaction():
            await quiz_time_store.create_session_tx(
                conn, session_id=_sid(), guild_id=gid,
                channel_id=CH, owner_id=1,
                config={"categories": ["anime", "memes"]},
                pack_ids=[], topic_filter=[], question_count=5,
                prize_pool=0)
    assert ei.value.activity == "event"
    counts = await _side_effect_counts(db, gid)
    assert counts["quiz_sessions"] == 0
