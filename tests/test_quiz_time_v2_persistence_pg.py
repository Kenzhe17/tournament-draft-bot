"""PG-интеграция Quiz Time V2 persistence/recovery (Agent 06).

Дополняет tests/test_quiz_time_v2_pg.py (foundation). Покрывает
review-блокеры PR #91:

- P0.1/P0.2 publish retry state machine: атомарный safe retry
  доказуемо неотправленного, unknown/sending без reconcile не
  переотправляются, валидация identity при повторе idempotency_key,
  строгие CAS-переходы, generation fencing, cancelled terminal,
  поздние receipts — evidence без переоткрытия раунда;
- P0.3 multi-message publication: per-ordinal intents/receipts,
  частичная публикация, транзакционная финальная фиксация шага
  вместе с publish_journal;
- P0.4 canonical migration: adapter НЕ playable, canonical producer
  hook, asset_root/quota, to_thread;
- P0.5 revision fencing: start_round_playback vs repin на одном
  session-lock, immutable playback revision/question_key,
  stale-write fence, unresolved intents блокируют repin/round start;
- P0.6 pool concurrency: nested pool acquisition устранён,
  конкурентные операции на минимальном pool.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import zipfile
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from services.quiz_time.siq import (
    SiqImportError,
    SiqMedia,
    SiqPack,
    SiqQuestion,
    import_siq,
)
from services.quiz_time.v2.contracts import RevisionConflict, V2Error
from services.quiz_time.v2.recovery import (
    _legacy_import,
    classify_publish_event,
    migrate_pack_archive,
    recover_round_publishes,
    siq_pack_to_ir,
)
from storage.quiz_time_store import DDL as LEGACY_DDL
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import V2_DDL, QuizTimeV2Store


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_quiz_v2_rec")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def stores(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=8)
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
            "quiz_v2_publish_event_msgs", "quiz_v2_publish_events",
            "quiz_v2_publish_journal", "quiz_v2_session_revisions",
            "quiz_v2_playback", "quiz_v2_assets", "quiz_v2_revisions",
            "quiz_answers", "quiz_rounds", "quiz_sessions",
            "quiz_restrictions", "quiz_automod_state",
            "quiz_question_history", "quiz_player_stats",
            "quiz_reward_ledger", "quiz_questions", "quiz_packs"):
            with contextlib.suppress(Exception):
                await conn.execute(f"DELETE FROM {t}")
        with contextlib.suppress(Exception):
            await conn.execute(
                "ALTER TABLE quiz_sessions "
                "DROP COLUMN IF EXISTS v2_revision_id")
        await conn.execute(V2_DDL)
    try:
        yield legacy, v2
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


def _pack(name: str = "V2 Pack", sha: str = "v2sha"):
    q = SimpleNamespace(
        ordinal=1, round_name="R", theme_name="T", question_type="text",
        text="2+2?", right_answers=["4"], wrong_answers=["5"],
        cost=None, comments="", showman_comments="", sources=[],
        media=[], fingerprint="fp1", image_phash=None,
        status="active", exclude_reason=None)
    return SimpleNamespace(
        name=name, version=5, package_id="v2pkg", language="ru",
        difficulty=None, publisher="", restriction="", date="",
        authors=[], sources=[], comments="", tags=[],
        questions=[q], media_files={}, zip_sha256=sha, zip_size=1,
        warnings=[])


def _ir(digest: str = "d" * 64, text: str = "2+2?") -> dict:
    return {
        "package_key": "v2pkg",
        "name": "V2 Pack",
        "siq_version": 5,
        "rounds": [{
            "round_key": "v2pkg/r1", "name": "R",
            "themes": [{
                "theme_key": "v2pkg/r1/t1", "name": "T",
                "questions": [{
                    "question_key": "v2pkg#1", "ordinal": 1,
                    "phases": [{"kind": "question", "items": [
                        {"kind": "text", "value": text}]}],
                    "answer": {"kind": "aliases", "aliases": ["4"]},
                }],
            }],
        }],
        "source_digest": digest,
    }


async def _mk_session(legacy, *, guild_id: int, pack_ids: list[int],
                      questions: int = 1, channel_id: int | None = None):
    sid = str(uuid4())
    await legacy.create_session(
        session_id=sid, guild_id=guild_id,
        channel_id=channel_id if channel_id is not None
        else 1000 + guild_id,
        owner_id=guild_id, config={}, pack_ids=pack_ids,
        topic_filter=[], question_count=questions, prize_pool=0)
    return sid


async def _rev(v2, pack_id: int, digest: str, **kw) -> dict:
    return (await v2.create_revision(
        pack_id=pack_id, ir=_ir(digest), source_digest=digest, **kw)
    )["revision"]


async def _round(legacy, sid: str, seq: int = 1) -> str:
    rid = str(uuid4())
    await legacy.create_round(round_id=rid, session_id=sid, seq=seq,
                              question_id=None)
    return rid


async def _pinned(legacy, v2, *, guild_id: int, digest: str):
    """pack + revision + session + round + pin — общий сетап."""
    pack_id = await legacy.import_pack(
        _pack(sha=digest[:8]), guild_id=guild_id, zip_path="x.zip",
        media_dir="m")
    rev = await _rev(v2, pack_id, digest)
    sid = await _mk_session(legacy, guild_id=guild_id, pack_ids=[pack_id])
    rid = await _round(legacy, sid)
    await v2.pin_session_revision(sid, pack_id, rev["id"])
    return pack_id, rev, sid, rid


# ------------------------------------------------------------- revisions

@pytest.mark.asyncio
async def test_revision_atomic_manifest_rollback(stores):
    """Падение при записи asset rows откатывает и revision row —
    manifest не существует без родительской ревизии."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=21, zip_path="a.zip", media_dir="m")
    # None в asset_manifest → AttributeError внутри транзакции.
    with pytest.raises(AttributeError):
        await v2.create_revision(
            pack_id=pack_id, ir=_ir("a" * 64), source_digest="a" * 64,
            asset_manifest=[None])
    assert await v2.latest_revision(pack_id) is None
    assert await v2.list_revisions(pack_id) == []


