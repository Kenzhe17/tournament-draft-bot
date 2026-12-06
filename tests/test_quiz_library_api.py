"""API-тесты Control Center — Quiz Library (Agent 08, read-only).

Покрытие на реальном PostgreSQL (pgserver) + dependency_overrides:
- доступ: quiz.library perm (organizer/admin/owner) → 200;
  viewer/moderator/без perm → 403; без сессии → 401;
- guild isolation: чужой pack → 404 на ВСЕХ endpoint'ах, включая
  media; общий pack (guild_id NULL) виден всем;
- IDOR: revision/question/asset, не принадлежащие pack'у → 404;
- path traversal: storage_path/relative_path с '..' → 404;
  mime allowlist: html → 415; Range → 206;
- V2: список/деталь вопросов, фильтры, admission merge, pins;
- V1: список/деталь/media fallback для паков без ревизий.
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
httpx = pytest.importorskip("httpx")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

import config
import storage.db as dbmod
from control_center.auth import PanelUser, current_user
from control_center.main import create_app
from control_center.routers import quiz_library as ql_api
from storage.quiz_time_store import DDL as LEGACY_DDL
from storage.quiz_time_store import quiz_time_store
from storage.quiz_time_v2_store import V2_DDL, QuizTimeV2Store

GUILD = 555
OTHER_GUILD = 777
OWNER_ID = 424242


def _png_bytes() -> bytes:
    """Минимальный валидный PNG 1x1."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw = zlib.compress(b"\x00\x00\x00\x00")
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_quiz_library")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def db(pg_uri, tmp_path, monkeypatch):
    """Реальная PG + временный DATA_DIR для media roots."""
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=6)
    prev_url, prev_pool = dbmod.DATABASE_URL, dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    v2 = QuizTimeV2Store()
    async with pool.acquire() as conn:
        await conn.execute(LEGACY_DDL)
        await conn.execute(V2_DDL)
        for t in (
            "quiz_v2_publish_event_msgs", "quiz_v2_publish_events",
            "quiz_v2_publish_journal", "quiz_v2_session_revisions",
            "quiz_v2_playback", "quiz_v2_assets", "quiz_v2_revisions",
            "quiz_v2_prepare_jobs",
            "quiz_answers", "quiz_rounds", "quiz_sessions",
            "quiz_restrictions", "quiz_automod_state",
            "quiz_question_history", "quiz_player_stats",
            "quiz_reward_ledger", "quiz_questions", "quiz_packs"):
            try:
                await conn.execute(f"DELETE FROM {t}")
            except Exception:  # noqa: BLE001, S110 — таблицы могут
                pass              # отсутствовать до DDL
    ql_api._rev_cache.clear()
    try:
        yield {"pool": pool, "v2": v2, "data_dir": data_dir}
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()
        ql_api._rev_cache.clear()


@pytest_asyncio.fixture
async def app(db):
    return create_app()


@pytest_asyncio.fixture
async def client(app):
    import httpx as _h
    async with _h.AsyncClient(
            transport=_h.ASGITransport(app=app),
            base_url="http://test") as c:
        yield c


def _auth(app, user: PanelUser):
    app.dependency_overrides[current_user] = lambda: user


def _user(uid=OWNER_ID, guild=GUILD, role="organizer",
          perms=("quiz.library",)):
    return PanelUser(
        {"sub": str(uid), "username": "t", "avatar": "",
         "guild_id": guild, "role": role}, set(perms))


# ------------------------------------------------------------ fixtures

def _v1_pack(name="V1 Pack", sha="sha-v1", guild_id=GUILD,
             media_dir=""):
    q = SimpleNamespace(
        ordinal=1, round_name="Раунд 1", theme_name="Тема А",
        question_type="text", text="Столица Франции?",
        right_answers=["Париж"], wrong_answers=["Лондон", "Рим"],
        cost=500, comments="коммент", showman_comments="showman",
        sources=[{"name": "wiki"}],
        media=[SimpleNamespace(
            kind="image", original_name="paris.png",
            archive_name="paris.png", relative_path="img/paris.png",
            mime="image/png", size=100, sha256="x", is_ref=True,
            external_url=None, phash=None)],
        fingerprint="fp-v1-1", image_phash=None,
        status="active", exclude_reason=None)
    return SimpleNamespace(
        name=name, version=4, package_id="pkg1", language="ru",
        difficulty=2, publisher="pub", restriction="", date="2024",
        authors=[{"name": "a1"}], sources=[{"name": "s1"}],
        comments="", tags=["geo"], questions=[q], media_files={},
        zip_sha256=sha, zip_size=2048, warnings=[]), media_dir


