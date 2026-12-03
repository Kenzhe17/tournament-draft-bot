"""PG-интеграция Quiz Time V2 persistence/recovery (Agent 06).

Дополняет tests/test_quiz_time_v2_pg.py (foundation):
- transactional rollback: manifest не может существовать без ревизии;
- concurrent revision creation: advisory lock, уникальные номера;
- repin запрещён при активном раунде (revision immutable в полёте);
- publish intents lifecycle: intent→sending→receipt, crash recovery,
  duplicate idempotency_key не даёт двойной отправки;
- atomic stats/rewards и сохранение истории (legacy + V2);
- миграция pack из локального SIQ-архива без повторной загрузки.
"""
from __future__ import annotations

import asyncio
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
from services.quiz_time.v2.contracts import RevisionConflict
from services.quiz_time.v2.recovery import migrate_pack_archive, siq_pack_to_ir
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
            "quiz_v2_publish_events", "quiz_v2_publish_journal",
            "quiz_v2_session_revisions", "quiz_v2_playback",
            "quiz_v2_assets", "quiz_v2_revisions",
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
                      questions: int = 1):
    sid = str(uuid4())
    await legacy.create_session(
        session_id=sid, guild_id=guild_id, channel_id=1000 + guild_id,
        owner_id=guild_id, config={}, pack_ids=pack_ids,
        topic_filter=[], question_count=questions, prize_pool=0)
    return sid


async def _rev(v2, pack_id: int, digest: str, **kw) -> dict:
    return (await v2.create_revision(
        pack_id=pack_id, ir=_ir(digest), source_digest=digest, **kw)
    )["revision"]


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
    rid = str(uuid4())
    await legacy.create_round(round_id=rid, session_id=sid, seq=1,
                              question_id=None)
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


# ------------------------------------------------------- publish events

@pytest.mark.asyncio
async def test_publish_events_recovery_and_duplicates(stores):
    """Durable publish intents: intent→sending→receipt, crash
    recovery, duplicate idempotency_key не даёт двойной отправки."""
    legacy, v2 = stores
    pack_id = await legacy.import_pack(
        _pack(), guild_id=26, zip_path="h.zip", media_dir="m")
    rev = await _rev(v2, pack_id, "3" * 64)
    sid = await _mk_session(legacy, guild_id=26, pack_ids=[pack_id])
    rid = str(uuid4())
    await legacy.create_round(round_id=rid, session_id=sid, seq=1,
                              question_id=None)
    await v2.pin_session_revision(sid, pack_id, rev["id"])

    def key(step: int) -> str:
        return f"qt2:{sid}:1:q#{step}:question:0"

    # Step 0: intent → sending → published (receipt).
    i0 = await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key(0),
        question_key="v2pkg#1", phase_kind="question", step_seq=0,
        channel_id=500, payload={"text": "q0"})
    assert i0["created"] and i0["should_send"]
    assert await v2.mark_publish_sending(key(0)) is not None
    rc = await v2.record_publish_receipt(
        key(0), channel_id=500, message_id=9001)
    assert rc["state"] == "published" and rc["message_id"] == 9001

    # Step 1: intent записан, send не начинался (crash до send).
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key(1),
        question_key="v2pkg#1", phase_kind="replic", step_seq=1)
    # Step 2: sending — crash ПОСЛЕ возможной отправки (unknown).
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key(2),
        question_key="v2pkg#1", phase_kind="explanation", step_seq=2)
    await v2.mark_publish_sending(key(2))
    await v2.record_publish_failure(key(2), "timeout", ambiguous=True)

    # Duplicate intent по ключу step0 — НЕ должен переотправлять.
    dup = await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key(0),
        question_key="v2pkg#1", phase_kind="question", step_seq=0)
    assert dup["created"] is False and dup["should_send"] is False
    assert dup["event"]["state"] == "published"

    # Restart recovery: unresolved = intent(step1) + unknown(step2).
    unresolved = await v2.unresolved_publishes()
    states = {e["idempotency_key"]: e["state"] for e in unresolved}
    assert states.get(key(1)) == "intent"
    assert states.get(key(2)) == "unknown"
    assert key(0) not in states

    # Step1 безопасно доигрывается: claim → send → receipt.
    assert await v2.mark_publish_sending(key(1)) is not None
    await v2.record_publish_receipt(key(1), channel_id=500,
                                    message_id=9002)
    # Step2 — только reconcile (send мог уже уйти).
    rec = await v2.reconcile_publish_event(
        key(2), state="published", message_id=9003, channel_id=500)
    assert rec["state"] == "published"

    # Journal — полная история всех шагов раунда.
    journal = await v2.list_publish_events(sid, rid)
    assert [e["step_seq"] for e in journal] == [0, 1, 2]
    assert all(e["state"] == "published" for e in journal)
    assert await v2.unresolved_publishes() == []

    # ambiguous=False failure → 'failed' → should_send=True (retry ok).
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key(3),
        question_key="v2pkg#1", step_seq=3)
    await v2.mark_publish_sending(key(3))
    await v2.record_publish_failure(key(3), "http_400", ambiguous=False)
    retry = await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key=key(3),
        question_key="v2pkg#1", step_seq=3)
    assert retry["created"] is False and retry["should_send"] is True
    await v2.reconcile_publish_event(key(3), state="published",
                                     message_id=9004)
    assert (await v2.publish_event(key(3)))["state"] == "published"


