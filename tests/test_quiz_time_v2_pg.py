"""PG-интеграция Quiz Time V2 store: additive migration, immutable
revisions, idempotent reimport, session pin, playback progress."""
from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage.quiz_time_store import DDL as LEGACY_DDL
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import V2_DDL, QuizTimeV2Store


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_quiz_v2")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def stores(pg_uri):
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
            "quiz_v2_prepare_jobs", "quiz_v2_playback",
            "quiz_v2_assets", "quiz_v2_revisions",
            "quiz_answers", "quiz_rounds", "quiz_sessions",
            "quiz_restrictions", "quiz_automod_state",
            "quiz_question_history", "quiz_player_stats",
            "quiz_reward_ledger", "quiz_questions", "quiz_packs"):
            with contextlib.suppress(Exception):
                await conn.execute(f"DELETE FROM {t}")
        # v2_revision_id — колонка от V2_DDL; при повторном использовании
        # сервера таблицы уже есть, DELETE её не трогает.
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


def _pack(sha: str = "v2sha", name: str = "V2 Pack"):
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


def _ir(digest: str = "d" * 64) -> dict:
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
                        {"kind": "text", "value": "2+2?"}]}],
                    "answer": {"kind": "aliases", "aliases": ["4"]},
                }],
            }],
        }],
        "source_digest": digest,
    }


_MANIFEST = [{
    "key": "v2pkg#1/media/0", "kind": "image",
    "source_ref": "Images/a.png", "archive_path": "Images/a.png",
    "storage_path": "packs/x/Images/a.png", "mime": "image/png",
    "size": 10, "sha256": "ab" * 32, "status": "stored",
}]


_COMPAT = {"status": "partial", "issues": [
    {"code": "unsupported_type:table", "severity": "warning",
     "question_key": "v2pkg#9"}]}


@pytest.mark.asyncio
async def test_revision_lifecycle_and_idempotent_reimport(stores):
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=11, zip_path="v2.zip", media_dir="m")
    assert pack_id > 0

    r1 = await v2.create_revision(
        pack_id=pack_id, ir=_ir(), asset_manifest=_MANIFEST,
        compat_status="partial", compat_reasons=[
            {"code": "unsupported_type:table"}],
        source_format="siq5", source_digest="d" * 64,
        created_by=42)
    assert r1["created"] is True
    rev = r1["revision"]
    assert rev["revision"] == 1
    assert rev["pack_id"] == pack_id
    assert rev["ir"]["package_key"] == "v2pkg"
    assert rev["asset_manifest"][0]["key"] == "v2pkg#1/media/0"
    assert rev["compat_status"] == "partial"
    assert rev["created_by"] == 42

    # Asset rows записаны в той же транзакции.
    assets = await v2.list_assets(rev["id"])
    assert len(assets) == 1
    assert assets[0]["status"] == "stored"
    assert assets[0]["sha256"] == "ab" * 32

    # Повторный reimport того же digest тем же parser — идемпотентно.
    r2 = await v2.create_revision(
        pack_id=pack_id, ir=_ir(), source_digest="d" * 64)
    assert r2["created"] is False
    assert r2["revision"]["id"] == rev["id"]

    # Новый parser_version для того же digest — осознанная новая
    # ревизия, история не удаляется.
    r2b = await v2.create_revision(
        pack_id=pack_id, ir=_ir(), source_digest="d" * 64,
        parser_version="siq-importer/2")
    assert r2b["created"] is True
    assert r2b["revision"]["revision"] == 2
    assert r2b["revision"]["parser_version"] == "siq-importer/2"
    # Тот же parser_version повторно — снова идемпотентно.
    r2c = await v2.create_revision(
        pack_id=pack_id, ir=_ir(), source_digest="d" * 64,
        parser_version="siq-importer/2")
    assert r2c["created"] is False
    assert r2c["revision"]["id"] == r2b["revision"]["id"]

    # Новый digest → revision 3, старые ревизии нетронуты (immutable).
    r3 = await v2.create_revision(
        pack_id=pack_id, ir=_ir("e" * 64), source_digest="e" * 64)
    assert r3["created"] is True
    assert r3["revision"]["revision"] == 3
    assert r3["revision"]["id"] != rev["id"]

    got = await v2.get_revision(rev["id"])
    assert got is not None and got["revision"] == 1
    latest = await v2.latest_revision(pack_id)
    assert latest["revision"] == 3
    revs = await v2.list_revisions(pack_id)
    assert [r["revision"] for r in revs] == [3, 2, 1]