async def _import_v1(gid=GUILD, name="V1 Pack", sha="sha-v1",
                     media_dir=""):
    pack, mdir = _v1_pack(name=name, sha=sha, media_dir=media_dir)
    return await quiz_time_store.import_pack(
        pack, guild_id=gid, zip_path="/tmp/x.zip", media_dir=mdir)


def _ir(digest="d" * 64, text="2+2?", aliases=None, with_media=False):
    media_item = []
    if with_media:
        media_item = [{
            "kind": "image", "value": "pic.png",
            "asset_key": "pkg#1/media/1"}]
    return {
        "package_key": "pkg", "name": "V2 Pack", "siq_version": 5,
        "language": "ru",
        "rounds": [{
            "round_key": "pkg/r1", "name": "Раунд 1",
            "themes": [{
                "theme_key": "pkg/r1/t1", "name": "Тема А",
                "questions": [
                    {"question_key": "pkg#1", "ordinal": 1,
                     "phases": [{"kind": "question", "items": [
                         {"kind": "text", "value": text},
                         *media_item]}],
                     "answer": {"kind": "aliases",
                                "aliases": aliases or ["4"]},
                     "status": "active"},
                    {"question_key": "pkg#2", "ordinal": 2,
                     "phases": [{"kind": "question", "items": [
                         {"kind": "text", "value": "3+3?"}]}],
                     "answer": {"kind": "aliases", "aliases": ["6"]},
                     "status": "active"},
                ],
            }],
        }],
        "source_digest": digest,
    }


async def _mk_v2_pack(db, gid=GUILD, sha="sha-v2", digest=None,
                      with_media=False, manifest=None):
    digest = digest or (sha * 8)[:64]
    pack_id = await _import_v1(gid=gid, name="V2 Pack", sha=sha,
                               media_dir="")
    rev = (await db["v2"].create_revision(
        pack_id=pack_id, ir=_ir(digest=digest, with_media=with_media),
        asset_manifest=manifest or [],
        compat_status="supported",
        compat_reasons=[],
        compat_verdicts={"structural": {"status": "supported",
                                       "codes": []},
                         "technical": {"status": "supported",
                                       "codes": []},
                         "runtime": {"status": "pending", "codes": []}},
        source_digest=digest))["revision"]
    return pack_id, rev


def _manifest_entry(key="pkg#1/media/1", storage="img/pic.png",
                    prepared="", status="stored", mime="image/png"):
    return {"key": key, "kind": "image", "source_ref": "pic.png",
            "archive_path": "", "storage_path": storage,
            "prepared_path": prepared, "mime": mime,
            "size": 100, "sha256": "x", "status": status}


# ------------------------------------------------------------ доступ

@pytest.mark.asyncio
async def test_unauthorized_401(client, app):
    app.dependency_overrides.pop(current_user, None)
    r = await client.get("/api/quiz-library/packs")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_forbidden_roles(client, app, db):
    pid, _ = await _mk_v2_pack(db)
    for perms in ({"panel.view"}, {"settings.view"}, set(),
                  {"tournament.manage"}):
        _auth(app, _user(perms=perms))
        r = await client.get("/api/quiz-library/packs")
        assert r.status_code == 403, perms
        r = await client.get(f"/api/quiz-library/packs/{pid}")
        assert r.status_code == 403, perms


@pytest.mark.asyncio
async def test_organizer_admin_owner_ok(client, app, db):
    pid, rev = await _mk_v2_pack(db)
    for role, perms in (("organizer", {"quiz.library"}),
                        ("admin", {"quiz.library"}),
                        ("owner", {"*"})):
        _auth(app, _user(role=role, perms=perms))
        r = await client.get("/api/quiz-library/packs")
        assert r.status_code == 200, role
        assert any(p["id"] == pid for p in r.json()["packs"])
        r = await client.get(f"/api/quiz-library/packs/{pid}")
        assert r.status_code == 200, role
        assert r.json()["selected_revision"]["id"] == rev["id"]


# ------------------------------------------------------------ packs