# ------------------------------------------------- stats / rewards / history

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
    rid = str(uuid4())
    await legacy.create_round(round_id=rid, session_id=sid, seq=1,
                              question_id=None)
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
    await v2.record_publish_intent(
        session_id=sid, round_id=rid, idempotency_key="qt2-hist",
        question_key="v2pkg#1", step_seq=0)
    await v2.repin_session_revision(sid, pack_id, r2["id"], actor_id=1)

    assert await v2.session_revision(sid, pack_id) == r2["id"]
    pb = await v2.get_playback(sid, rid)
    assert pb["revision_id"] == r1["id"]  # история на старой ревизии
    journal = await v2.list_publish_events(sid, rid)
    assert any(e["idempotency_key"] == "qt2-hist" for e in journal)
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
    повторный запуск идемпотентен."""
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

    res1 = await migrate_pack_archive(legacy, v2, pack_id=pack_id,
                                      created_by=55)
    assert res1["created"] is True
    assert res1["questions"] == 2 and res1["compat_status"] == "supported"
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
    res2 = await migrate_pack_archive(legacy, v2, pack_id=pack_id)
    assert res2["created"] is False
    assert res2["revision_id"] == res1["revision_id"]
    assert len(await v2.list_revisions(pack_id)) == 1

    # Reimport тем же архивом с другим parser_version (имитация
    # исправленного importer'а Agent 01) → новая ревизия, история цела.
    ir, man, compat = siq_pack_to_ir(siq_pack, media_root=media_dir)
    r3 = await v2.create_revision(
        pack_id=pack_id, ir=ir, asset_manifest=man,
        compat_status=compat["status"], compat_reasons=compat["issues"],
        source_format="siq5", source_digest=digest,
        parser_version="siq-importer/2")
    assert r3["created"] is True
    assert r3["revision"]["revision"] == 2
    assert len(await v2.list_revisions(pack_id)) == 2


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
    """Adapter: media → manifest entries stored/missing/rejected;
    детерминированность IR."""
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
    pack = SiqPack(
        name="MP", version=5, package_id="", language="ru",
        difficulty=None, publisher="", restriction="", date="",
        authors=[], sources=[], comments="", tags=[],
        questions=[q], media_files={}, zip_sha256="z" * 64,
        zip_size=1, warnings=[])

    (tmp_path / "Images").mkdir()
    (tmp_path / "Images" / "a.png").write_bytes(b"\x89PNG")
    ir1, man1, compat1 = siq_pack_to_ir(pack, media_root=tmp_path)
    ir2, _, _ = siq_pack_to_ir(pack, media_root=tmp_path)
    assert json.dumps(ir1, sort_keys=True) == \
        json.dumps(ir2, sort_keys=True)

    assert ir1["package_key"] == f"sha256:{'z' * 64}"
    assert compat1["status"] == "partial"
    assert compat1["issues"][0]["code"] == "external_media"
    by_key = {m["key"]: m for m in man1}
    akey0 = f"sha256:{'z' * 64}#1/media/0"
    akey1 = f"sha256:{'z' * 64}#1/media/1"
    assert by_key[akey0]["status"] == "stored"
    assert by_key[akey1]["status"] == "rejected"
    q_ir = ir1["rounds"][0]["themes"][0]["questions"][0]
    assert q_ir["question_key"] == f"sha256:{'z' * 64}#1"
    assert q_ir["status"] == "excluded"
    # Правильный ответ не в public items.
    items = q_ir["phases"][0]["items"]
    assert all("x" != str(i.get("value")) for i in items)