@pytest.mark.asyncio
async def test_concurrent_revision_creation(stores):
    """Advisory lock на пакет: конкурентные create_revision не
    получают одинаковый revision и не падают на unique violation."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=23, zip_path="c.zip", media_dir="m")

    async def one(i: int):
        return await v2.create_revision(
            pack_id=pack_id, ir=_ir(f"{i:064x}"),
            source_digest=f"{i:064x}", source_format="siq5")

    results = await asyncio.gather(*(one(i) for i in range(6)))
    created = [r for r in results if r["created"]]
    assert len(created) == 6
    numbers = sorted(r["revision"]["revision"] for r in created)
    assert numbers == [1, 2, 3, 4, 5, 6]

    # Конкурентный ПОВТОРНЫЙ import того же (digest, parser_version) —
    # ровно один created, остальные получают существующую ревизию.
    async def same():
        return await v2.create_revision(
            pack_id=pack_id, ir=_ir("f" * 64),
            source_digest="f" * 64, source_format="siq5")

    dup = await asyncio.gather(*(same() for _ in range(4)))
    ids = {r["revision"]["id"] for r in dup}
    assert len(ids) == 1
    assert sum(1 for r in dup if r["created"]) == 1

    # Reimport после «исправления parser'а» — новый parser_version для
    # того же digest → новая ревизия, прежняя сохранена.
    r_old = dup[0]["revision"]
    r_new = await v2.create_revision(
        pack_id=pack_id, ir=_ir("f" * 64, text="fixed"),
        source_digest="f" * 64, source_format="siq5",
        parser_version="siq-importer/2")
    assert r_new["created"] is True
    assert r_new["revision"]["revision"] == 8
    assert await v2.get_revision(r_old["id"]) is not None
    assert (await v2.find_revision_by_digest(pack_id, "f" * 64)
            )["id"] == r_new["revision"]["id"]


# ------------------------------------------------- repin / active round

@pytest.mark.asyncio
async def test_repin_blocked_during_active_round(stores):
    """Revision активного раунда immutable: repin → RevisionConflict,
    пока playback в полёте или round question_open/closing."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=25, zip_path="g.zip", media_dir="m")
    r1 = await _rev(v2, pack_id, "1" * 64)
    r2 = await _rev(v2, pack_id, "2" * 64)
    sid = await _mk_session(legacy, guild_id=25, pack_ids=[pack_id])
    rid = await _round(legacy, sid)
    await v2.pin_session_revision(sid, pack_id, r1["id"])

    # Активный раунд (state question_open) — repin запрещён.
    await legacy.update_round(rid, state="question_open")
    with pytest.raises(RevisionConflict,
                       match="active_round_revision_locked"):
        await v2.repin_session_revision(sid, pack_id, r2["id"])

    # Раунд закрыт, но playback в published — тоже запрещено.
    await legacy.update_round(rid, state="result")
    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=r1["id"],
        phase_state="published", idempotency_key="k")
    with pytest.raises(RevisionConflict,
                       match="active_round_revision_locked"):
        await v2.repin_session_revision(sid, pack_id, r2["id"])

    # Шаг завершён (done) — rollback разрешён, история сохранена.
    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=r1["id"],
        phase_state="done", idempotency_key="k")
    await v2.repin_session_revision(sid, pack_id, r2["id"], actor_id=1)
    assert await v2.session_revision(sid, pack_id) == r2["id"]
    pb = await v2.get_playback(sid, rid)
    assert pb is not None and pb["phase_state"] == "done"


# ------------------------------------------- P0.1/P0.2 publish machine

@pytest.mark.asyncio
async def test_publish_intent_identity_and_safe_retry(stores):
    """P0.1: повтор idempotency_key валидирует identity; 'failed'
    (доказуемо неотправленное) — единственный auto-retry; claim
    выигрывает ровно один worker."""
    _, v2 = stores
    legacy, _ = stores
    _, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=30, digest="a" * 64)
    key = f"qt2:{sid}:1:q1:question:0"
    base = {"session_id": sid, "round_id": rid, "idempotency_key": key,
            "question_key": "v2pkg#1", "phase_kind": "question",
            "step_seq": 0, "generation": 1, "revision_id": rev["id"],
            "message_ordinals": [0, 1], "payload": {"t": "x"}}

    i = await v2.record_publish_intent(**base)
    assert i["created"] and i["should_send"] and i["state"] == "intent"
    assert [m["ordinal"] for m in i["event"]["messages"]] == [0, 1]
    # Recovery-фильтры: session/round-scoped unresolved.
    un = await v2.unresolved_publishes(session_id=sid, round_id=rid)
    assert [e["idempotency_key"] for e in un] == [key]

    # Повтор с ДРУГИМ payload → конфликт, а не silent reuse.
    with pytest.raises(V2Error, match="publish_intent_conflict"):
        await v2.record_publish_intent(
            **{**base, "payload": {"t": "DIFFERENT"}})
    # И с другим generation / step / round.
    with pytest.raises(V2Error, match="publish_intent_conflict"):
        await v2.record_publish_intent(**{**base, "generation": 2})
    with pytest.raises(V2Error, match="publish_intent_conflict"):
        await v2.record_publish_intent(**{**base, "step_seq": 9})
    # Валидный повтор — тот же event, should_send пока 'intent'.
    again = await v2.record_publish_intent(**base)
    assert again["created"] is False
    assert again["should_send"] is True   # ещё не claimed — retry ok
    assert again["event"]["id"] == i["event"]["id"]

    # Claim: ровно один победитель при конкурентных вызовах.
    claims = await asyncio.gather(
        *(v2.mark_publish_sending(key, generation=1) for _ in range(4)))
    assert sum(1 for c in claims if c is not None) == 1
    # Stale generation — fencing.
    assert await v2.mark_publish_sending(
        key, generation=99) is None
    # 'sending' нельзя claim повторно — blind resend запрещён.
    assert await v2.mark_publish_sending(key) is None

    # Per-message claims: msg0 claimed, msg1 остаётся intent.
    m0 = await v2.claim_publish_message(key, 0, generation=1)
    assert m0 is not None and m0["state"] == "sending"
    assert await v2.claim_publish_message(key, 0) is None  # уже sending
    # Receipt без claim для msg1 — поздний/аномальный, late=True.
    r1 = await v2.record_message_receipt(
        key, 1, message_id=7002, channel_id=500)
    assert r1["late"] is True
    # msg0 receipt → partial? нет: оба published → 'published' + journal.
    r0 = await v2.record_message_receipt(
        key, 0, message_id=7001, channel_id=500)
    assert r0["finalized"] is True
    ev = await v2.publish_event(key)
    assert ev["state"] == "published"
    assert sorted(m["message_id"] for m in ev["messages"]) == [7001, 7002]
    # Journal зафиксирован той же финализацией, message_ids полные.
    pubs = await v2.list_publishes(sid, rid)
    assert len(pubs) == 1
    assert sorted(pubs[0]["message_ids"]) == [7001, 7002]


@pytest.mark.asyncio
async def test_publish_failed_retry_and_unknown_reconcile(stores):
    """P0.1/P0.2: 'failed' → безопасный retry; 'unknown' — только
    reconcile; cancelled терминален; cancelled→published запрещён."""
    legacy, v2 = stores
    _, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=31, digest="b" * 64)

    # --- failed retry ---
    kf = f"qt2:{sid}:f"
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=kf,
        question_key="v2pkg#1", step_seq=0, revision_id=rev["id"],
        generation=1)
    await v2.mark_publish_sending(kf, generation=1)
    # Доказуемо не отправлено (http_400 до send) → 'failed'.
    await v2.record_publish_failure(
        kf, "http_400", ambiguous=False, generation=1)
    ev = await v2.publish_event(kf)
    assert ev["state"] == "failed"
    msgs = ev["messages"]
    assert all(m["state"] == "failed" for m in msgs)
    # Retry: intent повтор → should_send; claim из 'failed' работает.
    retry = await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=kf,
        question_key="v2pkg#1", step_seq=0, revision_id=rev["id"],
        generation=1)
    assert retry["should_send"] is True
    assert await v2.mark_publish_sending(kf, generation=1) is not None
    await v2.record_publish_receipts(
        kf, [{"ordinal": 0, "message_id": 8001}], generation=1)
    assert (await v2.publish_event(kf))["state"] == "published"

    # --- unknown: нет auto-resend ---
    ku = f"qt2:{sid}:u"
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=ku,
        question_key="v2pkg#1", step_seq=1, revision_id=rev["id"],
        generation=1, message_ordinals=[0])
    await v2.mark_publish_sending(ku, generation=1)
    await v2.claim_publish_message(ku, 0, generation=1)
    await v2.record_message_failure(
        ku, 0, "timeout", ambiguous=True, generation=1)
    evu = await v2.publish_event(ku)
    assert evu["state"] == "unknown"
    # Повторный intent НЕ должен переотправлять unknown.
    ru = await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=ku,
        question_key="v2pkg#1", step_seq=1, revision_id=rev["id"],
        generation=1, message_ordinals=[0])
    assert ru["should_send"] is False
    assert await v2.mark_publish_sending(ku) is None
    # Поздний receipt разрешает unknown → published (evidence).
    rr = await v2.record_message_receipt(
        ku, 0, message_id=8002, channel_id=500, generation=1)
    assert rr["event"]["state"] == "published"
    assert rr["late"] is False  # unknown — ожидаемое разрешение

    # --- cancelled terminal ---
    kc = f"qt2:{sid}:c"
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=kc,
        question_key="v2pkg#1", step_seq=2, revision_id=rev["id"],
        generation=1, message_ordinals=[0])
    await v2.cancel_publish_event(kc, reason="round_cancelled")
    evc = await v2.publish_event(kc)
    assert evc["state"] == "cancelled"
    # cancelled → published ЗАПРЕЩЁН даже reconcile'ом.
    assert await v2.reconcile_publish_event(
        kc, state="published",
        evidence={"messages": [{"ordinal": 0, "message_id": 1}]}
    ) is None
    assert (await v2.publish_event(kc))["state"] == "cancelled"
    # Поздний receipt — evidence, шаг не открывается.
    late = await v2.record_message_receipt(
        kc, 0, message_id=8003, channel_id=500)
    assert late["late"] is True
    assert (await v2.publish_event(kc))["state"] == "cancelled"
    assert late["event"]["messages"][0]["message_id"] == 8003