@pytest.mark.asyncio
async def test_packs_catalog_fields(client, app, db):
    pid, rev = await _mk_v2_pack(db)
    await db["v2"].enqueue_prepare_job(pack_id=pid)
    _auth(app, _user())
    r = await client.get("/api/quiz-library/packs")
    assert r.status_code == 200
    pack = next(p for p in r.json()["packs"] if p["id"] == pid)
    assert pack["name"] == "V2 Pack"
    assert pack["status"] == "imported"
    assert pack["total_questions"] == 1
    assert pack["latest_revision_id"] == rev["id"]
    assert pack["revisions"][0]["compat_status"] == "supported"
    assert pack["revisions"][0]["compat_levels"]["structural"]["status"] \
        == "supported"
    assert pack["prepare_job"]["status"] == "pending"
    assert pack["admission"]["questions_total"] == 2
    assert pack["admission"]["counts"]


@pytest.mark.asyncio
async def test_pack_detail_revision_selection(client, app, db):
    pid, rev1 = await _mk_v2_pack(db, sha="sha-a", digest="a" * 64)
    rev2 = (await db["v2"].create_revision(
        pack_id=pid, ir=_ir(digest="b" * 64, text="9*9?"),
        source_digest="b" * 64,
        parser_version="siq-importer/1+prepared/1"))["revision"]
    _auth(app, _user())
    r = await client.get(f"/api/quiz-library/packs/{pid}")
    body = r.json()
    assert len(body["revisions"]) == 2
    # default — последняя ревизия
    assert body["selected_revision"]["id"] == rev2["id"]
    assert body["v2"]["questions_total"] == 2
    # явный выбор старой ревизии
    r = await client.get(
        f"/api/quiz-library/packs/{pid}?revision_id={rev1['id']}")
    assert r.json()["selected_revision"]["id"] == rev1["id"]
    # rounds/themes breakdown присутствует
    assert body["v2"]["rounds_themes"]["rounds"]
    assert body["v1_questions"]["total"] == 1


@pytest.mark.asyncio
async def test_pack_not_found_and_cross_guild(client, app, db):
    pid, rev = await _mk_v2_pack(db, gid=OTHER_GUILD, sha="sha-x",
                               digest="f" * 64)
    _auth(app, _user(guild=GUILD))
    for path in (
        f"/api/quiz-library/packs/{pid}",
        f"/api/quiz-library/packs/{pid}/questions",
        f"/api/quiz-library/packs/{pid}/questions/pkg%231",
        (f"/api/quiz-library/packs/{pid}/revisions/{rev['id']}"
         "/assets/content?key=k&variant=auto"),
    ):
        r = await client.get(path)
        assert r.status_code == 404, path
    # чужой guild не видит pack и в списке
    r = await client.get("/api/quiz-library/packs")
    assert all(p["id"] != pid for p in r.json()["packs"])
    # несуществующий pack — 404
    r = await client.get("/api/quiz-library/packs/999999")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_global_pack_visible_to_all_guilds(client, app, db):
    pid, _ = await _mk_v2_pack(db, gid=None, sha="sha-g",
                             digest="0" * 64)
    _auth(app, _user(guild=OTHER_GUILD))
    r = await client.get(f"/api/quiz-library/packs/{pid}")
    assert r.status_code == 200


# ------------------------------------------------------- questions v2

@pytest.mark.asyncio
async def test_questions_v2_list_and_filters(client, app, db):
    manifest = [_manifest_entry()]
    pid, rev = await _mk_v2_pack(db, sha="sha-q", digest="1" * 64,
                                 with_media=True, manifest=manifest)
    _auth(app, _user())
    r = await client.get(f"/api/quiz-library/packs/{pid}/questions")
    assert r.status_code == 200
    body = r.json()
    assert body["engine"] == "v2"
    assert body["total"] == 2
    assert body["revision"]["id"] == rev["id"]
    q1 = next(i for i in body["items"] if i["question_key"] == "pkg#1")
    assert q1["has_media"] is True
    assert "image" in q1["media_kinds"]
    assert q1["admission"]["status"]

    # search
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?q=3%2B3")
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["question_key"] == "pkg#2"
    # theme filter
    from urllib.parse import quote
    theme = quote("Тема А")
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?theme={theme}")
    assert r.json()["total"] == 2
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?theme=NoSuchTheme")
    assert r.json()["total"] == 0
    # media filter
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?media=with")
    assert r.json()["total"] == 1
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?media=image")
    assert r.json()["total"] == 1
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?media=without")
    assert r.json()["total"] == 1
    # playability filter (admission status)
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?playability=all")
    assert r.json()["total"] == 2
    # status filter
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?status=excluded")
    assert r.json()["total"] == 0
    # pagination
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?limit=1&offset=1")
    body = r.json()
    assert body["total"] == 2 and len(body["items"]) == 1
    # engine=v1 fallback для того же pack
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?engine=v1")
    assert r.json()["engine"] == "v1"
    assert r.json()["total"] == 1


