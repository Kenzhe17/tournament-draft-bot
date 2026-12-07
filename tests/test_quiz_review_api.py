"""API-тесты Quiz Review Center (/api/quiz-review).

Реальный PostgreSQL (pgserver) + dependency_overrides:
- RBAC: без сессии 401, без quiz.library 403, organizer+ 200;
- guild isolation: чужой контент не виден (404/пустые списки);
- questions list/detail: фильтры, поиск, статусы;
- moderation: set_status, bulk, collections (add/replace/delete);
- media: bundle media endpoint — traversal/mime/range;
- review-approve НЕ создаёт production-контент (quiz_packs пуст).
"""

from __future__ import annotations

import json
import struct
import sys
import zlib
from pathlib import Path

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
from storage.quiz_review_store import quiz_review_store

GUILD = 555
OTHER_GUILD = 777
OWNER_ID = 424242


def _png() -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
            + chunk(b"IEND", b""))


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_quiz_review")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def db(pg_uri, tmp_path, monkeypatch):
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=6)
    prev_url, prev_pool = dbmod.DATABASE_URL, dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    async with pool.acquire() as conn:
        for t in ("quiz_review_collection_items",
                  "quiz_review_collections", "quiz_review_questions",
                  "quiz_review_packs"):
            try:
                await conn.execute(f"DELETE FROM {t}")
            except Exception:  # noqa: BLE001, S110
                pass
    try:
        yield {"pool": pool, "data_dir": data_dir}
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


@pytest_asyncio.fixture
async def app(db):
    return create_app()


@pytest_asyncio.fixture
async def client(app):
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test") as c:
        yield c


def _auth(app, user: PanelUser):
    app.dependency_overrides[current_user] = lambda: user


def _user(uid=OWNER_ID, guild=GUILD, role="organizer",
          perms=("quiz.library",)):
    return PanelUser(
        {"sub": str(uid), "username": "t", "avatar": "",
         "guild_id": guild, "role": role}, set(perms))


def _q_payload(key, text, answer="42", aliases=None, playable=True,
               reason="", media_keys=None):
    return {
        "question_key": key, "ordinal": 1, "round_name": "R1",
        "theme_name": "T1", "question_type": "standard",
        "text": text, "text_preview": text[:80],
        "answer": {"kind": "text", "display": answer,
                   "aliases": aliases or []},
        "search_text": (text + " " + answer).lower(),
        "media_kinds": ["image"] if media_keys else [],
        "has_media": bool(media_keys),
        "question_media": ([{"kind": "image", "asset_key": k,
                             "value": ""} for k in (media_keys or [])]),
        "answer_media": [], "explanation_items": [],
        "admission": {"status": "playable" if playable else "unsupported",
                      "playable": playable,
                      "primary_reason": reason},
        "is_duplicate": False,
    }


async def _mk_pack(gid=GUILD, ref="ext:test1", name="Test Pack",
                   questions=None):
    pack = await quiz_review_store.upsert_pack(
        guild_id=gid, content_ref=ref, pack_key="k1", name=name,
        author="auth", source_url="https://example.com/p",
        source_kind="ext", status="indexed",
        meta={"tags": ["Мемы"]}, questions_total=2,
        playable_count=1, unsupported_count=1, indexed=True)
    await quiz_review_store.replace_questions(
        pack_row_id=int(pack["id"]), guild_id=gid, content_ref=ref,
        questions=questions or [
            _q_payload("k#1", "Столица Франции?", "Париж",
                       aliases=["Paris"]),
            _q_payload("k#2", "2+2=?", "4", playable=False,
                       reason="automod_unsafe"),
        ])
    return pack


# ------------------------------------------------------------ access

@pytest.mark.asyncio
async def test_unauthorized_401(client):
    r = await client.get("/api/quiz-review/packs")
    assert r.status_code == 401
    r = await client.get("/api/quiz-review/questions")
    assert r.status_code == 401
    r = await client.get("/api/quiz-review/media/x?key=a.png")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_forbidden_role(client, app):
    _auth(app, _user(role="viewer", perms=()))
    r = await client.get("/api/quiz-review/packs")
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_requires_perm(client, app, db):
    _auth(app, _user(perms=("settings.view",)))
    r = await client.get("/api/quiz-review/packs")
    assert r.status_code == 403


# ------------------------------------------------------------ catalog

@pytest.mark.asyncio
async def test_packs_and_questions(client, app, db):
    _auth(app, _user())
    await _mk_pack()
    r = await client.get("/api/quiz-review/packs")
    assert r.status_code == 200
    packs = r.json()["packs"]
    assert any(p["content_ref"] == "ext:test1" for p in packs)
    p = next(p for p in packs if p["content_ref"] == "ext:test1")
    assert p["playable"] == 1 and p["unsupported"] == 1

    r = await client.get("/api/quiz-review/questions?q=Франции")
    assert r.status_code == 200
    d = r.json()
    assert d["total"] == 1
    it = d["items"][0]
    assert it["answer_display"] == "Париж"
    assert "Paris" in it["aliases"]

    r = await client.get("/api/quiz-review/questions?playable=playable")
    assert r.json()["total"] == 1
    r = await client.get("/api/quiz-review/questions?playable=unsupported")
    assert r.json()["total"] == 1


