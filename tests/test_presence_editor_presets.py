"""Editor presets API: HTTP-уровень с моками БД/доступа + юнит-валидация.

PG-слой (SQL, лимит под advisory lock, изоляция) покрывается
test_presence_editor_presets_pg.py на настоящем PostgreSQL.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import pytest

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("PRESENCE_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("PRESENCE_PUBLIC_URL", "https://presence.example.test")
os.environ.setdefault("DISCORD_BOT_TOKEN", "test-bot-token")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from presence.app import editor, editor_presets  # noqa: E402
from presence.app.main import app  # noqa: E402

pytestmark = pytest.mark.asyncio

DID = "111111111111111111"
PID = "123e4567-e89b-42d3-a456-426614174000"

VALID_CONFIG = {
    "activityType": "playing",
    "platform": "desktop",
    "timer": {"mode": "count_up", "elapsedSeconds": 0, "durationSeconds": 0, "endAt": ""},
    "name": "Игра",
    "details": "Детали",
    "state": "",
    "partyCurrent": None,
    "partyMax": None,
    "statusDisplay": "name",
    "largeImage": {"url": "", "upload": None},
    "largeText": "",
    "smallImage": {"url": "", "upload": None},
    "smallText": "",
    "buttons": [{"label": ""}, {"label": ""}],
}


def _item(**kw):
    base = {
        "id": PID,
        "name": "Тест",
        "config": VALID_CONFIG,
        "visibility": "private",
        "created_at": "2025-01-01T00:00:00+00:00",
        "updated_at": "2025-01-02T00:00:00+00:00",
    }
    base.update(kw)
    return base


class FakePresets:
    """In-memory подмена editor_presets + session/access."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch):
        self.rows: dict[str, dict] = {}
        self.access = editor.AccessInfo("member", True, True, "ok")
        self.sessions = {"sess-ok": DID}

        async def get_session(token):
            return self.sessions.get(token) if token else None

        async def evaluate_access(discord_id):
            return self.access

        async def list_presets(discord_id):
            return [
                _item(id=k, name=r["name"], config=r["config"],
                      visibility=r.get("visibility", "private"))
                for k, r in self.rows.items()
                if r.get("_owner") == discord_id
            ]

        async def count_presets(discord_id):
            return sum(
                1 for r in self.rows.values() if r.get("_owner") == discord_id
            )

        async def get_preset(discord_id, preset_id):
            r = self.rows.get(preset_id)
            if not r or r.get("_owner") != discord_id:
                return None
            return _item(id=preset_id, name=r["name"], config=r["config"],
                         visibility=r.get("visibility", "private"))

        async def get_preset_payload(discord_id, preset_id):
            r = self.rows.get(preset_id)
            if not r or r.get("_owner") != discord_id:
                return None
            return {"config": r["config"], "settings": r.get("settings")}

        async def create_preset(discord_id, name, payload, visibility="private"):
            if sum(1 for r in self.rows.values() if r.get("_owner") == discord_id) >= 20:
                raise editor_presets.PresetError(409, "limit_reached")
            pid = f"pid-{len(self.rows) + 1}"
            self.rows[pid] = {
                "_owner": discord_id,
                "name": name,
                "config": payload["config"],
                "settings": payload.get("settings"),
                "visibility": visibility,
            }
            return _item(id=pid, name=name, visibility=visibility)

        async def update_preset(discord_id, preset_id, *, name=None,
                                payload=None, visibility=None):
            r = self.rows.get(preset_id)
            if not r or r.get("_owner") != discord_id:
                return None
            if name is not None:
                r["name"] = name
            if payload is not None:
                r["config"] = payload["config"]
                r["settings"] = payload.get("settings")
            if visibility is not None:
                r["visibility"] = visibility
            return _item(id=preset_id, name=r["name"],
                         visibility=r.get("visibility", "private"))

        async def delete_preset(discord_id, preset_id):
            r = self.rows.get(preset_id)
            if not r or r.get("_owner") != discord_id:
                return False
            del self.rows[preset_id]
            return True

        async def list_public_presets():
            return [
                {"id": k, "name": r["name"], "author": "Test User",
                 "created_at": "2025-01-01T00:00:00+00:00",
                 "updated_at": "2025-01-02T00:00:00+00:00",
                 "preview": {"activityType": "playing", "name": "Игра",
                             "details": "Детали", "state": ""}}
                for k, r in self.rows.items()
                if r.get("visibility") == "public"
            ]

        async def get_public_preset(preset_id):
            r = self.rows.get(preset_id)
            if not r or r.get("visibility") != "public":
                return None
            return _item(id=preset_id, name=r["name"], config=r["config"],
                         visibility="public", author="Test User")

        async def copy_preset(discord_id, preset_id):
            src = self.rows.get(preset_id)
            if not src or src.get("visibility") != "public":
                return None
            if sum(1 for r in self.rows.values()
                   if r.get("_owner") == discord_id) >= 20:
                raise editor_presets.PresetError(409, "limit_reached")
            pid = f"pid-{len(self.rows) + 1}"
            self.rows[pid] = {
                "_owner": discord_id,
                "name": src["name"],
                "config": src["config"],
                "settings": src.get("settings"),
                "visibility": "private",
            }
            return _item(id=pid, name=src["name"], visibility="private")

        async def list_member_presets():
            return [
                _item(id=k, author="Test User", visibility="public")
                for k, r in self.rows.items()
                if r.get("visibility") == "public"
            ]

        monkeypatch.setattr(editor, "get_session", get_session)
        monkeypatch.setattr(editor, "evaluate_access", evaluate_access)
        monkeypatch.setattr(editor_presets, "list_presets", list_presets)
        monkeypatch.setattr(editor_presets, "count_presets", count_presets)
        monkeypatch.setattr(editor_presets, "get_preset", get_preset)
        monkeypatch.setattr(
            editor_presets, "get_preset_payload", get_preset_payload
        )
        monkeypatch.setattr(editor_presets, "create_preset", create_preset)
        monkeypatch.setattr(editor_presets, "update_preset", update_preset)
        monkeypatch.setattr(editor_presets, "delete_preset", delete_preset)
        monkeypatch.setattr(
            editor_presets, "list_member_presets", list_member_presets
        )
        monkeypatch.setattr(
            editor_presets, "list_public_presets", list_public_presets
        )
        monkeypatch.setattr(
            editor_presets, "get_public_preset", get_public_preset
        )
        monkeypatch.setattr(editor_presets, "copy_preset", copy_preset)