@pytest.mark.asyncio
async def test_questions_v2_revision_idor(client, app, db):
    pid_a, rev_a = await _mk_v2_pack(db, sha="sha-ia", digest="2" * 64)
    pid_b, rev_b = await _mk_v2_pack(db, sha="sha-ib", digest="3" * 64)
    _auth(app, _user())
    # ревизия чужого пакета под pack A → 404
    r = await client.get(
        f"/api/quiz-library/packs/{pid_a}/questions"
        f"?revision_id={rev_b['id']}")
    assert r.status_code == 404
    # валидная ревизия pack A
    r = await client.get(
        f"/api/quiz-library/packs/{pid_a}/questions"
        f"?revision_id={rev_a['id']}")
    assert r.status_code == 200
    assert pid_b > 0


@pytest.mark.asyncio
async def test_question_detail_v2(client, app, db):
    manifest = [_manifest_entry(prepared="a1-abc.png")]
    pid, rev = await _mk_v2_pack(db, sha="sha-d", digest="4" * 64,
                                 with_media=True, manifest=manifest)
    _auth(app, _user())
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions/pkg%231")
    assert r.status_code == 200
    body = r.json()
    q = body["question"]
    assert q["question_key"] == "pkg#1"
    assert q["answer"]["aliases"] == ["4"]
    assert body["revision"]["id"] == rev["id"]
    assert "pkg#1/media/1" in body["media"]
    asset = body["media"]["pkg#1/media/1"]
    assert asset["kind"] == "image"
    assert "content_url" in asset
    # несуществующий question_key → 404
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions/pkg%2399")
    assert r.status_code == 404


# ------------------------------------------------------- questions v1

@pytest.mark.asyncio
async def test_questions_v1_fallback(client, app, db, tmp_path,
                                     monkeypatch):
    media_dir = tmp_path / "quiz_media" / "sha16"
    (media_dir / "img").mkdir(parents=True)
    (media_dir / "img" / "paris.png").write_bytes(_png_bytes())
    pid = await _import_v1(media_dir=str(media_dir))
    _auth(app, _user())
    r = await client.get(f"/api/quiz-library/packs/{pid}/questions")
    body = r.json()
    assert body["engine"] == "v1"
    assert body["total"] == 1
    it = body["items"][0]
    assert it["has_media"] is True
    assert "image" in it["media_kinds"]
    assert it["answer_count"] == 1
    # detail
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/v1/questions/{it['id']}")
    assert r.status_code == 200
    q = r.json()["question"]
    assert q["right_answers"] == ["Париж"]
    assert q["text"] == "Столица Франции?"
    assert r.json()["media"][0]["available"] is True
    # media content
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/v1/questions/{it['id']}"
        f"/media/0")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/png")
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    # range request
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/v1/questions/{it['id']}"
        f"/media/0", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206
    assert r.headers["content-range"].startswith("bytes 0-9/")
    assert len(r.content) == 10
    # index out of range
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/v1/questions/{it['id']}"
        f"/media/5")
    assert r.status_code == 404
    # question чужого pack'а → 404
    pid2 = await _import_v1(sha="sha-v1b")
    r = await client.get(
        f"/api/quiz-library/packs/{pid2}/v1/questions/{it['id']}")
    assert r.status_code == 404


# ------------------------------------------------------------- media v2

@pytest.mark.asyncio
async def test_asset_content_source_and_prepared(client, app, db):
    data_dir = db["data_dir"]
    pack_id, rev = await _mk_v2_pack(
        db, sha="sha-m", digest="5" * 64, with_media=True,
        manifest=[_manifest_entry(storage="img/pic.png",
                                  prepared="a1-xyz.png")])
    # source original
    src_dir = data_dir / "quiz_time_v2_media" / f"pack_{pack_id}" / "img"
    src_dir.mkdir(parents=True)
    (src_dir / "pic.png").write_bytes(_png_bytes())
    # prepared derivative
    prep_dir = data_dir / "quiz_time_v2" / "prepared"
    prep_dir.mkdir(parents=True)
    (prep_dir / "a1-xyz.png").write_bytes(_png_bytes())
    _auth(app, _user())
    base = (f"/api/quiz-library/packs/{pack_id}"
            f"/revisions/{rev['id']}/assets/content?key=pkg%231"
            "%2Fmedia%2F1")
    # auto → prepared preferred
    r = await client.get(f"{base}&variant=auto")
    assert r.status_code == 200
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert r.headers["cache-control"] == "private, no-store"
    # explicit variants
    r = await client.get(f"{base}&variant=prepared")
    assert r.status_code == 200
    r = await client.get(f"{base}&variant=source")
    assert r.status_code == 200
    # range
    r = await client.get(f"{base}&variant=source",
                         headers={"Range": "bytes=0-7"})
    assert r.status_code == 206
    assert len(r.content) == 8


