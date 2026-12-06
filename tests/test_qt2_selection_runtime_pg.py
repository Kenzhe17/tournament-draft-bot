"""Real-PG integration tests — Agent 00 selection runtime wiring.

Exercises the ACTUAL shared-transaction paths used by
``host.start`` (create_session_tx + reserve_plan_tx) and
``session._publish_step`` (Tx A: intent+claim+reservation arm;
Tx B: receipts+confirm+history; failure: failure+uncertain) plus
durable ``recover_session_reservations`` startup recovery — all on
real PostgreSQL schemas, no mocks.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from services.quiz_time.v2 import selection_flow as SF
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_selection_store import (
    QuizTimeV2SelectionStore,
    ReservationConflict,
    ReservationItem,
    SelectionReservationError,
)
from storage.quiz_time_v2_store import QuizTimeV2Store

FPV = "qt2-fp/2"
GUILD = 777001


def item(seq: int, *, fp: str, pack: int, rev: int,
         qkey: str | None = None) -> ReservationItem:
    return ReservationItem(
        seq=seq, question_key=qkey or f"p{pack}#q{seq}",
        pack_id=pack, revision_id=rev, fingerprint=fp,
        fingerprint_version=FPV,
        source_identity={"ordinal": seq, "pack_id": pack,
                         "revision_id": rev})


def fp(i: int) -> str:
    return f"{i:064x}"


async def make_pack_rev(pool, guild_id: int) -> tuple[int, int]:
    pack_id = int(await pool.fetchval(
        "INSERT INTO quiz_packs (guild_id, name, zip_sha256, status)"
        " VALUES ($1,$2,$3,'approved') RETURNING id",
        guild_id, f"pk-{uuid.uuid4().hex[:8]}", uuid.uuid4().hex))
    rev_id = int(await pool.fetchval(
        """INSERT INTO quiz_v2_revisions
            (pack_id, revision, source_format, source_digest,
             ir_schema_version, ir, compat_status)
           VALUES ($1,1,'siq5',$2,'quiz-time-v2.ir/1','{}'::jsonb,
                   'supported') RETURNING id""",
        pack_id, uuid.uuid4().hex))
    return pack_id, rev_id


async def make_session_tx(env, sid: str, guild_id: int = GUILD
                          ) -> None:
    await env["legacy"].create_session(
        session_id=sid, guild_id=guild_id, channel_id=1,
        owner_id=1, config={}, pack_ids=[], topic_filter=[],
        question_count=1, prize_pool=0)


async def make_round(env, sid: str) -> str:
    rid = str(uuid.uuid4())
    await env["legacy"].create_round(
        round_id=rid, session_id=sid, seq=1, question_id=None)
    return rid


async def pin(env, sid: str, pack_id: int, rev_id: int) -> None:
    await env["v2"].pin_session_revision(sid, pack_id, rev_id)


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_qt2_rt")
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
    v2 = QuizTimeV2Store()
    sel = QuizTimeV2SelectionStore()
    async with pool.acquire() as conn:
        await legacy._ensure_ddl(conn)
        await v2._ensure_ddl(conn)
    await sel.ensure_schema()
    try:
        yield {"pool": pool, "legacy": legacy, "v2": v2, "sel": sel}
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


# ------------------------------------------- session+reserve atomicity


@pytest.mark.asyncio
async def test_session_and_reserve_commit_atomically(env):
    """host.start path: create_session_tx + reserve_plan_tx in ONE
    conn.transaction — both commit together."""
    sid = str(uuid.uuid4())
    pack_id, rev_id = await make_pack_rev(env["pool"], GUILD)
    it = item(1, fp=fp(1), pack=pack_id, rev=rev_id)
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await env["legacy"].create_session_tx(
            conn, session_id=sid, guild_id=GUILD, channel_id=1,
            owner_id=1, config={}, pack_ids=[pack_id],
            topic_filter=[], question_count=1, prize_pool=0)
        receipt = await env["sel"].reserve_plan_tx(
            conn, guild_id=GUILD, session_id=sid, plan_id="p1",
            items=[it])
    sess = await env["legacy"].get_session(sid)
    assert sess is not None and sess["state"] == "created"
    rows = await env["pool"].fetch(
        "SELECT state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid)
    assert [r["state"] for r in rows] == ["reserved"]
    assert receipt.fencing_token > 0


@pytest.mark.asyncio
async def test_reserve_failure_rolls_back_session(env):
    """Blocked reservation inside the shared tx rolls the session
    row back too — no session without plan, no plan without
    session."""
    sid = str(uuid.uuid4())
    pack_id, rev_id = await make_pack_rev(env["pool"], GUILD)
    # Pre-existing active reservation on same fingerprint blocks.
    sid0 = str(uuid.uuid4())
    await make_session_tx(env, sid0)
    await env["sel"].reserve_plan(
        guild_id=GUILD, session_id=sid0, plan_id="p0",
        items=[item(1, fp=fp(9), pack=pack_id, rev=rev_id)])
    pool = await dbmod.get_pool()
    with pytest.raises(SelectionReservationError):
        async with pool.acquire() as conn, conn.transaction():
            await env["legacy"].create_session_tx(
                conn, session_id=sid, guild_id=GUILD, channel_id=1,
                owner_id=1, config={}, pack_ids=[pack_id],
                topic_filter=[], question_count=1, prize_pool=0)
            await env["sel"].reserve_plan_tx(
                conn, guild_id=GUILD, session_id=sid, plan_id="p1",
                items=[item(1, fp=fp(9), pack=pack_id, rev=rev_id)])
    assert await env["legacy"].get_session(sid) is None
    assert await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid) == 0


@pytest.mark.asyncio
async def test_concurrent_reserve_same_fingerprint(env):
    """Two simultaneous games racing the same fingerprint: advisory
    lock serializes; exactly one wins, loser gets blocked."""
    pack_id, rev_id = await make_pack_rev(env["pool"], GUILD)
    its = item(1, fp=fp(77), pack=pack_id, rev=rev_id)

    async def attempt(sid: str):
        await make_session_tx(env, sid)
        return await env["sel"].reserve_plan(
            guild_id=GUILD, session_id=sid, plan_id="px",
            items=[its])

    s1, s2 = str(uuid.uuid4()), str(uuid.uuid4())
    results = await asyncio.gather(
        attempt(s1), attempt(s2), return_exceptions=True)
    ok = [r for r in results
          if not isinstance(r, Exception)]
    errs = [r for r in results if isinstance(r, Exception)]
    assert len(ok) == 1 and len(errs) == 1


# ------------------------------------------------ publish Tx A / Tx B


async def _setup_q(env, *, fpv: str, plan_id: str = "p1"
                   ) -> tuple[str, str, int, int, ReservationItem,
                              object]:
    sid = str(uuid.uuid4())
    await make_session_tx(env, sid)
    rid = await make_round(env, sid)
    pack_id, rev_id = await make_pack_rev(env["pool"], GUILD)
    await pin(env, sid, pack_id, rev_id)
    it = item(1, fp=fpv, pack=pack_id, rev=rev_id)
    receipt = await env["sel"].reserve_plan(
        guild_id=GUILD, session_id=sid, plan_id=plan_id, items=[it])
    return sid, rid, pack_id, rev_id, it, receipt


@pytest.mark.asyncio
async def test_tx_a_intent_claim_arm_atomic(env):
    """Tx A: publish intent + claim + reservation arm in ONE tx —
    all-or-nothing; reservation 'publishing' iff event 'sending'."""
    sid, rid, _p, rev_id, it, rc = await _setup_q(env, fpv=fp(101))
    ikey = f"ik-{uuid.uuid4().hex[:10]}"
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        res = await env["v2"].record_publish_intent(
            session_id=sid, round_id=rid, idempotency_key=ikey,
            question_key=it.question_key, phase_kind="question",
            phase_index=0, generation=1, step_seq=1,
            channel_id=1, revision_id=rev_id, message_ordinals=[0],
            _tx_conn=conn)
        assert res["should_send"] is True
        claimed = await env["v2"].mark_publish_sending(
            ikey, generation=1, _tx_conn=conn)
        assert claimed is not None
        await env["sel"].record_publish_intent_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publish_ref=ikey)
    row = await env["pool"].fetchrow(
        "SELECT state, publish_ref FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid)
    assert row["state"] == "publishing"
    assert row["publish_ref"] == ikey
    ev = await env["v2"].publish_event(ikey)
    assert ev["state"] == "sending"


@pytest.mark.asyncio
async def test_tx_a_rollback_on_reservation_conflict(env):
    """Reservation arm failure inside Tx A rolls back the publish
    event too — no orphan 'sending' event."""
    sid, rid, _p, rev_id, it, rc = await _setup_q(env, fpv=fp(102))
    ikey = f"ik-{uuid.uuid4().hex[:10]}"
    pool = await dbmod.get_pool()
    with pytest.raises(ReservationConflict):
        async with pool.acquire() as conn, conn.transaction():
            await env["v2"].record_publish_intent(
                session_id=sid, round_id=rid, idempotency_key=ikey,
                question_key=it.question_key, phase_kind="question",
                phase_index=0, generation=1, step_seq=1,
                channel_id=1, revision_id=rev_id,
                message_ordinals=[0], _tx_conn=conn)
            await env["v2"].mark_publish_sending(
                ikey, generation=1, _tx_conn=conn)
            # Wrong fencing token -> conflict -> full rollback.
            await env["sel"].record_publish_intent_tx(
                conn, session_id=sid, seq=1,
                fencing_token=rc.fencing_token + 999,
                publish_ref=ikey)
    assert await env["v2"].publish_event(ikey) is None
    row = await env["pool"].fetchrow(
        "SELECT state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid)
    assert row["state"] == "reserved"


@pytest.mark.asyncio
async def test_tx_b_receipts_confirm_history_atomic(env):
    """Tx B: receipts + confirm_publication_tx — event published,
    reservation published, history row — one commit."""
    sid, rid, _p, rev_id, it, rc = await _setup_q(env, fpv=fp(103))
    ikey = f"ik-{uuid.uuid4().hex[:10]}"
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await env["v2"].record_publish_intent(
            session_id=sid, round_id=rid, idempotency_key=ikey,
            question_key=it.question_key, phase_kind="question",
            phase_index=0, generation=1, step_seq=1,
            channel_id=1, revision_id=rev_id, message_ordinals=[0],
            _tx_conn=conn)
        await env["v2"].mark_publish_sending(
            ikey, generation=1, _tx_conn=conn)
        await env["sel"].record_publish_intent_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publish_ref=ikey)
    # Discord 'send' happened (simulated); Tx B:
    async with pool.acquire() as conn, conn.transaction():
        for o in (0,):
            await env["v2"].claim_publish_message(
                ikey, o, generation=1)
        out = await env["v2"].record_publish_receipts(
            ikey, [{"ordinal": 0, "message_id": 555,
                    "channel_id": 1}], generation=1, _tx_conn=conn)
        assert out["event"]["state"] == "published"
        await env["sel"].confirm_publication_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publication_seq=0,
            publication_ref=ikey)
    row = await env["pool"].fetchrow(
        "SELECT state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid)
    assert row["state"] == "published"
    hist = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", sid)
    assert hist == 1


@pytest.mark.asyncio
async def test_history_exclusion_blocks_reselect(env):
    """After publish+confirm, the fingerprint enters 30-day guild
    history — a later session cannot reserve it."""
    sid, rid, _p, rev_id, it, rc = await _setup_q(env, fpv=fp(104))
    ikey = f"ik-{uuid.uuid4().hex[:10]}"
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await env["v2"].record_publish_intent(
            session_id=sid, round_id=rid, idempotency_key=ikey,
            question_key=it.question_key, phase_kind="question",
            phase_index=0, generation=1, step_seq=1,
            channel_id=1, revision_id=rev_id, message_ordinals=[0],
            _tx_conn=conn)
        await env["v2"].mark_publish_sending(
            ikey, generation=1, _tx_conn=conn)
        await env["sel"].record_publish_intent_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publish_ref=ikey)
    async with pool.acquire() as conn, conn.transaction():
        await env["v2"].claim_publish_message(ikey, 0,
                                              generation=1)
        await env["v2"].record_publish_receipts(
            ikey, [{"ordinal": 0, "message_id": 556,
                    "channel_id": 1}], generation=1, _tx_conn=conn)
        await env["sel"].confirm_publication_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publication_seq=0,
            publication_ref=ikey)
    # New session, same fingerprint -> blocked_history.
    sid2 = str(uuid.uuid4())
    await make_session_tx(env, sid2)
    with pytest.raises(SelectionReservationError):
        await env["sel"].reserve_plan(
            guild_id=GUILD, session_id=sid2, plan_id="p2",
            items=[item(1, fp=fp(104), pack=it.pack_id,
                        rev=it.revision_id)])


# ------------------------------------------------ startup recovery


@pytest.mark.asyncio
async def test_recover_published_after_crash(env):
    """Crash after receipts commit but before confirm: durable
    recover_session_reservations resolves 'published' from journal
    evidence — no in-memory runtime."""
    sid, rid, _p, rev_id, it, rc = await _setup_q(env, fpv=fp(105))
    ikey = f"ik-{uuid.uuid4().hex[:10]}"
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await env["v2"].record_publish_intent(
            session_id=sid, round_id=rid, idempotency_key=ikey,
            question_key=it.question_key, phase_kind="question",
            phase_index=0, generation=1, step_seq=1,
            channel_id=1, revision_id=rev_id, message_ordinals=[0],
            _tx_conn=conn)
        await env["v2"].mark_publish_sending(
            ikey, generation=1, _tx_conn=conn)
        await env["sel"].record_publish_intent_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publish_ref=ikey)
    # 'Send' + receipts committed (Tx B partial — crash before
    # confirm): simulate by committing receipts alone.
    await env["v2"].claim_publish_message(ikey, 0, generation=1)
    await env["v2"].record_publish_receipts(
        ikey, [{"ordinal": 0, "message_id": 557, "channel_id": 1}],
        generation=1)
    rep = await SF.recover_session_reservations(sid)
    assert rep["published"] == 1
    row = await env["pool"].fetchrow(
        "SELECT state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid)
    assert row["state"] == "published"


@pytest.mark.asyncio
async def test_recover_never_published_cancelled(env):
    """Cancelled publish event -> recover releases reservation as
    never_published (strict evidence rules)."""
    sid, rid, _p, rev_id, it, rc = await _setup_q(env, fpv=fp(106))
    ikey = f"ik-{uuid.uuid4().hex[:10]}"
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await env["v2"].record_publish_intent(
            session_id=sid, round_id=rid, idempotency_key=ikey,
            question_key=it.question_key, phase_kind="question",
            phase_index=0, generation=1, step_seq=1,
            channel_id=1, revision_id=rev_id, message_ordinals=[0],
            _tx_conn=conn)
        await env["v2"].mark_publish_sending(
            ikey, generation=1, _tx_conn=conn)
        await env["sel"].record_publish_intent_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publish_ref=ikey)
    await env["v2"].cancel_publish_event(ikey)
    rep = await SF.recover_session_reservations(sid)
    assert rep["released"] == 1
    row = await env["pool"].fetchrow(
        "SELECT state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid)
    assert row["state"] == "released"


@pytest.mark.asyncio
async def test_recover_leaves_inflight_blocked(env):
    """Event still 'sending' (ambiguous) -> recovery skips; row
    stays 'publishing' — never auto-released."""
    sid, rid, _p, rev_id, it, rc = await _setup_q(env, fpv=fp(107))
    ikey = f"ik-{uuid.uuid4().hex[:10]}"
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await env["v2"].record_publish_intent(
            session_id=sid, round_id=rid, idempotency_key=ikey,
            question_key=it.question_key, phase_kind="question",
            phase_index=0, generation=1, step_seq=1,
            channel_id=1, revision_id=rev_id, message_ordinals=[0],
            _tx_conn=conn)
        await env["v2"].mark_publish_sending(
            ikey, generation=1, _tx_conn=conn)
        await env["sel"].record_publish_intent_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publish_ref=ikey)
    rep = await SF.recover_session_reservations(sid)
    assert rep["skipped"] == 1 and rep["published"] == 0
    row = await env["pool"].fetchrow(
        "SELECT state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid)
    assert row["state"] == "publishing"


@pytest.mark.asyncio
async def test_recover_does_not_touch_live_reserved(env):
    """Startup recovery only touches publishing/uncertain — a live
    session's 'reserved' rows are untouched."""
    sid, _r, _p, _rv, _it, _rc = await _setup_q(env, fpv=fp(108))
    rep = await SF.recover_session_reservations(sid)
    assert rep == {"published": 0, "released": 0, "skipped": 0,
                   "errors": 0}
    row = await env["pool"].fetchrow(
        "SELECT state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid)
    assert row["state"] == "reserved"


# ------------------------------------------------- fencing / identity


@pytest.mark.asyncio
async def test_stale_fencing_rejected(env):
    sid, _r, _p, _rv, _it, rc = await _setup_q(env, fpv=fp(109))
    with pytest.raises(ReservationConflict):
        await env["sel"].record_publish_intent(
            session_id=sid, seq=1,
            fencing_token=rc.fencing_token + 1,
            publish_ref="ik-x")


@pytest.mark.asyncio
async def test_conflicting_publication_ref_rejected(env):
    """confirm with a publication_ref different from the pinned
    publish_ref -> conflicting_publication_ref."""
    sid, rid, _p, rev_id, it, rc = await _setup_q(env, fpv=fp(110))
    ikey = f"ik-{uuid.uuid4().hex[:10]}"
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await env["v2"].record_publish_intent(
            session_id=sid, round_id=rid, idempotency_key=ikey,
            question_key=it.question_key, phase_kind="question",
            phase_index=0, generation=1, step_seq=1,
            channel_id=1, revision_id=rev_id, message_ordinals=[0],
            _tx_conn=conn)
        await env["v2"].mark_publish_sending(
            ikey, generation=1, _tx_conn=conn)
        await env["sel"].record_publish_intent_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publish_ref=ikey)
    await env["v2"].claim_publish_message(ikey, 0, generation=1)
    await env["v2"].record_publish_receipts(
        ikey, [{"ordinal": 0, "message_id": 558, "channel_id": 1}],
        generation=1)
    with pytest.raises(ReservationConflict):
        await env["sel"].confirm_publication(
            session_id=sid, seq=1, fencing_token=rc.fencing_token,
            publication_seq=0, publication_ref="ik-DIFFERENT")


