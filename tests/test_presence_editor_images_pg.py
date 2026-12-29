"""Editor Images: upload/list/delete + публичная отдача на pgserver.

Покрывает: PNG/JPEG/WebP, лимит 5MB, SVG/MIME-spoof/битые файлы,
pixel-limit (decompression bomb), boost-gate, изоляция пользователей,
защита от удаления чужого/используемого изображения, сохранность
файлов после потери буста, интеграция URL в Large/Small Image,
restart persistence, отсутствие внутренних путей в API.
Discord не вызывается — сессия и boost замоканы.
"""

from __future__ import annotations

import dataclasses
import io
import os
import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from PIL import Image

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("PRESENCE_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("PRESENCE_PUBLIC_URL", "https://presence.example.test")
os.environ.setdefault("RIZ3_SERVER_INVITE_URL", "https://discord.gg/test")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from presence.app import crypto, db as pdb  # noqa: E402
from presence.app import editor, editor_images, editor_presets, image_store  # noqa: E402
from presence.app import editor_publisher as ep  # noqa: E402
from presence.app.config import SETTINGS as CFG  # noqa: E402
import presence.app.config as pconfig  # noqa: E402
from presence.app.main import app  # noqa: E402

pytestmark = pytest.mark.asyncio

DID = "888888888888888881"
DID2 = "888888888888888882"
COOKIE = f"sess-{DID}"
COOKIE2 = f"sess-{DID2}"


# ---------------------------------------------------------------- helpers


def _img_bytes(fmt: str, size: tuple[int, int] = (64, 64), **kw) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, format=fmt, **kw)
    return buf.getvalue()


def _png(size: tuple[int, int] = (64, 64)) -> bytes:
    return _img_bytes("PNG", size)


def _jpeg() -> bytes:
    return _img_bytes("JPEG")


def _webp() -> bytes:
    return _img_bytes("WEBP")


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://testserver",
        follow_redirects=False,
    )


def _cookies(did: str) -> dict[str, str]:
    return {editor.SESSION_COOKIE: f"sess-{did}"}


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_editor_images")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture()
def patched(pg_uri, tmp_path, monkeypatch):
    """pg + локальный image store в tmp_path + https public_url."""
    mp = pytest.MonkeyPatch()
    new = dataclasses.replace(
        CFG,
        database_url=pg_uri,
        token_encryption_key=os.environ["TOKEN_ENCRYPTION_KEY"],
        internal_token="test-internal-token",
        public_url="https://presence.example.test",
        invite_url="https://discord.gg/test",
        image_dir=str(tmp_path / "imgs"),
        image_s3_bucket="",
        image_public_base="",
    )
    for mod in (pdb, pconfig, image_store, ep):
        mp.setattr(mod, "SETTINGS", new)
    image_store.reset_store()
    yield new
    image_store.reset_store()
    mp.undo()


@pytest_asyncio.fixture()
async def pg(patched):
    await pdb.init()
    yield pdb
    await pdb.close()


@pytest_asyncio.fixture(autouse=True)
async def clean(pg):
    editor.rate_limiter._hits.clear()  # rate-limit не должен течь между тестами
    for t in (
        "users", "link_sessions", "events", "kv", "oauth_states",
        "editor_auth", "editor_presence", "editor_sessions",
        "editor_presets", "editor_images", "editor_image_cleanup", "install_ops",
    ):
        await pdb.execute(f"DELETE FROM presence.{t}")
    yield


@pytest.fixture()
def access(monkeypatch):
    """session + boost management: access.can_edit управляется тестом.

    Токены sess-<did> → discord_id (оба пользователя всегда валидны);
    can_edit — общий флаг (boost loss моделируется для текущего DID).
    """
    state = {"can_edit": True}

    async def get_session(token):
        if token == COOKIE:
            return DID
        if token == COOKIE2:
            return DID2
        return None

    async def evaluate_access(discord_id):
        return editor.AccessInfo(
            "member" if state["can_edit"] else "none",
            state["can_edit"], state["can_edit"],
            "ok" if state["can_edit"] else "not_member",
        )

    monkeypatch.setattr(editor, "get_session", get_session)
    monkeypatch.setattr(editor, "evaluate_access", evaluate_access)
    return state


async def _seed_auth(did: str = DID) -> None:
    await pdb.execute(
        """INSERT INTO presence.editor_auth
             (discord_id, username, access_token, refresh_token,
              token_expires_at, scope)
           VALUES ($1, 'ed', $2, $3, now() + interval '1 day', $4)""",
        did,
        crypto.encrypt("at-" + did),
        crypto.encrypt("rt-" + did),
        "identify guilds sdk.social_layer_presence",
    )


