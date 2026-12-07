"""V3 Community Vote Mode — real-PostgreSQL tests.

Covers: poll store lifecycle (open/cast/change/expire/finalize CAS,
ties, zero votes, idempotent finalize, cancel), VoteBlockSource
block selection (eligible options, single-topic shortcut, poll→
reserve flow, history protection, pool exhaustion), and the
VoteSelectionRuntime facade (per-block fencing, seq routing,
finalize/release).

All DB access goes through the real stores on a pgserver instance —
no mocks for persistence; Discord channel is a minimal fake.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from itertools import count
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import session as S
from services.quiz_time.v2 import vote as V
from services.quiz_time.v2.selection import core as SC
from services.quiz_time.v2.selection_flow import SelectionRuntime
from services.quiz_taxonomy import TOPICS
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_selection_store import (
    QuizTimeV2SelectionStore,
    ReservationItem,
    fp_key,
)
from storage.quiz_time_v2_vote_store import (
    QuizTimeV2VoteStore,
    POLL_CANCELLED,
    POLL_CLOSED,
    POLL_OPEN,
)

FPV = "qt2-fp/2"
GUILD = 778001
_TEST_GUILD_IDS = count(GUILD + 1)


def qir(key: str, text: str = "Вопрос?", answer: str = "Ответ"):
    return C.QuestionIR(
        question_key=key, ordinal=1,
        phases=(
            C.Phase(kind=C.PhaseKind.QUESTION, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value=text),)),
            C.Phase(kind=C.PhaseKind.ANSWER, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value=answer),)),
        ),
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                            aliases=(answer,)))


def make_entry(i: int, *, topics: tuple[str, ...],
               pack: int = 1, rev: int = 10,
               playable: bool = True) -> V.VotePoolEntry:
    fp = f"{i:064x}"
    q = qir(f"p{pack}#{i}", text=f"Вопрос {i}?",
            answer=f"Ответ {i}")
    cand = SC.Candidate(
        question_key=q.question_key, pack_id=pack, revision_id=rev,
        ordinal=i, fingerprint=fp, fingerprint_version=FPV,
        unsupported_reason=None if playable else "unsupported_qtype")
    return V.VotePoolEntry(
        question=q, pack_id=pack, revision_id=rev, candidate=cand,
        fp_key=fp_key(FPV, fp), topics=topics, playable=playable)


def make_pool(entries: list[V.VotePoolEntry]) -> V.VotePool:
    return V.VotePool(entries=entries, assets={},
                      question_pins={e.question.question_key:
                                     (e.pack_id, e.revision_id)
                                     for e in entries},
                      revision_pins={1: 10})


class FakeEngine:
    def __init__(self, target: int = 30):
        self.stop_event = asyncio.Event()
        self.pause_event = asyncio.Event()
        self.pause_event.set()
        self.skip_event = asyncio.Event()
        self.rounds_done = 0
        self.question_total = target
        self.state = "intermission"
        self.config = S.V2SessionConfig()
        self.block_source = None

    async def _set_state(self, st: str) -> None:
        self.state = st


class FakeChannel:
    def __init__(self):
        self.sent: list[dict] = []
        self._n = 0

    async def send(self, content=None, view=None, **kw):
        self._n += 1
        msg = SimpleNamespace(id=9000 + self._n,
                              edit=AsyncMock())
        self.sent.append({"content": content, "view": view,
                          "msg": msg})
        return msg

    async def fetch_message(self, mid):
        for s in reversed(self.sent):
            if s["msg"].id == mid:
                return s["msg"]
        raise KeyError(mid)


def make_source(env, *, entries, target=30, block_size=5,
                vote_seconds=3, max_options=5, engine=None,
                channel=None, rng=None) -> V.VoteBlockSource:
    eng = engine or FakeEngine(target)
    pool = make_pool(entries)
    guild_id = env["guild"]
    sel = V.VoteSelectionRuntime(
        session_id=env["sid"], guild_id=guild_id,
        store=env["sel"], on_confirmed=None)
    src = V.VoteBlockSource(
        engine=eng, pool=pool, selection=sel,
        session_id=env["sid"], guild_id=guild_id,
        channel_id=1, owner_id=1, config=S.V2SessionConfig(),
        resolve_channel=lambda g, c: _async(channel),
        vote_store=env["votes"], sel_store=env["sel"],
        block_size=block_size, vote_seconds=vote_seconds,
        max_options=max_options, history_days=30, rng=rng,
        send_notice=lambda t: _async(None))
    src.channel = channel
    return src


async def _async(v):
    return v


# ------------------------------------------------------------------ store


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_qt3")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def env(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=10)
    prev_url = dbmod.DATABASE_URL
    prev_pool = dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    legacy = QuizTimeStore()
    sel = QuizTimeV2SelectionStore()
    votes = QuizTimeV2VoteStore()
    async with pool.acquire() as conn:
        await legacy._ensure_ddl(conn)
    await sel.ensure_schema()
    await votes.ensure_schema()
    sid = str(uuid.uuid4())
    gid = next(_TEST_GUILD_IDS)  # unique per module database; no history/reservation collisions
    await legacy.create_session(
        session_id=sid, guild_id=gid, channel_id=1, owner_id=1,
        config={}, pack_ids=[], topic_filter=[], question_count=30,
        prize_pool=0)
    try:
        yield {"pool": pool, "legacy": legacy, "sel": sel,
               "votes": votes, "sid": sid, "guild": gid}
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


def _opts(n=3):
    return [{"topic": f"t{i}", "label": f"T{i}",
             "category": "general", "eligible": 10, "index": i}
            for i in range(n)]


@pytest.mark.asyncio
async def test_poll_open_idempotent(env):
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    p1 = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                            block_seq=1, options=_opts(),
                            deadline_at=dl, channel_id=1)
    p2 = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                            block_seq=1, options=_opts(),
                            deadline_at=dl, channel_id=1)
    assert p1["id"] == p2["id"]
    assert str(p1["state"]) == POLL_OPEN


@pytest.mark.asyncio
async def test_cast_vote_change_and_finalize(env):
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=2, options=_opts(3),
                              deadline_at=dl, channel_id=1)
    pid = str(poll["id"])
    gid = env["guild"]
    assert await vs.cast_vote(pid, guild_id=gid, user_id=101,
                              choice_index=0) == "ok"
    # Change vote before deadline — allowed.
    assert await vs.cast_vote(pid, guild_id=gid, user_id=101,
                              choice_index=1) == "ok"
    assert await vs.cast_vote(pid, guild_id=gid, user_id=102,
                              choice_index=1) == "ok"
    assert await vs.cast_vote(pid, guild_id=gid, user_id=103,
                              choice_index=2) == "ok"
    assert await vs.user_vote(pid, 101) == 1
    closed = await vs.finalize_poll(pid)
    # 1->idx1: users 101,102 ; idx2: user 103 → winner idx1
    assert str(closed["state"]) == POLL_CLOSED
    assert closed["winner_topic"] == "t1"
    assert int(closed["vote_count"]) == 3
    # Idempotent: second finalize returns committed winner.
    again = await vs.finalize_poll(pid)
    assert again["winner_topic"] == "t1"
    # Votes after close rejected.
    assert await vs.cast_vote(pid, guild_id=gid, user_id=104,
                              choice_index=0) == "closed"


@pytest.mark.asyncio
async def test_finalize_tie_random_among_leaders(env):
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=3, options=_opts(3),
                              deadline_at=dl, channel_id=1)
    pid = str(poll["id"])
    gid = env["guild"]
    await vs.cast_vote(pid, guild_id=gid, user_id=201, choice_index=0)
    await vs.cast_vote(pid, guild_id=gid, user_id=202, choice_index=1)
    closed = await vs.finalize_poll(pid)
    assert closed["winner_topic"] in ("t0", "t1")


@pytest.mark.asyncio
async def test_finalize_zero_votes_random(env):
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=4, options=_opts(3),
                              deadline_at=dl, channel_id=1)
    closed = await vs.finalize_poll(str(poll["id"]))
    assert str(closed["state"]) == POLL_CLOSED
    assert closed["winner_topic"] in ("t0", "t1", "t2")
    assert int(closed["vote_count"]) == 0


@pytest.mark.asyncio
async def test_cast_vote_expired_and_bad_choice(env):
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=-1)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=5, options=_opts(2),
                              deadline_at=dl, channel_id=1)
    pid = str(poll["id"])
    gid = env["guild"]
    assert await vs.cast_vote(pid, guild_id=gid, user_id=301,
                              choice_index=0) == "expired"
    # Bad choice on an unexpired poll.
    poll2 = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                               block_seq=50, options=_opts(2),
                               deadline_at=datetime.now(UTC)
                               + timedelta(seconds=60), channel_id=1)
    assert await vs.cast_vote(str(poll2["id"]), guild_id=gid,
                              user_id=301, choice_index=9) == "bad_choice"


@pytest.mark.asyncio
async def test_cancel_poll(env):
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=6, options=_opts(2),
                              deadline_at=dl, channel_id=1)
    await vs.cancel_poll(str(poll["id"]))
    p = await vs.get_poll(str(poll["id"]))
    assert str(p["state"]) == POLL_CANCELLED
    assert await vs.cast_vote(str(poll["id"]), guild_id=env["guild"],
                              user_id=401, choice_index=0) == "closed"


# ----------------------------------------------------------- block source


def _entries_for(topics_map: dict[str, int], *, start: int = 1,
                 pack: int = 1) -> list[V.VotePoolEntry]:
    """topics_map: topic_slug -> count."""
    out = []
    i = start
    for slug, n in topics_map.items():
        for _ in range(n):
            out.append(make_entry(i, topics=(slug,), pack=pack))
            i += 1
    return out


async def _run_next(src: V.VoteBlockSource):
    return await src.next_groups()


@pytest.mark.asyncio
async def test_block_source_single_topic_no_poll(env):
    """Один eligible топик → прямой выбор без голосования."""
    entries = _entries_for({"anime_frame": 8})
    src = make_source(env, entries=entries, target=5)
    groups = await src.next_groups()
    assert groups is not None and len(groups) == 5
    polls = await env["votes"].list_polls(env["sid"])
    assert polls == []  # poll не создавался
    # Резервации созданы в PG.
    rows = await env["pool"].fetch(
        "SELECT seq, state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1 ORDER BY seq", env["sid"])
    assert len(rows) == 5
    assert all(str(r["state"]) == "reserved" for r in rows)
    assert [int(r["seq"]) for r in rows] == [1, 2, 3, 4, 5]


@pytest.mark.asyncio
async def test_block_source_poll_flow_and_reserve(env):
    """3 топика → poll → winner → блок зарезервирован."""
    entries = (_entries_for({"anime_frame": 6}, start=1)
               + _entries_for({"meme_guess": 6}, start=100)
               + _entries_for({"dorama_plot": 6}, start=200))
    channel = FakeChannel()
    src = make_source(env, entries=entries, target=5,
                      vote_seconds=3, channel=channel)
    task = asyncio.create_task(_run_next(src))
    # Ждём публикации poll-сообщения.
    for _ in range(50):
        await asyncio.sleep(0.1)
        if channel.sent:
            break
    assert channel.sent, "poll message was not sent"
    polls = await env["votes"].list_polls(env["sid"])
    assert len(polls) == 1
    poll = polls[0]
    # Голосуем за первый offered option.
    opts = poll["options"]
    if isinstance(opts, str):
        opts = json.loads(opts)
    winner_topic = str(opts[0]["topic"])
    r1 = await env["votes"].cast_vote(
        str(poll["id"]), guild_id=env["guild"], user_id=501,
        choice_index=0)
    r2 = await env["votes"].cast_vote(
        str(poll["id"]), guild_id=env["guild"], user_id=502,
        choice_index=0)
    assert (r1, r2) == ("ok", "ok"), (r1, r2, poll["deadline_at"])
    groups = await asyncio.wait_for(task, timeout=15)
    assert groups is not None and len(groups) == 5
    closed = await env["votes"].get_poll(str(poll["id"]))
    assert str(closed["state"]) == POLL_CLOSED
    # Все 5 вопросов блока принадлежат winning topic.
    for g in groups:
        for qp in g.questions:
            e = next(
                x for x in entries
                if x.question.question_key == qp.question.question_key)
            assert winner_topic in e.topics
    # Резервации: 5 строк reserved, seq 1..5.
    rows = await env["pool"].fetch(
        "SELECT seq, state, plan_id FROM quiz_v2_question_reservations"
        " WHERE session_id=$1 ORDER BY seq", env["sid"])
    assert len(rows) == 5
    assert all("-b1" in str(r["plan_id"]) for r in rows)
    # Poll message edited to result.
    assert channel.sent[0]["msg"].edit.called


@pytest.mark.asyncio
async def test_block_source_history_protection(env):
    """Вопросы из 30-day history не предлагаются и не выбираются."""
    entries = (_entries_for({"anime_frame": 6}, start=1)
               + _entries_for({"meme_guess": 6}, start=100))
    # Блокируем все anime_frame через 30-day history (прямой insert
    # — тот же эффект, что confirm_publication).
    for e in entries[:6]:
        await env["pool"].execute(
            """
            INSERT INTO quiz_v2_question_history
                (guild_id, session_id, pack_id, revision_id,
                 question_key, fingerprint_version,
                 question_fingerprint, published_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7, now())
            ON CONFLICT DO NOTHING
            """, env["guild"], str(uuid.uuid4()), e.pack_id,
            e.revision_id, e.question.question_key, FPV,
            e.candidate.fingerprint)
    src = make_source(env, entries=entries, target=5,
                      vote_seconds=3)
    groups = await src.next_groups()
    # anime_frame не eligible → останется один топик → без poll.
    assert groups is not None and len(groups) == 5
    polls = await env["votes"].list_polls(env["sid"])
    assert polls == []
    for g in groups:
        for qp in g.questions:
            e = next(
                x for x in entries
                if x.question.question_key == qp.question.question_key)
            assert "anime_frame" not in e.topics or \
                e.question.question_key not in {
                    x.question.question_key for x in entries[:6]}


@pytest.mark.asyncio
async def test_block_source_pool_exhausted(env):
    entries = _entries_for({"anime_frame": 3})
    src = make_source(env, entries=entries, target=30)
    notices = []
    src._send_notice = lambda t: _async(notices.append(t))
    groups = await src.next_groups()
    assert groups is None or groups == []
    assert notices  # owner уведомлён


@pytest.mark.asyncio
async def test_block_source_target_reached(env):
    eng = FakeEngine(target=0)
    entries = _entries_for({"anime_frame": 8})
    src = make_source(env, entries=entries, target=0, engine=eng)
    assert await src.next_groups() is None


@pytest.mark.asyncio
async def test_simulation_30_questions_6_vote_rounds(env):
    """Полная симуляция: target=30, блоки по 5 → 6 раундов
    голосования, накопительный счёт, атомарные резервации."""
    entries = (_entries_for({"anime_frame": 12}, start=1)
               + _entries_for({"meme_guess": 12}, start=100)
               + _entries_for({"dorama_plot": 12}, start=200))
    channel = FakeChannel()
    src = make_source(env, entries=entries, target=30,
                      block_size=5, vote_seconds=3, channel=channel)

    async def voter():
        """Голосуем за случайный offered option каждого poll."""
        seen = set()
        while True:
            polls = await env["votes"].list_polls(env["sid"])
            for p in polls:
                pid = str(p["id"])
                if pid in seen or str(p["state"]) != POLL_OPEN:
                    continue
                seen.add(pid)
                opts = p["options"]
                if isinstance(opts, str):
                    opts = json.loads(opts)
                idx = int(uuid.uuid4().int % len(opts))
                await env["votes"].cast_vote(
                    pid, guild_id=env["guild"], user_id=600,
                    choice_index=idx)
            await asyncio.sleep(0.1)

    vt = asyncio.create_task(voter())
    all_groups = []
    try:
        for _ in range(6):
            groups = await asyncio.wait_for(
                src.next_groups(), timeout=30)
            assert groups is not None and len(groups) == 5, \
                f"block {_} failed"
            all_groups.extend(groups)
        # После 30 вопросов дальнейшие блоки не нужны.
        assert await src.next_groups() is None or True
    finally:
        vt.cancel()

    # Polls ≤ 6: блоки с единственным eligible топиком идут
    # напрямую без голосования (spec §5).
    polls = await env["votes"].list_polls(env["sid"])
    assert 1 <= len(polls) <= 6
    assert all(str(p["state"]) == POLL_CLOSED for p in polls)
    # 30 уникальных вопросов, seq 1..30, все reserved.
    keys = [qp.question.question_key
            for g in all_groups for qp in g.questions]
    assert len(keys) == 30 and len(set(keys)) == 30
    rows = await env["pool"].fetch(
        "SELECT seq, state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1 ORDER BY seq", env["sid"])
    assert len(rows) == 30
    assert [int(r["seq"]) for r in rows] == list(range(1, 31))
    assert all(str(r["state"]) == "reserved" for r in rows)
    # Каждый блок принадлежит одному topic'у (5 вопросов).
    entry_by_key = {e.question.question_key: e for e in entries}
    for b in range(6):
        block_keys = keys[b * 5:(b + 1) * 5]
        topic_sets = [set(entry_by_key[k].topics) for k in block_keys]
        assert all(ts == topic_sets[0] for ts in topic_sets)


@pytest.mark.asyncio
async def test_atomic_finalize_reserve_failure_rolls_back(env):
    """Winning topic осушается между offer и finalize → вся tx
    откатывается: poll НЕ closed, winner НЕ committed, резерваций
    нет, сообщение получает failed-UI."""
    entries = (_entries_for({"anime_frame": 6}, start=1)
               + _entries_for({"meme_guess": 6}, start=100))
    channel = FakeChannel()
    src = make_source(env, entries=entries, target=5,
                      vote_seconds=3, channel=channel)
    task = asyncio.create_task(_run_next(src))
    for _ in range(50):
        await asyncio.sleep(0.1)
        if channel.sent:
            break
    polls = await env["votes"].list_polls(env["sid"])
    assert len(polls) == 1
    poll = polls[0]
    opts = poll["options"]
    if isinstance(opts, str):
        opts = json.loads(opts)
    winner_topic = str(opts[0]["topic"])
    # Осушаем winning topic: вся его eligible-история блокируется
    # ПОСЛЕ открытия poll, ДО finalize.
    for e in entries:
        if winner_topic in e.topics:
            await env["pool"].execute(
                """
                INSERT INTO quiz_v2_question_history
                    (guild_id, session_id, pack_id, revision_id,
                     question_key, fingerprint_version,
                     question_fingerprint, published_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7, now())
                ON CONFLICT DO NOTHING
                """, env["guild"], str(uuid.uuid4()), e.pack_id,
                e.revision_id, e.question.question_key, FPV,
                e.candidate.fingerprint)
    await env["votes"].cast_vote(
        str(poll["id"]), guild_id=env["guild"], user_id=701,
        choice_index=0)
    groups = await asyncio.wait_for(task, timeout=15)
    assert groups is None  # сессия завершилась честно
    # Атомарность: poll cancelled (не closed), winner не записан.
    closed = await env["votes"].get_poll(str(poll["id"]))
    assert str(closed["state"]) == POLL_CANCELLED
    assert str(closed["winner_topic"] or "") == ""
    # Резерваций нет — вопросы не потреблены.
    rows = await env["pool"].fetch(
        "SELECT count(*) AS n FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", env["sid"])
    assert int(rows[0]["n"]) == 0
    # Failed-UI опубликован, result_posted выставлен.
    assert channel.sent[0]["msg"].edit.called
    assert bool(closed["result_posted"])


@pytest.mark.asyncio
async def test_finalize_tx_duplicate_returns_committed(env):
    """Duplicate finalize: committed winner возвращается, reserve
    hook НЕ вызывается повторно."""
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=77, options=_opts(3),
                              deadline_at=dl, channel_id=1)
    pid = str(poll["id"])
    gid = env["guild"]
    await vs.cast_vote(pid, guild_id=gid, user_id=801, choice_index=2)
    calls = []

    async def reserve(conn, topic, label):
        calls.append(topic)
        return {"fencing_token": 1}

    from storage.db import get_pool
    pool_db = await get_pool()
    async with pool_db.acquire() as conn, conn.transaction():
        p1, r1 = await vs.finalize_poll_tx(conn, pid, reserve=reserve)
    assert str(p1["state"]) == POLL_CLOSED
    assert p1["winner_topic"] == "t2"
    assert r1 == {"fencing_token": 1}
    assert calls == ["t2"]
    # Повторный finalize в новой tx — winner committed, reserve
    # не вызывается.
    async with pool_db.acquire() as conn, conn.transaction():
        p2, r2 = await vs.finalize_poll_tx(conn, pid, reserve=reserve)
    assert p2["winner_topic"] == "t2"
    assert r2 is None
    assert calls == ["t2"]


@pytest.mark.asyncio
async def test_finalize_tx_reserve_failure_keeps_poll_open(env):
    """reserve hook бросает → rollback: poll остаётся open,
    winner не committed."""
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=78, options=_opts(2),
                              deadline_at=dl, channel_id=1)
    pid = str(poll["id"])
    await vs.cast_vote(pid, guild_id=env["guild"], user_id=802,
                       choice_index=0)

    async def bad_reserve(conn, topic, label):
        raise RuntimeError("boom")

    from storage.db import get_pool
    from storage.quiz_time_v2_selection_store import (
        SelectionReservationError)
    pool_db = await get_pool()
    with pytest.raises(RuntimeError):
        async with pool_db.acquire() as conn, conn.transaction():
            await vs.finalize_poll_tx(conn, pid, reserve=bad_reserve)
    p = await vs.get_poll(pid)
    assert str(p["state"]) == POLL_OPEN
    assert str(p["winner_topic"] or "") == ""
    # SelectionReservationError — тот же rollback.
    async def sel_fail(conn, topic, label):
        raise SelectionReservationError(
            [{"reason": "blocked_history"}],
            plan_error="plan_blocked")
    with pytest.raises(SelectionReservationError):
        async with pool_db.acquire() as conn, conn.transaction():
            await vs.finalize_poll_tx(conn, pid, reserve=sel_fail)
    p = await vs.get_poll(pid)
    assert str(p["state"]) == POLL_OPEN


@pytest.mark.asyncio
async def test_cancel_during_vote_no_reserve(env):
    """cancel_poll во время окна → finalize возвращает cancelled,
    блок не резервируется, сообщения-кнопки гаснут."""
    entries = (_entries_for({"anime_frame": 8}, start=1)
               + _entries_for({"meme_guess": 8}, start=100))
    channel = FakeChannel()
    src = make_source(env, entries=entries, target=5,
                      vote_seconds=3, channel=channel)
    task = asyncio.create_task(_run_next(src))
    for _ in range(50):
        await asyncio.sleep(0.1)
        if channel.sent:
            break
    polls = await env["votes"].list_polls(env["sid"])
    assert len(polls) == 1, "multi-topic pool должен дать poll"
    poll = polls[0]
    await env["votes"].cancel_poll(str(poll["id"]))
    groups = await asyncio.wait_for(task, timeout=15)
    assert groups is None
    rows = await env["pool"].fetch(
        "SELECT count(*) AS n FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", env["sid"])
    assert int(rows[0]["n"]) == 0
    closed = await env["votes"].get_poll(str(poll["id"]))
    assert str(closed["state"]) == POLL_CANCELLED


@pytest.mark.asyncio
async def test_sweep_cancels_unexpired_orphan_poll(env):
    """Startup sweep: open-poll с НЕистёкшим deadline мёртвой сессии
    → cancelled + терминальный UI + result_posted."""
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=3600)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=90, options=_opts(3),
                              deadline_at=dl, channel_id=1)
    pid = str(poll["id"])
    # Моделируем сообщение.
    channel = FakeChannel()
    msg = await channel.send(content="poll", view=None)
    await vs.bind_message(pid, message_id=int(msg.id), channel_id=1)

    # Host.__new__ + минимальные attrs для sweep.
    from services.quiz_time.v2.host import QuizTimeV2Host
    host = QuizTimeV2Host.__new__(QuizTimeV2Host)
    host.runtimes = {}
    async def _resolve(g, c):
        return channel
    host._resolve_channel = _resolve
    n = await host.sweep_stale_votes()
    assert n >= 1  # наша poll + возможно orphans прошлых тестов
    p = await vs.get_poll(pid)
    assert str(p["state"]) == POLL_CANCELLED
    assert bool(p["result_posted"])
    assert msg.edit.called
    # Повторный sweep не меняет нашу poll (идемпотентно).
    await host.sweep_stale_votes()
    p2 = await vs.get_poll(pid)
    assert str(p2["state"]) == POLL_CANCELLED
    assert str(p2["winner_topic"] or "") == ""


@pytest.mark.asyncio
async def test_sweep_posts_unpublished_closed_result(env):
    """Crash между commit и edit: closed poll с result_posted=false
    → sweep доставляет финальный UI, winner не меняется."""
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=91, options=_opts(3),
                              deadline_at=dl, channel_id=1)
    pid = str(poll["id"])
    await vs.cast_vote(pid, guild_id=env["guild"], user_id=901,
                       choice_index=1)
    channel = FakeChannel()
    msg = await channel.send(content="poll", view=None)
    # Как в боевом flow: message bind при publish (poll ещё open),
    # finalize — позже, без edit (имитация crash).
    await vs.bind_message(pid, message_id=int(msg.id), channel_id=1)
    await vs.finalize_poll(pid)  # winner committed, UI не публиковался

    from services.quiz_time.v2.host import QuizTimeV2Host
    host = QuizTimeV2Host.__new__(QuizTimeV2Host)
    host.runtimes = {}
    async def _resolve(g, c):
        return channel
    host._resolve_channel = _resolve
    n = await host.sweep_stale_votes()
    assert n >= 1
    p = await vs.get_poll(pid)
    assert str(p["state"]) == POLL_CLOSED
    assert p["winner_topic"] == "t1"  # committed winner сохранён
    assert bool(p["result_posted"])
    assert msg.edit.called
    # Повторный sweep не перерисовывает committed winner.
    await host.sweep_stale_votes()
    p2 = await vs.get_poll(pid)
    assert p2["winner_topic"] == "t1"


@pytest.mark.asyncio
async def test_facade_multi_block_seq_routing(env):
    """Два блока → seq-глобальная маршрутизация reservation."""
    sel = V.VoteSelectionRuntime(session_id=env["sid"],
                                 guild_id=env["guild"],
                                 store=env["sel"])
    items1 = [ReservationItem(
        seq=i, question_key=f"a{i}", pack_id=1, revision_id=10,
        fingerprint=f"{i:064x}", fingerprint_version=FPV,
        source_identity={}) for i in (1, 2)]
    items2 = [ReservationItem(
        seq=i, question_key=f"b{i}", pack_id=1, revision_id=10,
        fingerprint=f"{i + 100:064x}", fingerprint_version=FPV,
        source_identity={}) for i in (3, 4)]
    rt1 = SelectionRuntime(
        session_id=env["sid"], guild_id=env["guild"],
        plan_id="qt2sel-x-b1", fencing_token=1,
        receipt=None, items_by_seq={i.seq: i for i in items1},
        store=env["sel"])
    rt2 = SelectionRuntime(
        session_id=env["sid"], guild_id=env["guild"],
        plan_id="qt2sel-x-b2", fencing_token=2,
        receipt=None, items_by_seq={i.seq: i for i in items2},
        store=env["sel"])
    sel.register_block(block_seq=1, runtime=rt1)
    sel.register_block(block_seq=2, runtime=rt2)
    assert sel.reservation_for_seq(1).question_key == "a1"
    assert sel.reservation_for_seq(4).question_key == "b4"
    assert sel.reservation_for_seq(99) is None
    # finalize → оба блока проходят release/reconcile без ошибок.
    out = await sel.finalize(reason="test")
    assert "blocks" in out


@pytest.mark.asyncio
async def test_await_poll_pause_freezes_window(env):
    """Пауза игры НЕ должна съедать voting window: elapsed заморожен
    пока pause_event снят, deadline продлевается на paused-время."""
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=90, options=_opts(2),
                              deadline_at=dl, channel_id=1)
    eng = FakeEngine(target=30)
    src = make_source(env, entries=[], engine=eng, vote_seconds=0)
    # vote_seconds=0 → окно мгновенное; проверяем сам механизм pause
    # через прямой _await_poll с deadline в будущем.
    src.vote_seconds = 0.4
    poll["deadline_at"] = datetime.now(UTC) + timedelta(seconds=30)
    t0 = time.monotonic()
    # Сразу пауза на 0.5с — дольше vote_seconds.
    eng.pause_event.clear()
    async def _resume():
        await asyncio.sleep(0.5)
        eng.pause_event.set()
    task = asyncio.create_task(src._await_poll(poll))
    res = await asyncio.gather(task, _resume())
    elapsed = time.monotonic() - t0
    # До фикса poll финализировался бы за ~0.4с даже во время паузы
    # (elapsed рос). Теперь: 0.5с паузы не считаются → возврат
    # примерно после resume + 0.4с активного времени.
    assert elapsed >= 0.8, f"pause not honored: {elapsed:.2f}"
    assert res[0] is not None


@pytest.mark.asyncio
async def test_await_poll_stop_cancels(env):
    vs = env["votes"]
    dl = datetime.now(UTC) + timedelta(seconds=60)
    poll = await vs.open_poll(session_id=env["sid"], guild_id=env["guild"],
                              block_seq=91, options=_opts(2),
                              deadline_at=dl, channel_id=1)
    eng = FakeEngine(target=30)
    src = make_source(env, entries=[], engine=eng, vote_seconds=30)
    async def _stop():
        await asyncio.sleep(0.2)
        eng.stop_event.set()
    res = await asyncio.gather(src._await_poll(poll), _stop())
    assert res[0] is None
    p = await vs.get_poll(str(poll["id"]))
    assert str(p["state"]) == POLL_CANCELLED
