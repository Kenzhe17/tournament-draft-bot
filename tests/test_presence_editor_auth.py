"""Editor OAuth / сессии / boost-gate: HTTP-уровень с моками БД и Discord API.

PG-слой (SQL) покрывается pg-тестами; здесь проверяем роутинг, cookie,
redirect-логику, статус-коды и evaluate_access — без реального Discord.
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

from presence.app import discord_api, editor  # noqa: E402
from presence.app.main import app  # noqa: E402

pytestmark = pytest.mark.asyncio

DID = "111111111111111111"


class FakeState:
    """In-memory подмена editor-хелперов и discord_api."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch):
        self.consumed: list[str] = []
        self.revoked: list[str] = []
        self.sessions: dict[str, str] = {f"sess-{DID}": DID}  # raw token -> discord_id
        self.profile: dict | None = {
            "discord_id": DID,
            "username": "testuser",
            "global_name": "Test User",
            "avatar": "abc123",
        }
        self.access = editor.AccessInfo("member", True, True, "ok")
        self.upserts: list[tuple] = []

        monkeypatch.setattr(
            editor, "create_oauth_state", self._create_oauth_state
        )
        monkeypatch.setattr(
            editor, "consume_oauth_state", self._consume_oauth_state
        )
        monkeypatch.setattr(editor, "create_session", self._create_session)
        monkeypatch.setattr(editor, "get_session", self._get_session)
        monkeypatch.setattr(editor, "revoke_session", self._revoke)
        monkeypatch.setattr(
            editor, "get_editor_profile", self._get_profile
        )
        monkeypatch.setattr(
            editor, "evaluate_access", self._evaluate_access
        )
        monkeypatch.setattr(
            discord_api, "exchange_code", self._exchange_code
        )
        monkeypatch.setattr(discord_api, "get_user", self._get_user)
        # db.execute для upsert editor_auth — просто записываем.
        from presence.app import db as pdb

        async def fake_execute(query, *args):
            if "editor_auth" in query:
                self.upserts.append(args)
            return "OK"

        monkeypatch.setattr(pdb, "execute", fake_execute)

    async def _create_oauth_state(self):
        return "state-abc", "challenge-xyz"

    async def _consume_oauth_state(self, state):
        self.consumed.append(state)
        return "verifier-1" if state == "state-abc" else None

    async def _create_session(self, discord_id):
        token = f"sess-{discord_id}"
        self.sessions[token] = discord_id
        return token

    async def _get_session(self, token):
        return self.sessions.get(token) if token else None

    async def _revoke(self, token):
        self.revoked.append(token or "")
        self.sessions.pop(token, None)

    async def _get_profile(self, discord_id):
        return self.profile if discord_id == DID else None

    async def _evaluate_access(self, discord_id):
        return self.access

    async def _exchange_code(self, code, verifier, redirect_uri):
        assert verifier == "verifier-1"
        return discord_api.TokenSet(
            access_token="at", refresh_token="rt", expires_in=3600, scope="identify guilds"
        )

    async def _get_user(self, access_token):
        return {
            "id": DID,
            "username": "testuser",
            "global_name": "Test User",
            "avatar": "abc123",
        }


@pytest.fixture()
def fake(monkeypatch):
    return FakeState(monkeypatch)


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        follow_redirects=False,
    )


# ------------------------------------------------------------------ OAuth start


async def test_auth_discord_redirects_to_discord(fake):
    async with client() as c:
        resp = await c.get(
            "/api/editor/auth/discord", headers={"x-forwarded-for": "10.0.0.1"}
        )
    assert resp.status_code == 302
    loc = resp.headers["location"]
    assert loc.startswith("https://discord.com/api/v10/oauth2/authorize?")
    assert "sdk.social_layer_presence" in loc
    assert "identify" in loc and "guilds" in loc
    assert "state=state-abc" in loc
    assert "code_challenge=challenge-xyz" in loc
    assert "redirect_uri=https%3A%2F%2Fpresence.example.test%2Fapi%2Feditor%2Fauth%2Fcallback" in loc