@pytest.mark.asyncio
async def test_asset_content_guards(client, app, db):
    data_dir = db["data_dir"]
    pack_id, rev = await _mk_v2_pack(
        db, sha="sha-g2", digest="6" * 64, with_media=True,
        manifest=[
            _manifest_entry(key="ok", storage="img/a.png"),
            _manifest_entry(key="evil", storage="../../secret.png"),
            _manifest_entry(key="html", storage="img/x.html",
                            mime="text/html"),
            _manifest_entry(key="missing", storage="img/nope.png"),
        ])
    src_dir = data_dir / "quiz_time_v2_media" / f"pack_{pack_id}" / "img"
    src_dir.mkdir(parents=True)
    (src_dir / "a.png").write_bytes(_png_bytes())
    (src_dir / "x.html").write_text("<script>alert(1)</script>")
    # traversal attempt через ".." в storage_path → containment fail
    (data_dir / "secret.png").write_bytes(_png_bytes())
    _auth(app, _user())
    base = (f"/api/quiz-library/packs/{pack_id}"
            f"/revisions/{rev['id']}/assets/content")
    r = await client.get(f"{base}?key=evil&variant=source")
    assert r.status_code == 404
    r = await client.get(f"{base}?key=html&variant=source")
    assert r.status_code == 415
    r = await client.get(f"{base}?key=missing&variant=source")
    assert r.status_code == 404
    r = await client.get(f"{base}?key=nonexistent&variant=auto")
    assert r.status_code == 404
    r = await client.get(f"{base}?key=ok&variant=bogus")
    assert r.status_code == 422
    # чужая ревизия → 404
    _, rev_b = await _mk_v2_pack(db, sha="sha-g3", digest="7" * 64)
    r = await client.get(
        f"/api/quiz-library/packs/{pack_id}"
        f"/revisions/{rev_b['id']}/assets/content?key=ok")
    assert r.status_code == 404
    # media чужого guild'а → 404 (IDOR)
    pid_x, rev_x = await _mk_v2_pack(db, gid=OTHER_GUILD, sha="sha-g4",
                                     digest="8" * 64)
    r = await client.get(
        f"/api/quiz-library/packs/{pid_x}"
        f"/revisions/{rev_x['id']}/assets/content?key=ok")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_v1_media_path_traversal(client, app, db, tmp_path):
    media_dir = tmp_path / "qm" / "s"
    media_dir.mkdir(parents=True)
    (media_dir / "ok.png").write_bytes(_png_bytes())
    pack = SimpleNamespace(
        name="T", version=4, package_id="p", language="ru",
        difficulty=None, publisher="", restriction="", date="",
        authors=[], sources=[], comments="", tags=[],
        questions=[SimpleNamespace(
            ordinal=1, round_name="", theme_name="", question_type="t",
            text="?", right_answers=["a"], wrong_answers=[],
            cost=None, comments="", showman_comments="", sources=[],
            media=[
                SimpleNamespace(
                    kind="image", original_name="ok.png",
                    archive_name="", relative_path="ok.png",
                    mime="image/png", size=1, sha256="",
                    is_ref=True, external_url=None, phash=None),
                SimpleNamespace(
                    kind="image", original_name="evil.png",
                    archive_name="", relative_path="../evil.png",
                    mime="image/png", size=1, sha256="",
                    is_ref=True, external_url=None, phash=None),
            ],
            fingerprint="f", image_phash=None, status="active",
            exclude_reason=None)],
        media_files={}, zip_sha256="trav", zip_size=1, warnings=[])
    pid = await quiz_time_store.import_pack(
        pack, guild_id=GUILD, zip_path="x", media_dir=str(media_dir))
    (tmp_path / "qm" / "evil.png").write_bytes(_png_bytes())
    _auth(app, _user())
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?engine=v1")
    qid = r.json()["items"][0]["id"]
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/v1/questions/{qid}/media/0")
    assert r.status_code == 200
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/v1/questions/{qid}/media/1")
    assert r.status_code == 404  # traversal отклонён


