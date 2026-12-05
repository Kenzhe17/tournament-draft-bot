"""PG tests — Quiz Time V2 selection reservations & history (Agent 09,
hardened acceptance).

Real PostgreSQL (pgserver) + real asyncpg pool. Covers the P0
blockers: revision ownership is unit-tested (repository fakes);
here: plan-identity idempotency, tx-aware confirm/intent,
verified-evidence resolution, enforced transitions + fencing,
publication-identity history idempotency, crash boundaries,
concurrency, cross-guild, cutoff, benchmarks.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import QuizTimeV2Store
from storage.quiz_time_v2_selection_store import (
    ACTIVE_RESERVATION_STATES,
    QuizTimeV2SelectionStore,
    ReservationConflict,
    ReservationItem,
    SchemaNotInitialized,
    SelectionReservationError,
    fp_key,
)

FPV = "qt2-fp/2"


# ----------------------------------------------------------------- fakes


def item(seq: int, *, fp: str, pack: int = 1,
         rev: int = 10, qkey: str | None = None) -> ReservationItem:
    return ReservationItem(
        seq=seq,
        question_key=qkey or f"pack{pack}#q{seq}",
        pack_id=pack, revision_id=rev,
        fingerprint=fp, fingerprint_version=FPV,
        source_identity={"ordinal": seq, "pack_id": pack,
                         "revision_id": rev})


def fp(i: int) -> str:
    return f"{i:064x}"


async def make_session(store: QuizTimeStore, guild_id: int,
                       state: str = "running") -> str:
    sid = str(uuid.uuid4())
    await store.create_session(
        session_id=sid, guild_id=guild_id, channel_id=1,
        owner_id=1, config={}, pack_ids=[], topic_filter=[],
        question_count=1, prize_pool=0)
    if state != "created":
        await store.update_session(sid, state=state)
    return sid


async def make_round(store: QuizTimeStore, session_id: str) -> str:
    rid = str(uuid.uuid4())
    await store.create_round(round_id=rid, session_id=session_id,
                             seq=1, question_id=None)
    return rid


async def insert_publish_event(pool, *, session_id: str, round_id: str,
                               question_key: str, ikey: str,
                               state: str) -> int:
    return int(await pool.fetchval(
        """
        INSERT INTO quiz_v2_publish_events
            (session_id, round_id, step_seq, question_key,
             phase_kind, idempotency_key, state)
        VALUES ($1,$2::uuid,0,$3,'question',$4,$5)
        RETURNING id
        """,
        session_id, round_id, question_key, ikey, state))


async def reservation_row(pool, reservation_id: int) -> dict:
    return dict(await pool.fetchrow(
        "SELECT * FROM quiz_v2_question_reservations WHERE id=$1",
        reservation_id))


# ------------------------------------------------------------------ pg


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_qt2_sel")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def env(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=8)
    prev_url = dbmod.DATABASE_URL
    prev_pool = dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    legacy = QuizTimeStore()
    v2 = QuizTimeV2Store()
    sel = QuizTimeV2SelectionStore()
    # Explicit schema activation (P1): startup-migration path only.
    async with pool.acquire() as conn:
        await legacy._ensure_ddl(conn)  # quiz_sessions/rounds/packs
        await v2._ensure_ddl(conn)       # publish_events/journal tables
    await sel.ensure_schema()
    try:
        yield {"pool": pool, "legacy": legacy, "v2": v2, "sel": sel}
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


# ------------------------------------------------------------ reserve


@pytest.mark.asyncio
async def test_reserve_plan_basic_and_idempotent(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=100)
    items = [item(i, fp=fp(1000 + i)) for i in range(1, 6)]
    r1 = await sel.reserve_plan(
        guild_id=100, session_id=sid, plan_id="plan-1", items=items)
    assert len(r1.reservation_ids) == 5
    assert r1.fencing_token > 0
    r2 = await sel.reserve_plan(
        guild_id=100, session_id=sid, plan_id="plan-1", items=items)
    assert r2.idempotent_replay is True
    assert r2.reservation_ids == r1.reservation_ids
    assert r2.fencing_token == r1.fencing_token
    rows = await env["pool"].fetch(
        "SELECT count(*) AS c FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", sid)
    assert int(rows[0]["c"]) == 5


@pytest.mark.asyncio
async def test_p02_conflicting_retry_fails(env):
    """Same (session, plan_id) with DIFFERENT items/policy must fail
    explicitly — never silently return a different plan (P0.2)."""
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=110)
    items = [item(1, fp=fp(2001))]
    await sel.reserve_plan(guild_id=110, session_id=sid,
                           plan_id="p", items=items)
    # Different fingerprint set.
    with pytest.raises(SelectionReservationError) as e1:
        await sel.reserve_plan(
            guild_id=110, session_id=sid, plan_id="p",
            items=[item(1, fp=fp(2999), qkey="other#1")])
    assert e1.value.plan_error == "conflicting_retry"
    # Same items, different order -> different plan digest
    # (one plan per session — use fresh sessions).
    items2 = [item(1, fp=fp(2002)), item(2, fp=fp(2003))]
    sid2 = await make_session(env["legacy"], guild_id=110)
    await sel.reserve_plan(guild_id=110, session_id=sid2,
                           plan_id="p2", items=items2)
    with pytest.raises(SelectionReservationError):
        await sel.reserve_plan(
            guild_id=110, session_id=sid2, plan_id="p2",
            items=[items2[1], items2[0]])
    # Different policy (history override) -> different digest.
    sid3 = await make_session(env["legacy"], guild_id=110)
    its = [item(1, fp=fp(2004))]
    await sel.reserve_plan(guild_id=110, session_id=sid3,
                           plan_id="p3", items=its)
    with pytest.raises(SelectionReservationError):
        await sel.reserve_plan(
            guild_id=110, session_id=sid3, plan_id="p3", items=its,
            allow_history_override=True)


@pytest.mark.asyncio
async def test_p02_released_plan_never_replayed(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=120)
    items = [item(1, fp=fp(3001))]
    r = await sel.reserve_plan(guild_id=120, session_id=sid,
                               plan_id="p", items=items)
    await sel.release_plan(session_id=sid, plan_id="p",
                           fencing_token=r.fencing_token,
                           reason="cancel")
    with pytest.raises(SelectionReservationError) as e:
        await sel.reserve_plan(guild_id=120, session_id=sid,
                               plan_id="p", items=items)
    assert e.value.plan_error == "plan_released_or_empty"


@pytest.mark.asyncio
async def test_reserve_blocked_by_active_reservation(env):
    sel = env["sel"]
    s1 = await make_session(env["legacy"], guild_id=200)
    s2 = await make_session(env["legacy"], guild_id=200)
    await sel.reserve_plan(
        guild_id=200, session_id=s1, plan_id="p1",
        items=[item(1, fp=fp(4001))])
    with pytest.raises(SelectionReservationError) as ei:
        await sel.reserve_plan(
            guild_id=200, session_id=s2, plan_id="p2",
            items=[item(1, fp=fp(4001), qkey="other#1")])
    assert ei.value.blocked[0]["reason"] == "blocked_reservation"
    rows = await env["pool"].fetch(
        "SELECT count(*) AS c FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", s2)
    assert int(rows[0]["c"]) == 0


@pytest.mark.asyncio
async def test_reserve_blocked_by_history(env):
    sel = env["sel"]
    s1 = await make_session(env["legacy"], guild_id=300)
    r1 = await sel.reserve_plan(
        guild_id=300, session_id=s1, plan_id="p1",
        items=[item(1, fp=fp(5001))])
    await sel.confirm_publication(
        reservation_id=r1.reservation_ids[0],
        fencing_token=r1.fencing_token,
        published_at=datetime.now(timezone.utc))
    s2 = await make_session(env["legacy"], guild_id=300)
    with pytest.raises(SelectionReservationError) as ei:
        await sel.reserve_plan(
            guild_id=300, session_id=s2, plan_id="p2",
            items=[item(1, fp=fp(5001), qkey="again#1")])
    assert ei.value.blocked[0]["reason"] == "blocked_history"


@pytest.mark.asyncio
async def test_fencing_required_and_checked(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=310)
    r = await sel.reserve_plan(
        guild_id=310, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(6001))])
    # Wrong fencing token on confirm -> conflict.
    with pytest.raises(ReservationConflict):
        await sel.confirm_publication(
            reservation_id=r.reservation_ids[0],
            fencing_token=r.fencing_token + 1,
            published_at=datetime.now(timezone.utc))
    # Fencing token is mandatory (signature), stale writer blocked.
    with pytest.raises(ReservationConflict):
        await sel.release_plan(session_id=sid, plan_id="p1",
                               fencing_token=r.fencing_token + 1)
    # Correct token works.
    n = await sel.release_plan(session_id=sid, plan_id="p1",
                               fencing_token=r.fencing_token)
    assert n == 1


@pytest.mark.asyncio
async def test_history_override_still_blocks_reservation(env):
    sel = env["sel"]
    s1 = await make_session(env["legacy"], guild_id=320)
    await sel.reserve_plan(
        guild_id=320, session_id=s1, plan_id="p1",
        items=[item(1, fp=fp(7001))])
    s2 = await make_session(env["legacy"], guild_id=320)
    with pytest.raises(SelectionReservationError):
        await sel.reserve_plan(
            guild_id=320, session_id=s2, plan_id="p2",
            items=[item(1, fp=fp(7001), qkey="x#1")],
            allow_history_override=True)


@pytest.mark.asyncio
async def test_cross_guild_independence(env):
    sel = env["sel"]
    s1 = await make_session(env["legacy"], guild_id=400)
    s2 = await make_session(env["legacy"], guild_id=401)
    await sel.reserve_plan(
        guild_id=400, session_id=s1, plan_id="p1",
        items=[item(1, fp=fp(8001))])
    r = await sel.reserve_plan(
        guild_id=401, session_id=s2, plan_id="p2",
        items=[item(1, fp=fp(8001))])
    assert len(r.reservation_ids) == 1


@pytest.mark.asyncio
async def test_concurrent_reserve_same_guild_race(env):
    sel = env["sel"]
    guild = 500
    s1 = await make_session(env["legacy"], guild_id=guild)
    s2 = await make_session(env["legacy"], guild_id=guild)
    results = await asyncio.gather(
        sel.reserve_plan(guild_id=guild, session_id=s1,
                         plan_id="race1",
                         items=[item(1, fp=fp(9001))]),
        sel.reserve_plan(guild_id=guild, session_id=s2,
                         plan_id="race2",
                         items=[item(1, fp=fp(9001), qkey="r2#1")]),
        return_exceptions=True)
    oks = [r for r in results
           if not isinstance(r, BaseException)]
    errs = [r for r in results
            if isinstance(r, SelectionReservationError)]
    assert len(oks) == 1 and len(errs) == 1
    assert errs[0].blocked[0]["reason"] == "blocked_reservation"


@pytest.mark.asyncio
async def test_duplicate_in_plan_rejected(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=600)
    with pytest.raises(SelectionReservationError) as ei:
        await sel.reserve_plan(
            guild_id=600, session_id=sid, plan_id="dup",
            items=[item(1, fp=fp(10001)),
                   item(2, fp=fp(10001), qkey="p#2")])
    assert ei.value.blocked[0]["reason"] == "duplicate_in_plan"


# -------------------------------------------------------- lifecycle


@pytest.mark.asyncio
async def test_confirm_publication_writes_history(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=700)
    r = await sel.reserve_plan(
        guild_id=700, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(11001))])
    rid = r.reservation_ids[0]
    pub_at = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    rec = await sel.confirm_publication(
        reservation_id=rid, fencing_token=r.fencing_token,
        published_at=pub_at, publication_ref="qt2:sess:q:0:1")
    assert rec.already_recorded is False
    assert rec.history_id is not None
    row = await reservation_row(env["pool"], rid)
    assert row["state"] == "published"
    assert row["published_at"] == pub_at
    hist = await env["pool"].fetchrow(
        "SELECT published_at, question_fingerprint, publication_ref"
        " FROM quiz_v2_question_history WHERE id=$1",
        rec.history_id)
    assert hist["question_fingerprint"] == fp(11001)
    assert hist["published_at"] == pub_at
    assert hist["publication_ref"] == "qt2:sess:q:0:1"


@pytest.mark.asyncio
async def test_p05_history_identity_and_conflicts(env):
    """Publication identity = (session, pack, revision, qkey, seq).
    Same key different pack/revision -> distinct rows; conflicting
    publication_ref -> explicit error; original timestamp kept."""
    sel = env["sel"]
    guild = 705
    sid = await make_session(env["legacy"], guild_id=guild)
    # Two packs sharing question_key "shared#1" — distinct rows.
    items = [
        item(1, fp=fp(11011), pack=1, rev=11, qkey="shared#1"),
        item(2, fp=fp(11012), pack=2, rev=22, qkey="shared#1"),
    ]
    r = await sel.reserve_plan(guild_id=guild, session_id=sid,
                               plan_id="p", items=items)
    pub_at = datetime.now(timezone.utc)
    await sel.confirm_publication(
        reservation_id=r.reservation_ids[0],
        fencing_token=r.fencing_token, published_at=pub_at,
        publication_ref="ref-A")
    await sel.confirm_publication(
        reservation_id=r.reservation_ids[1],
        fencing_token=r.fencing_token, published_at=pub_at,
        publication_ref="ref-B")
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1 AND question_key='shared#1'", sid)
    assert int(n) == 2
    # Conflicting ref on same publication identity -> conflict,
    # original row/timestamp preserved.
    with pytest.raises(ReservationConflict) as e:
        await sel.confirm_publication(
            reservation_id=r.reservation_ids[0],
            fencing_token=r.fencing_token, published_at=pub_at,
            publication_ref="ref-DIFFERENT")
    assert "conflicting_publication_ref" in str(e.value)
    row = await env["pool"].fetchrow(
        "SELECT published_at, publication_ref FROM"
        " quiz_v2_question_history WHERE session_id=$1"
        " AND pack_id=1 AND question_key='shared#1'", sid)
    assert row["publication_ref"] == "ref-A"
    assert row["published_at"] == pub_at
    # Same ref retry -> idempotent.
    rec = await sel.confirm_publication(
        reservation_id=r.reservation_ids[0],
        fencing_token=r.fencing_token, published_at=pub_at,
        publication_ref="ref-A")
    assert rec.already_recorded is True


@pytest.mark.asyncio
async def test_p05_repost_different_seq_records_separately(env):
    """A genuinely new publication (different publication_seq) is a
    distinct history row — question published twice counts twice."""
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=706)
    r = await sel.reserve_plan(
        guild_id=706, session_id=sid, plan_id="p",
        items=[item(1, fp=fp(11021))])
    rid = r.reservation_ids[0]
    t1 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 2, tzinfo=timezone.utc)
    await sel.confirm_publication(
        reservation_id=rid, fencing_token=r.fencing_token,
        publication_seq=0, published_at=t1, publication_ref="m1")
    rec2 = await sel.confirm_publication(
        reservation_id=rid, fencing_token=r.fencing_token,
        publication_seq=1, published_at=t2, publication_ref="m2")
    assert rec2.already_recorded is False
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", sid)
    assert int(n) == 2


@pytest.mark.asyncio
async def test_confirm_idempotent_and_fencing(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=710)
    r = await sel.reserve_plan(
        guild_id=710, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(12001))])
    rid = r.reservation_ids[0]
    pub_at = datetime.now(timezone.utc)
    rec1 = await sel.confirm_publication(
        reservation_id=rid, fencing_token=r.fencing_token,
        published_at=pub_at, publication_ref="r1")
    rec2 = await sel.confirm_publication(
        reservation_id=rid, fencing_token=r.fencing_token,
        published_at=pub_at, publication_ref="r1")
    assert rec2.already_recorded is True
    assert rec2.history_id == rec1.history_id
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", sid)
    assert int(n) == 1


@pytest.mark.asyncio
async def test_release_plan_cancel(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=800)
    r = await sel.reserve_plan(
        guild_id=800, session_id=sid, plan_id="p1",
        items=[item(i, fp=fp(13000 + i)) for i in range(1, 4)])
    n = await sel.release_plan(session_id=sid, plan_id="p1",
                               fencing_token=r.fencing_token,
                               reason="cancel")
    assert n == 3
    assert await sel.active_reservation_keys(guild_id=800) == set()
    # New session may reserve the released fingerprints.
    s2 = await make_session(env["legacy"], guild_id=800)
    r2 = await sel.reserve_plan(
        guild_id=800, session_id=s2, plan_id="p2",
        items=[item(1, fp=fp(13001))])
    assert len(r2.reservation_ids) == 1


@pytest.mark.asyncio
async def test_p04_release_cannot_touch_non_reserved(env):
    """release_plan may ONLY transition 'reserved' — published,
    publishing, uncertain are unreachable through it (P0.4)."""
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=810)
    r = await sel.reserve_plan(
        guild_id=810, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(14001)), item(2, fp=fp(14002)),
               item(3, fp=fp(14003))])
    ft = r.fencing_token
    # seq1 -> published
    await sel.confirm_publication(
        reservation_id=r.reservation_ids[0], fencing_token=ft,
        published_at=datetime.now(timezone.utc))
    # seq2 -> publishing (intent)
    await sel.record_publish_intent(
        reservation_id=r.reservation_ids[1], fencing_token=ft,
        publish_ref="ik-2")
    # seq3 -> uncertain
    await sel.mark_uncertain(
        reservation_id=r.reservation_ids[2], fencing_token=ft,
        reason="timeout")
    n = await sel.release_plan(session_id=sid, plan_id="p1",
                               fencing_token=ft, reason="cancel")
    assert n == 0
    states = [ (await reservation_row(env["pool"], rid))["state"]
               for rid in r.reservation_ids]
    assert states == ["published", "publishing", "uncertain"]


# ------------------------------------------------- crash boundaries


@pytest.mark.asyncio
async def test_crash_boundary_intent_blocks_reselect(env):
    """Boundary 2: intent recorded, send never happened, process
    died. 'publishing' blocks reselection and survives reconcile
    on a live session; on terminal session it STILL blocks until
    evidence-based resolve."""
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=900, state="running")
    r = await sel.reserve_plan(
        guild_id=900, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(15001))])
    rid = r.reservation_ids[0]
    await sel.record_publish_intent(
        reservation_id=rid, fencing_token=r.fencing_token,
        publish_ref="ik-crash")
    assert (await reservation_row(env["pool"], rid))["state"] == \
        "publishing"
    rep = await sel.reconcile_session_reservations(sid)
    assert rep.released == 0 and rep.still_publishing == 1
    # Terminal session: 'publishing' is NOT auto-released either.
    await env["legacy"].update_session(sid, state="failed")
    rep2 = await sel.reconcile_session_reservations(sid)
    assert rep2.released == 0 and rep2.still_publishing == 1
    assert fp_key(FPV, fp(15001)) in \
        await sel.active_reservation_keys(guild_id=900)


@pytest.mark.asyncio
async def test_crash_boundary_unknown_send_stays_uncertain(env):
    """Boundary 3: Discord send outcome unknown -> publish_events
    'unknown'; reservation must remain blocked; never_published
    resolve is REJECTED because the event is not proven-unsent."""
    sel = env["sel"]
    guild = 901
    sid = await make_session(env["legacy"], guild_id=guild)
    rid_round = await make_round(env["legacy"], sid)
    r = await sel.reserve_plan(
        guild_id=guild, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(15011))])
    rid = r.reservation_ids[0]
    ikey = "ik-unknown-1"
    await insert_publish_event(
        env["pool"], session_id=sid, round_id=rid_round,
        question_key="pack1#q1", ikey=ikey, state="unknown")
    await sel.record_publish_intent(
        reservation_id=rid, fencing_token=r.fencing_token,
        publish_ref=ikey)
    await sel.mark_uncertain(
        reservation_id=rid, fencing_token=r.fencing_token,
        reason="send_timeout")
    # Rejected: event state 'unknown' proves nothing.
    with pytest.raises(ReservationConflict) as e:
        await sel.resolve_uncertain(
            reservation_id=rid, fencing_token=r.fencing_token,
            outcome="never_published",
            evidence={"idempotency_key": ikey})
    assert "never_published_unverified" in str(e.value)
    assert (await reservation_row(env["pool"], rid))["state"] == \
        "uncertain"
    # Still blocks reselection.
    s2 = await make_session(env["legacy"], guild_id=guild)
    with pytest.raises(SelectionReservationError):
        await sel.reserve_plan(
            guild_id=guild, session_id=s2, plan_id="p2",
            items=[item(1, fp=fp(15011), qkey="z#1")])


@pytest.mark.asyncio
async def test_crash_boundary_receipt_then_confirm(env):
    """Boundaries 4-5: receipt recorded in publish_events
    ('published'), confirm crash -> reconcile path resolves
    'uncertain' -> 'published' with history exactly once."""
    sel = env["sel"]
    guild = 902
    sid = await make_session(env["legacy"], guild_id=guild)
    rid_round = await make_round(env["legacy"], sid)
    r = await sel.reserve_plan(
        guild_id=guild, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(15021))])
    rid = r.reservation_ids[0]
    ikey = "ik-published-1"
    await insert_publish_event(
        env["pool"], session_id=sid, round_id=rid_round,
        question_key="pack1#q1", ikey=ikey, state="published")
    await sel.record_publish_intent(
        reservation_id=rid, fencing_token=r.fencing_token,
        publish_ref=ikey)
    await sel.mark_uncertain(
        reservation_id=rid, fencing_token=r.fencing_token,
        reason="crash_after_receipt")
    # Resolve via verified durable event.
    await sel.resolve_uncertain(
        reservation_id=rid, fencing_token=r.fencing_token,
        outcome="published",
        evidence={"idempotency_key": ikey,
                  "publication_ref": ikey})
    row = await reservation_row(env["pool"], rid)
    assert row["state"] == "published"
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", sid)
    assert int(n) == 1
    # Idempotent re-resolve is rejected (no longer uncertain).
    with pytest.raises(ReservationConflict):
        await sel.resolve_uncertain(
            reservation_id=rid, fencing_token=r.fencing_token,
            outcome="published",
            evidence={"idempotency_key": ikey})


@pytest.mark.asyncio
async def test_crash_boundary_never_published_verified(env):
    """Confirmed never-sent ('failed' event) -> evidence-verified
    release; reservation becomes reservable again."""
    sel = env["sel"]
    guild = 903
    sid = await make_session(env["legacy"], guild_id=guild)
    rid_round = await make_round(env["legacy"], sid)
    r = await sel.reserve_plan(
        guild_id=guild, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(15031))])
    rid = r.reservation_ids[0]
    ikey = "ik-failed-1"
    await insert_publish_event(
        env["pool"], session_id=sid, round_id=rid_round,
        question_key="pack1#q1", ikey=ikey, state="failed")
    await sel.record_publish_intent(
        reservation_id=rid, fencing_token=r.fencing_token,
        publish_ref=ikey)
    await sel.mark_uncertain(
        reservation_id=rid, fencing_token=r.fencing_token,
        reason="ambiguous")
    await sel.resolve_uncertain(
        reservation_id=rid, fencing_token=r.fencing_token,
        outcome="never_published",
        evidence={"idempotency_key": ikey})
    assert (await reservation_row(env["pool"], rid))["state"] == \
        "released"
    # No history row — never actually published.
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", sid)
    assert int(n) == 0


@pytest.mark.asyncio
async def test_p04_evidence_identity_and_bare_dict_rejected(env):
    """Evidence must verify against durable publish state for THIS
    reservation — wrong session/question or bare dict rejected."""
    sel = env["sel"]
    guild = 904
    sid = await make_session(env["legacy"], guild_id=guild)
    sid_other = await make_session(env["legacy"], guild_id=guild)
    r_round = await make_round(env["legacy"], sid)
    r = await sel.reserve_plan(
        guild_id=guild, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(15041), qkey="pack1#q1")])
    rid = r.reservation_ids[0]
    await sel.mark_uncertain(
        reservation_id=rid, fencing_token=r.fencing_token,
        reason="x")
    # Bare non-empty dict without verifiable event -> rejected.
    with pytest.raises(ReservationConflict):
        await sel.resolve_uncertain(
            reservation_id=rid, fencing_token=r.fencing_token,
            outcome="never_published",
            evidence={"note": "trust me"})
    # Event belonging to ANOTHER session -> identity mismatch.
    ikey_other = "ik-other-session"
    await insert_publish_event(
        env["pool"], session_id=sid_other, round_id=r_round,
        question_key="pack1#q1", ikey=ikey_other, state="failed")
    with pytest.raises(ReservationConflict) as e:
        await sel.resolve_uncertain(
            reservation_id=rid, fencing_token=r.fencing_token,
            outcome="never_published",
            evidence={"idempotency_key": ikey_other})
    assert "identity_mismatch" in str(e.value) or \
        "not_found" in str(e.value)


@pytest.mark.asyncio
async def test_concurrent_cancel_vs_confirm(env):
    """Boundary 6: release and confirm race on the same
    reservation — exactly one wins; no torn state."""
    sel = env["sel"]
    guild = 905
    outcomes = []
    for trial in range(6):
        sid = await make_session(env["legacy"], guild_id=guild)
        r = await sel.reserve_plan(
            guild_id=guild, session_id=sid, plan_id=f"p{trial}",
            items=[item(1, fp=fp(16000 + trial))])
        rid = r.reservation_ids[0]
        ft = r.fencing_token
        results = await asyncio.gather(
            sel.release_plan(session_id=sid, plan_id=f"p{trial}",
                             fencing_token=ft, reason="cancel"),
            sel.confirm_publication(
                reservation_id=rid, fencing_token=ft,
                published_at=datetime.now(timezone.utc),
                publication_ref=f"race-{trial}"),
            return_exceptions=True)
        rel = next(x for x in results if isinstance(x, int))
        conf = next(x for x in results
                    if not isinstance(x, int))
        row = await reservation_row(env["pool"], rid)
        if rel == 1:
            # Release won: confirm must have failed, row released,
            # NO history.
            assert isinstance(conf, ReservationConflict)
            assert row["state"] == "released"
            outcomes.append("release_first")
        else:
            # Confirm won (or release saw no reserved rows):
            # published + history, release returned 0.
            assert row["state"] == "published"
            outcomes.append("confirm_first")
    assert set(outcomes) <= {"release_first", "confirm_first"}


@pytest.mark.asyncio
async def test_uncertain_resolve_published_via_tx(env):
    """_tx variants compose inside a caller transaction (P0.3)."""
    sel = env["sel"]
    guild = 906
    sid = await make_session(env["legacy"], guild_id=guild)
    r = await sel.reserve_plan(
        guild_id=guild, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(17001))])
    rid = r.reservation_ids[0]
    pool = env["pool"]
    async with pool.acquire() as conn:
        async with conn.transaction():
            n = await sel.mark_uncertain_tx(
                conn, reservation_id=rid,
                fencing_token=r.fencing_token, reason="t")
            assert n == 1
    assert (await reservation_row(pool, rid))["state"] == "uncertain"


# -------------------------------------------------------- recovery


@pytest.mark.asyncio
async def test_reconcile_terminal_session_releases_reserved(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=1000,
                             state="finished")
    await sel.reserve_plan(
        guild_id=1000, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(18001)), item(2, fp=fp(18002))])
    rep = await sel.reconcile_session_reservations(sid)
    assert rep.released == 2
    assert rep.session_state == "finished"
    assert await sel.active_reservation_keys(guild_id=1000) == set()


@pytest.mark.asyncio
async def test_reconcile_keeps_uncertain_and_live(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=1010,
                             state="running")
    await sel.reserve_plan(
        guild_id=1010, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(19001))])
    rep = await sel.reconcile_session_reservations(sid)
    assert rep.released == 0
    sid2 = await make_session(env["legacy"], guild_id=1010,
                              state="cancelled")
    r2 = await sel.reserve_plan(
        guild_id=1010, session_id=sid2, plan_id="p2",
        items=[item(1, fp=fp(19009))])
    await sel.mark_uncertain(
        reservation_id=r2.reservation_ids[0],
        fencing_token=r2.fencing_token, reason="lost")
    rep2 = await sel.reconcile_session_reservations(sid2)
    assert rep2.released == 0 and rep2.still_uncertain == 1


@pytest.mark.asyncio
async def test_history_window_cutoff(env):
    sel = env["sel"]
    guild = 1100
    old_fp, new_fp = fp(20001), fp(20002)
    sid = await make_session(env["legacy"], guild_id=guild)
    await env["pool"].execute(
        """
        INSERT INTO quiz_v2_question_history
            (guild_id, session_id, publication_seq, pack_id,
             revision_id, question_key, fingerprint_version,
             question_fingerprint, source_identity, published_at)
        VALUES ($1,$2,0,1,10,'old#1',$3,$4,'{}'::jsonb,
                now() - interval '40 days'),
               ($1,$2,1,1,10,'new#1',$3,$5,'{}'::jsonb, now())
        """,
        guild, sid, FPV, old_fp, new_fp)
    hits = await sel.history_status(
        guild_id=guild,
        fingerprint_keys=[fp_key(FPV, old_fp), fp_key(FPV, new_fp)],
        history_days=30)
    assert fp_key(FPV, old_fp) not in hits
    assert fp_key(FPV, new_fp) in hits
    assert hits[fp_key(FPV, new_fp)]["publish_count"] == 1


@pytest.mark.asyncio
async def test_history_status_multi_publish_counts(env):
    sel = env["sel"]
    guild = 1110
    f = fp(21001)
    sids = [await make_session(env["legacy"], guild_id=guild)
            for _ in range(2)]
    for i, sid in enumerate(sids):
        await env["pool"].execute(
            """
            INSERT INTO quiz_v2_question_history
                (guild_id, session_id, publication_seq, pack_id,
                 revision_id, question_key, fingerprint_version,
                 question_fingerprint, source_identity, published_at)
            VALUES ($1,$2,$3,1,10,$4,$5,$6,'{}'::jsonb, now())
            """,
            guild, sid, i, f"q{i}#1", FPV, f)
    hits = await sel.history_status(
        guild_id=guild, fingerprint_keys=[fp_key(FPV, f)])
    assert hits[fp_key(FPV, f)]["publish_count"] == 2


@pytest.mark.asyncio
async def test_active_reservation_keys_and_registry(env):
    sel = env["sel"]
    guild = 1200
    sid = await make_session(env["legacy"], guild_id=guild)
    await sel.reserve_plan(
        guild_id=guild, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(22001))])
    keys = await sel.active_reservation_keys(guild_id=guild)
    assert keys == {fp_key(FPV, fp(22001))}
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_fingerprints"
        " WHERE guild_id=$1", guild)
    assert int(n) == 1


@pytest.mark.asyncio
async def test_p01_preview_reads_do_not_mutate_schema(env):
    """P1: read paths perform NO DDL. After dropping the selection
    schema, reads raise SchemaNotInitialized — they do NOT recreate
    tables (preview stays read-only)."""
    sel = env["sel"]
    pool = env["pool"]
    await pool.execute(
        "DROP TABLE IF EXISTS quiz_v2_question_history,"
        " quiz_v2_question_reservations, quiz_v2_selection_plans,"
        " quiz_v2_question_fingerprints CASCADE")
    try:
        with pytest.raises(SchemaNotInitialized):
            await sel.history_status(guild_id=1,
                                     fingerprint_keys=["x:y"])
        with pytest.raises(SchemaNotInitialized):
            await sel.active_reservation_keys(guild_id=1)
        # ensure_schema() restores for subsequent tests.
        await sel.ensure_schema()
        assert await sel.active_reservation_keys(guild_id=1) == set()
    finally:
        await sel.ensure_schema()


# ------------------------------------------------------------- perf


@pytest.mark.asyncio
async def test_bounded_queries_5k_history_20k_pool(env):
    sel = env["sel"]
    guild = 2000
    sid = await make_session(env["legacy"], guild_id=guild)
    await env["pool"].execute(
        """
        INSERT INTO quiz_v2_question_history
            (guild_id, session_id, publication_seq, pack_id,
             revision_id, question_key, fingerprint_version,
             question_fingerprint, source_identity, published_at)
        SELECT $1, $2, g, 1, 10, 'q'||g||'#1', $3,
               lpad(to_hex(g), 64, '0'), '{}'::jsonb, now()
        FROM generate_series(1, 5000) g
        """,
        guild, sid, FPV)
    keys = [fp_key(FPV, f"{i:064x}") for i in range(1, 5001)]
    t0 = time.monotonic()
    hits = await sel.history_status(guild_id=guild,
                                    fingerprint_keys=keys)
    dt = time.monotonic() - t0
    assert len(hits) == 5000
    assert dt < 10.0, f"history_status too slow: {dt:.2f}s"

    s2 = await make_session(env["legacy"], guild_id=guild)
    items = [item(i, fp=f"{i:064x}", qkey=f"n{i}#1")
             for i in range(1, 501)]
    t0 = time.monotonic()
    with pytest.raises(SelectionReservationError) as ei:
        await sel.reserve_plan(guild_id=guild, session_id=s2,
                               plan_id="big", items=items)
    dt = time.monotonic() - t0
    assert len(ei.value.blocked) == 500
    assert all(b["reason"] == "blocked_history"
               for b in ei.value.blocked)
    assert dt < 15.0, f"reserve_plan too slow: {dt:.2f}s"


@pytest.mark.asyncio
async def test_reserve_success_path_1k_items(env):
    sel = env["sel"]
    guild = 3000
    sid = await make_session(env["legacy"], guild_id=guild)
    items = [item(i, fp=f"{900000 + i:064x}", qkey=f"big{i}#1")
             for i in range(1, 1001)]
    t0 = time.monotonic()
    r = await sel.reserve_plan(guild_id=guild, session_id=sid,
                               plan_id="bigok", items=items)
    dt = time.monotonic() - t0
    assert len(r.reservation_ids) == 1000
    assert dt < 30.0, f"reserve_plan 1k too slow: {dt:.2f}s"
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_reservations"
        " WHERE session_id=$1 AND state='reserved'", sid)
    assert int(n) == 1000
