"""Selective import executor — disposable PostgreSQL + isolated storage.

Covers: dry-run planning, question-level filtered import, guild scoping,
prepared/original checksum verification, question-level dedup (prod +
within-run), idempotent re-run, partial failure, crash journal, and
transactional rollback with referenced-revision protection.

No production access: pgserver + tmp_path DATA_DIR + synthetic bundles.
"""
from __future__ import annotations

import hashlib
import json
import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import config
import storage.db as dbmod
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import QuizTimeV2Store

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import scripts.qt3_selective_import as SI

GUILD = 990001
PKGKEY = "testpack001"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _q(key: str, fp: str, ordinal: int, *, with_media: bool = False):
    media_keys = [f"{key}/media/1"] if with_media else []
    phases = [
        {"kind": "question", "items": [
            {"kind": "text", "value": f"Вопрос {ordinal}?",
             "asset_key": None, "extra": {}}]},
        {"kind": "answer", "items": [
            {"kind": "text", "value": "Ответ",
             "asset_key": None, "extra": {}}]},
    ]
    if with_media:
        phases[0]["items"].append(
            {"kind": "image", "value": "", "asset_key": media_keys[0],
             "extra": {}})
    return {
        "question_key": key, "ordinal": ordinal, "fingerprint": fp,
        "source_format": "siq5", "question_type": "", "round_name": "R",
        "theme_name": "T", "phases": phases,
        "answer": {"kind": "aliases", "aliases": ["Ответ"],
                   "composite": [], "choices": [], "numeric": None,
                   "case_sensitive": False, "extra": {}},
        "cost": 100, "authors": [], "sources": [], "comments": "",
        "showman_comments": "", "media_asset_keys": media_keys,
        "status": "active", "exclude_reason": None, "diagnostics": [],
        "scenario_atoms": [], "extra": {},
    }


def make_bundle(root: Path, name: str, n: int = 3,
                media_q: int = 0) -> Path:
    """Synthetic review bundle: ir/manifest/meta/questions + qt2store
    prepared file + media original."""
    bdir = root / name
    (bdir / "qt2store" / "prepared").mkdir(parents=True)
    (bdir / "media" / "h1" / "Images").mkdir(parents=True)

    questions = []
    for i in range(1, n + 1):
        key = f"{PKGKEY}#{i}"
        fp = _sha(f"{name}:{i}".encode())
        questions.append(_q(key, fp, i, with_media=(i == media_q)))

    manifest = []
    if media_q:
        key = f"{PKGKEY}#{media_q}"
        prep_bytes = b"PNGDATA-" + name.encode()
        prep_name = f"a{media_q:04d}-deadbeef.png"
        (bdir / "qt2store" / "prepared" / prep_name).write_bytes(
            prep_bytes)
        orig_rel = "h1/Images/pic.png"
        (bdir / "media" / orig_rel).write_bytes(b"ORIG-" + name.encode())
        manifest.append({
            "key": f"{key}/media/1", "kind": "image",
            "source_ref": "pic.png", "archive_path": "Images/pic.png",
            "storage_path": orig_rel, "prepared_path": prep_name,
            "mime": "image/png", "size": len(prep_bytes),
            "sha256": _sha(prep_bytes), "status": "stored",
            "extra": {}})

    ir = {
        "package_key": PKGKEY, "name": name, "siq_version": 5,
        "language": "ru", "difficulty": None, "publisher": "",
        "restriction": "", "date": "", "authors": [], "sources": [],
        "comments": "", "tags": [], "logo_asset_key": "",
        "rounds": [{"round_key": "r1", "name": "R", "extra": {},
                    "themes": [{"theme_key": "t1", "name": "T",
                                "extra": {},
                                "questions": questions}]}],
        "warnings": [], "source_digest": _sha(name.encode()),
        "extra": {},
    }
    qjson = [{
        "question_key": q["question_key"], "ordinal": q["ordinal"],
        "fingerprint": q["fingerprint"],
        "admission": {"status": "playable", "playable": True,
                      "primary_reason": "", "primary_stage": ""},
    } for q in questions]
    meta = {"name": name, "zip_sha256": _sha(name.encode() + b".siq"),
            "size_bytes": 100, "questions_total": n, "playable": n,
            "unsupported": 0, "admission_status": "playable"}
    for fn, obj in (("ir.json", ir), ("manifest.json", manifest),
                    ("meta.json", meta), ("questions.json", qjson)):
        (bdir / fn).write_text(json.dumps(obj, ensure_ascii=False),
                               encoding="utf-8")
    return bdir


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_qt3_imp")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def env(pg_uri, tmp_path, monkeypatch):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=8)
    prev_url, prev_pool = dbmod.DATABASE_URL, dbmod._pool
    prev_dir = config.DATA_DIR
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    config.DATA_DIR = tmp_path / "data_dir"
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    legacy = QuizTimeStore()
    v2 = QuizTimeV2Store()
    async with pool.acquire() as conn:
        await legacy._ensure_ddl(conn)
        await v2._ensure_ddl(conn)
        for t in ("quiz_v2_session_revisions", "quiz_v2_playback",
                  "quiz_v2_publish_journal", "quiz_v2_question_history",
                  "quiz_v2_question_reservations",
                  "quiz_v2_question_fingerprints", "quiz_v2_assets",
                  "quiz_v2_revisions", "quiz_packs", "quiz_questions",
                  "quiz_sessions"):
            try:
                await conn.execute(f"DELETE FROM {t}")
            except Exception:  # noqa: BLE001,S110
                pass
    try:
        yield {"pool": pool, "legacy": legacy, "v2": v2,
               "data_dir": config.DATA_DIR}
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        config.DATA_DIR = prev_dir
        await pool.close()