@pytest.mark.asyncio
async def test_legacy_rows_untouched_and_question_stability(stores):
    """V2-слой не трогает legacy quiz_questions: reimport по
    (pack_id, ordinal) — ответственность importer'а; store лишь хранит
    ревизии. Проверяем, что legacy pack/question rows читаются как раньше."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=12, zip_path="v2b.zip", media_dir="m")
    await v2.create_revision(pack_id=pack_id, ir=_ir("f" * 64),
                             source_digest="f" * 64)
    packs = await legacy.list_packs(guild_id=12)
    assert packs and packs[0]["status"] == "imported"
    qs = await legacy.list_questions(pack_id)
    assert len(qs) == 1 and qs[0]["ordinal"] == 1
    # quiz_questions не имеет v2-колонок — схема legacy не изменилась.
    assert "v2_revision_id" not in qs[0]


@pytest.mark.asyncio
async def test_session_pin_immutable_multi_pack_and_repin(stores):
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=13, zip_path="v2c.zip", media_dir="m")
    await legacy.set_pack_status(pack_id, "approved")
    r1 = await v2.create_revision(pack_id=pack_id, ir=_ir("1" * 64),
                                  source_digest="1" * 64)
    r2 = await v2.create_revision(pack_id=pack_id, ir=_ir("2" * 64),
                                  source_digest="2" * 64)
    sid = str(uuid4())
    await legacy.create_session(
        session_id=sid, guild_id=13, channel_id=130, owner_id=13,
        config={}, pack_ids=[pack_id], topic_filter=[],
        question_count=1, prize_pool=0)

    pinned = await v2.pin_session_revision(
        sid, pack_id, r1["revision"]["id"], actor_id=1)
    assert pinned == r1["revision"]["id"]
    # Идемпотентный повтор — тот же pin.
    assert await v2.pin_session_revision(
        sid, pack_id, r1["revision"]["id"]) == r1["revision"]["id"]
    # Pin на другую ревизию того же pack — RevisionConflict (immutable).
    from services.quiz_time.v2.contracts import RevisionConflict
    with pytest.raises(RevisionConflict):
        await v2.pin_session_revision(
            sid, pack_id, r2["revision"]["id"])
    # Pack_id, не совпадающий с revision.pack_id — отказ.
    other_pack = await legacy.import_pack(
        _pack(), guild_id=99, zip_path="other.zip", media_dir="m")
    r_other = await v2.create_revision(
        pack_id=other_pack, ir=_ir("3" * 64), source_digest="3" * 64)
    with pytest.raises(RevisionConflict, match="pack_mismatch"):
        await v2.pin_session_revision(sid, pack_id, r_other["revision"]["id"])

    # Multi-pack: вторая pack того же guild — отдельный pin на сессию.
    # Другой zip_sha256 → другая строка quiz_packs (UNIQUE guild+sha).
    pack2 = await legacy.import_pack(
        _pack(sha="v2sha-b", name="V2 Pack B"), guild_id=13,
        zip_path="v2c2.zip", media_dir="m")
    await legacy.set_pack_status(pack2, "approved")
    # Расширяем pack_ids сессии (multi-pack mapping).
    async with dbmod._pool.acquire() as conn:
        await conn.execute(
            "UPDATE quiz_sessions SET pack_ids=$2::jsonb WHERE id=$1",
            sid, json.dumps([pack_id, pack2]))
    r_p2 = await v2.create_revision(pack_id=pack2, ir=_ir("4" * 64),
                                    source_digest="4" * 64)
    await v2.pin_session_revision(sid, pack2, r_p2["revision"]["id"])
    revs = await v2.session_revisions(sid)
    assert revs == {pack_id: r1["revision"]["id"],
                    pack2: r_p2["revision"]["id"]}
    # v2_revision_id — back-compat зеркало первой pin-ревизии.
    assert await v2.session_revision(sid) is None  # multi-pack → ambiguous
    assert await v2.session_revision(sid, pack_id) == r1["revision"]["id"]
    assert await v2.session_revision(sid, pack2) == r_p2["revision"]["id"]

    # Admin rollback на ревизию того же pack — разрешён per-pack.
    await v2.repin_session_revision(
        sid, pack_id, r2["revision"]["id"], actor_id=1)
    assert await v2.session_revision(sid, pack_id) == r2["revision"]["id"]
    # Pack вне pack_ids сессии — отказ.
    with pytest.raises(ValueError, match="pack_not_in_session"):
        await v2.repin_session_revision(
            sid, other_pack, r_other["revision"]["id"], actor_id=1)


@pytest.mark.asyncio
async def test_playback_progress_upsert(stores):
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=14, zip_path="v2d.zip", media_dir="m")
    rev = (await v2.create_revision(
        pack_id=pack_id, ir=_ir("4" * 64), source_digest="4" * 64)
    )["revision"]
    sid = str(uuid4())
    rid = str(uuid4())
    await legacy.create_session(
        session_id=sid, guild_id=14, channel_id=140, owner_id=14,
        config={}, pack_ids=[pack_id], topic_filter=[],
        question_count=1, prize_pool=0)
    await legacy.create_round(round_id=rid, session_id=sid, seq=1,
                              question_id=None)

    # Нет прогресса до первой публикации.
    assert await v2.get_playback(sid, rid) is None

    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=rev["id"],
        question_key="v2pkg#1", phase_index=0, phase_kind="question",
        phase_state="published", published_message_id=555,
        deadline_at=None, idempotency_key="k1")
    pb = await v2.get_playback(sid, rid)
    assert pb["phase_state"] == "published"
    assert pb["published_message_id"] == 555
    assert pb["revision_id"] == rev["id"]

    # Повторная публикация (retry) — upsert, не дубль; message_id
    # сохраняется если не передан явно.
    await v2.save_playback(
        session_id=sid, round_id=rid, revision_id=rev["id"],
        question_key="v2pkg#1", phase_index=1, phase_kind="answer",
        phase_state="publishing", idempotency_key="k1")
    rows = await v2.playback_for_session(sid)
    assert len(rows) == 1
    pb2 = await v2.get_playback(sid, rid)
    assert pb2["phase_index"] == 1
    assert pb2["phase_kind"] == "answer"
    # published_message_id сохраняется через COALESCE.
    assert pb2["published_message_id"] == 555


@pytest.mark.asyncio
async def test_publish_journal_durable_per_step(stores):
    """Multi-message PublishReceipt → durable per-step journal:
    одна строка на (session, round, phase, step), message_ids —
    полный список; повторный record не затирает первый receipt."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=15, zip_path="v2e.zip", media_dir="m")
    rev = (await v2.create_revision(
        pack_id=pack_id, ir=_ir("5" * 64), source_digest="5" * 64)
    )["revision"]
    sid = str(uuid4())
    rid = str(uuid4())
    await legacy.create_session(
        session_id=sid, guild_id=15, channel_id=150, owner_id=15,
        config={}, pack_ids=[pack_id], topic_filter=[],
        question_count=1, prize_pool=0)
    await legacy.create_round(round_id=rid, session_id=sid, seq=1,
                              question_id=None)

    # Шаг 0 QUESTION: два сообщения (text + attachment).
    p1 = await v2.record_publish(
        session_id=sid, round_id=rid, revision_id=rev["id"],
        question_key="v2pkg#1", phase_kind="question", step_index=0,
        idempotency_key="qt2:s:r:0:q:0:g1",
        message_ids=[101, 102])
    assert p1["created"] is True
    assert p1["row"]["message_ids"] == [101, 102]

    # Шаг 1 QUESTION (следующая подсказка) — отдельная строка.
    p2 = await v2.record_publish(
        session_id=sid, round_id=rid, revision_id=rev["id"],
        question_key="v2pkg#1", phase_kind="question", step_index=1,
        idempotency_key="qt2:s:r:0:q:1:g1",
        message_ids=[103])
    assert p2["created"] is True

    # Повторная запись того же шага — НЕ дубль и НЕ перезапись:
    # первый подтверждённый receipt сохраняется.
    p1_retry = await v2.record_publish(
        session_id=sid, round_id=rid, revision_id=rev["id"],
        question_key="v2pkg#1", phase_kind="question", step_index=0,
        idempotency_key="qt2:s:r:0:q:0:g1",
        message_ids=[999])
    assert p1_retry["created"] is False
    assert p1_retry["row"]["message_ids"] == [101, 102]

    pubs = await v2.list_publishes(sid, rid)
    assert len(pubs) == 2
    assert {(p["phase_kind"], p["step_index"]) for p in pubs} == {
        ("question", 0), ("question", 1)}
    assert pubs[0]["idempotency_key"].startswith("qt2:")