@pytest.mark.asyncio
async def test_released_reservation_cannot_arm(env):
    """A released reservation must never reach Discord send:
    intent raises intent_requires_reserved:released."""
    sid, _r, _p, _rv, _it, rc = await _setup_q(env, fpv=fp(111))
    await env["sel"].release_plan(
        session_id=sid, fencing_token=rc.fencing_token,
        plan_id="p1", reason="test")
    with pytest.raises(ReservationConflict) as ei:
        await env["sel"].record_publish_intent(
            session_id=sid, seq=1, fencing_token=rc.fencing_token,
            publish_ref="ik-anything")
    assert "released" in str(ei.value)


@pytest.mark.asyncio
async def test_confirm_replay_idempotent_single_history(env):
    """Double confirm of same publication -> already_recorded,
    history row written exactly once."""
    sid, rid, _p, rev_id, it, rc = await _setup_q(env, fpv=fp(112))
    ikey = f"ik-{uuid.uuid4().hex[:10]}"
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await env["v2"].record_publish_intent(
            session_id=sid, round_id=rid, idempotency_key=ikey,
            question_key=it.question_key, phase_kind="question",
            phase_index=0, generation=1, step_seq=1,
            channel_id=1, revision_id=rev_id, message_ordinals=[0],
            _tx_conn=conn)
        await env["v2"].mark_publish_sending(
            ikey, generation=1, _tx_conn=conn)
        await env["sel"].record_publish_intent_tx(
            conn, session_id=sid, seq=1,
            fencing_token=rc.fencing_token, publish_ref=ikey)
    await env["v2"].claim_publish_message(ikey, 0, generation=1)
    await env["v2"].record_publish_receipts(
        ikey, [{"ordinal": 0, "message_id": 559, "channel_id": 1}],
        generation=1)
    for _ in range(2):
        await env["sel"].confirm_publication(
            session_id=sid, seq=1, fencing_token=rc.fencing_token,
            publication_seq=0, publication_ref=ikey)
    hist = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", sid)
    assert hist == 1


@pytest.mark.asyncio
async def test_reconcile_releases_created_session_expired_lease(env):
    """Orphaned 'created' session (crash between session+reserve
    commit and engine start): 'reserved' rows past their lease are
    released by reconcile; unexpired leases are kept blocked."""
    sid = str(uuid.uuid4())
    pack_id, rev_id = await make_pack_rev(env["pool"], GUILD)
    await make_session_tx(env, sid)
    await env["sel"].reserve_plan(
        guild_id=GUILD, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(11), pack=pack_id, rev=rev_id),
               item(2, fp=fp(12), pack=pack_id, rev=rev_id)])
    await env["pool"].execute(
        """UPDATE quiz_v2_question_reservations
           SET lease_expires_at = now() - interval '1 second'
           WHERE session_id=$1 AND seq=1""", sid)
    rep = await env["sel"].reconcile_session_reservations(sid)
    assert rep.released == 1
    states = await env["pool"].fetch(
        "SELECT seq, state FROM quiz_v2_question_reservations"
        " WHERE session_id=$1 ORDER BY seq", sid)
    assert [r["state"] for r in states] == ["released", "reserved"]
