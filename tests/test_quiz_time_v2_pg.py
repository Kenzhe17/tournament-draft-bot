"""PG-интеграция Quiz Time V2 store: additive migration, immutable
revisions, idempotent reimport, session pin, playback progress."""
from __future__ import annotations

import contextlib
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
            "quiz_v2_playback", "quiz_v2_assets", "quiz_v2_revisions",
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


def _pack():
    q = SimpleNamespace(
        ordinal=1, round_name="R", theme_name="T", question_type="text",
        text="2+2?", right_answers=["4"], wrong_answers=["5"],
        cost=None, comments="", showman_comments="", sources=[],
        media=[], fingerprint="fp1", image_phash=None,
        status="active", exclude_reason=None)
    return SimpleNamespace(
        name="V2 Pack", version=5, package_id="v2pkg", language="ru",
        difficulty=None, publisher="", restriction="", date="",
        authors=[], sources=[], comments="", tags=[],
        questions=[q], media_files={}, zip_sha256="v2sha", zip_size=1,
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

    # Повторный reimport того же digest — идемпотентно, новой ревизии нет.
    r2 = await v2.create_revision(
        pack_id=pack_id, ir=_ir(), source_digest="d" * 64)
    assert r2["created"] is False
    assert r2["revision"]["id"] == rev["id"]

    # Новый digest → revision 2, revision 1 нетронут (immutable).
    r3 = await v2.create_revision(
        pack_id=pack_id, ir=_ir("e" * 64), source_digest="e" * 64)
    assert r3["created"] is True
    assert r3["revision"]["revision"] == 2
    assert r3["revision"]["id"] != rev["id"]

    got = await v2.get_revision(rev["id"])
    assert got is not None and got["revision"] == 1
    latest = await v2.latest_revision(pack_id)
    assert latest["revision"] == 2
    revs = await v2.list_revisions(pack_id)
    assert [r["revision"] for r in revs] == [2, 1]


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
async def test_session_pin_immutable_and_repin(stores):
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

    pinned = await v2.pin_session_revision(sid, r1["revision"]["id"])
    assert pinned == r1["revision"]["id"]
    # Идемпотентный повтор — тот же pin.
    assert await v2.pin_session_revision(
        sid, r1["revision"]["id"]) == r1["revision"]["id"]
    # Pin на другую ревизию — RevisionConflict (immutable).
    from services.quiz_time.v2.contracts import RevisionConflict
    with pytest.raises(RevisionConflict):
        await v2.pin_session_revision(sid, r2["revision"]["id"])
    # Admin rollback на старую ревизию того же pack — разрешён.
    await v2.repin_session_revision(
        sid, r2["revision"]["id"], actor_id=1)
    assert await v2.session_revision(sid) == r2["revision"]["id"]
    # Чужой pack_id — отказ.
    other_pack = await legacy.import_pack(
        _pack(), guild_id=99, zip_path="other.zip", media_dir="m")
    r_other = await v2.create_revision(
        pack_id=other_pack, ir=_ir("3" * 64), source_digest="3" * 64)
    with pytest.raises(ValueError, match="pack_mismatch"):
        await v2.repin_session_revision(sid, r_other["revision"]["id"])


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
