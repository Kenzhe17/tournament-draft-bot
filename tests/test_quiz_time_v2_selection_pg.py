"""PG tests — Quiz Time V2 selection reservations & history (Agent 09,
final integration hardening).

Real PostgreSQL (pgserver) + real asyncpg pool + the REAL V2 publish
protocol (``quiz_v2_publish_events`` / ``_msgs`` / ``_journal`` /
``quiz_v2_session_revisions`` pins via ``QuizTimeV2Store`` methods —
no simplified mock schemas). Covers: plan-identity idempotency,
tx-aware confirm/intent, EXACT publication evidence binding,
verified never_published fencing (cancelled | failed+terminal,
per-message states, late receipts, partial exposure), enforced
transitions + fencing, publication-identity history idempotency,
same-delivery dedupe, crash boundaries, concurrency, cross-guild,
cutoff, benchmarks.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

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


async def make_pack_rev(env, guild_id: int,
                        *, status: str = "approved"
                        ) -> tuple[int, int]:
    """Real quiz_packs + quiz_v2_revisions rows — the FK chain
    required by session pins, publish journal and asset scoping."""
    pool = env["pool"]
    pack_id = int(await pool.fetchval(
        "INSERT INTO quiz_packs (guild_id, name, zip_sha256, status)"
        " VALUES ($1,$2,$3,$4) RETURNING id",
        guild_id, f"pack-{uuid.uuid4().hex[:8]}",
        uuid.uuid4().hex, status))
    rev_id = int(await pool.fetchval(
        """
        INSERT INTO quiz_v2_revisions
            (pack_id, revision, source_format, source_digest,
             ir_schema_version, ir, compat_status)
        VALUES ($1,1,'siq5',$2,'quiz-time-v2.ir/1','{}'::jsonb,
                'supported')
        RETURNING id
        """, pack_id, uuid.uuid4().hex))
    return pack_id, rev_id


async def pin_revision(env, sid: str, pack_id: int, rev_id: int
                       ) -> None:
    await env["v2"].pin_session_revision(sid, pack_id, rev_id)


async def reservation_row(pool, reservation_id: int) -> dict:
    return dict(await pool.fetchrow(
        "SELECT * FROM quiz_v2_question_reservations WHERE id=$1",
        reservation_id))


class Q:
    """A reserved question wired to REAL pack/revision/pin/round."""

    def __init__(self, *, sid, round_id, pack_id, rev_id, it, receipt):
        self.sid = sid
        self.round_id = round_id
        self.pack_id = pack_id
        self.rev_id = rev_id
        self.item = it
        self.receipt = receipt

    @property
    def rid(self) -> int:
        return self.receipt.reservation_ids[0]

    @property
    def ft(self) -> int:
        return self.receipt.fencing_token

    @property
    def ikey(self) -> str:
        return f"ik-{self.sid[:8]}-{self.item.seq}"


async def setup_question(env, *, guild_id: int, fpx: str,
                         qkey: str | None = None,
                         state: str = "running",
                         plan_id: str = "p1",
                         extra_items: list | None = None
                         ) -> Q:
    """Session + round + real pack/revision + pin + reserved item."""
    sel = env["sel"]
    sid = await make_session(env["legacy"], guild_id=guild_id,
                             state=state)
    rid_round = await make_round(env["legacy"], sid)
    pack_id, rev_id = await make_pack_rev(env, guild_id)
    await pin_revision(env, sid, pack_id, rev_id)
    it = ReservationItem(
        seq=1, question_key=qkey or f"{pack_id}#q1",
        pack_id=pack_id, revision_id=rev_id, fingerprint=fpx,
        fingerprint_version=FPV,
        source_identity={"ordinal": 1, "pack_id": pack_id,
                         "revision_id": rev_id})
    items = [it] + list(extra_items or [])
    r = await sel.reserve_plan(
        guild_id=guild_id, session_id=sid, plan_id=plan_id,
        items=items)
    return Q(sid=sid, round_id=rid_round, pack_id=pack_id,
             rev_id=rev_id, it=it, receipt=r)


async def ev_intent(env, q: Q, ikey: str, *,
                    ordinals=(0,), step_seq: int | None = None,
                    revision_id: int | None = None,
                    question_key: str | None = None) -> dict:
    """Durable publish-event intent (REAL V2 protocol, step 1)."""
    return await env["v2"].record_publish_intent(
        session_id=q.sid, round_id=q.round_id, idempotency_key=ikey,
        question_key=question_key or q.item.question_key,
        phase_kind="question", phase_index=0,
        step_seq=step_seq if step_seq is not None else q.item.seq,
        generation=1,
        revision_id=revision_id if revision_id is not None
        else q.rev_id,
        message_ordinals=list(ordinals))


async def sel_intent(env, q: Q, ikey: str) -> None:
    """Reservation intent (reserved -> publishing) — AFTER the
    publish-event intent, the required composition order."""
    await env["sel"].record_publish_intent(
        reservation_id=q.rid, fencing_token=q.ft, publish_ref=ikey)


async def ev_send_all(env, ikey: str, ordinals=(0,), *,
                      message_id: int = 4242) -> dict:
    """Claim step + every ordinal + receipts -> event 'published'
    and quiz_v2_publish_journal row (atomic, REAL protocol)."""
    v2 = env["v2"]
    assert await v2.mark_publish_sending(ikey) is not None
    for o in ordinals:
        assert await v2.claim_publish_message(ikey, o) is not None
    await v2.record_publish_receipts(
        ikey, [{"ordinal": o, "message_id": message_id + int(o),
                "channel_id": 1} for o in ordinals])
    return await v2.publish_event(ikey)


async def publish_fully(env, q: Q, ikey: str | None = None,
                        *, ordinals=(0,)) -> str:
    """Full happy path: event intent -> reservation intent -> send
    -> receipts. Returns the idempotency key."""
    ikey = ikey or q.ikey
    await ev_intent(env, q, ikey, ordinals=ordinals)
    await sel_intent(env, q, ikey)
    ev = await ev_send_all(env, ikey, ordinals=ordinals)
    assert ev["state"] == "published", ev["state"]
    return ikey


async def confirm(env, q: Q, ikey: str, *,
                  publication_seq: int = 0,
                  publication_ref: str | None = None,
                  evidence: dict | None = None) -> object:
    return await env["sel"].confirm_publication(
        reservation_id=q.rid, fencing_token=q.ft,
        publication_seq=publication_seq,
        publication_ref=(publication_ref if publication_ref is not None
                         else ikey),
        evidence=evidence)


async def journal_row(env, q: Q, ikey: str) -> dict | None:
    return await env["pool"].fetchrow(
        "SELECT * FROM quiz_v2_publish_journal"
        " WHERE session_id=$1 AND idempotency_key=$2",
        q.sid, ikey)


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
    with pytest.raises(SelectionReservationError) as e1:
        await sel.reserve_plan(
            guild_id=110, session_id=sid, plan_id="p",
            items=[item(1, fp=fp(2999), qkey="other#1")])
    assert e1.value.plan_error == "conflicting_retry"
    items2 = [item(1, fp=fp(2002)), item(2, fp=fp(2003))]
    sid2 = await make_session(env["legacy"], guild_id=110)
    await sel.reserve_plan(guild_id=110, session_id=sid2,
                           plan_id="p2", items=items2)
    with pytest.raises(SelectionReservationError):
        await sel.reserve_plan(
            guild_id=110, session_id=sid2, plan_id="p2",
            items=[items2[1], items2[0]])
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
    # History row inserted directly — this test isolates reserve
    # blocking, not the confirm path.
    await env["pool"].execute(
        """
        INSERT INTO quiz_v2_question_history
            (guild_id, session_id, publication_seq, pack_id,
             revision_id, question_key, fingerprint_version,
             question_fingerprint, source_identity, published_at)
        VALUES ($1,$2,0,1,10,'hist#1',$3,$4,'{}'::jsonb, now())
        """, 300, s1, FPV, fp(5001))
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
    with pytest.raises(ReservationConflict):
        await sel.confirm_publication(
            reservation_id=r.reservation_ids[0],
            fencing_token=r.fencing_token + 1,
            published_at=datetime.now(timezone.utc))
    with pytest.raises(ReservationConflict):
        await sel.release_plan(session_id=sid, plan_id="p1",
                               fencing_token=r.fencing_token + 1)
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
    """Full REAL protocol: intent -> reservation intent -> send ->
    receipts -> confirm. published_at comes from the durable
    publish_journal, not the caller."""
    q = await setup_question(env, guild_id=700, fpx=fp(11001))
    ikey = await publish_fully(env, q)
    rec = await confirm(env, q, ikey)
    assert rec.already_recorded is False
    assert rec.history_id is not None
    row = await reservation_row(env["pool"], q.rid)
    assert row["state"] == "published"
    j = await journal_row(env, q, ikey)
    assert j is not None
    hist = await env["pool"].fetchrow(
        "SELECT published_at, question_fingerprint, publication_ref,"
        " round_id FROM quiz_v2_question_history WHERE id=$1",
        rec.history_id)
    assert hist["question_fingerprint"] == fp(11001)
    assert hist["publication_ref"] == ikey
    assert str(hist["round_id"]) == str(q.round_id)
    # Durable timestamp = journal confirmed time.
    assert hist["published_at"] == j["published_at"]
    assert row["published_at"] == j["published_at"]


@pytest.mark.asyncio
async def test_p0_confirm_requires_verified_publication(env):
    """P0 confirm path: 'reserved' confirm WITHOUT durable evidence
    is rejected; arbitrary published_at/publication_ref cannot
    substitute; empty publication_ref impossible on verified path."""
    q = await setup_question(env, guild_id=701, fpx=fp(11050))
    # reserved + arbitrary confirm -> rejected.
    with pytest.raises(ReservationConflict) as e:
        await env["sel"].confirm_publication(
            reservation_id=q.rid, fencing_token=q.ft,
            published_at=datetime.now(timezone.utc),
            publication_ref="made-up")
    assert "confirm_requires_verified_publication" in str(e.value)
    # reserved + evidence pointing at nonexistent event -> rejected.
    with pytest.raises(ReservationConflict):
        await env["sel"].confirm_publication(
            reservation_id=q.rid, fencing_token=q.ft,
            evidence={"idempotency_key": "no-such-event"})
    # Event exists but NOT visible (still 'intent') -> rejected.
    await ev_intent(env, q, q.ikey)
    await sel_intent(env, q, q.ikey)
    with pytest.raises(ReservationConflict) as e2:
        await env["sel"].confirm_publication(
            reservation_id=q.rid, fencing_token=q.ft,
            publication_ref=q.ikey)
    assert "confirm_requires_visible_publication" in str(e2.value)
    # publication_ref diverging from the delivery key -> conflict.
    await env["v2"].mark_publish_sending(q.ikey)
    await env["v2"].claim_publish_message(q.ikey, 0)
    await env["v2"].record_message_receipt(
        q.ikey, 0, message_id=1, channel_id=1)
    with pytest.raises(ReservationConflict) as e3:
        await env["sel"].confirm_publication(
            reservation_id=q.rid, fencing_token=q.ft,
            publication_ref="different-ref")
    assert "conflicting_publication_ref" in str(e3.value)
    # Correct confirm now succeeds.
    rec = await env["sel"].confirm_publication(
        reservation_id=q.rid, fencing_token=q.ft,
        publication_ref=q.ikey)
    assert rec.already_recorded is False


@pytest.mark.asyncio
async def test_p0_intent_requires_real_event(env):
    """Reservation intent binds publish_ref to a durable event —
    bogus refs and terminal events are rejected."""
    q = await setup_question(env, guild_id=702, fpx=fp(11060))
    with pytest.raises(ReservationConflict) as e:
        await env["sel"].record_publish_intent(
            reservation_id=q.rid, fencing_token=q.ft,
            publish_ref="bogus-key")
    assert "publish_event_not_found" in str(e.value)
    # Empty publish_ref rejected.
    with pytest.raises(ReservationConflict) as e2:
        await env["sel"].record_publish_intent(
            reservation_id=q.rid, fencing_token=q.ft,
            publish_ref="")
    assert "publish_ref_required" in str(e2.value)
    # Event for a DIFFERENT question -> identity mismatch.
    await ev_intent(env, q, q.ikey, question_key="other#q")
    with pytest.raises(ReservationConflict) as e3:
        await env["sel"].record_publish_intent(
            reservation_id=q.rid, fencing_token=q.ft,
            publish_ref=q.ikey)
    assert "identity_mismatch" in str(e3.value)


@pytest.mark.asyncio
async def test_p0_exact_evidence_binding(env):
    """_load_delivery exact association: wrong revision on the event
    and missing session pin are rejected at intent/confirm."""
    sel = env["sel"]
    # Event pinned to a DIFFERENT revision -> rejected at intent.
    q = await setup_question(env, guild_id=703, fpx=fp(11070))
    _, other_rev = await make_pack_rev(env, 703)
    await ev_intent(env, q, q.ikey, revision_id=other_rev)
    with pytest.raises(ReservationConflict) as e:
        await sel_intent(env, q, q.ikey)
    assert "revision_mismatch" in str(e.value)
    # Missing session pin: reservation for an unpinned pack still
    # reserves, but confirm fails session_pin_missing.
    sid2 = await make_session(env["legacy"], guild_id=703)
    rid2 = await make_round(env["legacy"], sid2)
    pack2, rev2 = await make_pack_rev(env, 703)
    it2 = ReservationItem(
        seq=1, question_key=f"{pack2}#q1", pack_id=pack2,
        revision_id=rev2, fingerprint=fp(11071),
        fingerprint_version=FPV, source_identity={})
    r2 = await sel.reserve_plan(
        guild_id=703, session_id=sid2, plan_id="p2", items=[it2])
    ikey2 = f"ik-{sid2[:8]}-1"
    await env["v2"].record_publish_intent(
        session_id=sid2, round_id=rid2, idempotency_key=ikey2,
        question_key=it2.question_key, phase_kind="question",
        step_seq=1, revision_id=rev2, message_ordinals=[0])
    await sel.record_publish_intent(
        reservation_id=r2.reservation_ids[0],
        fencing_token=r2.fencing_token, publish_ref=ikey2)
    await env["v2"].mark_publish_sending(ikey2)
    await env["v2"].claim_publish_message(ikey2, 0)
    await env["v2"].record_message_receipt(
        ikey2, 0, message_id=2, channel_id=1)
    with pytest.raises(ReservationConflict) as e2:
        await sel.confirm_publication(
            reservation_id=r2.reservation_ids[0],
            fencing_token=r2.fencing_token, publication_ref=ikey2)
    assert "session_pin_missing" in str(e2.value)


@pytest.mark.asyncio
async def test_p05_history_identity_and_conflicts(env):
    """Publication identity = (session, pack, revision, qkey, seq).
    Same key different pack/revision -> distinct rows; publication_ref
    canonicalized to the delivery idempotency key; conflicting ref
    -> explicit error; original timestamp kept."""
    sel = env["sel"]
    guild = 705
    sid = await make_session(env["legacy"], guild_id=guild)
    rid_round = await make_round(env["legacy"], sid)
    pack_a, rev_a = await make_pack_rev(env, guild)
    pack_b, rev_b = await make_pack_rev(env, guild)
    await pin_revision(env, sid, pack_a, rev_a)
    await pin_revision(env, sid, pack_b, rev_b)
    it_a = ReservationItem(
        seq=1, question_key="shared#1", pack_id=pack_a,
        revision_id=rev_a, fingerprint=fp(11011),
        fingerprint_version=FPV, source_identity={})
    it_b = ReservationItem(
        seq=2, question_key="shared#1", pack_id=pack_b,
        revision_id=rev_b, fingerprint=fp(11012),
        fingerprint_version=FPV, source_identity={})
    r = await sel.reserve_plan(guild_id=guild, session_id=sid,
                               plan_id="p", items=[it_a, it_b])
    qa = Q(sid=sid, round_id=rid_round, pack_id=pack_a, rev_id=rev_a,
           it=it_a, receipt=r)
    qb = Q(sid=sid, round_id=rid_round, pack_id=pack_b, rev_id=rev_b,
           it=it_b, receipt=r)
    # Publish both through the real protocol (distinct step_seq).
    ik_a = f"ik-{sid[:8]}-a"
    ik_b = f"ik-{sid[:8]}-b"
    await ev_intent(env, qa, ik_a, step_seq=1)
    await sel.record_publish_intent(
        reservation_id=r.reservation_ids[0],
        fencing_token=r.fencing_token, publish_ref=ik_a)
    await ev_send_all(env, ik_a)
    await ev_intent(env, qb, ik_b, step_seq=2)
    await env["sel"].record_publish_intent(
        reservation_id=r.reservation_ids[1],
        fencing_token=r.fencing_token, publish_ref=ik_b)
    await ev_send_all(env, ik_b)
    await sel.confirm_publication(
        reservation_id=r.reservation_ids[0],
        fencing_token=r.fencing_token, publication_ref=ik_a)
    await sel.confirm_publication(
        reservation_id=r.reservation_ids[1],
        fencing_token=r.fencing_token, publication_ref=ik_b)
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1 AND question_key='shared#1'", sid)
    assert int(n) == 2
    # Conflicting ref on same publication identity -> conflict,
    # original row/timestamp preserved.
    with pytest.raises(ReservationConflict) as e:
        await sel.confirm_publication(
            reservation_id=r.reservation_ids[0],
            fencing_token=r.fencing_token,
            publication_ref="ref-DIFFERENT")
    assert "conflicting_publication_ref" in str(e.value)
    row = await env["pool"].fetchrow(
        "SELECT published_at, publication_ref FROM"
        " quiz_v2_question_history WHERE session_id=$1"
        " AND pack_id=$2 AND question_key='shared#1'",
        sid, pack_a)
    assert row["publication_ref"] == ik_a
    # Same ref retry -> idempotent.
    rec = await sel.confirm_publication(
        reservation_id=r.reservation_ids[0],
        fencing_token=r.fencing_token, publication_ref=ik_a)
    assert rec.already_recorded is True


@pytest.mark.asyncio
async def test_p05_same_delivery_seq_dedupe(env):
    """P0.5/final: the SAME Discord delivery (same idempotency key)
    can never create duplicate history — a new publication_seq on
    the same delivery returns the original row."""
    q = await setup_question(env, guild_id=706, fpx=fp(11020))
    ikey = await publish_fully(env, q)
    rec1 = await confirm(env, q, ikey, publication_seq=0)
    assert rec1.already_recorded is False
    # Retry claiming a DIFFERENT publication_seq for the SAME
    # delivery -> dedupe, no second row, original timestamp kept.
    rec2 = await confirm(env, q, ikey, publication_seq=7)
    assert rec2.already_recorded is True
    assert rec2.history_id == rec1.history_id
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", q.sid)
    assert int(n) == 1


@pytest.mark.asyncio
async def test_p05_repost_new_delivery_records_separately(env):
    """A genuinely NEW publication (new idempotency key/generation,
    alternate_delivery evidence) IS a distinct exposure -> new
    history row under a new publication_seq."""
    q = await setup_question(env, guild_id=707, fpx=fp(11030))
    ik1 = await publish_fully(env, q)
    rec1 = await confirm(env, q, ik1, publication_seq=0)
    # Second delivery: new publish event (new ikey, new step_seq),
    # same pinned question/revision — a real repost.
    ik2 = f"{q.ikey}-repost"
    await ev_intent(env, q, ik2, step_seq=q.item.seq + 100)
    await env["v2"].mark_publish_sending(ik2)
    await env["v2"].claim_publish_message(ik2, 0)
    await env["v2"].record_message_receipt(
        ik2, 0, message_id=9999, channel_id=1)
    rec2 = await env["sel"].confirm_publication(
        reservation_id=q.rid, fencing_token=q.ft,
        publication_seq=1, publication_ref=ik2,
        evidence={"idempotency_key": ik2,
                  "alternate_delivery": True})
    assert rec2.already_recorded is False
    assert rec2.history_id != rec1.history_id
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", q.sid)
    assert int(n) == 2
    # Without the explicit alternate_delivery flag the diverging
    # ref is rejected (publish_ref binding preserved).
    ik3 = f"{q.ikey}-repost2"
    await ev_intent(env, q, ik3, step_seq=q.item.seq + 200)
    await env["v2"].mark_publish_sending(ik3)
    await env["v2"].claim_publish_message(ik3, 0)
    await env["v2"].record_message_receipt(
        ik3, 0, message_id=9998, channel_id=1)
    with pytest.raises(ReservationConflict) as e:
        await env["sel"].confirm_publication(
            reservation_id=q.rid, fencing_token=q.ft,
            publication_seq=2, publication_ref=ik3,
            evidence={"idempotency_key": ik3})
    assert "publish_ref_mismatch" in str(e.value)


@pytest.mark.asyncio
async def test_confirm_idempotent_and_fencing(env):
    q = await setup_question(env, guild_id=710, fpx=fp(12001))
    ikey = await publish_fully(env, q)
    rec1 = await confirm(env, q, ikey)
    rec2 = await confirm(env, q, ikey)
    assert rec2.already_recorded is True
    assert rec2.history_id == rec1.history_id
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", q.sid)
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
    guild = 810
    sid = await make_session(env["legacy"], guild_id=guild)
    rid_round = await make_round(env["legacy"], sid)
    pack_id, rev_id = await make_pack_rev(env, guild)
    await pin_revision(env, sid, pack_id, rev_id)
    items = [
        ReservationItem(seq=i, question_key=f"{pack_id}#q{i}",
                        pack_id=pack_id, revision_id=rev_id,
                        fingerprint=fp(14000 + i),
                        fingerprint_version=FPV,
                        source_identity={})
        for i in (1, 2, 3)]
    r = await sel.reserve_plan(guild_id=guild, session_id=sid,
                               plan_id="p1", items=items)
    ft = r.fencing_token
    # seq1 -> published via real protocol.
    ik1 = f"ik-{sid[:8]}-1"
    await ev_intent(env, SimpleNamespace(
        sid=sid, round_id=rid_round, rev_id=rev_id,
        item=SimpleNamespace(question_key=f"{pack_id}#q1", seq=1)),
        ik1, step_seq=1)
    await sel.record_publish_intent(
        reservation_id=r.reservation_ids[0], fencing_token=ft,
        publish_ref=ik1)
    await ev_send_all(env, ik1)
    await sel.confirm_publication(
        reservation_id=r.reservation_ids[0], fencing_token=ft,
        publication_ref=ik1)
    # seq2 -> publishing (intent only, send never happened).
    ik2 = f"ik-{sid[:8]}-2"
    await ev_intent(env, SimpleNamespace(
        sid=sid, round_id=rid_round, rev_id=rev_id,
        item=SimpleNamespace(question_key=f"{pack_id}#q2", seq=2)),
        ik2, step_seq=2)
    await sel.record_publish_intent(
        reservation_id=r.reservation_ids[1], fencing_token=ft,
        publish_ref=ik2)
    # seq3 -> uncertain.
    await sel.mark_uncertain(
        reservation_id=r.reservation_ids[2], fencing_token=ft,
        reason="timeout")
    n = await sel.release_plan(session_id=sid, plan_id="p1",
                               fencing_token=ft, reason="cancel")
    assert n == 0
    states = [(await reservation_row(env["pool"], rid))["state"]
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
    guild = 900
    sid = await make_session(env["legacy"], guild_id=guild,
                             state="running")
    rid_round = await make_round(env["legacy"], sid)
    pack_id, rev_id = await make_pack_rev(env, guild)
    await pin_revision(env, sid, pack_id, rev_id)
    it = ReservationItem(
        seq=1, question_key=f"{pack_id}#q1", pack_id=pack_id,
        revision_id=rev_id, fingerprint=fp(15001),
        fingerprint_version=FPV, source_identity={})
    r = await sel.reserve_plan(guild_id=guild, session_id=sid,
                               plan_id="p1", items=[it])
    rid = r.reservation_ids[0]
    ikey = f"ik-{sid[:8]}-c2"
    await ev_intent(env, SimpleNamespace(
        sid=sid, round_id=rid_round, rev_id=rev_id,
        item=SimpleNamespace(question_key=it.question_key, seq=1)),
        ikey, step_seq=1)
    await sel.record_publish_intent(
        reservation_id=rid, fencing_token=r.fencing_token,
        publish_ref=ikey)
    assert (await reservation_row(env["pool"], rid))["state"] == \
        "publishing"
    rep = await sel.reconcile_session_reservations(sid)
    assert rep.released == 0 and rep.still_publishing == 1
    await env["legacy"].update_session(sid, state="failed")
    rep2 = await sel.reconcile_session_reservations(sid)
    assert rep2.released == 0 and rep2.still_publishing == 1
    assert fp_key(FPV, fp(15001)) in \
        await sel.active_reservation_keys(guild_id=guild)


@pytest.mark.asyncio
async def test_crash_boundary_unknown_send_stays_uncertain(env):
    """Boundary 3: ambiguous send -> msg/event 'unknown';
    never_published REJECTED (unproven), published REJECTED
    (in-flight/unknown msgs), reservation stays blocked."""
    sel = env["sel"]
    guild = 901
    q = await setup_question(env, guild_id=guild, fpx=fp(15011))
    ikey = q.ikey
    await ev_intent(env, q, ikey)
    await sel_intent(env, q, ikey)
    await env["v2"].mark_publish_sending(ikey)
    await env["v2"].claim_publish_message(ikey, 0)
    await env["v2"].record_message_failure(
        ikey, 0, "timeout", ambiguous=True)
    ev = await env["v2"].publish_event(ikey)
    assert ev["state"] == "unknown"
    await sel.mark_uncertain(
        reservation_id=q.rid, fencing_token=q.ft,
        reason="send_timeout")
    with pytest.raises(ReservationConflict) as e:
        await sel.resolve_uncertain(
            reservation_id=q.rid, fencing_token=q.ft,
            outcome="never_published",
            evidence={"idempotency_key": ikey})
    assert "never_published_unverified" in str(e.value)
    with pytest.raises(ReservationConflict):
        await sel.resolve_uncertain(
            reservation_id=q.rid, fencing_token=q.ft,
            outcome="published",
            evidence={"idempotency_key": ikey})
    assert (await reservation_row(env["pool"], q.rid))["state"] == \
        "uncertain"
    s2 = await make_session(env["legacy"], guild_id=guild)
    with pytest.raises(SelectionReservationError):
        await sel.reserve_plan(
            guild_id=guild, session_id=s2, plan_id="p2",
            items=[item(1, fp=fp(15011), qkey="z#1")])


@pytest.mark.asyncio
async def test_crash_boundary_receipt_then_confirm(env):
    """Boundaries 4-5: receipt+journal committed, confirm crashed.
    'uncertain' resolves 'published' via verified durable evidence —
    history exactly once, durable journal timestamp."""
    sel = env["sel"]
    guild = 902
    q = await setup_question(env, guild_id=guild, fpx=fp(15021))
    ikey = q.ikey
    await ev_intent(env, q, ikey)
    await sel_intent(env, q, ikey)
    await env["v2"].mark_publish_sending(ikey)
    await env["v2"].claim_publish_message(ikey, 0)
    await env["v2"].record_message_receipt(
        ikey, 0, message_id=31337, channel_id=1)
    ev = await env["v2"].publish_event(ikey)
    assert ev["state"] == "published"
    # Crash before confirm -> uncertain.
    await sel.mark_uncertain(
        reservation_id=q.rid, fencing_token=q.ft,
        reason="crash_after_receipt")
    await sel.resolve_uncertain(
        reservation_id=q.rid, fencing_token=q.ft,
        outcome="published",
        evidence={"idempotency_key": ikey})
    row = await reservation_row(env["pool"], q.rid)
    assert row["state"] == "published"
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", q.sid)
    assert int(n) == 1
    j = await journal_row(env, q, ikey)
    hist = await env["pool"].fetchrow(
        "SELECT published_at FROM quiz_v2_question_history"
        " WHERE session_id=$1", q.sid)
    assert hist["published_at"] == j["published_at"]
    with pytest.raises(ReservationConflict):
        await sel.resolve_uncertain(
            reservation_id=q.rid, fencing_token=q.ft,
            outcome="published",
            evidence={"idempotency_key": ikey})


@pytest.mark.asyncio
async def test_p0_never_published_requires_fence(env):
    """P0 failed/cancelled semantics: 'failed' alone is NOT proof —
    it is retryable. never_published requires a FENCED event:
    'cancelled' (protocol-terminal) or 'failed' + terminal
    session/round; plus every msg proven-unsent, no journal,
    no message_id."""
    sel = env["sel"]
    guild = 903
    # --- failed + LIVE session -> rejected (retry still possible).
    q1 = await setup_question(env, guild_id=guild, fpx=fp(15030))
    ik1 = q1.ikey
    await ev_intent(env, q1, ik1)
    await sel_intent(env, q1, ik1)
    await env["v2"].mark_publish_sending(ik1)
    await env["v2"].claim_publish_message(ik1, 0)
    await env["v2"].record_message_failure(
        ik1, 0, "discord_4xx", ambiguous=False)
    ev1 = await env["v2"].publish_event(ik1)
    assert ev1["state"] == "failed"
    await sel.mark_uncertain(
        reservation_id=q1.rid, fencing_token=q1.ft, reason="x")
    with pytest.raises(ReservationConflict) as e:
        await sel.resolve_uncertain(
            reservation_id=q1.rid, fencing_token=q1.ft,
            outcome="never_published",
            evidence={"idempotency_key": ik1})
    assert "never_published_unverified" in str(e.value)
    # --- same 'failed' event + TERMINAL session -> fenced -> release.
    await env["legacy"].update_session(q1.sid, state="failed")
    await sel.resolve_uncertain(
        reservation_id=q1.rid, fencing_token=q1.ft,
        outcome="never_published",
        evidence={"idempotency_key": ik1})
    assert (await reservation_row(env["pool"], q1.rid))["state"] == \
        "released"
    # --- 'cancelled' is protocol-terminal -> fenced even live.
    q2 = await setup_question(env, guild_id=guild, fpx=fp(15031))
    ik2 = q2.ikey
    await ev_intent(env, q2, ik2)
    await sel_intent(env, q2, ik2)
    await env["v2"].cancel_publish_event(ik2, "organizer_cancel")
    ev2 = await env["v2"].publish_event(ik2)
    assert ev2["state"] == "cancelled"
    await sel.mark_uncertain(
        reservation_id=q2.rid, fencing_token=q2.ft, reason="x")
    await sel.resolve_uncertain(
        reservation_id=q2.rid, fencing_token=q2.ft,
        outcome="never_published",
        evidence={"idempotency_key": ik2})
    assert (await reservation_row(env["pool"], q2.rid))["state"] == \
        "released"


@pytest.mark.asyncio
async def test_p0_late_receipt_is_exposure(env):
    """P0: a 'cancelled' event with a LATE published receipt proves
    visibility — never_published rejected, 'published' outcome
    records history (partial exposure counts)."""
    sel = env["sel"]
    guild = 904
    q = await setup_question(env, guild_id=guild, fpx=fp(15040))
    ikey = q.ikey
    await ev_intent(env, q, ikey)
    await sel_intent(env, q, ikey)
    # Send ambiguous -> cancel -> LATE receipt lands as evidence.
    await env["v2"].mark_publish_sending(ikey)
    await env["v2"].claim_publish_message(ikey, 0)
    await env["v2"].cancel_publish_event(ikey, "cancelled_mid_send")
    await env["v2"].record_message_receipt(
        ikey, 0, message_id=777001, channel_id=1)
    ev = await env["v2"].publish_event(ikey)
    assert ev["state"] == "cancelled"
    assert ev["messages"][0]["state"] == "published"
    assert ev["messages"][0]["late"] is True
    await sel.mark_uncertain(
        reservation_id=q.rid, fencing_token=q.ft, reason="x")
    with pytest.raises(ReservationConflict):
        await sel.resolve_uncertain(
            reservation_id=q.rid, fencing_token=q.ft,
            outcome="never_published",
            evidence={"idempotency_key": ikey})
    await sel.resolve_uncertain(
        reservation_id=q.rid, fencing_token=q.ft,
        outcome="published",
        evidence={"idempotency_key": ikey})
    row = await reservation_row(env["pool"], q.rid)
    assert row["state"] == "published"
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", q.sid)
    assert int(n) == 1


@pytest.mark.asyncio
async def test_p0_partial_event_counts_as_exposure(env):
    """'partial' publication (some msgs published, some failed) —
    visibility proven -> 'published' outcome writes history;
    never_published rejected."""
    sel = env["sel"]
    guild = 905
    q = await setup_question(env, guild_id=guild, fpx=fp(15050))
    ikey = q.ikey
    await ev_intent(env, q, ikey, ordinals=(0, 1))
    await sel_intent(env, q, ikey)
    await env["v2"].mark_publish_sending(ikey)
    await env["v2"].claim_publish_message(ikey, 0)
    await env["v2"].claim_publish_message(ikey, 1)
    await env["v2"].record_message_receipt(
        ikey, 0, message_id=888001, channel_id=1)
    await env["v2"].record_message_failure(
        ikey, 1, "discord_5xx", ambiguous=False)
    ev = await env["v2"].publish_event(ikey)
    assert ev["state"] == "partial"
    await sel.mark_uncertain(
        reservation_id=q.rid, fencing_token=q.ft, reason="x")
    with pytest.raises(ReservationConflict):
        await sel.resolve_uncertain(
            reservation_id=q.rid, fencing_token=q.ft,
            outcome="never_published",
            evidence={"idempotency_key": ikey})
    await sel.resolve_uncertain(
        reservation_id=q.rid, fencing_token=q.ft,
        outcome="published",
        evidence={"idempotency_key": ikey})
    assert (await reservation_row(env["pool"], q.rid))["state"] == \
        "published"
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_v2_question_history"
        " WHERE session_id=$1", q.sid)
    assert int(n) == 1


@pytest.mark.asyncio
async def test_p0_arbitrary_published_at_rejected(env):
    """A nonempty published_at is NOT evidence: resolve 'published'
    without a verifiable durable event is rejected."""
    sel = env["sel"]
    guild = 906
    sid = await make_session(env["legacy"], guild_id=guild)
    r = await sel.reserve_plan(
        guild_id=guild, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(15060), qkey="np#1")])
    rid = r.reservation_ids[0]
    await sel.mark_uncertain(
        reservation_id=rid, fencing_token=r.fencing_token,
        reason="lost")
    # Bare timestamp + ref, no durable event -> rejected.
    with pytest.raises(ReservationConflict):
        await sel.resolve_uncertain(
            reservation_id=rid, fencing_token=r.fencing_token,
            outcome="published",
            evidence={"published_at":
                      datetime.now(timezone.utc).isoformat(),
                      "publication_ref": "trust-me"})
    assert (await reservation_row(env["pool"], rid))["state"] == \
        "uncertain"


@pytest.mark.asyncio
async def test_p04_evidence_identity_and_bare_dict_rejected(env):
    """Evidence must verify against durable publish state for THIS
    reservation — wrong session/question or bare dict rejected."""
    sel = env["sel"]
    guild = 907
    sid = await make_session(env["legacy"], guild_id=guild)
    sid_other = await make_session(env["legacy"], guild_id=guild)
    r_round = await make_round(env["legacy"], sid)
    # Other session's publish event (real row, wrong session).
    r_other = await make_round(env["legacy"], sid_other)
    pack_o, rev_o = await make_pack_rev(env, guild)
    await pin_revision(env, sid_other, pack_o, rev_o)
    await env["v2"].record_publish_intent(
        session_id=sid_other, round_id=r_other,
        idempotency_key="ik-other", question_key="pack1#q1",
        phase_kind="question", step_seq=1, revision_id=rev_o,
        message_ordinals=[0])
    r = await sel.reserve_plan(
        guild_id=guild, session_id=sid, plan_id="p1",
        items=[item(1, fp=fp(15070), qkey="pack1#q1")])
    rid = r.reservation_ids[0]
    await sel.mark_uncertain(
        reservation_id=rid, fencing_token=r.fencing_token,
        reason="x")
    with pytest.raises(ReservationConflict):
        await sel.resolve_uncertain(
            reservation_id=rid, fencing_token=r.fencing_token,
            outcome="never_published",
            evidence={"note": "trust me"})
    with pytest.raises(ReservationConflict) as e:
        await sel.resolve_uncertain(
            reservation_id=rid, fencing_token=r.fencing_token,
            outcome="never_published",
            evidence={"idempotency_key": "ik-other"})
    assert "identity_mismatch" in str(e.value) or \
        "not_found" in str(e.value) or "revision_mismatch" in \
        str(e.value)


@pytest.mark.asyncio
async def test_concurrent_cancel_vs_confirm(env):
    """Boundary 6: release and confirm race on the same
    reservation — exactly one wins; no torn state."""
    sel = env["sel"]
    guild = 908
    outcomes = []
    for trial in range(6):
        q = await setup_question(
            env, guild_id=guild, fpx=fp(16000 + trial),
            plan_id=f"p{trial}")
        ikey = await publish_fully(env, q)
        # NOTE: reservation is now 'publishing'; confirm vs release
        # race — release only touches 'reserved' so confirm should
        # always win here. Use a fresh reserved reservation for the
        # real race below.
        results = await asyncio.gather(
            sel.release_plan(session_id=q.sid, plan_id=f"p{trial}",
                             fencing_token=q.ft, reason="cancel"),
            sel.confirm_publication(
                reservation_id=q.rid, fencing_token=q.ft,
                publication_ref=ikey),
            return_exceptions=True)
        rel = next(x for x in results if isinstance(x, int))
        conf = next(x for x in results
                    if not isinstance(x, int))
        row = await reservation_row(env["pool"], q.rid)
        # publishing -> release_plan cannot touch it; confirm wins.
        assert rel == 0
        assert row["state"] == "published"
        assert not isinstance(conf, ReservationConflict) or \
            row["state"] == "published"
        outcomes.append("confirm_won")
    assert outcomes == ["confirm_won"] * 6


@pytest.mark.asyncio
async def test_concurrent_release_vs_confirm_reserved(env):
    """Real race: 'reserved' reservation, release_plan vs
    confirm_publication (with verified evidence already committed)
    — CAS/row-lock gives exactly one winner, no torn state."""
    sel = env["sel"]
    guild = 909
    for trial in range(6):
        q = await setup_question(
            env, guild_id=guild, fpx=fp(16100 + trial),
            plan_id=f"r{trial}")
        # Publish fully EXCEPT reservation intent/confirm: keep
        # reservation 'reserved' but event+journal published.
        ikey = q.ikey
        await ev_intent(env, q, ikey)
        await env["v2"].mark_publish_sending(ikey)
        await env["v2"].claim_publish_message(ikey, 0)
        await env["v2"].record_message_receipt(
            ikey, 0, message_id=61000 + trial, channel_id=1)
        results = await asyncio.gather(
            sel.release_plan(session_id=q.sid, plan_id=f"r{trial}",
                             fencing_token=q.ft, reason="cancel"),
            sel.confirm_publication(
                reservation_id=q.rid, fencing_token=q.ft,
                publication_ref=ikey,
                evidence={"idempotency_key": ikey}),
            return_exceptions=True)
        rel = next(x for x in results if isinstance(x, int))
        conf = next(x for x in results
                    if not isinstance(x, int))
        row = await reservation_row(env["pool"], q.rid)
        if rel == 1:
            assert isinstance(conf, ReservationConflict)
            assert row["state"] == "released"
            n = await env["pool"].fetchval(
                "SELECT count(*) FROM quiz_v2_question_history"
                " WHERE session_id=$1", q.sid)
            assert int(n) == 0
        else:
            assert row["state"] == "published"
            n = await env["pool"].fetchval(
                "SELECT count(*) FROM quiz_v2_question_history"
                " WHERE session_id=$1", q.sid)
            assert int(n) == 1


@pytest.mark.asyncio
async def test_uncertain_resolve_published_via_tx(env):
    """_tx variants compose inside a caller transaction (P0.3)."""
    sel = env["sel"]
    guild = 910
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
