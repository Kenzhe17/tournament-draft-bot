"""PG lifecycle-тесты Quiz Time 2.0 session engine (Agent 04).

Real PostgreSQL (pgserver) + реальные ``QuizTimeStore`` /
``QuizTimeV2Store`` — не FakeStore: проверяются настоящие guard'ы
(record_answer deadline/duplicate/advisory lock, round states,
playback/journal rows, session finalize). Renderer/gate/
channel_control — минимальные fakes (Agent 03/05 seams).
"""
from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from services.quiz_time.v2 import contracts as c
from services.quiz_time.v2 import session as sm
from storage.quiz_time_store import DDL as LEGACY_DDL
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import V2_DDL, QuizTimeV2Store

# ----------------------------------------------------------------- fakes


class FakeClock:
    def __init__(self) -> None:
        self.mono = 1000.0
        self.wall = 1_700_000_000.0

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds


class FakeRenderer:
    """Agent-03 seam: PublishReceipt на phase/hint с channel_id и
    generation из публичного RenderContext."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.requests: list[sm.RenderRequest] = []
        self._seq = 0

    async def render(self, request: sm.RenderRequest):
        self.requests.append(request)
        if request.kind in {"phase", "hint"}:
            self._seq += 1
            plan = request.plan
            ctx = request.context
            extra = (ctx.extra if ctx is not None else {}) or {}
            return c.PublishReceipt(
                question_key=plan.question_key,
                phase=plan.phase,
                step_index=plan.step_index,
                channel_id=int(extra.get("channel_id") or 0),
                messages=(c.PublishMessage(
                    message_id=9000 + self._seq, content_kind="text"),),
                published_at_ms=int(self.clock.wall * 1000),
                idempotency_key=plan.idempotency_key,
                generation=(ctx.generation if ctx is not None else 0))
        return {"ok": True}


class FakeGate:
    def __init__(self) -> None:
        self.closed: list[str] = []
        self.restricted: list[int] = []

    async def preflight(self, *, guild_id, channel_id, questions):
        return None

    async def open_round(self, ctx):
        return sm.GateHandle(key=f"g-{ctx.round_id}",
                             round_id=ctx.round_id,
                             automod_state_id=1,
                             meta={"rule_id": 555,
                                   "generation": ctx.generation,
                                   "session_id": ctx.session_id})

    async def confirm_blocked(self, handle, *, user_id, content,
                              matched):
        return True

    async def restrict_user(self, handle, *, user_id, release_at):
        self.restricted.append(user_id)
        return True

    async def close_round(self, handle):
        self.closed.append(handle.key)
        return sm.GateCloseReport(ok=True)


class FakeChannelControl:
    """slowmode seam: original=0 (уже нулевой), restore всегда ок."""

    async def slowmode_zero(self):
        return 0

    async def restore_slowmode(self, original):
        return True


# ----------------------------------------------------------------- helpers


def _pack(sha: str = "pgsha", name: str = "PG Pack"):
    q = SimpleNamespace(
        ordinal=1, round_name="R", theme_name="T", question_type="text",
        text="2+2?", right_answers=["4"], wrong_answers=["5"],
        cost=None, comments="", showman_comments="", sources=[],
        media=[], fingerprint="fp1", image_phash=None,
        status="active", exclude_reason=None)
    return SimpleNamespace(
        name=name, version=5, package_id="pgpkg", language="ru",
        difficulty=None, publisher="", restriction="", date="",
        authors=[], sources=[], comments="", tags=[],
        questions=[q], media_files={}, zip_sha256=sha, zip_size=1,
        warnings=[])


def _ir(digest: str = "d" * 64) -> dict:
    return {
        "package_key": "pgpkg",
        "name": "PG Pack",
        "siq_version": 5,
        "rounds": [{
            "round_key": "pgpkg/r1", "name": "R",
            "themes": [{
                "theme_key": "pgpkg/r1/t1", "name": "T",
                "questions": [{
                    "question_key": "pgpkg#1", "ordinal": 1,
                    "phases": [{"kind": "question", "items": [
                        {"kind": "text", "value": "2+2?"}]}],
                    "answer": {"kind": "aliases", "aliases": ["4"]},
                }],
            }],
        }],
        "source_digest": digest,
    }


def make_question(key: str = "pgpkg#1", *, aliases=("4",),
                  text: str = "2+2?") -> c.QuestionIR:
    return c.QuestionIR(
        question_key=key, ordinal=1,
        phases=(c.Phase(kind=c.PhaseKind.QUESTION, items=(
            c.ContentItem(kind=c.ItemKind.TEXT, value=text),)),),
        answer=c.AnswerSpec(kind=c.AnswerKind.ALIASES,
                            aliases=tuple(aliases)),
        status="active", source_format="siq5")


def make_config() -> sm.V2SessionConfig:
    return sm.V2SessionConfig(question_ms=2000, pause_seconds=0,
                              announcement_seconds=0,
                              media_buffer_ms=500, max_window_ms=60_000,
                              leaderboard_every=0)


async def wait_for(pred, timeout: float = 10.0, interval: float = 0.05):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if pred():
            return True
        await asyncio.sleep(interval)
    return False


# ------------------------------------------------------------------ pg


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_qt2_session")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def stores(pg_uri, monkeypatch_module):
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    prev_url = dbmod.DATABASE_URL
    prev_pool = dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    legacy = QuizTimeStore()
    v2 = QuizTimeV2Store()
    async with pool.acquire() as conn:
        await conn.execute(LEGACY_DDL)
        await conn.execute(V2_DDL)
        for t in (
            "quiz_v2_playback", "quiz_v2_assets", "quiz_v2_revisions",
            "quiz_answers", "quiz_rounds", "quiz_sessions",
            "quiz_restrictions", "quiz_automod_state",
            "quiz_question_history", "quiz_player_stats",
            "quiz_reward_ledger", "quiz_questions", "quiz_packs"):
            with contextlib.suppress(Exception):
                await conn.execute(f"DELETE FROM {t}")
    try:
        yield legacy, v2
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


@pytest.fixture(scope="module")
def monkeypatch_module():
    # PAUSE_MIN_S=0/PAUSE_MAX_S=100 — intermission мгновенна в тестах.
    old_min, old_max = sm.PAUSE_MIN_S, sm.PAUSE_MAX_S
    sm.PAUSE_MIN_S = 0
    sm.PAUSE_MAX_S = 100
    yield
    sm.PAUSE_MIN_S, sm.PAUSE_MAX_S = old_min, old_max


async def _make_revision(legacy, v2, guild_id: int = 21):
    """import_pack + approve + create_revision -> (pack_id, rev_id)."""
    pack_id = await legacy.import_pack(
        _pack(), guild_id=guild_id, zip_path="pg.zip", media_dir="m")
    await legacy.set_pack_status(pack_id, "approved")
    rev = await v2.create_revision(
        pack_id=pack_id, ir=_ir(), source_digest="d" * 64)
    return pack_id, int(rev["revision"]["id"])


async def _new_session(legacy, *, pack_ids, guild_id=21,
                       channel_id=210, prize_pool=0):
    sid = str(uuid4())
    await legacy.create_session(
        session_id=sid, guild_id=guild_id, channel_id=channel_id,
        owner_id=1, config={}, pack_ids=list(pack_ids), topic_filter=[],
        question_count=1, prize_pool=prize_pool)
    return sid


# ---------------------------------------------------------------- tests


@pytest.mark.asyncio
async def test_engine_full_lifecycle_real_pg(stores):
    """Полный lifecycle на реальном PG: prepare→publish→answer→
    close→reveal→cleanup→finalize. Настоящие guards: deadline
    fencing, duplicate, session/round states, playback+journal."""
    legacy, v2 = stores
    pack_id, rev_id = await _make_revision(legacy, v2)
    sid = await _new_session(legacy, pack_ids=[pack_id])
    clock = FakeClock()
    renderer = FakeRenderer(clock)
    gate = FakeGate()

    eng = sm.V2SessionEngine(
        session_id=sid, guild_id=21, channel_id=210, owner_id=1,
        plan=sm.build_session_plan([make_question()],
                                   config=make_config()),
        config=make_config(), revision_id=rev_id, pack_id=pack_id,
        renderer=renderer, gate=gate, channel_control=FakeChannelControl(),
        store=legacy, v2store=v2,
        mono=clock.monotonic, wall=clock.time)
    task = asyncio.ensure_future(eng.run())

    assert await wait_for(
        lambda: eng.current and eng.current[0].published)
    rq = eng.current[0]
    # playback row 'published' с реальным revision_id
    pb = await v2.get_playback(sid, rq.plan.round_id)
    assert pb is not None and pb["phase_state"] == "published"
    assert int(pb["revision_id"]) == rev_id
    # publish journal: per-step durable rows
    pubs = await v2.list_publishes(sid, rq.plan.round_id)
    assert any(p["phase_kind"] == "question" for p in pubs)

    # automod-ответ до дедлайна + дубликат + late — реальные guards
    eng.submit_answer(501, "4", source="automod")
    eng.submit_answer(501, "4", source="automod")   # duplicate
    await asyncio.sleep(0.4)
    # late answer: получен после deadline (по received_at)
    eng.submit_answer(502, "4", source="admin",
                      received_wall=clock.wall + 9999,
                      received_mono=clock.mono + 9999)
    await asyncio.sleep(0.4)
    async with dbmod._pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT user_id, score FROM quiz_answers "
            "WHERE session_id=$1::uuid", sid)
    assert [int(r["user_id"]) for r in rows] == [501]
    assert int(rows[0]["score"]) == 1000

    clock.advance(5.0)   # за дедлайн 2s -> close/reveal/cleanup/final
    assert await wait_for(lambda: task.done(), timeout=15)
    assert task.exception() is None
    sess = await legacy.get_session(sid)
    assert sess["state"] == "finished"
    assert sess["finalized_at"] is not None
    pb2 = await v2.get_playback(sid, rq.plan.round_id)
    assert pb2["phase_state"] == "done"
    # ANSWER reveal-only step тоже в журнале
    pubs2 = await v2.list_publishes(sid, rq.plan.round_id)
    assert any(p["phase_kind"] == "answer" for p in pubs2)
    # gate закрыт, stats применены (player_stats), session finished
    assert gate.closed
    async with dbmod._pool.acquire() as conn:
        stats = await conn.fetchval(
            "SELECT count(*) FROM quiz_player_stats WHERE guild_id=$1",
            21)
    assert int(stats or 0) >= 1


@pytest.mark.asyncio
async def test_engine_deadline_fairness_real_pg(stores):
    """P0.8 на реальном PG: ответ с received_at < deadline
    засчитывается, даже если обработан позже; stale/late — нет."""
    legacy, v2 = stores
    pack_id, rev_id = await _make_revision(legacy, v2, guild_id=22)
    sid = await _new_session(legacy, pack_ids=[pack_id], guild_id=22,
                             channel_id=220)
    clock = FakeClock()
    eng = sm.V2SessionEngine(
        session_id=sid, guild_id=22, channel_id=220, owner_id=1,
        plan=sm.build_session_plan([make_question("pgpkg#9")],
                                   config=make_config()),
        config=make_config(), revision_id=rev_id, pack_id=pack_id,
        renderer=FakeRenderer(clock), gate=FakeGate(),
        channel_control=FakeChannelControl(), store=legacy, v2store=v2,
        mono=clock.monotonic, wall=clock.time)
    task = asyncio.ensure_future(eng.run())
    assert await wait_for(
        lambda: eng.current and eng.current[0].published)
    rq = eng.current[0]
    # legits: received незадолго до deadline, обработка — после
    # (явные timestamps, settle проверяет received_at).
    eng.submit_answer(
        601, "4", source="admin",
        received_wall=rq.deadline_wall - 0.2,
        received_mono=rq.deadline_mono - 0.2)
    # stale: до публикации t0
    eng.submit_answer(
        602, "4", source="admin",
        received_wall=rq.publish_wall - 5.0,
        received_mono=rq.publish_mono - 5.0)
    # late: после deadline
    eng.submit_answer(
        603, "4", source="admin",
        received_wall=rq.deadline_wall + 0.2,
        received_mono=rq.deadline_mono + 0.2)
    await asyncio.sleep(0.5)
    clock.advance(5.0)
    assert await wait_for(lambda: task.done(), timeout=15)
    async with dbmod._pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT user_id FROM quiz_answers WHERE session_id=$1::uuid",
            sid)
    assert sorted(int(r["user_id"]) for r in rows) == [601]


@pytest.mark.asyncio
async def test_engine_multi_pack_real_pg(stores):
    """P0.6 на реальном PG: две pack с разными revision —
    per-question revision_id в playback rows."""
    legacy, v2 = stores
    p1, r1 = await _make_revision(legacy, v2, guild_id=23)
    # второй pack: другой sha -> другая строка quiz_packs
    pack2 = await legacy.import_pack(
        _pack(sha="pgsha2", name="PG Pack 2"), guild_id=23,
        zip_path="pg2.zip", media_dir="m")
    await legacy.set_pack_status(pack2, "approved")
    rev2 = await v2.create_revision(
        pack_id=pack2, ir=_ir("e" * 64), source_digest="e" * 64)
    r2 = int(rev2["revision"]["id"])
    sid = await _new_session(legacy, pack_ids=[p1, pack2],
                             guild_id=23, channel_id=230)
    clock = FakeClock()
    q1 = make_question("pgpkg#1")
    q2 = make_question("pgpkg2#1", aliases=("5",), text="3+2?")
    plan = sm.build_session_plan(
        [q1, q2], config=make_config(),
        question_pins={"pgpkg#1": (p1, r1), "pgpkg2#1": (pack2, r2)})
    eng = sm.V2SessionEngine(
        session_id=sid, guild_id=23, channel_id=230, owner_id=1,
        plan=plan, config=make_config(), revision_id=None,
        revision_pins={p1: r1, pack2: r2},
        renderer=FakeRenderer(clock), gate=FakeGate(),
        channel_control=FakeChannelControl(), store=legacy, v2store=v2,
        mono=clock.monotonic, wall=clock.time)
    task = asyncio.ensure_future(eng.run())
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    clock.advance(5.0)
    assert await wait_for(
        lambda: len(eng.plan.questions) >= 2
        and eng.rounds_done >= 1, timeout=15)
    # дождаться второго вопроса
    assert await wait_for(lambda: eng.rounds_done >= 2, timeout=15)
    clock.advance(5.0)
    assert await wait_for(lambda: task.done(), timeout=15)
    async with dbmod._pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT question_key, revision_id FROM quiz_v2_playback "
            "WHERE session_id=$1", sid)
    rev_by_q = {r["question_key"]: int(r["revision_id"]) for r in rows}
    assert rev_by_q.get("pgpkg#1") == r1
    assert rev_by_q.get("pgpkg2#1") == r2
    # pins per-pack
    revs = await v2.session_revisions(sid)
    assert revs == {p1: r1, pack2: r2}
