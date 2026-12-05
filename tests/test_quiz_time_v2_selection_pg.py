"""PG tests — Quiz Time V2 selection reservations & history (Agent 09).

Real PostgreSQL (pgserver) + real asyncpg pool: advisory-lock
serialization, all-or-nothing reserve, cross-guild isolation,
history window, publish/cancel/uncertain lifecycle, idempotency,
crash recovery, fencing. Mirrors test_quiz_time_v2_session_pg.py
fixture style — no fakes for the store under test.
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
from storage.quiz_time_v2_selection_store import (
    ACTIVE_RESERVATION_STATES,
    QuizTimeV2SelectionStore,
    ReservationConflict,
    ReservationItem,
    SelectionReservationError,
    fp_key,
)

FPV = "qt2-fp/1"


# ----------------------------------------------------------------- fakes


def item(seq: int, *, fp: str, guild_pack: int = 1,
         rev: int = 10, qkey: str | None = None) -> ReservationItem:
    return ReservationItem(
        seq=seq,
        question_key=qkey or f"pack{guild_pack}#q{seq}",
        pack_id=guild_pack, revision_id=rev,
        fingerprint=fp, fingerprint_version=FPV,
        source_identity={"ordinal": seq, "pack_id": guild_pack,
                         "revision_id": rev})


def fps(*n: int) -> list[str]:
    return [f"fp{i:064x}" for i in n]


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
    sel = QuizTimeV2SelectionStore()
    try:
        yield {"pool": pool, "legacy": legacy, "sel": sel}
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


# ------------------------------------------------------------ reserve


@pytest.mark.asyncio
async def test_reserve_plan_basic_and_idempotent(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=100)
    items = [item(i, fp=f"a{i:064x}") for i in range(1, 6)]
    r1 = await sel.reserve_plan(
        guild_id=100, session_id=sid, plan_id="plan-1", items=items)
    assert len(r1.reservation_ids) == 5
    assert r1.fencing_token > 0
    # Idempotent replay — same plan returns same receipt, no dup rows.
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
async def test_reserve_blocked_by_active_reservation(env):
    sel = env["sel"]
    s1 = await make_session(env["legacy"], guild_id=200)
    s2 = await make_session(env["legacy"], guild_id=200)
    shared = f"b{1:064x}"
    await sel.reserve_plan(
        guild_id=200, session_id=s1, plan_id="p1",
        items=[item(1, fp=shared)])
    with pytest.raises(SelectionReservationError) as ei:
        await sel.reserve_plan(
            guild_id=200, session_id=s2, plan_id="p2",
            items=[item(1, fp=shared, qkey="other#1")])
    assert ei.value.blocked[0]["reason"] == "blocked_reservation"
    # All-or-nothing: the second plan inserted nothing.
    rows = await env["pool"].fetch(
        "SELECT count(*) AS c FROM quiz_v2_question_reservations"
        " WHERE session_id=$1", s2)
    assert int(rows[0]["c"]) == 0


@pytest.mark.asyncio
async def test_reserve_blocked_by_history(env):
    sel = env["sel"]
    s1 = await make_session(env["legacy"], guild_id=300)
    fp = f"c{1:064x}"
    await sel.reserve_plan(
        guild_id=300, session_id=s1, plan_id="p1",
        items=[item(1, fp=fp)])
    await sel.confirm_publication(
        session_id=s1, seq=1,
        published_at=datetime.now(timezone.utc))
    s2 = await make_session(env["legacy"], guild_id=300)
    with pytest.raises(SelectionReservationError) as ei:
        await sel.reserve_plan(
            guild_id=300, session_id=s2, plan_id="p2",
            items=[item(1, fp=fp, qkey="again#1")])
    assert ei.value.blocked[0]["reason"] == "blocked_history"


@pytest.mark.asyncio
async def test_history_override_still_blocks_reservation(env):
    sel = env["sel"]
    s1 = await make_session(env["legacy"], guild_id=310)
    fp = f"d{1:064x}"
    await sel.reserve_plan(
        guild_id=310, session_id=s1, plan_id="p1",
        items=[item(1, fp=fp)])
    s2 = await make_session(env["legacy"], guild_id=310)
    with pytest.raises(SelectionReservationError):
        await sel.reserve_plan(
            guild_id=310, session_id=s2, plan_id="p2",
            items=[item(1, fp=fp, qkey="x#1")],
            allow_history_override=True)


@pytest.mark.asyncio
async def test_cross_guild_independence(env):
    sel = env["sel"]
    fp = f"e{1:064x}"
    s1 = await make_session(env["legacy"], guild_id=400)
    s2 = await make_session(env["legacy"], guild_id=401)
    await sel.reserve_plan(
        guild_id=400, session_id=s1, plan_id="p1",
        items=[item(1, fp=fp)])
    # Same fingerprint reservable in another guild.
    r = await sel.reserve_plan(
        guild_id=401, session_id=s2, plan_id="p2",
        items=[item(1, fp=fp)])
    assert len(r.reservation_ids) == 1


@pytest.mark.asyncio
async def test_concurrent_reserve_same_guild_race(env):
    """Two sessions race for the same fingerprint — exactly one wins."""
    sel = env["sel"]
    guild = 500
    s1 = await make_session(env["legacy"], guild_id=guild)
    s2 = await make_session(env["legacy"], guild_id=guild)
    shared = f"f{1:064x}"
    results = await asyncio.gather(
        sel.reserve_plan(guild_id=guild, session_id=s1,
                         plan_id="race1",
                         items=[item(1, fp=shared)]),
        sel.reserve_plan(guild_id=guild, session_id=s2,
                         plan_id="race2",
                         items=[item(1, fp=shared, qkey="r2#1")]),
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
    fp = f"0{1:064x}"
    with pytest.raises(SelectionReservationError) as ei:
        await sel.reserve_plan(
            guild_id=600, session_id=sid, plan_id="dup",
            items=[item(1, fp=fp), item(2, fp=fp, qkey="p#2")])
    assert ei.value.blocked[0]["reason"] == "duplicate_in_plan"


# -------------------------------------------------------- lifecycle


@pytest.mark.asyncio
async def test_confirm_publication_writes_history(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=700)
    fp = f"1{1:064x}"
    r = await sel.reserve_plan(
        guild_id=700, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp)])
    pub_at = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    rec = await sel.confirm_publication(
        reservation_id=r.reservation_ids[0], fencing_token=
        r.fencing_token, published_at=pub_at,
        publication_ref="qt2:sess:q:question:0:1")
    assert rec.already_recorded is False
    assert rec.history_id is not None
    row = await env["pool"].fetchrow(
        "SELECT state, published_at FROM"
        " quiz_v2_question_reservations WHERE id=$1",
        r.reservation_ids[0])
    assert row["state"] == "published"
    assert row["published_at"] == pub_at
    hist = await env["pool"].fetchrow(
        "SELECT published_at, question_fingerprint FROM"
        " quiz_v2_question_history WHERE id=$1", rec.history_id)
    assert hist["question_fingerprint"] == fp
    assert hist["published_at"] == pub_at


@pytest.mark.asyncio
async def test_confirm_idempotent_and_fencing(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=710)
    fp = f"2{1:064x}"
    r = await sel.reserve_plan(
        guild_id=710, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp)])
    pub_at = datetime.now(timezone.utc)
    rec1 = await sel.confirm_publication(
        reservation_id=r.reservation_ids[0],
        fencing_token=r.fencing_token, published_at=pub_at)
    rec2 = await sel.confirm_publication(
        reservation_id=r.reservation_ids[0],
        fencing_token=r.fencing_token, published_at=pub_at)
    assert rec2.already_recorded is True
    assert rec2.history_id == rec1.history_id
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", sid)
    assert int(n) == 1
    with pytest.raises(ReservationConflict):
        await sel.confirm_publication(
            reservation_id=r.reservation_ids[0],
            fencing_token=r.fencing_token + 999,
            published_at=pub_at)


@pytest.mark.asyncio
async def test_release_plan_cancel(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=800)
    r = await sel.reserve_plan(
        guild_id=800, session_id=sid, plan_id="p1",
        items=[item(i, fp=f"3{i:064x}") for i in range(1, 4)])
    n = await sel.release_plan(session_id=sid, reason="cancel")
    assert n == 3
    keys = await sel.active_reservation_keys(guild_id=800)
    assert keys == set()
    # Released fingerprints are reservable again (new session —
    # one plan per session_id is the contract).
    s2 = await make_session(env["legacy"], guild_id=800)
    r2 = await sel.reserve_plan(
        guild_id=800, session_id=s2, plan_id="p2",
        items=[item(1, fp=f"3{1:064x}")])
    assert len(r2.reservation_ids) == 1


@pytest.mark.asyncio
async def test_release_never_touches_published(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=810)
    fp = f"4{1:064x}"
    r = await sel.reserve_plan(
        guild_id=810, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp)])
    await sel.confirm_publication(
        reservation_id=r.reservation_ids[0],
        fencing_token=r.fencing_token,
        published_at=datetime.now(timezone.utc))
    n = await sel.release_plan(session_id=sid, reason="late_cancel")
    assert n == 0
    row = await env["pool"].fetchrow(
        "SELECT state FROM quiz_v2_question_reservations WHERE id=$1",
        r.reservation_ids[0])
    assert row["state"] == "published"


@pytest.mark.asyncio
async def test_uncertain_blocks_until_resolved(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=900)
    fp = f"5{1:064x}"
    r = await sel.reserve_plan(
        guild_id=900, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp)])
    n = await sel.mark_uncertain(
        session_id=sid, reason="publish_timeout")
    assert n == 1
    # Uncertain blocks reselection in same guild.
    s2 = await make_session(env["legacy"], guild_id=900)
    with pytest.raises(SelectionReservationError):
        await sel.reserve_plan(
            guild_id=900, session_id=s2, plan_id="p2",
            items=[item(1, fp=fp, qkey="z#1")])
    # Explicit resolve: never_published with evidence -> released.
    await sel.resolve_uncertain(
        reservation_id=r.reservation_ids[0],
        outcome="never_published",
        evidence={"source": "reconcile", "journal_state": "failed"})
    keys = await sel.active_reservation_keys(guild_id=900)
    assert keys == set()


@pytest.mark.asyncio
async def test_uncertain_resolve_published_writes_history(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=910)
    fp = f"6{1:064x}"
    r = await sel.reserve_plan(
        guild_id=910, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp)])
    await sel.mark_uncertain(session_id=sid, reason="crash_mid_publish")
    pub_at = datetime.now(timezone.utc)
    await sel.resolve_uncertain(
        reservation_id=r.reservation_ids[0], outcome="published",
        evidence={"published_at": pub_at,
                  "publication_ref": "msg:123"})
    hist = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", sid)
    assert int(hist) == 1
    row = await env["pool"].fetchrow(
        "SELECT state FROM quiz_v2_question_reservations WHERE id=$1",
        r.reservation_ids[0])
    assert row["state"] == "published"


@pytest.mark.asyncio
async def test_resolve_requires_evidence(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=920)
    r = await sel.reserve_plan(
        guild_id=920, session_id=sid, plan_id="p1",
        items=[item(1, fp=f"7{1:064x}")])
    await sel.mark_uncertain(session_id=sid, reason="x")
    with pytest.raises(ReservationConflict):
        await sel.resolve_uncertain(
            reservation_id=r.reservation_ids[0],
            outcome="never_published", evidence={})


# -------------------------------------------------------- recovery


@pytest.mark.asyncio
async def test_reconcile_terminal_session_releases_reserved(env):
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=1000,
                             state="finished")
    await sel.reserve_plan(
        guild_id=1000, session_id=sid, plan_id="p1",
        items=[item(1, fp=f"8{1:064x}"), item(2, fp=f"8{2:064x}")])
    rep = await sel.reconcile_session_reservations(sid)
    assert rep.released == 2
    assert rep.session_state == "finished"
    assert await sel.active_reservation_keys(guild_id=1000) == set()


@pytest.mark.asyncio
async def test_reconcile_keeps_uncertain_and_live_session(env):
    sel = env["sel"]
    # Live session: nothing released even if 'reserved' is stale.
    sid = await make_session(env["legacy"], guild_id=1010,
                             state="running")
    await sel.reserve_plan(
        guild_id=1010, session_id=sid, plan_id="p1",
        items=[item(1, fp=f"9{1:064x}")])
    rep = await sel.reconcile_session_reservations(sid)
    assert rep.released == 0
    # Uncertain survives reconcile on terminal session.
    sid2 = await make_session(env["legacy"], guild_id=1010,
                              state="cancelled")
    r2 = await sel.reserve_plan(
        guild_id=1010, session_id=sid2, plan_id="p2",
        items=[item(1, fp=f"9{9:064x}")])
    await sel.mark_uncertain(session_id=sid2, reason="lost")
    rep2 = await sel.reconcile_session_reservations(sid2)
    assert rep2.released == 0
    assert rep2.still_uncertain == 1


@pytest.mark.asyncio
async def test_history_window_cutoff(env):
    """published_at older than window does not block; inside does."""
    sel = env["sel"]
    guild = 1100
    old_fp = f"a{1:064x}"
    new_fp = f"a{2:064x}"
    sid = await make_session(env["legacy"], guild_id=guild)
    # Seed history directly with controlled timestamps.
    await env["pool"].execute(
        """
        INSERT INTO quiz_v2_question_history
            (guild_id, session_id, publication_seq, pack_id,
             revision_id, question_key, fingerprint_version,
             question_fingerprint, source_identity, published_at)
        VALUES ($1,$2,0,1,10,'old#1',$3,$4,'{}',
                now() - interval '40 days'),
               ($1,$2,1,1,10,'new#1',$3,$5,'{}', now())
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
    fp = f"b{1:064x}"
    sids = [await make_session(env["legacy"], guild_id=guild)
            for _ in range(2)]
    for i, sid in enumerate(sids):
        await env["pool"].execute(
            """
            INSERT INTO quiz_v2_question_history
                (guild_id, session_id, publication_seq, pack_id,
                 revision_id, question_key, fingerprint_version,
                 question_fingerprint, source_identity, published_at)
            VALUES ($1,$2,$3,1,10,$4,$5,$6,'{}', now())
            """,
            guild, sid, i, f"q{i}#1", FPV, fp)
    hits = await sel.history_status(
        guild_id=guild, fingerprint_keys=[fp_key(FPV, fp)])
    assert hits[fp_key(FPV, fp)]["publish_count"] == 2


@pytest.mark.asyncio
async def test_active_reservation_keys_and_duplicate_groups(env):
    sel = env["sel"]
    guild = 1200
    sid = await make_session(env["legacy"], guild_id=guild)
    await sel.reserve_plan(
        guild_id=guild, session_id=sid, plan_id="p1",
        items=[item(1, fp=f"c{1:064x}")])
    keys = await sel.active_reservation_keys(guild_id=guild)
    assert keys == {fp_key(FPV, f"c{1:064x}")}
    # Registry upsert happened at reserve time.
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_fingerprints"
        " WHERE guild_id=$1", guild)
    assert int(n) == 1


# ------------------------------------------------------------- perf


@pytest.mark.asyncio
async def test_bounded_queries_5k_history_20k_pool(env):
    """Benchmark-ish: history_status over 5k fingerprints and
    reserve_plan validation scale — bounded queries, no N+1."""
    sel = env["sel"]
    guild = 2000
    # Seed 5k history rows in one statement.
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

    # reserve_plan with 500 items against the 5k history — the
    # blocked check must fail fast with reasons, not per-row queries.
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
    """Successful all-or-nothing reserve of 1000 items — single
    transaction, bounded queries (history lookup chunked)."""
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