@pytest.mark.asyncio
async def test_publish_partial_and_cancel_mid_send(stores):
    """P0.3: частичная публикация — cancel после части send →
    'partial', поздний receipt сохраняется как evidence,
    blind resend невозможен."""
    legacy, v2 = stores
    _, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=32, digest="c" * 64)
    k = f"qt2:{sid}:p"
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=k,
        question_key="v2pkg#1", step_seq=0, revision_id=rev["id"],
        generation=1, message_ordinals=[0, 1, 2])
    await v2.mark_publish_sending(k, generation=1)
    # msg0 published, msg1 send failed non-ambiguous, msg2 в полёте.
    await v2.claim_publish_message(k, 0, generation=1)
    await v2.record_message_receipt(
        k, 0, message_id=9001, channel_id=500, generation=1)
    await v2.claim_publish_message(k, 1, generation=1)
    await v2.record_message_failure(
        k, 1, "http_500", ambiguous=False, generation=1)
    await v2.claim_publish_message(k, 2, generation=1)
    # Cancel пока msg2 'sending' (HTTP send в полёте).
    cancelled = await v2.cancel_publish_event(k, "round_closed")
    assert cancelled["state"] == "partial"   # msg0 published → partial
    ev = await v2.publish_event(k)
    states = {m["ordinal"]: m["state"] for m in ev["messages"]}
    assert states == {0: "published", 1: "failed", 2: "cancelled"}
    # Поздний receipt msg2 — evidence, partial не реанимируется.
    late = await v2.record_message_receipt(
        k, 2, message_id=9003, channel_id=500, generation=1)
    assert late["late"] is True
    ev2 = await v2.publish_event(k)
    assert ev2["state"] == "partial"
    assert ev2["messages"][2]["message_id"] == 9003
    # Journal НЕ записан — шаг не published (частичная публикация).
    assert await v2.list_publishes(sid, rid) == []
    # blind resend: claim невозможен — событие terminal.
    assert await v2.mark_publish_sending(k) is None
    assert await v2.claim_publish_message(k, 1) is None


@pytest.mark.asyncio
async def test_publish_closed_round_rejects_new_intent(stores):
    """P0.2: повторная активация отменённого раунда запрещена —
    новый intent на cancelled round → V2Error."""
    legacy, v2 = stores
    _, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=33, digest="d" * 64)
    await legacy.update_round(rid, state="cancelled")
    with pytest.raises(V2Error, match="round_closed"):
        await v2.record_publish_intent(
            session_id=sid, round_id=rid,
            idempotency_key=f"qt2:{sid}:x", question_key="v2pkg#1",
            step_seq=0, revision_id=rev["id"])
    # А receipt по уже существующему intent — evidence сохраняется.
    rid2 = await _round(legacy, sid, seq=2)
    k = f"qt2:{sid}:ok"
    await v2.record_publish_intent(
        session_id=sid, round_id=rid2, idempotency_key=k,
        question_key="v2pkg#1", step_seq=0, revision_id=rev["id"],
        message_ordinals=[0])
    await legacy.update_round(rid2, state="cancelled")
    await v2.mark_publish_sending(k)
    r = await v2.record_message_receipt(
        k, 0, message_id=9500, channel_id=500)
    assert r["event"]["state"] == "published"  # evidence фиксируется


# ------------------------------------------- P0.5 revision fencing

@pytest.mark.asyncio
async def test_start_round_playback_fencing(stores):
    """P0.5: round start сериализован с repin на session-lock;
    pin mismatch / pack not in session / stale revision / unresolved
    intents → RevisionConflict."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=34, zip_path="f.zip", media_dir="m")
    r1 = await _rev(v2, pack_id, "e" * 64)
    r2 = await _rev(v2, pack_id, "f" * 64)
    sid = await _mk_session(legacy, guild_id=34, pack_ids=[pack_id])
    rid = await _round(legacy, sid)
    await v2.pin_session_revision(sid, pack_id, r1["id"])

    # Нет pin на r2 → mismatch.
    with pytest.raises(RevisionConflict, match="revision_pin_mismatch"):
        await v2.start_round_playback(
            session_id=sid, round_id=rid, pack_id=pack_id,
            revision_id=r2["id"])
    # Чужой pack_id не в session.
    with pytest.raises(RevisionConflict):
        await v2.start_round_playback(
            session_id=sid, round_id=rid, pack_id=99999,
            revision_id=r1["id"])
    # Корректный start → playback 'pending'.
    pb = await v2.start_round_playback(
        session_id=sid, round_id=rid, pack_id=pack_id,
        revision_id=r1["id"], question_key="v2pkg#1")
    assert pb["phase_state"] == "pending"
    # Идемпотентный повтор — та же строка.
    pb2 = await v2.start_round_playback(
        session_id=sid, round_id=rid, pack_id=pack_id,
        revision_id=r1["id"], question_key="v2pkg#1")
    assert pb2["id" if "id" in pb2 else "session_id"] is not None
    # Stale revision_id через save_playback → immutable conflict.
    with pytest.raises(RevisionConflict,
                       match="playback_revision_immutable"):
        await v2.save_playback(
            session_id=sid, round_id=rid, revision_id=r2["id"],
            question_key="v2pkg#1", phase_state="publishing")
    # Stale worker: expected_states fence.
    with pytest.raises(RevisionConflict, match="stale_playback_write"):
        await v2.save_playback(
            session_id=sid, round_id=rid, revision_id=r1["id"],
            question_key="v2pkg#1", phase_state="published",
            expected_states=["question_open"])
    # Корректный переход pending → publishing → done.
    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=r1["id"],
        question_key="v2pkg#1", phase_state="publishing",
        expected_states=["pending"])
    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=r1["id"],
        question_key="v2pkg#1", phase_state="done",
        expected_states=["publishing"])
    # Незакрытый publish intent блокирует repin.
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=f"qt2:{sid}:i",
        question_key="v2pkg#1", step_seq=0, revision_id=r1["id"])
    with pytest.raises(RevisionConflict, match="unresolved_publishes"):
        await v2.repin_session_revision(sid, pack_id, r2["id"])
    # ...и новый round start на другой ревизии/раунде.
    rid2 = await _round(legacy, sid, seq=2)
    with pytest.raises(RevisionConflict, match="unresolved_publishes"):
        await v2.start_round_playback(
            session_id=sid, round_id=rid2, pack_id=pack_id,
            revision_id=r1["id"])


@pytest.mark.asyncio
async def test_repin_vs_round_start_serialized(stores):
    """P0.5 regression: concurrent repin vs round start — один
    session-row lock сериализует; repin либо выигрывает (start видит
    новую ревизию → pin_mismatch), либо start выигрывает (repin видит
    активный playback → active_round_revision_locked)."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=35, zip_path="r.zip", media_dir="m")
    r1 = await _rev(v2, pack_id, "1" * 63 + "a", parser_version="p/1")
    r2 = await _rev(v2, pack_id, "1" * 63 + "b", parser_version="p/1")
    sid = await _mk_session(legacy, guild_id=35, pack_ids=[pack_id])
    rid = await _round(legacy, sid)
    await v2.pin_session_revision(sid, pack_id, r1["id"])

    async def do_repin():
        try:
            await v2.repin_session_revision(sid, pack_id, r2["id"])
            return "repinned"
        except RevisionConflict as e:
            return f"repin_conflict:{e}"

    async def do_start():
        try:
            await v2.start_round_playback(
                session_id=sid, round_id=rid, pack_id=pack_id,
                revision_id=r1["id"], question_key="v2pkg#1")
            return "started"
        except RevisionConflict as e:
            return f"start_conflict:{e}"

    repin_res, start_res = await asyncio.gather(do_repin(), do_start())
    # Ни один не должен «тихо» пройти с несогласованным состоянием:
    # repin OK ⇒ start обязан был увидеть mismatch/lock;
    # start OK ⇒ repin обязан был увидеть активный playback.
    pin_now = await v2.session_revision(sid, pack_id)
    pb = await v2.get_playback(sid, rid)
    if repin_res == "repinned":
        assert pin_now == r2["id"]
        assert start_res != "started" or pb is None
    if start_res == "started":
        assert pb is not None
        assert pb["revision_id"] == r1["id"]
        assert repin_res != "repinned" or pin_now == r2["id"]