@pytest.mark.asyncio
async def test_empty_pack(client, app, db):
    pack = SimpleNamespace(
        name="Empty", version=4, package_id="e", language="ru",
        difficulty=None, publisher="", restriction="", date="",
        authors=[], sources=[], comments="", tags=[], questions=[],
        media_files={}, zip_sha256="empty1", zip_size=1, warnings=[])
    pid = await quiz_time_store.import_pack(
        pack, guild_id=GUILD, zip_path="x", media_dir="")
    _auth(app, _user())
    r = await client.get(f"/api/quiz-library/packs/{pid}/questions")
    assert r.status_code == 200
    assert r.json()["total"] == 0
    r = await client.get(f"/api/quiz-library/packs/{pid}")
    body = r.json()
    assert body["v1_questions"]["total"] == 0
    assert body["v2"] is None
    assert body["revisions"] == []


@pytest.mark.asyncio
async def test_revision_pin_counts(client, app, db):
    """Pinned revision отображается в detail (session pin)."""
    pid, rev = await _mk_v2_pack(db, sha="sha-pin", digest="9" * 64)
    # сессия + pin через V2 store API
    from storage.quiz_time_store import QuizTimeStore
    legacy = QuizTimeStore()
    sid = "12345678-1234-1234-1234-123456789abc"
    await legacy.create_session(
        session_id=sid, guild_id=GUILD, channel_id=1, owner_id=1,
        config={}, pack_ids=[pid], topic_filter=[],
        question_count=1, prize_pool=0)
    await db["v2"].pin_session_revision(sid, pid, rev["id"])
    _auth(app, _user())
    r = await client.get(f"/api/quiz-library/packs/{pid}")
    revs = r.json()["revisions"]
    assert revs[0]["pinned_sessions"] == 1
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions/pkg%231")
    assert r.json()["revision"]["pinned_sessions"] == 1


# ------------------------------------------------- acceptance additions

@pytest.mark.asyncio
async def test_search_matches_answers_v2(client, app, db):
    """Поиск q= находит вопрос по каноническому ответу/alias (V2)."""
    pid, _ = await _mk_v2_pack(db, sha="sha-s", digest="a1" * 32,
                             with_media=False)
    _auth(app, _user())
    # alias "4" — ответ pkg#1; текст вопроса не содержит "4" как
    # отдельный токен поиска по display "4"
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?q=4")
    keys = {i["question_key"] for i in r.json()["items"]}
    assert "pkg#1" in keys
    # поиск по уникальному alias
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?q=6")
    keys = {i["question_key"] for i in r.json()["items"]}
    assert "pkg#2" in keys


@pytest.mark.asyncio
async def test_search_matches_answers_v1(client, app, db):
    """V1: q= ищет и по right_answers/wrong_answers (JSONB)."""
    pid = await _import_v1(sha="sha-sv1")
    _auth(app, _user())
    # "Париж" — right_answer; "Лондон" — wrong_answer
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?engine=v1&q="
        + "%D0%9F%D0%B0%D1%80%D0%B8%D0%B6")  # Париж
    assert r.json()["total"] == 1
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?engine=v1&q="
        + "%D0%9B%D0%BE%D0%BD%D0%B4%D0%BE%D0%BD")  # Лондон
    assert r.json()["total"] == 1
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions?engine=v1&q=zzz")
    assert r.json()["total"] == 0


@pytest.mark.asyncio
async def test_json_responses_no_store(client, app, db):
    """Защищённые JSON-ответы: Cache-Control no-store + nosniff."""
    pid, _rev = await _mk_v2_pack(db, sha="sha-h", digest="b2" * 32)
    _auth(app, _user())
    for path in (
        "/api/quiz-library/packs",
        f"/api/quiz-library/packs/{pid}",
        f"/api/quiz-library/packs/{pid}/questions",
        f"/api/quiz-library/packs/{pid}/questions/pkg%231",
    ):
        r = await client.get(path)
        assert r.status_code == 200, path
        assert r.headers["cache-control"] == "private, no-store", path
        assert r.headers["x-content-type-options"] == "nosniff", path