async def _upload(client, data: bytes, name="x.png", mime="image/png",
                  cookie=COOKIE):
    return await client.post(
        "/api/editor/images",
        cookies={editor.SESSION_COOKIE: cookie},
        files={"file": (name, data, mime)},
    )


async def _mk_preset_with_url(did: str, url: str) -> None:
    await pdb.execute(
        """INSERT INTO presence.editor_presets (discord_id, name, config)
           VALUES ($1, 'p', $2::jsonb)""",
        did,
        '{"config": {"name": "X", "largeImage": {"url": "%s", "upload": null}},'
        ' "settings": {"hideWhenOffline": false}}' % url,
    )


# ------------------------------------------------------------- uploads


async def test_upload_png(pg, access, patched):
    await _seed_auth()
    async with _client() as c:
        r = await _upload(c, _png(), "a.png", "image/png")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["url"].startswith("https://presence.example.test/api/images/")
    assert body["format"] == "png"
    assert body["width"] == 64 and body["size"] > 0
    # URL не содержит внутренних путей.
    assert "storage" not in body["url"] and "/data/" not in body["url"]


async def test_upload_jpeg(pg, access, patched):
    await _seed_auth()
    async with _client() as c:
        r = await _upload(c, _jpeg(), "a.jpg", "image/jpeg")
    assert r.status_code == 201
    assert r.json()["format"] == "jpeg"
    assert r.json()["url"].endswith(".jpg")


async def test_upload_webp(pg, access, patched):
    await _seed_auth()
    async with _client() as c:
        r = await _upload(c, _webp(), "a.webp", "image/webp")
    assert r.status_code == 201
    assert r.json()["format"] == "webp"


async def test_upload_too_large(pg, access, patched):
    await _seed_auth()
    big = _png() + b"\x00" * (5 * 1024 * 1024 + 1)
    async with _client() as c:
        r = await _upload(c, big)
    assert r.status_code == 413
    assert r.json()["detail"] == "file_too_large"


async def test_upload_svg_rejected(pg, access, patched):
    await _seed_auth()
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    async with _client() as c:
        r = await _upload(c, svg, "x.svg", "image/svg+xml")
    assert r.status_code == 422
    assert r.json()["detail"] in ("unsupported_format", "invalid_image")


async def test_upload_spoofed_mime_rejected(pg, access, patched):
    """HTML/EXE под видом image/png — реальное содержимое решает."""
    await _seed_auth()
    async with _client() as c:
        r1 = await _upload(c, b"<html><body>hi</body></html>", "x.png")
        r2 = await _upload(c, b"MZ" + b"\x00" * 100, "x.png")
        r3 = await _upload(c, _png(), "x.exe", "application/octet-stream")
    assert r1.status_code == 422
    assert r2.status_code == 422
    # Валидный PNG принимается независимо от имени/заявленного MIME —
    # контент переопределяет метаданные.
    assert r3.status_code == 201


async def test_upload_corrupt_image_rejected(pg, access, patched):
    await _seed_auth()
    broken = _png()[:40]  # обрезанный PNG
    async with _client() as c:
        r = await _upload(c, broken)
    assert r.status_code == 422
    assert r.json()["detail"] == "invalid_image"


async def test_upload_pixel_bomb_rejected(pg, access, patched):
    """5000x5000 PNG (25 MP > 16.7 MP лимита) — decompression bomb."""
    await _seed_auth()
    bomb = _png((5000, 5000))
    async with _client() as c:
        r = await _upload(c, bomb)
    assert r.status_code == 413
    assert r.json()["detail"] == "image_too_large"


async def test_upload_requires_boost(pg, access, patched):
    await _seed_auth()
    access["can_edit"] = False
    async with _client() as c:
        r = await _upload(c, _png())
    assert r.status_code == 403


async def test_upload_no_session(pg, patched):
    await _seed_auth()
    async with _client() as c:
        r = await c.post(
            "/api/editor/images",
            files={"file": ("x.png", _png(), "image/png")},
        )
    assert r.status_code == 401


# ------------------------------------------------------- list / delete


async def test_list_only_own_images(pg, access, patched):
    await _seed_auth(DID)
    await _seed_auth(DID2)
    async with _client() as c:
        r1 = await _upload(c, _png(), cookie=COOKIE)
        r2 = await _upload(c, _png(), cookie=COOKIE2)
        lst1 = await c.get("/api/editor/images", cookies=_cookies(DID))
        lst2 = await c.get("/api/editor/images", cookies=_cookies(DID2))
    assert r1.status_code == 201 and r2.status_code == 201
    assert len(lst1.json()["images"]) == 1
    assert len(lst2.json()["images"]) == 1
    assert lst1.json()["images"][0]["id"] != lst2.json()["images"][0]["id"]