@pytest.mark.asyncio
async def test_question_detail(client, app, db):
    _auth(app, _user())
    pack = await _mk_pack(ref="ext:test2", name="Detail Pack")
    r = await client.get("/api/quiz-review/questions?pack_id="
                         f"{pack['id']}")
    qid = r.json()["items"][0]["id"]
    r = await client.get(f"/api/quiz-review/questions/{qid}")
    assert r.status_code == 200
    d = r.json()
    assert d["text"] == "Столица Франции?"
    assert d["answer"]["display"] == "Париж"
    assert d["answer"]["original"] is True
    assert d["pack"]["name"] == "Detail Pack"
    # prod media URL не должен протекать для ext-рефов без media
    assert isinstance(d["media"], dict)


@pytest.mark.asyncio
async def test_guild_isolation(client, app, db):
    _auth(app, _user(guild=OTHER_GUILD))
    r = await client.get("/api/quiz-review/packs")
    assert r.json()["total"] == 0
    r = await client.get("/api/quiz-review/questions")
    assert r.json()["total"] == 0
    # detail чужого вопроса → 404
    _auth(app, _user())
    await _mk_pack(ref="ext:iso", name="Iso")
    r = await client.get("/api/quiz-review/questions?pack_key=k1")
    qid = r.json()["items"][0]["id"]
    _auth(app, _user(guild=OTHER_GUILD))
    r = await client.get(f"/api/quiz-review/questions/{qid}")
    assert r.status_code == 404


# ------------------------------------------------------------ moderation

@pytest.mark.asyncio
async def test_status_and_collections(client, app, db):
    _auth(app, _user())
    pack = await _mk_pack(ref="ext:test3", name="Mod Pack")
    r = await client.get("/api/quiz-review/questions?pack_id="
                         f"{pack['id']}")
    ids = [i["id"] for i in r.json()["items"]]
    r = await client.post("/api/quiz-review/questions/status",
                          json={"ids": ids, "status": "favorite"})
    assert r.json()["updated"] == 2
    r = await client.get("/api/quiz-review/questions?review_status=favorite")
    assert r.json()["total"] == 2
    r = await client.post("/api/quiz-review/questions/status",
                          json={"ids": ids, "status": "bogus"})
    assert r.status_code == 400

    r = await client.post("/api/quiz-review/collections",
                          json={"name": "Мемы"})
    assert r.status_code == 200
    coll = r.json()
    r = await client.put(
        f"/api/quiz-review/collections/{coll['id']}/items",
        json={"question_ids": ids[:1], "mode": "add"})
    assert r.json()["items"] == 1
    r = await client.get("/api/quiz-review/questions"
                         f"?collection_id={coll['id']}")
    assert r.json()["total"] == 1
    r = await client.delete(
        f"/api/quiz-review/collections/{coll['id']}")
    assert r.json()["deleted"] is True


@pytest.mark.asyncio
async def test_bulk_status_by_filter(client, app, db):
    _auth(app, _user())
    await _mk_pack(ref="ext:test4", name="Bulk")
    r = await client.post("/api/quiz-review/questions/status-bulk",
                          json={"status": "later", "q": "Франции"})
    assert r.json()["updated"] == 1


@pytest.mark.asyncio
async def test_review_approve_no_prod_import(client, app, db):
    """Review-approve не должен создавать quiz_packs/quiz_questions."""
    _auth(app, _user())
    await _mk_pack(ref="ext:test5", name="NoImport")
    await client.post("/api/quiz-review/questions/status",
                      json={"ids": [1, 2], "status": "approved"})
    async with db["pool"].acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM quiz_packs") \
            if await conn.fetchval(
                "SELECT to_regclass('quiz_packs')") else 0
    assert n == 0


# ------------------------------------------------------------ media

@pytest.mark.asyncio
async def test_bundle_media(client, app, db):
    _auth(app, _user())
    bdir = (db["data_dir"] / "quiz_review_bundles" / "bndl1" / "media")
    bdir.mkdir(parents=True)
    (bdir / "pic.png").write_bytes(_png())
    meta = {"asset_map": {"k1": "pic.png"}}
    (db["data_dir"] / "quiz_review_bundles" / "bndl1"
     / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    r = await client.get("/api/quiz-review/media/bndl1?key=k1")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/png")
    assert "no-store" in r.headers.get("cache-control", "")
    # traversal
    r = await client.get(
        "/api/quiz-review/media/bndl1?key=..%2F..%2Fmeta.json")
    assert r.status_code in (400, 404, 422)
    r = await client.get("/api/quiz-review/media/bndl1?key=missing.png")
    assert r.status_code == 404
    # range
    r = await client.get("/api/quiz-review/media/bndl1?key=k1",
                         headers={"Range": "bytes=0-9"})
    assert r.status_code == 206