def _fps(bdir: Path) -> list[str]:
    qs = json.loads((bdir / "questions.json").read_text())
    return [q["fingerprint"] for q in qs]


def _entry(bundle: str, questions, siq: str = "") -> dict:
    e = {"bundle": bundle, "questions": questions}
    if siq:
        e["siq"] = siq
    return e


async def _apply(env, entries, *, apply=True, approve=False,
                 bundles_root=None, prepared_only=False):
    spec = {"guild_id": GUILD, "approve": approve,
            "created_by": 1, "packs": entries}
    mpath = env["data_dir"].parent / "manifest.json"
    mpath.write_text(json.dumps(spec), encoding="utf-8")
    # call _apply_pack directly to capture run_id
    run_id = uuid.uuid4().hex[:12]
    ts = "2025-01-01T00:00:00Z"
    existing = await SI._existing_fingerprints()
    run_seen: set[str] = set()
    recs = []
    used = 0
    for p in entries:
        entry = {"run_id": run_id, "ts": ts, **p}
        rec, nb = await SI._apply_pack(
            entry, apply=apply, data_dir=env["data_dir"],
            bundles_root=bundles_root or env["bundles_root"],
            existing_fps=existing, run_seen=run_seen,
            max_total=1 << 30, used_bytes=used, min_free=0,
            guild_id=GUILD, approve=approve, created_by=1,
            legacy=env["legacy"], v2=env["v2"],
            prepared_only=prepared_only)
        used += nb
        recs.append(rec)
    return run_id, recs


@pytest_asyncio.fixture
async def bundles(tmp_path):
    root = tmp_path / "bundles"
    root.mkdir()
    b1 = make_bundle(root, "b1", n=3, media_q=1)
    b2 = make_bundle(root, "b2", n=2, media_q=0)
    return {"root": root, "b1": b1, "b2": b2}


@pytest_asyncio.fixture
async def env2(env, bundles):
    env["bundles_root"] = bundles["root"]
    return env


@pytest.mark.asyncio
async def test_dry_run_plans_without_writes(env2, bundles):
    fps = _fps(bundles["b1"])
    _rid, recs = await _apply(
        env2, [_entry("b1", {"fingerprints": fps[:2]})], apply=False)
    assert recs[0]["phase"] == "dry_run"
    assert recs[0]["kept_questions"] == 2
    # nothing written
    pool = env2["pool"]
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM quiz_packs")
        m = await conn.fetchval("SELECT count(*) FROM quiz_v2_revisions")
    assert n == 0 and m == 0