async def test_cannot_delete_foreign_image(pg, access, patched):
    await _seed_auth(DID)
    await _seed_auth(DID2)
    async with _client() as c:
        up = await _upload(c, _png())
        img_id = up.json()["id"]
        r = await c.delete(
            f"/api/editor/images/{img_id}", cookies=_cookies(DID2)
        )
        lst = await c.get("/api/editor/images", cookies=_cookies(DID))
    assert r.status_code == 404
    assert len(lst.json()["images"]) == 1  # чужой файл не тронут


async def test_repeat_delete_is_404(pg, access, patched):
    await _seed_auth()
    async with _client() as c:
        up = await _upload(c, _png())
        img_id = up.json()["id"]
        r1 = await c.delete(f"/api/editor/images/{img_id}", cookies=_cookies(DID))
        r2 = await c.delete(f"/api/editor/images/{img_id}", cookies=_cookies(DID))
    assert r1.status_code == 200
    assert r2.status_code == 404


async def test_files_survive_boost_loss(pg, access, patched):
    """Потеря буста не удаляет файлы: список (session) и публичная
    отдача продолжают работать; upload/delete блокируются."""
    await _seed_auth()
    async with _client() as c:
        up = await _upload(c, _png())
        url = up.json()["url"]
        access["can_edit"] = False
        lst = await c.get("/api/editor/images", cookies=_cookies(DID))
        pub = await c.get(url.replace("https://presence.example.test", ""))
        up2 = await _upload(c, _jpeg(), cookie=COOKIE)
    assert len(lst.json()["images"]) == 1
    assert pub.status_code == 200 and pub.content[:4] == b"\x89PNG"
    assert pub.headers["content-type"] == "image/png"
    assert up2.status_code == 403


async def test_delete_blocked_when_used_in_preset(pg, access, patched):
    await _seed_auth()
    async with _client() as c:
        up = await _upload(c, _png())
        body = up.json()
        await _mk_preset_with_url(DID, body["url"])
        r = await c.delete(
            f"/api/editor/images/{body['id']}", cookies=_cookies(DID)
        )
    assert r.status_code == 409
    assert r.json()["detail"] == "image_in_use"


async def test_delete_blocked_when_used_in_active_presence(pg, access, patched):
    await _seed_auth()
    async with _client() as c:
        up = await _upload(c, _png())
        body = up.json()
        await pdb.execute(
            """INSERT INTO presence.editor_presence
                 (discord_id, config, state, version)
               VALUES ($1, $2::jsonb, 'active', 1)""",
            DID,
            '{"config": {"name": "G", "largeImage": {"url": "%s"}},'
            ' "settings": {}}' % body["url"],
        )
        r = await c.delete(
            f"/api/editor/images/{body['id']}", cookies=_cookies(DID)
        )
    assert r.status_code == 409


async def test_delete_allowed_after_removing_reference(pg, access, patched):
    await _seed_auth()
    async with _client() as c:
        up = await _upload(c, _png())
        body = up.json()
        await _mk_preset_with_url(DID, body["url"])
        await pdb.execute("DELETE FROM presence.editor_presets")
        r = await c.delete(
            f"/api/editor/images/{body['id']}", cookies=_cookies(DID)
        )
    assert r.status_code == 200


# ------------------------------------------------- integration / misc


def _cfg(url_large: str, url_small: str = "") -> dict:
    return {
        "activityType": "playing",
        "platform": "desktop",
        "timer": {"mode": "off", "elapsedSeconds": 0, "durationSeconds": 0,
                  "endAt": ""},
        "name": "Game",
        "details": "",
        "state": "",
        "partyCurrent": None,
        "partyMax": None,
        "statusDisplay": "name",
        "largeImage": {"url": url_large, "upload": None},
        "largeText": "Big",
        "smallImage": {"url": url_small, "upload": None},
        "smallText": "Small",
        "buttons": [{"label": ""}, {"label": ""}],
    }


async def test_url_integrates_large_image(pg, access, patched):
    """URL из API попадает в large_image activity asset (https only)."""
    await _seed_auth()
    async with _client() as c:
        up = await _upload(c, _png())
        url = up.json()["url"]
    act = ep.build_custom_activity(
        _cfg(url), DID, "https://discord.gg/x", 0.0
    )
    assert act["assets"]["large_image"] == url
    assert act["assets"]["large_text"] == "Big"