async def test_auth_discord_rate_limited(fake):
    headers = {"x-forwarded-for": "10.9.9.9"}
    async with client() as c:
        codes = [
            (await c.get("/api/editor/auth/discord", headers=headers)).status_code
            for _ in range(11)
        ]
    assert codes[:10] == [302] * 10
    assert codes[10] == 429


# ------------------------------------------------------------------ callback


async def test_callback_success_sets_session_cookie(fake):
    async with client() as c:
        resp = await c.get(
            "/api/editor/auth/callback",
            params={"code": "good", "state": "state-abc"},
            headers={"x-forwarded-for": "10.1.1.1"},
        )
    assert resp.status_code == 303
    assert resp.headers["location"].endswith("/editor?auth=ok")
    cookie = resp.headers["set-cookie"]
    assert "rz3_editor=sess-" in cookie
    assert "HttpOnly" in cookie
    assert "Secure" in cookie  # public_url https → Secure cookie
    assert "samesite=lax" in cookie.lower()
    assert "Path=/api/editor" in cookie
    # access/refresh токены не попадают в ответ или cookie.
    assert '"at"' not in resp.text and "rt" not in cookie.split(";")[0]
    assert fake.upserts, "editor_auth upsert must run"
    assert fake.sessions["sess-" + DID] == DID


async def test_callback_user_denied(fake):
    async with client() as c:
        resp = await c.get(
            "/api/editor/auth/callback",
            params={"error": "access_denied", "state": "state-abc"},
            headers={"x-forwarded-for": "10.1.1.2"},
        )
    assert resp.status_code == 303
    assert "auth=denied" in resp.headers["location"]
    assert "set-cookie" not in resp.headers


async def test_callback_bad_or_reused_state(fake):
    async with client() as c:
        for state in ("bogus", ""):
            resp = await c.get(
                "/api/editor/auth/callback",
                params={"code": "x", "state": state},
                headers={"x-forwarded-for": "10.1.1.3"},
            )
            assert resp.status_code == 303
            assert "auth=state" in resp.headers["location"] or "auth=error" in resp.headers["location"]


async def test_callback_exchange_failure(fake, monkeypatch):
    async def boom(code, verifier, redirect_uri):
        raise discord_api.DiscordAuthError("invalid_grant", "bad code")

    monkeypatch.setattr(discord_api, "exchange_code", boom)
    async with client() as c:
        resp = await c.get(
            "/api/editor/auth/callback",
            params={"code": "bad", "state": "state-abc"},
            headers={"x-forwarded-for": "10.1.1.4"},
        )
    assert "auth=exchange" in resp.headers["location"]
    assert "set-cookie" not in resp.headers


# ------------------------------------------------------------------ me/access


async def test_me_requires_session(fake):
    async with client() as c:
        resp = await c.get("/api/editor/auth/me")
        resp2 = await c.get("/api/editor/access")
    assert resp.status_code == 401
    assert resp2.status_code == 401


async def test_me_booster_can_edit(fake):
    fake.access = editor.AccessInfo("member", True, True, "ok")
    async with client() as c:
        c.cookies.set("rz3_editor", f"sess-{DID}")
        resp = await c.get("/api/editor/auth/me")
    assert resp.status_code == 200
    body = resp.json()
    assert body["authenticated"] is True
    assert body["user"]["id"] == DID
    assert body["user"]["display_name"] == "Test User"
    assert body["user"]["avatar_url"].endswith("/api/editor/auth/avatar")
    assert body["membership"] == "member"
    assert body["boost"] is True
    assert body["can_edit"] is True
    assert body["reason"] == "ok"
    # Токены/секреты не отдаются.
    assert "access_token" not in resp.text
    assert "refresh_token" not in resp.text
    assert "sess-" not in resp.text


async def test_me_member_without_boost_can_edit(fake):
    """Member без буста: can_edit=True, boost остаётся информационным."""
    fake.access = editor.AccessInfo("member", False, True, "ok")
    async with client() as c:
        c.cookies.set("rz3_editor", f"sess-{DID}")
        resp = await c.get("/api/editor/auth/me")
        acc = await c.get("/api/editor/access")
    body = resp.json()
    assert body["authenticated"] is True
    assert body["can_edit"] is True
    assert body["boost"] is False
    assert body["reason"] == "ok"
    assert acc.json()["can_edit"] is True