@pytest.mark.asyncio
async def test_real_session_grant_lifecycle(client, app, db,
                                            monkeypatch):
    """Реальный current_user (БЕЗ dependency_overrides):

    - viewer-сессия без гранта → 403;
    - grant_permission(quiz.library) в БД → 200 на следующем запросе
      (effective_permissions перечитывается на каждый запрос);
    - revoke_permission → сразу 403 (revocation без перелогина);
    - просроченный/поддельный токен → 401.
    """
    from control_center import config as cc_config
    from control_center import security
    monkeypatch.setattr(cc_config, "SESSION_SECRET", "s" * 40)
    from storage import admin_config_store as acs

    await db["pool"].execute(acs.SCHEMA)
    uid = 880001
    tok = security.issue_session({
        "sub": str(uid), "username": "viewer1", "avatar": "",
        "guild_id": GUILD, "role": "viewer"})
    client.cookies.set("cc_session", tok)

    r = await client.get("/api/quiz-library/packs")
    assert r.status_code == 403

    await acs.grant_permission(GUILD, uid, "quiz.library")
    try:
        r = await client.get("/api/quiz-library/packs")
        assert r.status_code == 200
        # и media endpoint тоже открывается грантом
        pid, rev = await _mk_v2_pack(db, sha="sha-sess",
                                     digest="c3" * 32)
        r = await client.get(
            f"/api/quiz-library/packs/{pid}"
            f"/revisions/{rev['id']}/assets/content?key=x")
        assert r.status_code == 404  # auth OK, asset нет — не 403
    finally:
        await acs.revoke_permission(GUILD, uid, "quiz.library")

    r = await client.get("/api/quiz-library/packs")
    assert r.status_code == 403

    # просроченная сессия → 401
    expired = security.issue_session({
        "sub": str(uid), "username": "v", "avatar": "",
        "guild_id": GUILD, "role": "viewer"}, ttl=-10)
    client.cookies.set("cc_session", expired)
    r = await client.get("/api/quiz-library/packs")
    assert r.status_code == 401

    # подделанный токен → 401
    client.cookies.set("cc_session", tok[:-4] + "AAAA")
    r = await client.get("/api/quiz-library/packs")
    assert r.status_code == 401


# ------------------------------------------------- smart answers preview

async def _put_smart_artifact(db, rev_id, qkey="pkg#1",
                              aliases=None):
    """Реальный shadow-compile одного AnswerSpec -> artifact row."""
    from services.quiz_time.v2 import contracts as C
    from services.quiz_time.v2.smart import compiler as SC
    spec = C.AnswerSpec.from_dict(
        {"kind": "aliases", "aliases": aliases or ["4"]})
    art = SC.compile_answer_spec(
        spec, question_key=qkey, revision_id=int(rev_id))
    ok = await db["v2"].put_acceptance_artifact(
        revision_id=int(rev_id), question_key=qkey,
        compiler_fingerprint=art.compiler_fingerprint,
        spec_version=art.spec_version,
        matching_mode=art.matching_mode,
        artifact=art.to_dict())
    assert ok
    return art


@pytest.mark.asyncio
async def test_smart_preview_in_question_detail(client, app, db):
    """preview/1 payload в detail: shadow_only, L0/generated split,
    coverage, fingerprint — read-only."""
    pid, rev = await _mk_v2_pack(db, sha="sha-sm1", digest="d4" * 32)
    art = await _put_smart_artifact(db, int(rev["id"]))
    _auth(app, _user())
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions/pkg%231"
        f"?revision_id={rev['id']}")
    assert r.status_code == 200
    sm = r.json()["smart"]
    assert sm is not None
    assert sm["schema"] == "preview/1"
    assert sm["shadow_only"] is True
    assert sm["compiler_fingerprint"] == art.compiler_fingerprint
    assert sm["answer_class"] == art.answer_class
    assert sm["coverage"]["status"] == art.coverage.status
    assert any(a["layer"] == "L0" for a in sm["original_aliases"])
    # вопрос без артефакта → smart: null
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions/pkg%232"
        f"?revision_id={rev['id']}")
    assert r.json()["smart"] is None