async def test_url_integrates_small_image(pg, access, patched):
    await _seed_auth()
    async with _client() as c:
        up = await _upload(c, _png())
        url = up.json()["url"]
    act = ep.build_custom_activity(
        _cfg("", url), DID, None, 0.0
    )
    assert act["assets"]["small_image"] == url


async def test_images_persist_across_restart(pg, access, patched):
    """После 'перезапуска' (re-init pool) метаданные и файл на месте."""
    await _seed_auth()
    async with _client() as c:
        up = await _upload(c, _png())
        url = up.json()["url"]
    await pdb.close()
    await pdb.init()
    async with _client() as c:
        lst = await c.get("/api/editor/images", cookies=_cookies(DID))
        pub = await c.get(url.replace("https://presence.example.test", ""))
    assert len(lst.json()["images"]) == 1
    assert pub.status_code == 200


async def test_no_internal_paths_exposed(pg, access, patched):
    """API не раскрывает storage_key/внутренние пути; traversal → 404."""
    await _seed_auth()
    async with _client() as c:
        up = await _upload(c, _png())
        body = up.json()
        lst = await c.get("/api/editor/images", cookies=_cookies(DID))
        for bad in (
            "/api/images/..%2F..%2Fetc%2Fpasswd",
            "/api/images/....//....//etc/passwd",
            "/api/images/nonexistentkey123.png",
            "/api/images/" + body["url"].split("/")[-2],  # uuid, не key
        ):
            r = await c.get(bad)
            assert r.status_code == 404, bad
        item = lst.json()["images"][0]
        assert "storage_key" not in item
        assert str(patched.image_dir) not in str(item)


async def test_copy_preset_clones_images(pg, access, patched):
    """6.2: копия публичной кастомки с изображением — blob
    клонируется в аккаунт копирующего. Удаление оригинального
    пресета и изображения автора не ломает копию."""
    await _seed_auth(DID)
    await _seed_auth(DID2)
    async with _client() as c:
        r = await _upload(c, _png(), "a.png", "image/png")
        assert r.status_code == 201
        img = r.json()
    url = img["url"]

    payload = editor_presets.validate_payload(
        {"config": {"name": "X",
                    "largeImage": {"url": url, "upload": None}}}
    )
    preset = await editor_presets.create_preset(
        DID, "Shared", payload, visibility="public"
    )
    copy = await editor_presets.copy_preset(DID2, preset["id"])
    assert copy is not None
    new_url = copy["config"]["largeImage"]["url"]
    assert new_url != url
    assert "/api/images/" in new_url

    # Клон — отдельная строка editor_images, принадлежащая DID2.
    new_key = new_url.rsplit("/", 1)[-1]
    row = await pdb.fetch_one(
        "SELECT discord_id, storage_key FROM presence.editor_images "
        "WHERE storage_key = $1",
        new_key,
    )
    assert row is not None and row["discord_id"] == DID2

    # Автор удаляет пресет и своё изображение — копия не страдает.
    assert await editor_presets.delete_preset(DID, preset["id"])
    assert await editor_images.delete_image(DID, img["id"]) == "deleted"

    async with _client() as c:
        # Оригинал мёртв, клон жив.
        assert (await c.get(f"/api/images/{url.rsplit('/', 1)[-1]}")
                ).status_code == 404
        ok = await c.get(f"/api/images/{new_key}")
        assert ok.status_code == 200
        assert ok.content[:8] == b"\x89PNG\r\n\x1a\n"


# ------------------------------------------- copy image cloning (6.4)


def _blob_count(image_dir: str) -> int:
    return len(list(Path(image_dir).iterdir()))


async def _public_preset_with_images(did: str, urls: dict) -> str:
    """Публичный пресет DID с заданными image-полями."""
    payload = editor_presets.validate_payload({"config": {"name": "X", **urls}})
    preset = await editor_presets.create_preset(
        did, "Shared", payload, visibility="public"
    )
    return preset["id"]