async def test_me_not_member(fake):
    fake.access = editor.AccessInfo("none", False, False, "not_member")
    async with client() as c:
        c.cookies.set("rz3_editor", f"sess-{DID}")
        resp = await c.get("/api/editor/auth/me")
    assert resp.json()["reason"] == "not_member"
    assert resp.json()["can_edit"] is False


async def test_me_session_revoked(fake):
    fake.sessions.clear()  # revoked/expired → get_session None
    async with client() as c:
        c.cookies.set("rz3_editor", f"sess-{DID}")
        resp = await c.get("/api/editor/auth/me")
    assert resp.status_code == 401


async def test_me_session_without_profile(fake):
    fake.profile = None
    async with client() as c:
        c.cookies.set("rz3_editor", f"sess-{DID}")
        resp = await c.get("/api/editor/auth/me")
    assert resp.status_code == 401


async def test_logout_revokes_session(fake):
    async with client() as c:
        c.cookies.set("rz3_editor", f"sess-{DID}")
        resp = await c.post("/api/editor/auth/logout")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert fake.revoked == [f"sess-{DID}"]
    assert f"sess-{DID}" not in fake.sessions
    assert "rz3_editor" in resp.headers.get("set-cookie", "")


# ------------------------------------------------------- evaluate_access unit


async def test_evaluate_access_booster(monkeypatch):
    async def member(gid, uid):
        assert gid == "1196165488565289012"
        return {"user": {"id": uid}, "premium_since": "2024-01-01T00:00:00+00:00"}

    monkeypatch.setattr(discord_api, "get_guild_member", member)
    info = await editor.evaluate_access(DID)
    assert info.can_edit and info.reason == "ok" and info.boost is True


async def test_evaluate_access_member_no_boost(monkeypatch):
    """Member без буста: доступ разрешён, boost — информационное поле."""
    async def member(gid, uid):
        return {"user": {"id": uid}, "premium_since": None}

    monkeypatch.setattr(discord_api, "get_guild_member", member)
    info = await editor.evaluate_access(DID)
    assert info.can_edit and info.reason == "ok" and info.boost is False


async def test_evaluate_access_not_member(monkeypatch):
    async def member(gid, uid):
        return None

    monkeypatch.setattr(discord_api, "get_guild_member", member)
    info = await editor.evaluate_access(DID)
    assert info.membership == "none" and info.reason == "not_member"


async def test_evaluate_access_api_down_denies(monkeypatch):
    async def member(gid, uid):
        raise discord_api.DiscordAPIError("http_500")

    monkeypatch.setattr(discord_api, "get_guild_member", member)
    info = await editor.evaluate_access(DID)
    assert info.membership == "unknown"
    assert info.can_edit is False
    assert info.reason == "check_failed"


async def test_evaluate_access_lost_boost_still_member(monkeypatch):
    """Буст пропал после авторизации — доступ сохраняется (member)."""
    calls = {"n": 0}

    async def member(gid, uid):
        calls["n"] += 1
        return {
            "user": {"id": uid},
            "premium_since": "2024-01-01T00:00:00+00:00" if calls["n"] == 1 else None,
        }

    monkeypatch.setattr(discord_api, "get_guild_member", member)
    first = await editor.evaluate_access(DID)
    second = await editor.evaluate_access(DID)
    assert first.can_edit is True
    assert second.can_edit is True and second.boost is False


async def test_evaluate_access_left_server_denies(monkeypatch):
    """Пользователь покинул сервер — доступ закрывается сразу."""
    calls = {"n": 0}

    async def member(gid, uid):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"user": {"id": uid}, "premium_since": None}
        return None

    monkeypatch.setattr(discord_api, "get_guild_member", member)
    first = await editor.evaluate_access(DID)
    second = await editor.evaluate_access(DID)
    assert first.can_edit is True
    assert second.can_edit is False and second.reason == "not_member"