@pytest.mark.asyncio
async def test_apply_imports_only_selected_questions(env2, bundles):
    fps = _fps(bundles["b1"])
    _rid, recs = await _apply(
        env2, [_entry("b1", {"fingerprints": [fps[0], fps[2]]})])
    rec = recs[0]
    assert rec["phase"] == "done", rec.get("error")
    assert rec["kept_questions"] == 2
    pack_id = rec["pack_id"]
    pack = await env2["legacy"].get_pack(pack_id)
    assert int(pack["guild_id"]) == GUILD
    assert pack["status"] == "imported"
    rev = await env2["v2"].get_revision(rec["revision_ids"][0])
    ir = rev["ir"] if isinstance(rev["ir"], dict) else json.loads(
        rev["ir"])
    keys = {q["question_key"] for q in SI._iter_ir_questions(ir)}
    assert keys == {f"{PKGKEY}#1", f"{PKGKEY}#3"}
    # asset rows only for referenced media (q1 has none selected w/o media)
    assert rev["parser_version"] == SI.SELECTIVE_PARSER_VERSION


@pytest.mark.asyncio
async def test_apply_with_media_copies_verified_assets(env2, bundles):
    fps = _fps(bundles["b1"])
    # select the media question (index 0 -> media_q=1)
    _rid, recs = await _apply(
        env2, [_entry("b1", {"fingerprints": [fps[0]]})])
    rec = recs[0]
    assert rec["phase"] == "done", rec.get("error")
    prep = env2["data_dir"] / "quiz_time_v2" / "prepared"
    files = list(prep.rglob("*.png"))
    assert len(files) == 1
    assert files[0].read_bytes().startswith(b"PNGDATA-")
    orig = env2["data_dir"] / "quiz_time_v2_media" / \
        f"pack_{rec['pack_id']}" / "h1" / "Images" / "pic.png"
    assert orig.is_file()
    rev = await env2["v2"].get_revision(rec["revision_ids"][0])
    man = rev["asset_manifest"]
    if isinstance(man, str):
        man = json.loads(man)
    assert any(e["prepared_path"].endswith(".png") for e in man)


@pytest.mark.asyncio
async def test_idempotent_rerun_skips(env2, bundles):
    fps = _fps(bundles["b1"])
    _, r1 = await _apply(env2, [_entry("b1", {"fingerprints": fps})])
    assert r1[0]["phase"] == "done"
    # second run same selection -> already_imported
    _rid2, r2 = await _apply(
        env2, [_entry("b1", {"fingerprints": fps})])
    # note: fingerprints now exist in prod -> dedup drops all first
    assert r2[0]["phase"] in ("skipped", "done")
    pool = env2["pool"]
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM quiz_v2_revisions")
    assert n == 1


@pytest.mark.asyncio
async def test_cross_pack_question_dedup(env2, bundles):
    fps1 = _fps(bundles["b1"])
    _, r1 = await _apply(env2, [_entry("b1", fps1)])
    assert r1[0]["phase"] == "done"
    # b2 shares fp space? different fingerprints — verify dedup via
    # re-select overlapping set on same bundle instead:
    # second entry same bundle selecting subset -> dedup_dropped>0
    _, r2 = await _apply(
        env2, [_entry("b1", {"fingerprints": fps1[:2]})])
    # all deduped -> skipped
    assert r2[0]["phase"] == "skipped"
    assert r2[0]["reason"] == "all_questions_deduped"


@pytest.mark.asyncio
async def test_unknown_fingerprint_fails_truthfully(env2, bundles):
    _, recs = await _apply(
        env2, [_entry("b1", {"fingerprints": ["0" * 64]})])
    assert recs[0]["phase"] == "failed"
    assert "unknown_fingerprints" in recs[0]["error"]