async def test_copy_clone_rollback_on_store_failure(pg, access, patched, monkeypatch):
    """All-or-nothing: сбой put на втором клоне → copy падает,
    пресет не создан, первый клон откачен (БД + blob)."""
    await _seed_auth(DID)
    await _seed_auth(DID2)
    async with _client() as c:
        r1 = await _upload(c, _png(), "a.png", "image/png")
        r2 = await _upload(c, _png((32, 32)), "b.png", "image/png")
    url1, url2 = r1.json()["url"], r2.json()["url"]
    blobs_before = _blob_count(patched.image_dir)
    assert blobs_before == 2

    pid = await _public_preset_with_images(
        DID,
        {
            "largeImage": {"url": url1, "upload": None},
            "smallImage": {"url": url2, "upload": None},
        },
    )

    # Второй put падает — первый клон уже создан и должен откатиться.
    store = image_store.get_store()
    orig_put = store.put
    calls = {"n": 0}

    async def flaky_put(key, data, content_type):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("s3 down")
        return await orig_put(key, data, content_type)

    monkeypatch.setattr(store, "put", flaky_put)
    # Unexpected store-сбой → откат клонов и проброс (HTTP 500).
    with pytest.raises(RuntimeError):
        await editor_presets.copy_preset(DID2, pid)

    # Ни пресета, ни клонов у копирующего, ни лишних blob'ов.
    assert await editor_presets.count_presets(DID2) == 0
    rows = await pdb.fetch_all(
        "SELECT count(*) AS c FROM presence.editor_images WHERE discord_id = $1",
        DID2,
    )
    assert int(rows[0]["c"]) == 0
    assert _blob_count(patched.image_dir) == blobs_before


async def test_copy_clone_missing_blob_fails(pg, access, patched):
    """Blob удалён, метаданные остались → copy отклоняется,
    копия не создаётся и не ссылается на мёртвый URL."""
    await _seed_auth(DID)
    await _seed_auth(DID2)
    async with _client() as c:
        r = await _upload(c, _png(), "a.png", "image/png")
    url = r.json()["url"]
    key = url.rsplit("/", 1)[-1]
    # Удаляем blob напрямую — строка editor_images остаётся.
    await image_store.get_store().delete(key)

    pid = await _public_preset_with_images(
        DID, {"largeImage": {"url": url, "upload": None}}
    )
    with pytest.raises(editor_presets.PresetError) as exc:
        await editor_presets.copy_preset(DID2, pid)
    assert exc.value.detail == "image_clone_failed"
    assert await editor_presets.count_presets(DID2) == 0


async def test_copy_external_and_data_urls_preserved(pg, access, patched):
    """Внешний https URL и data URL не клонируются (нет owner-
    зависимости) и сохраняются в копии как есть."""
    await _seed_auth(DID)
    await _seed_auth(DID2)
    data_url = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    payload = editor_presets.validate_payload(
        {
            "config": {
                "name": "X",
                "largeImage": {"url": "https://example.com/pic.png", "upload": None},
                "smallImage": {
                    "url": "",
                    "upload": {"dataUrl": data_url, "fileName": "x.png"},
                },
            }
        }
    )
    preset = await editor_presets.create_preset(
        DID, "Shared", payload, visibility="public"
    )
    copy = await editor_presets.copy_preset(DID2, preset["id"])
    assert copy is not None
    assert copy["config"]["largeImage"]["url"] == "https://example.com/pic.png"
    assert copy["config"]["smallImage"]["upload"]["dataUrl"] == data_url
    # Клонов нет — внешние/data URL не создают строк editor_images.
    rows = await pdb.fetch_all(
        "SELECT count(*) AS c FROM presence.editor_images WHERE discord_id = $1",
        DID2,
    )
    assert int(rows[0]["c"]) == 0


async def test_copy_gallery_limit_fails(pg, access, patched):
    """Галерея копирующего полна (100) → copy отклоняется до
    клонирования, пресет не создаётся."""
    await _seed_auth(DID)
    await _seed_auth(DID2)
    async with _client() as c:
        r = await _upload(c, _png(), "a.png", "image/png")
    url = r.json()["url"]
    pid = await _public_preset_with_images(
        DID, {"largeImage": {"url": url, "upload": None}}
    )
    for i in range(editor_images.MAX_IMAGES_PER_USER):
        await pdb.execute(
            """INSERT INTO presence.editor_images
                 (discord_id, storage_key, url, file_name, mime_type,
                  size_bytes, width, height)
               VALUES ($1, $2, $3, 'x.png', 'image/png', 1, 1, 1)""",
            DID2,
            f"{i:026d}.png"[:32] + ".png",
            f"https://x/{i}.png",
        )
    with pytest.raises(editor_presets.PresetError) as exc:
        await editor_presets.copy_preset(DID2, pid)
    assert exc.value.status_code == 429
    assert exc.value.detail == "too_many_images"
    assert await editor_presets.count_presets(DID2) == 0