# ------------------------------------------- stats / rewards / history

@pytest.mark.asyncio
async def test_atomic_stats_rewards_and_history(stores):
    """Stats/rewards атомарны и идемпотентны; repin не теряет
    историю; legacy quiz_questions нетронуты."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=27, zip_path="i.zip", media_dir="m")
    r1 = await _rev(v2, pack_id, "4" * 64)
    r2 = await _rev(v2, pack_id, "5" * 64)
    sid = await _mk_session(legacy, guild_id=27, pack_ids=[pack_id])
    rid = await _round(legacy, sid)
    await v2.pin_session_revision(sid, pack_id, r1["id"])

    # Stats: apply_session_stats атомарен и одноразовый.
    rows = [{"user_id": 101, "total_score": 800, "correct_count": 1,
             "total_time_ms": 5000, "fastest_ms": 5000},
            {"user_id": 102, "total_score": 400, "correct_count": 1,
             "total_time_ms": 9000, "fastest_ms": 9000}]
    assert await legacy.apply_session_stats(sid, 27, rows) is True
    assert await legacy.apply_session_stats(sid, 27, rows) is False
    st = await legacy.player_stats(27, 101)
    assert st["total_score"] == 800 and st["sessions_played"] == 1

    # Rewards: grant_key идемпотентен, claim/complete атомарны.
    gk = f"quiz2:{sid}:1"
    rw1 = await legacy.record_reward(
        grant_key=gk, session_id=sid, guild_id=27, user_id=101,
        amount=100, rank=1)
    rw2 = await legacy.record_reward(
        grant_key=gk, session_id=sid, guild_id=27, user_id=101,
        amount=100, rank=1)
    assert rw1["grant_key"] == rw2["grant_key"] == gk
    claimed = await legacy.claim_reward(gk)
    assert claimed is not None
    assert await legacy.claim_reward(gk) is None  # уже processing
    assert await legacy.complete_reward(gk, attempts=claimed["attempts"])
    assert await legacy.complete_reward(gk) is False

    # Rollback repin после завершения раунда — история цела.
    await legacy.update_round(rid, state="finished")
    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=r1["id"],
        question_key="v2pkg#1", phase_state="done",
        idempotency_key="k-done")
    # Publish intent → полный цикл до terminal, затем repin.
    k = f"qt2:{sid}:hist"
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=k,
        question_key="v2pkg#1", step_seq=0, revision_id=r1["id"],
        message_ordinals=[0])
    await v2.mark_publish_sending(k)
    await v2.record_publish_receipts(
        k, [{"ordinal": 0, "message_id": 9600}])
    await v2.repin_session_revision(sid, pack_id, r2["id"], actor_id=1)

    assert await v2.session_revision(sid, pack_id) == r2["id"]
    pb = await v2.get_playback(sid, rid)
    assert pb["revision_id"] == r1["id"]  # история на старой ревизии
    journal = await v2.list_publish_events(sid, rid)
    assert any(e["idempotency_key"] == k for e in journal)
    rev1 = await v2.get_revision(r1["id"])
    assert rev1["revision"] == 1  # immutable, не перезаписана

    # Legacy quiz_questions нетронуты V2-операциями.
    qs = await legacy.list_questions(pack_id)
    assert len(qs) == 1 and qs[0]["ordinal"] == 1


# ------------------------------------------------------------- migration

def _siq_v5_zip() -> bytes:
    """Минимальный валидный siq v5 пакет: 2 текстовых вопроса."""
    content = """<?xml version="1.0" encoding="utf-8"?>
<package id="migpkg" name="Mig Pack" version="5" language="ru">
  <round name="R1"><theme name="T1">
    <question type="text">
      <param name="question" type="content">
        <item type="text" value="Столица Франции?"/>
      </param>
      <right><answer>Париж</answer></right>
      <wrong><answer>Лондон</answer></wrong>
    </question>
    <question type="text">
      <param name="question" type="content">
        <item type="text" value="2+2?"/>
      </param>
      <right><answer>4</answer></right>
    </question>
  </theme></round>
</package>
"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("content.xml", content)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_migrate_pack_from_local_archive(stores, tmp_path):
    """Миграция pack из локального SIQ-архива: без повторной
    загрузки, без изменения оригинала, legacy-данные сохранены,
    повторный запуск идемпотентен. Fallback adapter — НЕ playable."""
    legacy, v2 = stores
    data = _siq_v5_zip()
    zip_path = tmp_path / "pack1.siq"
    zip_path.write_bytes(data)
    media_dir = tmp_path / "media1"
    media_dir.mkdir()

    siq_pack = import_siq(data)
    pack_id = await legacy.import_pack(
        siq_pack, guild_id=28, zip_path=str(zip_path),
        media_dir=str(media_dir))
    digest = siq_pack.zip_sha256

    # Явный legacy producer — детерминированный adapter-fallback
    # независимо от доступности canonical importer'а.
    def legacy_producer(p):
        return _legacy_import(p, None)

    res1 = await migrate_pack_archive(
        legacy, v2, pack_id=pack_id, created_by=55,
        producer=legacy_producer)
    assert res1["created"] is True
    assert res1["questions"] == 2
    # Adapter-ревизия НЕ playable — ждёт canonical importer.
    assert res1["compat_status"] == "unsupported"
    assert res1["canonical"] is False
    rev = await v2.get_revision(res1["revision_id"])
    assert rev["source_digest"] == digest
    assert rev["source_format"] == "siq5"
    assert rev["parser_version"] == "qt2-agent06-siq-adapter/1"
    # IR: стабильные question_key, ответы — серверные.
    qs = [q for r in rev["ir"]["rounds"] for t in r["themes"]
          for q in t["questions"]]
    assert [q["question_key"] for q in qs] == ["migpkg#1", "migpkg#2"]
    assert qs[0]["answer"]["aliases"] == ["Париж"]
    assert qs[0]["status"] == "active"

    # Оригинальный архив не изменён.
    assert zip_path.read_bytes() == data
    # Legacy quiz_questions живы.
    assert len(await legacy.list_questions(pack_id)) == 2

    # Повторная миграция — идемпотентно.
    res2 = await migrate_pack_archive(
        legacy, v2, pack_id=pack_id, producer=legacy_producer)
    assert res2["created"] is False
    assert res2["revision_id"] == res1["revision_id"]
    assert len(await v2.list_revisions(pack_id)) == 1

    # Canonical reimport (имитация importer'а Agent 01 через producer)
    # → новая ревизия, adapter-ревизия сохранена.
    def canon(_path) -> dict:
        return {
            "ir": _ir(digest),
            "asset_manifest": [],
            "compat_status": "supported",
            "compat_reasons": [],
            "source_format": "siq5",
            "source_digest": digest,
            "parser_version": "siq-importer/1",
            "media_files": {},
            "question_count": 2,
            "canonical": True,
        }

    res3 = await migrate_pack_archive(
        legacy, v2, pack_id=pack_id, producer=canon)
    assert res3["created"] is True
    assert res3["parser_version"] == "siq-importer/1"
    assert res3["canonical"] is True
    assert len(await v2.list_revisions(pack_id)) == 2