@pytest.mark.asyncio
async def test_acceptance_test_verdicts(client, app, db):
    """acceptance-test: smart shadow verdict + legacy production
    match_answer_spec; 404 без артефакта/по чужому fingerprint;
    cross-guild → 404."""
    pid, rev = await _mk_v2_pack(db, sha="sha-sm2", digest="e5" * 32)
    await _put_smart_artifact(db, int(rev["id"]))
    _auth(app, _user())
    base = (f"/api/quiz-library/packs/{pid}/questions/pkg%231"
            f"/acceptance-test?revision_id={rev['id']}")

    r = await client.get(base + "&message=4")
    assert r.status_code == 200
    j = r.json()
    assert j["shadow_only"] is True and j["experimental"] is True
    assert j["smart"]["accepted"] is True
    assert j["smart"]["matched_layer"] == "L0"
    assert j["legacy"]["matched"] is True
    assert j["legacy"]["matched_answer"] == "4"

    r = await client.get(base + "&message=5")
    j = r.json()
    assert j["smart"]["accepted"] is False
    assert j["legacy"]["matched"] is False

    # whitespace/punct нормализация — тот же accepted key
    r = await client.get(base + "&message=%204%20")
    assert r.json()["smart"]["accepted"] is True

    # неверный fingerprint → артефакт не найден → 404
    r = await client.get(base + "&message=4&fingerprint=deadbeef")
    assert r.status_code == 404

    # вопрос без артефакта → 404
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/questions/pkg%232"
        f"/acceptance-test?revision_id={rev['id']}&message=6")
    assert r.status_code == 404

    # cross-guild → 404
    pid2, rev2 = await _mk_v2_pack(db, gid=OTHER_GUILD, sha="sha-sm3",
                                   digest="f6" * 32)
    r = await client.get(
        f"/api/quiz-library/packs/{pid2}/questions/pkg%231"
        f"/acceptance-test?revision_id={rev2['id']}&message=4")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_questions_smart_and_reason_filters(client, app, db):
    """Фильтры answer_class / smart coverage / exclude_reason."""
    pid, rev = await _mk_v2_pack(db, sha="sha-sm4", digest="a7" * 32)
    art = await _put_smart_artifact(db, int(rev["id"]))
    _auth(app, _user())
    qurl = (f"/api/quiz-library/packs/{pid}/questions"
            f"?revision_id={rev['id']}")

    r = await client.get(qurl + f"&answer_class={art.answer_class}")
    j = r.json()
    assert j["total"] == 1
    assert j["items"][0]["question_key"] == "pkg#1"
    assert j["items"][0]["smart"]["coverage_status"] == \
        art.coverage.status

    r = await client.get(qurl + "&smart=none")
    assert r.json()["total"] == 1  # только pkg#2 без артефакта

    r = await client.get(qurl + f"&smart={art.coverage.status}")
    assert r.json()["total"] == 1

    r = await client.get(qurl + "&smart=full&answer_class=free_text")
    # combo: может быть 0 или 1 — проверяем только консистентность
    assert r.json()["total"] in (0, 1)

    r = await client.get(qurl + "&exclude_reason=nonexistent_reason")
    assert r.json()["total"] == 0


@pytest.mark.asyncio
async def test_revisions_compare(client, app, db):
    """compare endpoint: diff двух ревизий одного пакета; IDOR → 404."""
    pid, rev1 = await _mk_v2_pack(db, sha="sha-c1", digest="b8" * 32)
    ir2 = _ir(digest="c9" * 32, aliases=["5"])
    rev2 = (await db["v2"].create_revision(
        pack_id=pid, ir=ir2, asset_manifest=[],
        compat_status="supported", compat_reasons=[],
        compat_verdicts={}, source_digest="c9" * 32))["revision"]
    # чужой pack для IDOR-проверки
    pid_x, rev_x = await _mk_v2_pack(db, gid=OTHER_GUILD, sha="sha-cx",
                                     digest="d0" * 32)
    _auth(app, _user())

    r = await client.get(
        f"/api/quiz-library/packs/{pid}/revisions/compare"
        f"?a={rev1['id']}&b={rev2['id']}")
    assert r.status_code == 200
    j = r.json()
    assert j["summary"]["from_total"] == 2
    assert j["summary"]["to_total"] == 2
    changed_keys = {c["question_key"] for c in j["changed"]}
    assert "pkg#1" in changed_keys  # answer aliases изменились
    assert "answer" in next(
        c["fields"] for c in j["changed"]
        if c["question_key"] == "pkg#1")

    # ревизия чужого пакета → 404
    r = await client.get(
        f"/api/quiz-library/packs/{pid}/revisions/compare"
        f"?a={rev1['id']}&b={rev_x['id']}")
    assert r.status_code == 404
    # сам чужой pack → 404 ещё раньше
    r = await client.get(
        f"/api/quiz-library/packs/{pid_x}/revisions/compare"
        f"?a={rev_x['id']}&b={rev_x['id']}")
    assert r.status_code == 404