async def test_copy_preset_limit_rolls_back_clones(pg, access, patched):
    """Лимит 20 пресетов срабатывает ПОСЛЕ клонирования — клоны
    обязаны откатиться: ни строк, ни blob'ов у копирующего."""
    await _seed_auth(DID)
    await _seed_auth(DID2)
    async with _client() as c:
        r = await _upload(c, _png(), "a.png", "image/png")
    url = r.json()["url"]
    pid = await _public_preset_with_images(
        DID, {"largeImage": {"url": url, "upload": None}}
    )
    blobs_before = _blob_count(patched.image_dir)
    for i in range(editor_presets.MAX_PRESETS_PER_USER):
        await editor_presets.create_preset(DID2, f"B{i}", {"config": {"name": "B"}})
    with pytest.raises(editor_presets.PresetError) as exc:
        await editor_presets.copy_preset(DID2, pid)
    assert exc.value.detail == "limit_reached"
    rows = await pdb.fetch_all(
        "SELECT count(*) AS c FROM presence.editor_images WHERE discord_id = $1",
        DID2,
    )
    assert int(rows[0]["c"]) == 0
    assert _blob_count(patched.image_dir) == blobs_before


# ------------------------------ durable cleanup queue (6.5 hardening)


async def _mk_image(did: str = DID) -> tuple[str, str, str]:
    """upload → (row_id, storage_key, url)."""
    async with _client() as c:
        r = await _upload(
            c, _png(), "c.png", "image/png", cookie=f"sess-{did}"
        )
    item = r.json()
    return item["id"], item["url"].rsplit("/", 1)[-1], item["url"]


async def _cleanup_row(key: str):
    return await pdb.fetch_one(
        "SELECT * FROM presence.editor_image_cleanup WHERE storage_key = $1",
        key,
    )


async def _force_cleanup_due(key: str) -> None:
    await pdb.execute(
        "UPDATE presence.editor_image_cleanup SET next_retry_at = now() "
        "WHERE storage_key = $1",
        key,
    )


def _blob_exists(image_dir: str, key: str) -> bool:
    return (Path(image_dir) / key).exists()


class _CleanupConnProxy:
    """Прокси asyncpg-conn: падает один раз на заданном SQL."""

    def __init__(self, conn, pool_proxy):
        self._c = conn
        self._pp = pool_proxy

    async def fetchrow(self, q, *a):
        return await self._c.fetchrow(q, *a)

    async def fetch(self, q, *a):
        return await self._c.fetch(q, *a)

    async def fetchval(self, q, *a):
        return await self._c.fetchval(q, *a)

    async def execute(self, q, *a):
        if self._pp.armed and "DELETE FROM presence.editor_images" in q:
            self._pp.armed = False
            raise RuntimeError("db down")
        return await self._c.execute(q, *a)

    def transaction(self):
        return self._c.transaction()


class _CleanupAcquireProxy:
    def __init__(self, cm, pp):
        self._cm = cm
        self._pp = pp

    async def __aenter__(self):
        conn = await self._cm.__aenter__()
        return _CleanupConnProxy(conn, self._pp)

    async def __aexit__(self, *a):
        return await self._cm.__aexit__(*a)


class _CleanupPoolProxy:
    def __init__(self, pool):
        self._pool = pool
        self.armed = True

    def acquire(self):
        return _CleanupAcquireProxy(self._pool.acquire(), self)