@pytest.mark.asyncio
async def test_migrate_media_staging_and_quota(stores, tmp_path):
    """P0.4: media_files canonical-импорта → asset_root staging;
    квота max_media_bytes; legacy media_dir не используется."""
    legacy, v2 = stores
    siq_pack = import_siq(_siq_v5_zip())
    zip_path = tmp_path / "p.siq"
    zip_path.write_bytes(_siq_v5_zip())
    pack_id = await legacy.import_pack(
        siq_pack, guild_id=30, zip_path=str(zip_path),
        media_dir=str(tmp_path / "legacy_media"))
    digest = siq_pack.zip_sha256

    big = b"x" * 2048

    def canon(_path) -> dict:
        return {
            "ir": _ir(digest),
            "asset_manifest": [{"key": "a1", "status": "pending"}],
            "compat_status": "partial",
            "compat_reasons": [],
            "source_format": "siq5",
            "source_digest": digest,
            "parser_version": "siq-importer/1",
            "media_files": {"Images/a.png": big,
                            "Images/b.png": big},
            "question_count": 1,
            "canonical": True,
        }

    asset_root = tmp_path / "v2assets"
    res = await migrate_pack_archive(
        legacy, v2, pack_id=pack_id, producer=canon,
        asset_root=asset_root)
    assert res["media_files"] == 2 and res["media_written"] == 2
    assert (asset_root / str(pack_id) / "Images" / "a.png"
            ).read_bytes() == big
    # Quota: 2*2048 > 3000 → отказ до записи ревизии? ревизия уже...
    # quota проверяется ДО create_revision — revisions не растут.
    before = len(await v2.list_revisions(pack_id))
    with pytest.raises(SiqImportError, match="media_quota"):
        await migrate_pack_archive(
            legacy, v2, pack_id=pack_id, producer=canon,
            max_media_bytes=3000)
    assert len(await v2.list_revisions(pack_id)) == before


@pytest.mark.asyncio
async def test_missing_archive_fails_without_db_writes(stores, tmp_path):
    """Архив отсутствует на диске → честный отказ, ревизий нет."""
    legacy, v2 = stores
    siq_pack = import_siq(_siq_v5_zip())
    pack_id = await legacy.import_pack(
        siq_pack, guild_id=29, zip_path=str(tmp_path / "gone.siq"),
        media_dir=str(tmp_path))
    with pytest.raises(SiqImportError, match="archive_missing"):
        await migrate_pack_archive(legacy, v2, pack_id=pack_id)
    assert await v2.list_revisions(pack_id) == []


def test_siq_pack_to_ir_media_manifest(tmp_path):
    """Adapter: media → pending/rejected (НЕ stored — legacy media_dir
    не prepared asset); compat 'unsupported' (не playable);
    детерминированность IR; одинаковые имена rounds не сливаются."""
    q = SiqQuestion(
        ordinal=1, round_name="R", theme_name="T", question_type="picture",
        text="Что на картинке?", right_answers=["x"], wrong_answers=[],
        cost=100, comments="", showman_comments="", sources=[],
        media=[
            SiqMedia(kind="image", original_name="a.png",
                     archive_name="a.png", relative_path="Images/a.png",
                     mime="image/png", size=10, sha256="ab" * 32),
            SiqMedia(kind="audio", original_name="b.mp3",
                     archive_name="", relative_path="",
                     mime="audio/mpeg", size=0, sha256="",
                     external_url="https://example.com/b.mp3"),
        ],
        fingerprint="fp", status="excluded",
        exclude_reason="external_media")
    # Одинаковое имя round/theme в разных «блоках» — не сливаются.
    q2 = SiqQuestion(
        ordinal=2, round_name="R", theme_name="T", question_type="text",
        text="Ещё?", right_answers=["y"], wrong_answers=[],
        cost=None, comments="", showman_comments="", sources=[],
        media=[], fingerprint="fp2", status="active",
        exclude_reason=None)
    pack = SiqPack(
        name="MP", version=5, package_id="", language="ru",
        difficulty=None, publisher="", restriction="", date="",
        authors=[], sources=[], comments="", tags=[],
        questions=[q, q2], media_files={}, zip_sha256="z" * 64,
        zip_size=1, warnings=[])

    ir1, man1, compat1 = siq_pack_to_ir(pack)
    ir2, _, _ = siq_pack_to_ir(pack)
    assert json.dumps(ir1, sort_keys=True) == \
        json.dumps(ir2, sort_keys=True)

    assert ir1["package_key"] == f"sha256:{'z' * 64}"
    # Adapter — НЕ playable.
    assert compat1["status"] == "unsupported"
    codes = [i["code"] for i in compat1["issues"]]
    assert "awaiting_canonical_import" in codes
    by_key = {m["key"]: m for m in man1}
    akey0 = f"sha256:{'z' * 64}#1/media/0"
    akey1 = f"sha256:{'z' * 64}#1/media/1"
    assert by_key[akey0]["status"] == "pending"   # не stored!
    assert by_key[akey0]["storage_path"] == ""
    assert by_key[akey1]["status"] == "rejected"
    q_ir = ir1["rounds"][0]["themes"][0]["questions"][0]
    assert q_ir["question_key"] == f"sha256:{'z' * 64}#1"
    assert q_ir["status"] == "excluded"
    # Правильный ответ не в public items.
    items = q_ir["phases"][0]["items"]
    assert all("x" != str(i.get("value")) for i in items)
    # Оба вопроса в ОДНОМ непрерывном блоке R/T.
    qs = ir1["rounds"][0]["themes"][0]["questions"]
    assert [x["ordinal"] for x in qs] == [1, 2]


def test_siq_pack_to_ir_noncontiguous_names_not_merged():
    """Одинаковые round/theme имена в разных местах пакета НЕ
    объединяются — каждый блок получает свой round_key/theme_key."""
    def mkq(o, r, t):
        return SiqQuestion(
            ordinal=o, round_name=r, theme_name=t, question_type="text",
            text=f"q{o}", right_answers=["a"], wrong_answers=[],
            cost=None, comments="", showman_comments="", sources=[],
            media=[], fingerprint=f"fp{o}", status="active",
            exclude_reason=None)
    pack = SiqPack(
        name="P", version=5, package_id="pid", language="ru",
        difficulty=None, publisher="", restriction="", date="",
        authors=[], sources=[], comments="", tags=[],
        # R/T, затем R/U, затем снова R/T — три разных блока.
        questions=[mkq(1, "R", "T"), mkq(2, "R", "U"), mkq(3, "R", "T")],
        media_files={}, zip_sha256="z" * 64, zip_size=1, warnings=[])
    ir, _, _ = siq_pack_to_ir(pack)
    rounds = ir["rounds"]
    assert len(rounds) == 1 and rounds[0]["name"] == "R"
    themes = rounds[0]["themes"]
    # T, U, T — второй T отдельная theme-запись, не слита.
    assert [t["name"] for t in themes] == ["T", "U", "T"]
    assert themes[0]["theme_key"] != themes[2]["theme_key"]
    assert ([q["ordinal"] for q in themes[0]["questions"]] == [1])
    assert ([q["ordinal"] for q in themes[2]["questions"]] == [3])