@pytest.fixture()
def fake(monkeypatch):
    # Rate-limit не должен течь между тестами (общий RateLimiter).
    editor.rate_limiter._hits.clear()
    return FakePresets(monkeypatch)


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        follow_redirects=False,
    )


def auth(c: httpx.AsyncClient) -> None:
    c.cookies.set("rz3_editor", "sess-ok")


BODY = {"name": "Мой пресет", "config": VALID_CONFIG, "settings": {"hideWhenOffline": True}}


# ------------------------------------------------------------------ чтение


async def test_presets_list_requires_session(fake):
    async with client() as c:
        resp = await c.get("/api/editor/presets")
    assert resp.status_code == 401


async def test_presets_list_ok_without_boost(fake):
    """Просмотр списка не требует буста — данные не блокируются."""
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    fake.rows["pid-1"] = {"_owner": DID, "name": "A", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/presets")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    assert body["max"] == 20
    assert body["presets"][0]["name"] == "A"


async def test_preset_get_and_404(fake):
    fake.rows[PID] = {"_owner": DID, "name": "A", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        ok = await c.get(f"/api/editor/presets/{PID}")
        missing = await c.get("/api/editor/presets/123e4567-e89b-42d3-a456-426614174999")
        bad = await c.get("/api/editor/presets/not-a-uuid")
    assert ok.status_code == 200
    assert ok.json()["config"]["name"] == "Игра"
    assert missing.status_code == 404
    assert bad.status_code == 404


async def test_member_presets_requires_session(fake):
    async with client() as c:
        resp = await c.get("/api/editor/member-presets")
    assert resp.status_code == 401


async def test_member_presets_lists_all(fake):
    fake.rows["pid-1"] = {"_owner": DID, "name": "A", "config": VALID_CONFIG,
                          "visibility": "public"}
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/member-presets")
    assert resp.status_code == 200
    assert resp.json()["presets"][0]["author"] == "Test User"


# ------------------------------------------------------------------ запись


async def test_create_preset_success(fake):
    async with client() as c:
        auth(c)
        resp = await c.post("/api/editor/presets", json=BODY)
    assert resp.status_code == 201
    assert resp.json()["name"] == "Мой пресет"


async def test_create_requires_member(fake):
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    async with client() as c:
        auth(c)
        resp = await c.post("/api/editor/presets", json=BODY)
    assert resp.status_code == 403
    assert resp.json()["detail"] == "not_member"


async def test_create_requires_session(fake):
    async with client() as c:
        resp = await c.post("/api/editor/presets", json=BODY)
    assert resp.status_code == 401


async def test_create_access_lost_after_login(fake):
    """Буст пропал — запись закрывается, чтение остаётся."""
    fake.rows["pid-1"] = {"_owner": DID, "name": "A", "config": VALID_CONFIG}
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    async with client() as c:
        auth(c)
        assert (await c.get("/api/editor/presets")).status_code == 200
        assert (await c.post("/api/editor/presets", json=BODY)).status_code == 403
        assert (await c.delete(f"/api/editor/presets/pid-1")).status_code == 403


async def test_create_limit_reached(fake):
    for i in range(20):
        fake.rows[f"pid-{i}"] = {"_owner": DID, "name": f"P{i}", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        resp = await c.post("/api/editor/presets", json=BODY)
    assert resp.status_code == 409
    assert resp.json()["detail"] == "limit_reached"


async def test_create_validation_errors(fake):
    async with client() as c:
        auth(c)
        empty = await c.post("/api/editor/presets", json={"name": "  ", "config": VALID_CONFIG})
        long_name = await c.post(
            "/api/editor/presets", json={"name": "x" * 61, "config": VALID_CONFIG}
        )
        bad_config = await c.post(
            "/api/editor/presets", json={"name": "ok", "config": {"activityType": "hack"}}
        )
        no_config = await c.post("/api/editor/presets", json={"name": "ok"})
    assert empty.status_code == 422 and empty.json()["detail"] == "empty_name"
    assert long_name.status_code == 422 and long_name.json()["detail"] == "name_too_long"
    assert bad_config.status_code == 422 and bad_config.json()["detail"] == "invalid_config"
    assert no_config.status_code == 422


async def test_create_rejects_empty_config_name(fake):
    """config.name обязателен: пустое/пробельное/отсутствующее имя
    не должно сохраняться — иначе apply упрётся в publish-валидацию."""
    blank = dict(VALID_CONFIG, name="   ")
    missing = {k: v for k, v in VALID_CONFIG.items() if k != "name"}
    async with client() as c:
        auth(c)
        r1 = await c.post("/api/editor/presets", json={"name": "a", "config": blank})
        r2 = await c.post("/api/editor/presets", json={"name": "a", "config": missing})
    assert r1.status_code == 422 and r1.json()["detail"] == "empty_name"
    assert r2.status_code == 422 and r2.json()["detail"] == "empty_name"


async def test_update_rejects_empty_config_name(fake):
    fake.rows[PID] = {"_owner": DID, "name": "Old", "config": VALID_CONFIG}
    bad = dict(VALID_CONFIG, name="")
    async with client() as c:
        auth(c)
        resp = await c.put(f"/api/editor/presets/{PID}", json={"config": bad})
    assert resp.status_code == 422
    assert resp.json()["detail"] == "empty_name"
    # Конфиг не перезаписан.
    assert fake.rows[PID]["config"]["name"] == "Игра"


async def test_create_rejects_secret_keys_and_http_url(fake):
    bad1 = dict(VALID_CONFIG, access_token="x")
    bad2 = dict(
        VALID_CONFIG,
        largeImage={"url": "http://evil.example/x.png", "upload": None},
    )
    async with client() as c:
        auth(c)
        r1 = await c.post("/api/editor/presets", json={"name": "a", "config": bad1})
        r2 = await c.post("/api/editor/presets", json={"name": "a", "config": bad2})
    assert r1.status_code == 422
    assert r2.status_code == 422


async def test_create_payload_too_large(fake):
    huge = dict(VALID_CONFIG, details="x" * 200_000)
    async with client() as c:
        auth(c)
        resp = await c.post("/api/editor/presets", json={"name": "a", "config": huge})
    assert resp.status_code in (413, 422)


async def test_update_rename_only(fake):
    fake.rows[PID] = {"_owner": DID, "name": "Old", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        resp = await c.put(f"/api/editor/presets/{PID}", json={"name": "New"})
    assert resp.status_code == 200
    assert resp.json()["name"] == "New"


async def test_update_config_and_settings(fake):
    fake.rows[PID] = {"_owner": DID, "name": "Old", "config": VALID_CONFIG}
    new_cfg = dict(VALID_CONFIG, name="Обновлённая игра")
    async with client() as c:
        auth(c)
        resp = await c.put(
            f"/api/editor/presets/{PID}",
            json={"config": new_cfg, "settings": {"hideWhenOffline": True}},
        )
    assert resp.status_code == 200
    assert fake.rows[PID]["config"]["name"] == "Обновлённая игра"
    assert fake.rows[PID]["settings"] == {"hideWhenOffline": True}


async def test_update_partial_settings_keeps_config(fake):
    fake.rows[PID] = {
        "_owner": DID,
        "name": "Old",
        "config": VALID_CONFIG,
        "settings": {"hideWhenOffline": False},
    }
    async with client() as c:
        auth(c)
        resp = await c.put(
            f"/api/editor/presets/{PID}", json={"settings": {"hideWhenOffline": True}}
        )
    assert resp.status_code == 200
    assert fake.rows[PID]["config"] == VALID_CONFIG
    assert fake.rows[PID]["settings"]["hideWhenOffline"] is True


async def test_update_empty_body_422(fake):
    fake.rows[PID] = {"_owner": DID, "name": "Old", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        resp = await c.put(f"/api/editor/presets/{PID}", json={})
    assert resp.status_code == 422
    assert resp.json()["detail"] == "nothing_to_update"


async def test_update_other_users_preset_404(fake):
    fake.rows[PID] = {"_owner": "999", "name": "Чужой", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        put = await c.put(f"/api/editor/presets/{PID}", json={"name": "Mine"})
        delete = await c.delete(f"/api/editor/presets/{PID}")
        get = await c.get(f"/api/editor/presets/{PID}")
    assert put.status_code == 404
    assert delete.status_code == 404
    assert get.status_code == 404
    assert fake.rows[PID]["name"] == "Чужой"


async def test_delete_preset(fake):
    fake.rows[PID] = {"_owner": DID, "name": "A", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        resp = await c.delete(f"/api/editor/presets/{PID}")
        again = await c.delete(f"/api/editor/presets/{PID}")
    assert resp.status_code == 200
    assert again.status_code == 404
    assert PID not in fake.rows


async def test_update_requires_member(fake):
    fake.rows[PID] = {"_owner": DID, "name": "Old", "config": VALID_CONFIG}
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    async with client() as c:
        auth(c)
        resp = await c.put(f"/api/editor/presets/{PID}", json={"name": "New"})
    assert resp.status_code == 403


# ------------------------------------------------------- validate_payload юниты


async def test_validate_payload_keeps_unknown_fields():
    cfg = dict(VALID_CONFIG, futureField={"nested": [1, 2, 3]})
    out = editor_presets.validate_payload({"config": cfg, "settings": {"hideWhenOffline": True}})
    assert out["config"]["futureField"] == {"nested": [1, 2, 3]}
    assert out["settings"] == {"hideWhenOffline": True}


async def test_validate_payload_rejects_deep_nesting():
    node = {}
    cur = node
    for _ in range(12):
        cur["x"] = {}
        cur = cur["x"]
    with pytest.raises(editor_presets.PresetError):
        editor_presets.validate_payload({"config": dict(VALID_CONFIG, deep=node)})


async def test_validate_payload_requires_config_name():
    cfg = {k: v for k, v in VALID_CONFIG.items() if k != "name"}
    with pytest.raises(editor_presets.PresetError) as exc:
        editor_presets.validate_payload({"config": cfg})
    assert exc.value.detail == "empty_name"
    with pytest.raises(editor_presets.PresetError) as exc2:
        editor_presets.validate_payload(
            {"config": dict(VALID_CONFIG, name="  ")}
        )
    assert exc2.value.detail == "empty_name"


async def test_validate_payload_settings_timezone():
    out = editor_presets.validate_payload(
        {
            "config": VALID_CONFIG,
            "settings": {"hideWhenOffline": True, "timezone": "Asia/Almaty"},
        }
    )
    assert out["settings"]["timezone"] == "Asia/Almaty"
    with pytest.raises(editor_presets.PresetError):
        editor_presets.validate_payload(
            {"config": VALID_CONFIG, "settings": {"timezone": 123}}
        )


async def test_validate_payload_rejects_non_https_image_url():
    cfg = dict(
        VALID_CONFIG, largeImage={"url": "javascript:alert(1)", "upload": None}
    )
    with pytest.raises(editor_presets.PresetError):
        editor_presets.validate_payload({"config": cfg})


async def test_validate_name_bounds():
    assert editor_presets.validate_name("  Игра  ") == "Игра"
    with pytest.raises(editor_presets.PresetError):
        editor_presets.validate_name("")
    with pytest.raises(editor_presets.PresetError):
        editor_presets.validate_name("x" * 61)
    with pytest.raises(editor_presets.PresetError):
        editor_presets.validate_name(123)


# ------------------------------------------------- member-presets auth (5.8.2)


async def test_member_presets_denies_non_member(fake):
    """Пользователь вне сервера → 403, данные не раскрываются."""
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    fake.rows["pid-1"] = {"_owner": DID, "name": "A", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/member-presets")
    assert resp.status_code == 403
    assert resp.json()["detail"] == "not_member"
    assert "presets" not in resp.json()


async def test_member_presets_api_error_503(fake):
    """Discord API недоступен → 503, fail-open запрещён."""
    fake.access = editor.AccessInfo("unknown", None, False, "check_failed")
    fake.rows["pid-1"] = {"_owner": DID, "name": "A", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/member-presets")
    assert resp.status_code == 503
    assert resp.json()["detail"] == "check_failed"
    assert "presets" not in resp.json()


async def test_member_presets_member_without_boost_allowed(fake):
    """Участник сервера без буста может смотреть пресеты участников —
    membership, а не boost, является условием доступа."""
    fake.access = editor.AccessInfo("member", False, True, "ok")
    fake.rows["pid-1"] = {"_owner": DID, "name": "A", "config": VALID_CONFIG,
                          "visibility": "public"}
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/member-presets")
    assert resp.status_code == 200
    assert resp.json()["presets"]


# ------------------------------------------- visibility & public catalog (6.2)


async def test_create_preset_default_private(fake):
    async with client() as c:
        auth(c)
        resp = await c.post("/api/editor/presets", json=BODY)
    assert resp.status_code == 201
    assert resp.json()["visibility"] == "private"
    row = next(iter(fake.rows.values()))
    assert row["visibility"] == "private"


async def test_create_preset_public(fake):
    async with client() as c:
        auth(c)
        resp = await c.post(
            "/api/editor/presets", json={**BODY, "visibility": "public"}
        )
    assert resp.status_code == 201
    assert resp.json()["visibility"] == "public"


async def test_create_preset_invalid_visibility(fake):
    async with client() as c:
        auth(c)
        resp = await c.post(
            "/api/editor/presets", json={**BODY, "visibility": "friends"}
        )
    assert resp.status_code == 422
    assert resp.json()["detail"] == "invalid_visibility"
    assert not fake.rows


async def test_update_preset_visibility_toggle(fake):
    """public → private: запись сразу пропадает из публичного каталога."""
    fake.rows[PID] = {"_owner": DID, "name": "A", "config": VALID_CONFIG,
                      "visibility": "public"}
    async with client() as c:
        auth(c)
        before = await c.get("/api/editor/presets/public")
        assert before.status_code == 200
        assert len(before.json()["presets"]) == 1
        resp = await c.put(
            f"/api/editor/presets/{PID}", json={"visibility": "private"}
        )
        assert resp.status_code == 200
        assert resp.json()["visibility"] == "private"
        after = await c.get("/api/editor/presets/public")
        assert after.json()["presets"] == []
    row = fake.rows[PID]
    assert row["visibility"] == "private"


async def test_update_preset_invalid_visibility(fake):
    fake.rows[PID] = {"_owner": DID, "name": "A", "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        resp = await c.put(
            f"/api/editor/presets/{PID}", json={"visibility": "everyone"}
        )
    assert resp.status_code == 422
    assert resp.json()["detail"] == "invalid_visibility"


async def test_public_catalog_requires_session(fake):
    async with client() as c:
        resp = await c.get("/api/editor/presets/public")
    assert resp.status_code == 401


async def test_public_catalog_denies_non_member(fake):
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/presets/public")
    assert resp.status_code == 403
    assert resp.json()["detail"] == "not_member"


async def test_public_catalog_api_error_503(fake):
    fake.access = editor.AccessInfo("unknown", None, False, "check_failed")
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/presets/public")
    assert resp.status_code == 503
    assert resp.json()["detail"] == "check_failed"


async def test_public_catalog_lists_only_public(fake):
    fake.rows[PID] = {"_owner": DID, "name": "Публичная",
                      "config": VALID_CONFIG, "visibility": "public"}
    fake.rows["pid-2"] = {"_owner": DID, "name": "Приватная",
                          "config": VALID_CONFIG, "visibility": "private"}
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/presets/public")
    assert resp.status_code == 200
    presets = resp.json()["presets"]
    assert len(presets) == 1
    item = presets[0]
    assert item["id"] == PID
    assert item["name"] == "Публичная"
    assert item["author"] == "Test User"
    assert "config" not in item  # список — только метаданные + preview
    assert "preview" in item


async def test_public_catalog_empty(fake):
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/presets/public")
    assert resp.status_code == 200
    assert resp.json()["presets"] == []


async def test_public_preset_detail(fake):
    fake.rows[PID] = {"_owner": DID, "name": "Публичная",
                      "config": VALID_CONFIG, "visibility": "public"}
    async with client() as c:
        auth(c)
        resp = await c.get(f"/api/editor/presets/public/{PID}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == PID
    assert body["visibility"] == "public"
    assert body["config"]["name"] == VALID_CONFIG["name"]
    assert body["author"] == "Test User"


async def test_public_preset_detail_private_404(fake):
    """Приватная запись недоступна по ID даже владельцу через public API."""
    fake.rows[PID] = {"_owner": DID, "name": "Приватная",
                      "config": VALID_CONFIG, "visibility": "private"}
    async with client() as c:
        auth(c)
        resp = await c.get(f"/api/editor/presets/public/{PID}")
    assert resp.status_code == 404


async def test_public_preset_detail_bad_id_404(fake):
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/presets/public/not-a-uuid")
    assert resp.status_code == 404


async def test_copy_public_preset(fake):
    fake.rows[PID] = {"_owner": "999", "name": "Чужая публичная",
                      "config": VALID_CONFIG, "visibility": "public"}
    async with client() as c:
        auth(c)
        resp = await c.post(f"/api/editor/presets/{PID}/copy")
    assert resp.status_code == 201
    body = resp.json()
    assert body["visibility"] == "private"
    assert body["name"] == "Чужая публичная"
    new_id = body["id"]
    copy_row = fake.rows[new_id]
    assert copy_row["_owner"] == DID  # владелец — копирующий
    assert copy_row["visibility"] == "private"
    assert copy_row["config"] == VALID_CONFIG


async def test_copy_private_preset_404(fake):
    """Чужая/приватная кастомка по ID не копируется."""
    fake.rows[PID] = {"_owner": "999", "name": "Чужая приватная",
                      "config": VALID_CONFIG, "visibility": "private"}
    async with client() as c:
        auth(c)
        resp = await c.post(f"/api/editor/presets/{PID}/copy")
    assert resp.status_code == 404
    assert len(fake.rows) == 1  # копия не создана


async def test_copy_preset_requires_member(fake):
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    async with client() as c:
        auth(c)
        resp = await c.post(f"/api/editor/presets/{PID}/copy")
    assert resp.status_code == 403


async def test_copy_preset_limit_reached(fake):
    fake.rows[PID] = {"_owner": "999", "name": "Публичная",
                      "config": VALID_CONFIG, "visibility": "public"}
    for i in range(20):
        fake.rows[f"own-{i}"] = {"_owner": DID, "name": f"M{i}",
                                 "config": VALID_CONFIG}
    async with client() as c:
        auth(c)
        resp = await c.post(f"/api/editor/presets/{PID}/copy")
    assert resp.status_code == 409
    assert resp.json()["detail"] == "limit_reached"


async def test_member_presets_excludes_private(fake):
    """member-presets отдаёт только публичные записи."""
    fake.rows[PID] = {"_owner": DID, "name": "Публичная",
                      "config": VALID_CONFIG, "visibility": "public"}
    fake.rows["pid-2"] = {"_owner": "999", "name": "Чужая приватная",
                          "config": VALID_CONFIG, "visibility": "private"}
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/member-presets")
    assert resp.status_code == 200
    presets = resp.json()["presets"]
    assert len(presets) == 1
    assert presets[0]["id"] == PID


# ------------------------------------------------- official templates (6.4)


async def test_templates_endpoint(fake):
    """GET /api/editor/templates — 16 официальных шаблонов."""
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/templates")
    assert resp.status_code == 200
    templates = resp.json()["templates"]
    assert len(templates) == 16
    ids = {t["id"] for t in templates}
    assert "moonlight" in ids and "gta_vi" in ids
    moon = next(t for t in templates if t["id"] == "moonlight")
    cfg = moon["config"]
    assert cfg["activityType"] == "playing"
    assert cfg["platform"] == "xbox"
    assert cfg["timer"]["mode"] == "custom_elapsed"
    assert "/assets/moonlight.png" in cfg["largeImage"]["url"]
    assert cfg["name"]


async def test_templates_requires_session(fake):
    async with client() as c:
        resp = await c.get("/api/editor/templates")
    assert resp.status_code == 401