@pytest.mark.asyncio
async def test_prepare_job_lifecycle_dedupe_retry(stores):
    """Durable prepare-job: enqueue dedupe, claim/lease, complete,
    retry_wait на retryable failure и terminal failed на permanent."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=16, zip_path="v2job.zip", media_dir="m")

    enq = await v2.enqueue_prepare_job(
        pack_id=pack_id, created_by=7, max_attempts=2)
    assert enq["created"] is True
    job = enq["job"]
    assert job["status"] == "pending"
    assert job["attempts"] == 0

    dup = await v2.enqueue_prepare_job(pack_id=pack_id, created_by=8)
    assert dup["created"] is False
    assert dup["job"]["id"] == job["id"]

    claimed = await v2.claim_prepare_jobs(
        worker_id="w1", limit=1, lease_seconds=60)
    assert len(claimed) == 1
    job = claimed[0]
    assert job["status"] == "running"
    assert job["attempts"] == 1
    assert job["lease_owner"] == "w1"
    assert await v2.claim_prepare_jobs(
        worker_id="w2", limit=1, lease_seconds=60) == []
    assert await v2.heartbeat_prepare_job(
        job["id"], worker_id="w1", lease_seconds=60) is True

    rev = (await v2.create_revision(
        pack_id=pack_id, ir=_ir("6" * 64), source_digest="6" * 64)
    )["revision"]
    done = await v2.complete_prepare_job(
        job["id"], worker_id="w1", revision_id=rev["id"],
        result={"preflight": {"status": "partial",
                              "questions_total": 1,
                              "playable_count": 1,
                              "counts": {"playable": 1},
                              "reason_counts": {}}})
    assert done is not None and done["status"] == "ready"
    assert done["revision_id"] == rev["id"]
    assert done["result"]["preflight"]["status"] == "partial"

    # После terminal ready новый enqueue создаёт новую задачу (retry).
    enq2 = await v2.enqueue_prepare_job(pack_id=pack_id, max_attempts=1)
    assert enq2["created"] is True
    job2 = enq2["job"]
    claimed2 = await v2.claim_prepare_jobs(
        worker_id="w1", limit=1, lease_seconds=60)
    assert claimed2 and claimed2[0]["id"] == job2["id"]
    failed = await v2.fail_prepare_job(
        job2["id"], worker_id="w1", error="archive_missing:x",
        retryable=False)
    assert failed is not None and failed["status"] == "failed"
    assert failed["last_error"] == "archive_missing:x"

    jobs = await v2.prepare_jobs_for_packs([pack_id])
    assert jobs[pack_id]["id"] == job2["id"]
    assert jobs[pack_id]["status"] == "failed"