# ------------------------------------------- canonical importer (real)

_V5_RICH_XML = """<?xml version="1.0" encoding="UTF-8"?>
<package id="canon" name="Canon Pack" version="5" language="ru">
<rounds><round name="R"><themes><theme name="T"><questions>
<question price="100">
  <params>
    <param name="question" type="content">
      <item type="text">Столица Франции?</item>
      <item type="image" isRef="True">@Images/paris.png</item>
    </param>
    <param name="answer" type="content">
      <item type="image" isRef="True">@Images/ans.png</item>
    </param>
  </params>
  <right><answer>Париж</answer><answer>Paris</answer></right>
  <wrong><answer>Лондон</answer></wrong>
</question>
<question price="200">
  <params>
    <param name="question" type="content">
      <item type="text">2+2?</item>
    </param>
    <param name="answerType">number</param>
    <param name="answerDeviation">0.5</param>
  </params>
  <right><answer>4</answer></right>
</question>
<question price="300">
  <params>
    <param name="question" type="content">
      <item type="text">Выбери вариант</item>
    </param>
    <param name="answerType">select</param>
    <param name="answerOptions" type="group">
      <param name="A" type="content"><item type="text">Раз</item></param>
      <param name="B" type="content"><item type="text">Два</item></param>
    </param>
  </params>
  <right><answer>A</answer></right>
</question>
<question price="400">
  <params>
    <param name="question" type="content">
      <item type="text">Невыразимый тип</item>
    </param>
    <param name="answerType">point</param>
  </params>
  <right><answer>x</answer></right>
</question>
</questions></theme></themes></round></rounds>
</package>
"""


def _v5_rich_zip() -> bytes:
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
        "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.xml", _V5_RICH_XML)
        zf.writestr("Images/paris.png", png)
        zf.writestr("Images/ans.png", png)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_canonical_importer_real_integration(stores, tmp_path):
    """Реальный importer Agent 01 (без mock producer): typed IR →
    immutable revision. Пропускается, пока importer не влит."""
    importer = pytest.importorskip("services.quiz_time.v2.importer")
    from services.quiz_time.v2 import contracts as C

    legacy, v2 = stores
    data = _v5_rich_zip()
    zip_path = tmp_path / "canon.siq"
    zip_path.write_bytes(data)
    siq_pack = import_siq(data)
    pack_id = await legacy.import_pack(
        siq_pack, guild_id=37, zip_path=str(zip_path),
        media_dir=str(tmp_path / "lm"))

    asset_root = tmp_path / "v2assets"
    res = await migrate_pack_archive(
        legacy, v2, pack_id=pack_id, asset_root=asset_root)
    assert res["canonical"] is True
    assert res["parser_version"] == getattr(
        importer, "PARSER_VERSION", "siq-importer/1")
    assert res["compat_status"] in ("supported", "partial")

    rev = await v2.get_revision(res["revision_id"])
    # IR переживает round-trip через контракты (typed serialization).
    pkg = C.ir_package_from_dict(rev["ir"])
    questions = list(pkg.iter_questions())
    assert len(questions) >= 3

    # Typed NumericRule.
    num_q = next(q for q in questions
                 if q.answer.kind == C.AnswerKind.NUMERIC)
    assert num_q.answer.numeric is not None
    assert num_q.answer.numeric.tolerance == 0.5

    # Choice: typed Choice serialization — reveal читает correct=True,
    # не позицию; без метки — empty reveal (не угадывание).
    choice_q = next((q for q in questions
                     if q.answer.kind == C.AnswerKind.CHOICE), None)
    if choice_q is not None:
        for ch in choice_q.answer.choices:
            assert isinstance(ch, C.Choice)
        # answer_display_text не должен угадывать первую позицию.
        disp = C.answer_display_text(choice_q.answer)
        assert disp == "" or any(c.correct for c in choice_q.answer.choices)

    # Unsupported question exclusion.
    unsup = [q for q in questions if q.status == "unsupported"]
    assert unsup, "point-type question must be excluded, not silent"

    # Asset manifest: prepared_path — поле Agent 02 (пусто до pipeline),
    # storage_path — importer contract, archive_path сохранён.
    assets = await v2.list_assets(res["revision_id"])
    assert assets, "media assets expected"
    for a in assets:
        assert "prepared_path" in a
        assert a["status"] in ("stored", "pending", "missing",
                               "rejected")
    stored = [a for a in assets if a["status"] == "stored"]
    assert stored and all(a["storage_path"] for a in stored)

    # media_files → asset_root staging (не legacy media_dir).
    staged = list((asset_root / str(pack_id)).rglob("*"))
    staged = [p for p in staged if p.is_file()]
    assert staged, "canonical media_files must be staged"

    # Immutable revision: повторная миграция идемпотентна.
    res2 = await migrate_pack_archive(legacy, v2, pack_id=pack_id)
    assert res2["created"] is False
    assert res2["revision_id"] == res["revision_id"]
    # А adapter fallback никогда не создаёт playable revision —
    # даже если canonical недоступен, compat остаётся unsupported.
    _, _, comp_a = siq_pack_to_ir(siq_pack)
    assert comp_a["status"] == "unsupported"


# ------------------------------------------------- P0.6 pool concurrency

@pytest.mark.asyncio
async def test_concurrent_publish_ops_small_pool(stores, pg_uri):
    """P0.6: record_publish_receipt не делает nested pool acquire —
    на max_size=2 конкурентные intent/claim/receipt не дедлочатся."""
    legacy, v2 = stores
    _, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=36, digest="9" * 64)

    small = await asyncpg.create_pool(pg_uri, min_size=1, max_size=2)
    prev = dbmod._pool
    dbmod._pool = small
    try:
        async def flow(i: int):
            k = f"qt2:{sid}:s{i}"
            await v2.record_publish_intent(
                session_id=sid, round_id=rid, idempotency_key=k,
                question_key="v2pkg#1", step_seq=i,
                revision_id=rev["id"], message_ordinals=[0])
            await v2.mark_publish_sending(k)
            await v2.claim_publish_message(k, 0)
            return await v2.record_message_receipt(
                k, 0, message_id=10000 + i)

        results = await asyncio.wait_for(
            asyncio.gather(*(flow(i) for i in range(8))), timeout=30)
        assert all(r["event"]["state"] == "published" for r in results)
        pubs = await v2.list_publishes(sid, rid)
        assert len(pubs) == 8
    finally:
        dbmod._pool = prev
        await small.close()


# ------------------------------------------- integrated scope (final TZ)

