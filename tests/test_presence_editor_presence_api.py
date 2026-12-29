"""HTTP-уровень /api/editor/presence: сессия, буст, scope, идемпотентность.

Publisher замокан — здесь проверяем роутинг, коды ошибок и контракт
ответа; реальный SQL и Discord покрыты pg/unit тестами.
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
os.environ.setdefault("DISCORD_CLIENT_ID", "999999999999999999")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from presence.app import editor  # noqa: E402
from presence.app import editor_publisher as ep  # noqa: E402
from presence.app.main import app  # noqa: E402
from presence.app.routers import editor as editor_router  # noqa: E402

pytestmark = pytest.mark.asyncio

DID = "111111111111111111"
COOKIE = f"sess-{DID}"

VALID_BODY = {
    "config": {
        "activityType": "playing",
        "platform": "desktop",
        "timer": {"mode": "off", "elapsedSeconds": 0, "durationSeconds": 0, "endAt": ""},
        "name": "Test Game",
        "details": "",
        "state": "",
        "partyCurrent": None,
        "partyMax": None,
        "statusDisplay": "name",
        "largeImage": {"url": "", "upload": None},
        "largeText": "",
        "smallImage": {"url": "", "upload": None},
        "smallText": "",
        "buttons": [{"label": "Join"}, {"label": ""}],
    },
    "settings": {"hideWhenOffline": False},
}

STATE_ACTIVE = {
    "state": "active",
    "version": 2,
    "published_version": 2,
    "last_error": None,
    "session_at": "2024-01-01T00:00:00+00:00",
    "updated_at": "2024-01-01T00:00:00+00:00",
    "boost_status": "active",
}


class FakePresence:
    def __init__(self, monkeypatch: pytest.MonkeyPatch):
        self.session_did = DID
        self.access = editor.AccessInfo("member", True, True, "ok")
        self.apply_calls: list[tuple] = []
        self.apply_result = dict(STATE_ACTIVE)
        self.apply_error: ep.PublishError | None = None
        self.stop_calls = 0
        self.state_result = dict(STATE_ACTIVE)

        async def get_session(token):
            return self.session_did if token == COOKIE else None

        async def evaluate_access(discord_id):
            return self.access

        async def apply_presence(discord_id, payload, invite_url):
            self.apply_calls.append((discord_id, payload, invite_url))
            if self.apply_error:
                raise self.apply_error
            return dict(self.apply_result)

        async def get_state(discord_id):
            return dict(self.state_result)

        async def stop_presence(discord_id):
            self.stop_calls += 1
            return {**dict(self.state_result), "state": "idle"}

        async def invite():
            return "https://discord.gg/riz3"

        monkeypatch.setattr(editor, "get_session", get_session)
        monkeypatch.setattr(editor, "evaluate_access", evaluate_access)
        monkeypatch.setattr(ep, "apply_presence", apply_presence)
        monkeypatch.setattr(ep, "get_state", get_state)
        monkeypatch.setattr(ep, "stop_presence", stop_presence)
        monkeypatch.setattr(editor_router, "_refresh_invite_link", invite)


@pytest.fixture()
def fake(monkeypatch):
    return FakePresence(monkeypatch)


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        follow_redirects=False,
    )


def auth(c: httpx.AsyncClient) -> None:
    c.cookies.set("rz3_editor", COOKIE)


# ------------------------------------------------------------------ PUT


async def test_put_requires_session(fake):
    async with client() as c:
        resp = await c.put("/api/editor/presence", json=VALID_BODY)
    assert resp.status_code == 401
    assert resp.json()["detail"] == "unauthorized"
    assert fake.apply_calls == []


async def test_put_requires_boost(fake):
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    async with client() as c:
        auth(c)
        resp = await c.put("/api/editor/presence", json=VALID_BODY)
    assert resp.status_code == 403
    assert resp.json()["detail"] == "not_member"


async def test_put_reauthorization_required(fake):
    fake.apply_error = ep.PublishError(403, "reauthorization_required")
    async with client() as c:
        auth(c)
        resp = await c.put("/api/editor/presence", json=VALID_BODY)
    assert resp.status_code == 403
    assert resp.json()["detail"] == "reauthorization_required"


async def test_put_invalid_json(fake):
    async with client() as c:
        auth(c)
        resp = await c.put(
            "/api/editor/presence",
            content=b"not-json",
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 422
    assert resp.json()["detail"] == "invalid_json"


async def test_put_invalid_config(fake):
    bad = {**VALID_BODY, "config": {**VALID_BODY["config"], "activityType": "bogus"}}
    async with client() as c:
        auth(c)
        resp = await c.put("/api/editor/presence", json=bad)
    assert resp.status_code == 422
    assert fake.apply_calls == []


async def test_put_blank_name_rejected(fake):
    """Пустое config.name отклоняется до publish — не доходит до
    состояния 'publishing' (Bug 2, этап 5.8.1)."""
    bad = {**VALID_BODY, "config": {**VALID_BODY["config"], "name": "   "}}
    async with client() as c:
        auth(c)
        resp = await c.put("/api/editor/presence", json=bad)
    assert resp.status_code == 422
    assert resp.json()["detail"] == "empty_name"
    assert fake.apply_calls == []


async def test_put_missing_name_rejected(fake):
    cfg = {k: v for k, v in VALID_BODY["config"].items() if k != "name"}
    bad = {**VALID_BODY, "config": cfg}
    async with client() as c:
        auth(c)
        resp = await c.put("/api/editor/presence", json=bad)
    assert resp.status_code == 422
    assert resp.json()["detail"] == "empty_name"
    assert fake.apply_calls == []


async def test_put_empty_name_rejected(fake):
    bad = {**VALID_BODY, "config": {**VALID_BODY["config"], "name": ""}}
    async with client() as c:
        auth(c)
        resp = await c.put("/api/editor/presence", json=bad)
    assert resp.status_code == 422
    assert resp.json()["detail"] == "empty_name"
    assert fake.apply_calls == []


async def test_put_success(fake):
    async with client() as c:
        auth(c)
        resp = await c.put("/api/editor/presence", json=VALID_BODY)
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == "active"
    assert body["version"] == 2
    # Publisher получил discord_id, нормализованный payload и invite.
    did, payload, invite = fake.apply_calls[0]
    assert did == DID
    assert invite == "https://discord.gg/riz3"
    assert payload["config"]["name"] == "Test Game"
    assert "access_token" not in resp.text and "refresh_token" not in resp.text


async def test_put_discord_unavailable(fake):
    fake.apply_error = ep.PublishError(503, "discord_unavailable")
    async with client() as c:
        auth(c)
        resp = await c.put("/api/editor/presence", json=VALID_BODY)
    assert resp.status_code == 503
    assert resp.json()["detail"] == "discord_unavailable"


async def test_put_unauthenticated_from_publisher(fake):
    fake.apply_error = ep.PublishError(401, "unauthenticated")
    async with client() as c:
        auth(c)
        resp = await c.put("/api/editor/presence", json=VALID_BODY)
    assert resp.status_code == 401


# ------------------------------------------------------------------ GET


async def test_get_requires_session(fake):
    async with client() as c:
        resp = await c.get("/api/editor/presence")
    assert resp.status_code == 401


async def test_get_without_boost_allowed(fake):
    """Чтение состояния не требует буста — только сессию."""
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/presence")
    assert resp.status_code == 200
    assert resp.json()["state"] == "active"


async def test_get_no_row_returns_idle(fake):
    fake.state_result = {
        "state": "idle",
        "version": 0,
        "published_version": None,
        "last_error": None,
        "session_at": None,
        "updated_at": None,
        "boost_status": None,
    }
    async with client() as c:
        auth(c)
        resp = await c.get("/api/editor/presence")
    assert resp.status_code == 200
    assert resp.json()["state"] == "idle"


# ---------------------------------------------------------------- DELETE


async def test_delete_requires_boost(fake):
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    async with client() as c:
        auth(c)
        resp = await c.delete("/api/editor/presence")
    assert resp.status_code == 403
    assert fake.stop_calls == 0


async def test_delete_success(fake):
    async with client() as c:
        auth(c)
        resp = await c.delete("/api/editor/presence")
    assert resp.status_code == 200
    assert resp.json()["state"] == "idle"
    assert fake.stop_calls == 1


async def test_delete_idempotent_via_publisher(fake):
    """Повторный DELETE безопасен — publisher сам возвращает idle."""
    async with client() as c:
        auth(c)
        r1 = await c.delete("/api/editor/presence")
        r2 = await c.delete("/api/editor/presence")
    assert r1.status_code == r2.status_code == 200
    assert fake.stop_calls == 2


async def test_presence_endpoints_isolated_per_user(fake):
    """state/apply всегда идут с discord_id сессии — чужих данных нет."""
    async with client() as c:
        auth(c)
        await c.get("/api/editor/presence")
        await c.put("/api/editor/presence", json=VALID_BODY)
        await c.delete("/api/editor/presence")
    assert all(call[0] == DID for call in fake.apply_calls)