async def test_cleanup_retry_after_store_delete_failure(
    pg, access, patched, monkeypatch
):
    """store.delete падает → задача остаётся pending с backoff,
    повторный sweep после восстановления завершает зачистку."""
    await _seed_auth(DID)
    row_id, key, _url = await _mk_image()
    await editor_images.enqueue_image_cleanup(DID, key, row_id)

    store = image_store.get_store()
    orig_delete = store.delete
    calls = {"n": 0}

    async def flaky_delete(k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("s3 down")
        return await orig_delete(k)

    monkeypatch.setattr(store, "delete", flaky_delete)
    assert await editor_images.sweep_image_cleanup() == 1

    row = await _cleanup_row(key)
    assert row["state"] == "pending"
    assert int(row["attempts"]) == 1
    # Backoff: next_retry_at в будущем — немедленный повтор не берёт.
    assert await editor_images.sweep_image_cleanup() == 0

    await _force_cleanup_due(key)
    assert await editor_images.sweep_image_cleanup() == 1
    row = await _cleanup_row(key)
    assert row["state"] == "done"
    assert not _blob_exists(patched.image_dir, key)
    assert (
        await pdb.fetch_val(
            "SELECT count(*) FROM presence.editor_images WHERE id = $1::uuid",
            row_id,
        )
        == 0
    )


async def test_cleanup_retry_after_db_delete_failure(
    pg, access, patched, monkeypatch
):
    """DELETE editor_images падает → blob уже удалён, строка остаётся
    и retry удаляет её при следующем sweep."""
    await _seed_auth(DID)
    row_id, key, _url = await _mk_image()
    await editor_images.enqueue_image_cleanup(DID, key, row_id)

    proxy = _CleanupPoolProxy(pdb.pool())
    monkeypatch.setattr(pdb, "pool", lambda: proxy)
    assert await editor_images.sweep_image_cleanup() == 1

    row = await _cleanup_row(key)
    assert row["state"] == "pending"
    assert int(row["attempts"]) == 1
    # Blob удалён, DB-строка ещё жива (сломанная картинка до retry).
    assert not _blob_exists(patched.image_dir, key)
    assert (
        await pdb.fetch_val(
            "SELECT count(*) FROM presence.editor_images WHERE id = $1::uuid",
            row_id,
        )
        == 1
    )

    await _force_cleanup_due(key)
    # armed уже False — прокси больше не падает, sweep проходит.
    assert await editor_images.sweep_image_cleanup() == 1
    row = await _cleanup_row(key)
    assert row["state"] == "done"
    assert (
        await pdb.fetch_val(
            "SELECT count(*) FROM presence.editor_images WHERE id = $1::uuid",
            row_id,
        )
        == 0
    )


async def test_cleanup_mixed_blob_and_row_states(pg, access, patched):
    """Смешанный случай: blob уже удалён вручную (строка жива) +
    blob-only задача без строки БД — обе завершаются done."""
    await _seed_auth(DID)
    row_id, key, _url = await _mk_image()
    await image_store.get_store().delete(key)  # blob ушёл раньше
    await editor_images.enqueue_image_cleanup(DID, key, row_id)

    orphan_key = "orphanblobkey01.png"
    await image_store.get_store().put(orphan_key, _png(), "image/png")
    await editor_images.enqueue_image_cleanup(DID, orphan_key, None)

    assert await editor_images.sweep_image_cleanup() == 2
    for k in (key, orphan_key):
        row = await _cleanup_row(k)
        assert row["state"] == "done", k
    assert (
        await pdb.fetch_val(
            "SELECT count(*) FROM presence.editor_images WHERE id = $1::uuid",
            row_id,
        )
        == 0
    )
    assert not _blob_exists(patched.image_dir, orphan_key)


async def test_cleanup_restart_recovery(pg, access, patched, monkeypatch):
    """Pending-задача переживает «перезапуск» (новый sweep-проход)
    и не обрабатывается до next_retry_at."""
    await _seed_auth(DID)
    row_id, key, _url = await _mk_image()
    await editor_images.enqueue_image_cleanup(DID, key, row_id)

    store = image_store.get_store()
    orig_delete = store.delete

    async def always_fail(k):
        raise RuntimeError("s3 down")

    monkeypatch.setattr(store, "delete", always_fail)
    await editor_images.sweep_image_cleanup()
    # «Рестарт»: monkeypatch снят ниже, состояние в БД сохранилось.
    monkeypatch.setattr(store, "delete", orig_delete)
    row = await _cleanup_row(key)
    assert row["state"] == "pending"
    assert await editor_images.sweep_image_cleanup() == 0  # ещё не due
    await _force_cleanup_due(key)
    assert await editor_images.sweep_image_cleanup() == 1
    assert (await _cleanup_row(key))["state"] == "done"
    assert not _blob_exists(patched.image_dir, key)


async def test_cleanup_terminal_failure_after_max_attempts(
    pg, access, patched, monkeypatch
):
    """После CLEANUP_MAX_ATTEMPTS задача → 'failed' (наблюдаемый
    терминальный статус), sweep её больше не берёт."""
    await _seed_auth(DID)
    _row_id, key, _url = await _mk_image()
    await editor_images.enqueue_image_cleanup(DID, key, None)
    await pdb.execute(
        "UPDATE presence.editor_image_cleanup SET attempts = $2 "
        "WHERE storage_key = $1",
        key,
        editor_images.CLEANUP_MAX_ATTEMPTS - 1,
    )
    store = image_store.get_store()

    async def always_fail(k):
        raise RuntimeError("s3 down")

    monkeypatch.setattr(store, "delete", always_fail)
    assert await editor_images.sweep_image_cleanup() == 1
    row = await _cleanup_row(key)
    assert row["state"] == "failed"
    assert row["last_error"] == "RuntimeError"
    # blob и строка не тронуты — failed не удаляет данные.
    assert _blob_exists(patched.image_dir, key)
    await _force_cleanup_due(key)
    assert await editor_images.sweep_image_cleanup() == 0


async def test_cleanup_never_deletes_referenced_image(pg, access, patched):
    """Если clone-URL уже попал в конфиг/пресет владельца — cleanup
    помечается done/referenced и ничего не удаляет."""
    await _seed_auth(DID)
    row_id, key, url = await _mk_image()
    # Владелец сохранил пресет, ссылающийся на этот URL.
    await editor_presets.create_preset(
        DID, "Uses img", {"config": {"name": "X", "largeImage": {"url": url}}}
    )
    await editor_images.enqueue_image_cleanup(DID, key, row_id)
    assert await editor_images.sweep_image_cleanup() == 1
    row = await _cleanup_row(key)
    assert row["state"] == "done"
    assert row["last_error"] == "referenced"
    assert _blob_exists(patched.image_dir, key)
    assert (
        await pdb.fetch_val(
            "SELECT count(*) FROM presence.editor_images WHERE id = $1::uuid",
            row_id,
        )
        == 1
    )


async def test_cleanup_owner_mismatch_protected(pg, access, patched):
    """image_row_id указывает на строку другого владельца — sweep
    не удаляет чужое изображение."""
    await _seed_auth(DID)
    await _seed_auth(DID2)
    row_id, key, _url = await _mk_image(DID2)  # владелец DID2
    # Задача «от DID» ссылается на чужую строку — защита по владельцу.
    await pdb.execute(
        """INSERT INTO presence.editor_image_cleanup
             (discord_id, storage_key, image_row_id)
           VALUES ($1, $2, $3::uuid)""",
        DID,
        key,
        row_id,
    )
    assert await editor_images.sweep_image_cleanup() == 1
    row = await _cleanup_row(key)
    assert row["state"] == "done"
    assert row["last_error"] == "owner_mismatch"
    # Чужой blob и строка нетронуты.
    assert _blob_exists(patched.image_dir, key)
    assert (
        await pdb.fetch_val(
            "SELECT count(*) FROM presence.editor_images WHERE id = $1::uuid",
            row_id,
        )
        == 1
    )


async def _force_all_cleanup_due() -> None:
    await pdb.execute(
        "UPDATE presence.editor_image_cleanup SET next_retry_at = now() "
        "WHERE state = 'pending'"
    )


async def test_copy_rollback_failure_enqueues_cleanup(
    pg, access, patched, monkeypatch
):
    """End-to-end: copy падает на image_clone_failed И store.delete
    тоже падает во время отката → durable-задача создана, sweep
    завершает зачистку без пресета и без утечек."""
    await _seed_auth(DID)
    await _seed_auth(DID2)
    async with _client() as c:
        c.cookies.set(editor.SESSION_COOKIE, f"sess-{DID}")
        r = await _upload(c, _png(), "a.png", "image/png")
        r2 = await _upload(c, _png((32, 32)), "b.png", "image/png")
    url1, url2 = r.json()["url"], r2.json()["url"]

    pid = await _public_preset_with_images(
        DID,
        {
            "largeImage": {"url": url1, "upload": None},
            "smallImage": {"url": url2, "upload": None},
        },
    )

    # store.put падает на втором клоне → rollback; store.delete
    # тоже падает → созданные клоны уходят в cleanup-очередь.
    store = image_store.get_store()
    orig_put, orig_delete = store.put, store.delete
    puts = {"n": 0}

    async def flaky_put(key, data, content_type):
        puts["n"] += 1
        if puts["n"] == 2:
            raise RuntimeError("s3 down")
        return await orig_put(key, data, content_type)

    async def flaky_delete(key):
        raise RuntimeError("s3 down")

    monkeypatch.setattr(store, "put", flaky_put)
    monkeypatch.setattr(store, "delete", flaky_delete)
    with pytest.raises(RuntimeError):
        await editor_presets.copy_preset(DID2, pid)

    rows = await pdb.fetch_all(
        "SELECT storage_key FROM presence.editor_image_cleanup "
        "WHERE discord_id = $1 AND state = 'pending'",
        DID2,
    )
    assert len(rows) >= 1
    n_pending = len(rows)

    monkeypatch.setattr(store, "delete", orig_delete)
    await _force_all_cleanup_due()
    assert await editor_images.sweep_image_cleanup(limit=100) >= n_pending

    assert await editor_presets.count_presets(DID2) == 0
    left = await pdb.fetch_val(
        "SELECT count(*) FROM presence.editor_image_cleanup "
        "WHERE discord_id = $1 AND state = 'pending'",
        DID2,
    )
    assert int(left) == 0
    # У копирующего не осталось строк editor_images.
    assert (
        await pdb.fetch_val(
            "SELECT count(*) FROM presence.editor_images WHERE discord_id = $1",
            DID2,
        )
        == 0
    )