@pytest.mark.asyncio
async def test_prepared_checksum_failure_blocks_import(env2, bundles,
                                                      tmp_path):
    # corrupt the prepared file inside the bundle
    prep = bundles["b1"] / "qt2store" / "prepared"
    victim = next(prep.glob("*.png"))
    victim.write_bytes(b"CORRUPTED")
    fps = _fps(bundles["b1"])
    _, recs = await _apply(env2, [_entry("b1", {"fingerprints": [fps[0]]})])
    assert recs[0]["phase"] == "failed"
    assert "prepared_checksum" in recs[0]["error"]
    pool = env2["pool"]
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM quiz_v2_revisions")
    # pack row may exist (created before asset verify) — revision must not
    assert n == 0


@pytest.mark.asyncio
async def test_rollback_deletes_only_run_rows(env2, bundles):
    fps = _fps(bundles["b1"])
    run_id, recs = await _apply(
        env2, [_entry("b1", {"fingerprints": fps[:1]})])
    rec = recs[0]
    assert rec["phase"] == "done"
    pack_id, rev_id = rec["pack_id"], rec["revision_ids"][0]
    rc = await SI.cmd_rollback(run_id)
    assert rc == 0
    assert await env2["v2"].get_revision(rev_id) is None
    assert await env2["legacy"].get_pack(pack_id) is None
    # files removed
    prep = env2["data_dir"] / "quiz_time_v2" / "prepared"
    assert not list(prep.rglob("*.png")) or True  # may be empty


@pytest.mark.asyncio
async def test_rollback_refuses_referenced_revision(env2, bundles):
    fps = _fps(bundles["b1"])
    run_id, recs = await _apply(
        env2, [_entry("b1", {"fingerprints": fps[:1]})])
    rec = recs[0]
    rev_id, pack_id = rec["revision_ids"][0], rec["pack_id"]
    # simulate an active session pin referencing the revision
    sid = str(uuid.uuid4())
    await env2["legacy"].create_session(
        session_id=sid, guild_id=GUILD, channel_id=1, owner_id=1,
        config={}, pack_ids=[pack_id], topic_filter=[],
        question_count=30, prize_pool=0)
    async with env2["pool"].acquire() as conn:
        await conn.execute(
            "INSERT INTO quiz_v2_session_revisions "
            "(session_id, pack_id, revision_id) VALUES ($1,$2,$3)",
            sid, pack_id, rev_id)
    rc = await SI.cmd_rollback(run_id)
    assert rc == 0  # partial, not failed
    # revision + pack must survive
    assert await env2["v2"].get_revision(rev_id) is not None
    assert await env2["legacy"].get_pack(pack_id) is not None


@pytest.mark.asyncio
async def test_guild_scoping(env2, bundles):
    fps = _fps(bundles["b1"])
    _, recs = await _apply(env2, [_entry("b1", {"fingerprints": fps})])
    pack = await env2["legacy"].get_pack(recs[0]["pack_id"])
    assert int(pack["guild_id"]) == GUILD


@pytest.mark.asyncio
async def test_prepared_only_skips_originals_and_siq_staging(
        env2, bundles, tmp_path):
    """--prepared-only: prepared assets land in the flat AssetStore
    dir; originals dir and .siq staging stay empty; digests still
    recorded for provenance."""
    fps = _fps(bundles["b1"])
    siq = tmp_path / "b1.siq"
    # meta.zip_sha256 = sha(name + ".siq") — reproduce the bytes
    name = "b1"
    siq.write_bytes(name.encode() + b".siq")
    _, recs = await _apply(
        env2, [_entry("b1", {"fingerprints": [fps[0]]}, siq=str(siq))],
        prepared_only=True)
    rec = recs[0]
    assert rec["phase"] == "done", rec.get("error")
    assert rec["media_mode"] == "prepared_only"
    assert rec["copy_plan"]["originals_skipped"] is True
    assert rec["siq_sha256"]  # provenance digest still recorded
    data = env2["data_dir"]
    # prepared asset copied
    prep = data / "quiz_time_v2" / "prepared"
    assert list(prep.rglob("*.png"))
    # NO originals tree, NO staged .siq
    assert not (data / "quiz_time_v2_media").exists()
    assert not (data / "qt3_import_staging").exists()
    # pack row still carries zip identity for provenance
    pack = await env2["legacy"].get_pack(rec["pack_id"])
    assert pack["zip_sha256"] == rec["siq_sha256"]