@pytest.mark.asyncio
async def test_compat_verdicts_three_tier_and_immutable(stores):
    """§12.2/§12.3: трёхуровневые verdicts + canonical R_* codes
    хранятся на ревизии; immutability — reimport не затирает."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=40, zip_path="cv.zip", media_dir="m")
    verdicts = {
        "structural": {"status": "supported", "codes": []},
        "technical": {"status": "partial",
                      "codes": ["asset_not_ready"]},
        "runtime": {"status": "unsupported",
                    "codes": ["answer_kind_not_playable"]},
    }
    reasons = [{"code": "answer_kind_not_playable",
                "severity": "error", "question_key": "v2pkg#1"}]
    res = await v2.create_revision(
        pack_id=pack_id, ir=_ir("c" * 64), source_digest="c" * 64,
        compat_status="partial", compat_reasons=reasons,
        compat_verdicts=verdicts)
    rev = res["revision"]
    got = await v2.get_revision(rev["id"])
    assert got["compat_verdicts"] == verdicts
    assert got["compat_reasons"][0]["code"] == \
        "answer_kind_not_playable"
    listed = await v2.list_revisions(pack_id)
    assert listed[0]["compat_verdicts"]["runtime"]["codes"] == \
        ["answer_kind_not_playable"]

    # Immutability: та же (digest, parser_version) → существующая
    # ревизия, verdicts НЕ перезаписываются новой политикой.
    res2 = await v2.create_revision(
        pack_id=pack_id, ir=_ir("c" * 64, text="changed"),
        source_digest="c" * 64,
        compat_status="supported", compat_reasons=[],
        compat_verdicts={"structural": {"status": "supported"}})
    assert res2["created"] is False
    assert res2["revision"]["id"] == rev["id"]
    still = await v2.get_revision(rev["id"])
    assert still["compat_verdicts"] == verdicts
    assert still["compat_status"] == "partial"

    # Данные неподдерживаемых вопросов сохраняются в IR (история).
    ir = _ir("d" * 64)
    q = ir["rounds"][0]["themes"][0]["questions"][0]
    q["status"] = "excluded"
    q["exclude_reason"] = "unsupported_qtype"
    q["diagnostics"] = [{"code": "unsupported_qtype"}]
    rev2 = (await v2.create_revision(
        pack_id=pack_id, ir=ir, source_digest="d" * 64,
        compat_status="partial",
        compat_verdicts={"structural": {
            "status": "partial",
            "codes": ["unsupported_qtype"]}}))["revision"]
    got2 = await v2.get_revision(rev2["id"])
    q2 = got2["ir"]["rounds"][0]["themes"][0]["questions"][0]
    assert q2["status"] == "excluded"
    assert q2["exclude_reason"] == "unsupported_qtype"
    assert q2["diagnostics"][0]["code"] == "unsupported_qtype"


@pytest.mark.asyncio
async def test_channel_busy_guard(stores):
    """§12.5: один активный раунд на канал — persistence boundary.
    Другая сессия в том же канале с живым раундом/playback →
    RevisionConflict('channel_busy'); другой канал и та же сессия
    (parallel group Agent 04) — разрешены."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=41, zip_path="ch.zip", media_dir="m")
    rev = await _rev(v2, pack_id, "b" * 64)
    ch = 5550
    sid_a = await _mk_session(legacy, guild_id=41, pack_ids=[pack_id],
                              channel_id=ch)
    rid_a = await _round(legacy, sid_a)
    await v2.pin_session_revision(sid_a, pack_id, rev["id"])
    await v2.start_round_playback(
        session_id=sid_a, round_id=rid_a, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")

    # Parallel group той же сессии (Agent 04): второй раунд той же
    # сессии — НЕ channel conflict (проверяем до появления B).
    rid_a2 = await _round(legacy, sid_a, seq=2)
    pb_a2 = await v2.start_round_playback(
        session_id=sid_a, round_id=rid_a2, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#2")
    assert pb_a2["phase_state"] == "pending"

    # Вторая сессия в ТОМ ЖЕ канале — конфликт (prepared-раунд уже
    # достаточно: живая игра занимает канал).
    sid_b = await _mk_session(legacy, guild_id=41, pack_ids=[pack_id],
                              channel_id=ch)
    rid_b = await _round(legacy, sid_b)
    await v2.pin_session_revision(sid_b, pack_id, rev["id"])
    with pytest.raises(RevisionConflict, match="channel_busy"):
        await v2.start_round_playback(
            session_id=sid_b, round_id=rid_b, pack_id=pack_id,
            revision_id=rev["id"], question_key="v2pkg#1")

    # Тот же pack/session в ДРУГОМ канале — ок.
    sid_c = await _mk_session(legacy, guild_id=41, pack_ids=[pack_id],
                              channel_id=ch + 1)
    rid_c = await _round(legacy, sid_c)
    await v2.pin_session_revision(sid_c, pack_id, rev["id"])
    pb_c = await v2.start_round_playback(
        session_id=sid_c, round_id=rid_c, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")
    assert pb_c["phase_state"] == "pending"

    # Сессия A завершена → канал освобождается для B.
    await legacy.update_session(sid_a, state="finished")
    pb_b = await v2.start_round_playback(
        session_id=sid_b, round_id=rid_b, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")
    assert pb_b["phase_state"] == "pending"


# ------------------------------------ publish recovery crash windows

async def _open_step(v2, sid, rid, rev_id, key, *, ordinals=(0, 1)):
    """Engine-side: intent + claim шага (без send/receipt)."""
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key,
        question_key="v2pkg#1", phase_kind="question", step_seq=0,
        revision_id=rev_id, message_ordinals=list(ordinals))
    won = await v2.mark_publish_sending(key)
    assert won is not None
    for o in ordinals:
        assert await v2.claim_publish_message(key, o) is not None
    return won


@pytest.mark.asyncio
async def test_recovery_crash_before_any_send(stores):
    """Crash между intent и Discord send: ничего не отправлено →
    recovery классифицирует safe_retry, НИЧЕГО не переотправляет,
    будущие этапы не создаются."""
    from services.quiz_time.v2 import recovery as rec

    legacy, v2 = stores
    pack_id, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=42, digest="1" * 64)
    await v2.start_round_playback(
        session_id=sid, round_id=rid, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")
    key = f"qt2:{sid}:0:q:0:0"
    # Только intent — claim не выполнялся (crash до send).
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key,
        question_key="v2pkg#1", step_seq=0, revision_id=rev["id"],
        message_ordinals=[0, 1])
    ev = await v2.publish_event(key)
    assert rec.classify_publish_event(ev) == "safe_retry"

    report = await recover_round_publishes(v2, sid, rid)
    assert report["retryable"] == [key]
    assert report["aborted"] == [] and report["cleanup_message_ids"] == []
    # Событие осталось intent — движок может безопасно claim'нуть.
    ev2 = await v2.publish_event(key)
    assert ev2["state"] == "intent"
    # Никаких новых intents для «будущих этапов» recovery не создал.
    assert len(await v2.list_publish_events(sid, rid)) == 1


@pytest.mark.asyncio
async def test_recovery_crash_after_claim_before_send(stores):
    """Crash после CAS claim, до Discord send: msg 'sending' без
    receipt — ambiguous → abort, НЕ resend; playback → failed."""
    legacy, v2 = stores
    pack_id, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=43, digest="2" * 64)
    await v2.start_round_playback(
        session_id=sid, round_id=rid, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")
    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=rev["id"],
        question_key="v2pkg#1", phase_state="publishing",
        idempotency_key=f"qt2:{sid}:pb")
    key = f"qt2:{sid}:0:q:0:0"
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key,
        question_key="v2pkg#1", step_seq=0, revision_id=rev["id"],
        message_ordinals=[0, 1])
    await v2.mark_publish_sending(key)
    # ordinal 0 claim'нут, ordinal 1 — нет. «Отправка» не состоялась.
    await v2.claim_publish_message(key, 0)
    # Crash. msg0='sending' (ambiguous), msg1='intent'.
    ev = await v2.publish_event(key)
    assert classify_publish_event(ev) == "abort"

    report = await recover_round_publishes(v2, sid, rid)
    assert key in report["aborted"]
    ev2 = await v2.publish_event(key)
    # Ни одного published → событие 'cancelled' (не partial).
    assert ev2["state"] == "cancelled"
    assert all(str(m["state"]) == "cancelled"
               for m in ev2["messages"])
    # playback → failed (раунд не продолжается, история жива).
    pb = await v2.get_playback(sid, rid)
    assert pb["phase_state"] == "failed"
    assert report["playback_failed"] is True
    # Повторный recovery — идемпотентен, ничего не меняет.
    report2 = await recover_round_publishes(v2, sid, rid)
    assert report2["events"] and all(
        e["action"] == "done" for e in report2["events"])


@pytest.mark.asyncio
async def test_recovery_partial_step_resume_and_cleanup(stores):
    """Частичная публикация: msg0 confirmed, msg1 ambiguous-crash.
    Abort → 'partial', cleanup_message_ids содержит ТОЛЬКО
    подтверждённые Discord ids; поздний receipt msg1 ложится как
    late-evidence и НЕ переоткрывает шаг."""
    legacy, v2 = stores
    pack_id, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=44, digest="3" * 64)
    await v2.start_round_playback(
        session_id=sid, round_id=rid, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")
    key = f"qt2:{sid}:0:q:0:0"
    await _open_step(v2, sid, rid, rev["id"], key, ordinals=(0, 1))
    # msg0 дошёл, receipt сохранён; msg1 claim'нут, send — неизвестно.
    await v2.record_message_receipt(key, 0, message_id=7101,
                                    channel_id=1044)
    report = await recover_round_publishes(v2, sid, rid)
    assert key in report["aborted"]
    assert report["cleanup_message_ids"] == [7101]
    ev = await v2.publish_event(key)
    assert ev["state"] == "partial"
    # Поздний receipt за msg1 — evidence, шаг не реанимируется.
    late = await v2.record_message_receipt(
        key, 1, message_id=7102, channel_id=1044)
    assert late["late"] is True
    ev2 = await v2.publish_event(key)
    assert ev2["state"] == "partial"
    m1 = next(m for m in ev2["messages"] if m["ordinal"] == 1)
    assert m1["state"] == "published" and m1["late"] is True


@pytest.mark.asyncio
async def test_recovery_evidence_fn_reconciles_published(stores):
    """Discord-side проверка (evidence_fn) доказывает доставку →
    reconcile 'published' с message_ids, publish_journal пишется
    атомарно — без abort и без resend."""
    legacy, v2 = stores
    pack_id, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=45, digest="4" * 64)
    await v2.start_round_playback(
        session_id=sid, round_id=rid, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")
    key = f"qt2:{sid}:0:q:0:0"
    await _open_step(v2, sid, rid, rev["id"], key, ordinals=(0,))
    # Crash после send: msg 'sending', receipt потерян.
    async def discord_has_message(ev):
        return {"messages": [{"ordinal": 0, "message_id": 7201,
                              "channel_id": 1045}]}

    report = await recover_round_publishes(
        v2, sid, rid, evidence_fn=discord_has_message)
    assert report["aborted"] == []
    ev = await v2.publish_event(key)
    assert ev["state"] == "published"
    assert ev["messages"][0]["message_id"] == 7201
    pubs = await v2.list_publishes(sid, rid)
    assert len(pubs) == 1 and pubs[0]["message_ids"] == [7201]


@pytest.mark.asyncio
async def test_recovery_safe_retry_never_resends(stores):
    """safe_retry — только ПЛАН: recovery не меняет state и не
    вызывает Discord; engine решает retry через обычный CAS claim
    (ровно один победитель при гонке)."""
    legacy, v2 = stores
    pack_id, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=46, digest="5" * 64)
    await v2.start_round_playback(
        session_id=sid, round_id=rid, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")
    key = f"qt2:{sid}:0:q:0:0"
    # intent записан, claim не было → доказуемо ничего не sent.
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key,
        question_key="v2pkg#1", step_seq=0, revision_id=rev["id"],
        message_ordinals=[0])
    report = await recover_round_publishes(v2, sid, rid)
    assert report["retryable"] == [key]
    ev = await v2.publish_event(key)
    assert ev["state"] == "intent"      # recovery НЕ отправлял
    # Два recovery worker'а одновременно claim'ят — один победитель.
    w = await asyncio.gather(
        v2.mark_publish_sending(key), v2.mark_publish_sending(key))
    assert sum(1 for x in w if x is not None) == 1


@pytest.mark.asyncio
async def test_joint_publish_pipeline_5_1(stores):
    """§5.1 joint pipeline (03 renderer ↔ 04 engine ↔ 06 store):
    intent → CAS claim → per-message send → receipts → confirm.
    На одном PG — не сумма модульных тестов."""
    legacy, v2 = stores
    pack_id, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=47, digest="6" * 64)
    await v2.start_round_playback(
        session_id=sid, round_id=rid, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")
    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=rev["id"],
        question_key="v2pkg#1", phase_state="publishing",
        idempotency_key=f"qt2:{sid}:pb")
    key = f"qt2:{sid}:0:q:0:0"
    ch = 1047

    # 1. Engine открывает шаг: durable intent ДО Discord-вызова.
    intent = await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key,
        question_key="v2pkg#1", phase_kind="question", step_seq=0,
        revision_id=rev["id"], channel_id=ch,
        message_ordinals=[0, 1],
        payload={"phase": "question", "step": 0})
    assert intent["should_send"] is True
    assert intent["event"]["state"] == "intent"

    # 2. Renderer: ровно один worker выигрывает CAS claim.
    claims = await asyncio.gather(
        v2.mark_publish_sending(key), v2.mark_publish_sending(key))
    assert sum(1 for c in claims if c is not None) == 1

    # 3. Per-message claim → «Discord send» → receipt.
    sent = []
    for o in (0, 1):
        assert await v2.claim_publish_message(key, o) is not None
        mid = 8000 + o
        sent.append({"ordinal": o, "message_id": mid,
                     "channel_id": ch})
    # «Отправка» подтверждена пакетом receipts — финализация
    # (event→published + publish_journal) одной транзакцией.
    res = await v2.record_publish_receipts(key, sent)
    assert res["event"]["state"] == "published"
    ev = await v2.publish_event(key)
    assert ev["state"] == "published"
    assert sorted(int(m["message_id"]) for m in ev["messages"]) == \
        [8000, 8001]

    # 4. Confirm: journal first-receipt-wins + playback published.
    pubs = await v2.list_publishes(sid, rid)
    assert len(pubs) == 1
    assert sorted(pubs[0]["message_ids"]) == [8000, 8001]
    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=rev["id"],
        question_key="v2pkg#1", phase_state="published",
        expected_states=["publishing"])
    assert await v2.unresolved_publishes(session_id=sid) == []

    # 5. «Restart»: recovery находит ноль unresolved; повторный
    # journal-вызов не дублирует (first-receipt-wins).
    rep = await recover_round_publishes(v2, sid, rid)
    assert rep["aborted"] == [] and rep["cleanup_message_ids"] == []
    dup = await v2.record_publish(
        session_id=sid, round_id=rid, revision_id=rev["id"],
        question_key="v2pkg#1", phase_kind="question", step_index=0,
        idempotency_key=key, message_ids=[9999])
    assert dup["created"] is False
    assert sorted(dup["row"]["message_ids"]) == [8000, 8001]


@pytest.mark.asyncio
async def test_publish_receipt_count_mismatch_never_published(stores):
    """Ожидалось 2 сообщения, подтверждено 1 → шаг НЕ published:
    derive оставляет в полёте; recovery видит abort,
    никаких домыслов."""
    legacy, v2 = stores
    pack_id, rev, sid, rid = await _pinned(
        legacy, v2, guild_id=48, digest="7" * 64)
    await v2.start_round_playback(
        session_id=sid, round_id=rid, pack_id=pack_id,
        revision_id=rev["id"], question_key="v2pkg#1")
    key = f"qt2:{sid}:0:q:0:0"
    await _open_step(v2, sid, rid, rev["id"], key, ordinals=(0, 1))
    await v2.record_message_receipt(key, 0, message_id=8100)
    ev = await v2.publish_event(key)
    # msg1 'sending' → шаг ещё в полёте, НЕ published.
    assert ev["state"] in ("sending", "unknown")
    assert ev["state"] != "published"
    assert await v2.list_publishes(sid, rid) == []
    # Recovery: ambiguous → abort с cleanup только msg0.
    rep = await recover_round_publishes(v2, sid, rid)
    assert rep["cleanup_message_ids"] == [8100]
    ev2 = await v2.publish_event(key)
    assert ev2["state"] == "partial"
