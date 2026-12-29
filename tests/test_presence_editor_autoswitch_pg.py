"""Auto-switch Presets: валидация, выбор правила, worker-интеграция.

Покрывает: enable/disable, выбор по времени/дням/приоритету/fallback,
переход через полночь, timezone, идемпотентность, удаление пресета,
manual_override (ручной Apply/Stop), конфликты состояний
(idle/boost_lost/paused_offline/failed), expected_hash-гонка,
owner isolation, HTTP-уровень API.
Discord замокан — реальных публикаций нет.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio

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
from presence.app import discord_api, editor  # noqa: E402
from presence.app import editor_autoswitch as eas  # noqa: E402
from presence.app import editor_presets as epres  # noqa: E402
from presence.app import editor_publisher as ep  # noqa: E402
from presence.app import worker as pworker  # noqa: E402
from presence.app.config import SETTINGS as CFG  # noqa: E402
import presence.app.config as pconfig  # noqa: E402
from presence.app.main import app  # noqa: E402

pytestmark = pytest.mark.asyncio

DID = "777777777777777771"
DID2 = "777777777777777772"
SCOPE_FULL = "identify guilds sdk.social_layer_presence"
MEMBER_OK = editor.AccessInfo("member", True, True, "ok")


def _cfg(name: str) -> dict:
    return {
        "activityType": "playing",
        "platform": "desktop",
        "timer": {"mode": "off", "elapsedSeconds": 0, "durationSeconds": 0,
                  "endAt": ""},
        "name": name,
        "details": "",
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


def _payload(name: str) -> dict:
    return {"config": _cfg(name), "settings": {"hideWhenOffline": True}}


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_autoswitch")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture()
def patched(pg_uri, monkeypatch):
    mp = pytest.MonkeyPatch()
    new = dataclasses.replace(
        CFG,
        database_url=pg_uri,
        token_encryption_key=os.environ["TOKEN_ENCRYPTION_KEY"],
        internal_token="test-internal-token",
        public_url="https://presence.example.test",
        invite_url="https://discord.gg/test",
    )
    for mod in (pdb, pconfig, discord_api, crypto, ep, pworker):
        mp.setattr(mod, "SETTINGS", new)
    yield new
    mp.undo()


@pytest_asyncio.fixture()
async def pg(patched):
    await pdb.init()
    yield pdb
    await pdb.close()


@pytest_asyncio.fixture(autouse=True)
async def clean(pg):
    editor.rate_limiter._hits.clear()
    for t in (
        "users", "link_sessions", "events", "kv", "oauth_states",
        "editor_auth", "editor_presence", "editor_sessions",
        "editor_presets", "editor_autoswitch", "editor_images", "editor_image_cleanup",
        "install_ops",
    ):
        await pdb.execute(f"DELETE FROM presence.{t}")
    yield


# ------------------------------------------------------------------ seeds


async def _mk_editor_auth(did: str = DID) -> None:
    await pdb.execute(
        """INSERT INTO presence.editor_auth
             (discord_id, username, access_token, refresh_token,
              token_expires_at, scope)
           VALUES ($1, 'ed', $2, $3, now() + interval '1 day', $4)""",
        did,
        crypto.encrypt("at-" + did),
        crypto.encrypt("rt-" + did),
        SCOPE_FULL,
    )


async def _mk_preset(did: str, name: str) -> str:
    row = await pdb.fetch_one(
        """INSERT INTO presence.editor_presets (discord_id, name, config)
           VALUES ($1, $2, $3::jsonb)
           RETURNING id::text AS id""",
        did,
        name,
        json.dumps(_payload(name), ensure_ascii=False),
    )
    return row["id"]


async def _apply(did: str, name: str) -> None:
    await ep.apply_presence(did, _payload(name), "https://discord.gg/test")


async def _presence(did: str = DID):
    return dict(await pdb.fetch_one(
        "SELECT * FROM presence.editor_presence WHERE discord_id = $1", did))


def _conf_name(row) -> str:
    cfg = row["config"]
    if isinstance(cfg, str):
        cfg = json.loads(cfg)
    return cfg["config"]["name"]


def _mock_discord(monkeypatch, calls: dict):
    async def fake_headless(access, activity, session_token):
        calls["headless"] = calls.get("headless", 0) + 1
        calls.setdefault("names", []).append(activity.get("name"))
        return discord_api.HeadlessResult(
            ok=True, session_token="csess-new", status=200)

    async def fake_delete(access, session_token):
        calls["delete"] = calls.get("delete", 0) + 1
        return True

    async def fake_access(discord_id):
        calls["boost_checks"] = calls.get("boost_checks", 0) + 1
        return MEMBER_OK

    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(editor, "evaluate_access", fake_access)


def _freeze_now(monkeypatch, dt: datetime):
    monkeypatch.setattr(eas, "_local_now", lambda tz: dt)


# ------------------------------------------------------- pure choose tests


def _st(settings_rules, fallback=None):
    return {
        "enabled": True,
        "timezone": "UTC",
        "rules": settings_rules,
        "fallback_preset_id": fallback,
    }


def test_choose_time_match():
    st = _st([{
        "preset_id": "p1", "start": 540, "end": 720, "days": [0, 1, 2, 3, 4],
    }])
    # 2026-12-21 — понедельник, 11:30 UTC (внутри 09:00–12:00)
    now = datetime(2026, 12, 21, 11, 30, tzinfo=ZoneInfo("UTC"))
    assert eas.choose_preset_id(st, {"p1"}, now) == "p1"
    # 13:00 — вне интервала
    now2 = datetime(2026, 12, 21, 13, 0, tzinfo=ZoneInfo("UTC"))
    assert eas.choose_preset_id(st, {"p1"}, now2) is None
    # Суббота — день не выбран
    now3 = datetime(2026, 12, 26, 12, 0, tzinfo=ZoneInfo("UTC"))
    assert eas.choose_preset_id(st, {"p1"}, now3) is None


def test_choose_wrap_midnight():
    st = _st([{
        "preset_id": "p1", "start": 22 * 60, "end": 2 * 60,
        "days": [0],  # понедельник
    }])
    # Пн 23:00 — внутри
    assert eas.choose_preset_id(
        st, {"p1"}, datetime(2026, 12, 21, 23, 0, tzinfo=ZoneInfo("UTC"))
    ) == "p1"
    # Вт 01:00 — «хвост» понедельничного интервала
    assert eas.choose_preset_id(
        st, {"p1"}, datetime(2026, 12, 22, 1, 0, tzinfo=ZoneInfo("UTC"))
    ) == "p1"
    # Вт 23:00 — вторник не в days
    assert eas.choose_preset_id(
        st, {"p1"}, datetime(2026, 12, 22, 23, 0, tzinfo=ZoneInfo("UTC"))
    ) is None
    # Вт 12:00 — мёртвая зона
    assert eas.choose_preset_id(
        st, {"p1"}, datetime(2026, 12, 22, 12, 0, tzinfo=ZoneInfo("UTC"))
    ) is None


def test_choose_priority_and_fallback():
    st = _st(
        [
            {"preset_id": "low", "start": 0, "end": 1439, "days": [0, 1, 2, 3, 4, 5, 6]},
            {"preset_id": "high", "start": 0, "end": 1439, "days": [0, 1, 2, 3, 4, 5, 6]},
        ],
        fallback="fb",
    )
    now = datetime(2026, 12, 21, 12, 0, tzinfo=ZoneInfo("UTC"))
    # Оба совпадают → побеждает первый (высший приоритет)
    assert eas.choose_preset_id(st, {"low", "high", "fb"}, now) == "low"
    # Ни одно правило не совпадает (пустые days) → fallback
    st2 = _st(
        [{"preset_id": "x", "start": 0, "end": 100, "days": []}],
        fallback="fb",
    )
    assert eas.choose_preset_id(st2, {"x", "fb"}, now) == "fb"
    # Удалённый пресет пропускается
    st3 = _st(
        [{"preset_id": "gone", "start": 0, "end": 1439, "days": [0]}],
        fallback=None,
    )
    assert eas.choose_preset_id(st3, set(), now) is None


# ------------------------------------------------------------- API (HTTP)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://testserver",
        follow_redirects=False,
    )


@pytest.fixture()
def api(monkeypatch):
    state = {"can_edit": True}

    async def get_session(token):
        return DID if token == "sess-ok" else None

    async def evaluate_access(discord_id):
        return editor.AccessInfo(
            "member" if state["can_edit"] else "none",
            state["can_edit"], state["can_edit"],
            "ok" if state["can_edit"] else "not_member",
        )

    monkeypatch.setattr(editor, "get_session", get_session)
    monkeypatch.setattr(editor, "evaluate_access", evaluate_access)
    return state


async def test_api_requires_session(pg, api):
    async with _client() as c:
        r = await c.get("/api/editor/autoswitch")
    assert r.status_code == 401


async def test_api_put_requires_boost(pg, api):
    api["can_edit"] = False
    async with _client() as c:
        r = await c.put(
            "/api/editor/autoswitch",
            cookies={editor.SESSION_COOKIE: "sess-ok"},
            json={"enabled": True},
        )
    assert r.status_code == 403


async def test_api_get_default_and_save(pg, api):
    await _mk_editor_auth()
    pid = await _mk_preset(DID, "Night")
    async with _client() as c:
        cookies = {editor.SESSION_COOKIE: "sess-ok"}
        g = await c.get("/api/editor/autoswitch", cookies=cookies)
        assert g.json()["enabled"] is False
        p = await c.put("/api/editor/autoswitch", cookies=cookies, json={
            "enabled": True,
            "timezone": "Asia/Almaty",
            "rules": [{
                "preset_id": pid, "start": "22:00", "end": "02:00",
                "days": [0, 1, 2, 3, 4],
            }],
            "fallback_preset_id": None,
        })
    assert p.status_code == 200, p.text
    body = p.json()
    assert body["enabled"] is True
    assert body["timezone"] == "Asia/Almaty"
    assert body["rules"][0]["start"] == "22:00"
    assert body["rules"][0]["days"] == [0, 1, 2, 3, 4]


async def test_api_rejects_foreign_preset(pg, api):
    await _mk_editor_auth(DID)
    await _mk_editor_auth(DID2)
    foreign = await _mk_preset(DID2, "Theirs")
    async with _client() as c:
        r = await c.put(
            "/api/editor/autoswitch",
            cookies={editor.SESSION_COOKIE: "sess-ok"},
            json={"enabled": True, "rules": [{
                "preset_id": foreign, "start": "10:00", "end": "11:00",
                "days": [0]}]},
        )
    assert r.status_code == 422
    assert r.json()["detail"] == "unknown_preset"


async def test_api_validates_rule_and_timezone(pg, api):
    async with _client() as c:
        cookies = {editor.SESSION_COOKIE: "sess-ok"}
        r1 = await c.put("/api/editor/autoswitch", cookies=cookies, json={
            "enabled": True, "timezone": "Mars/Olympus",
        })
        r2 = await c.put("/api/editor/autoswitch", cookies=cookies, json={
            "enabled": True,
            "rules": [{"preset_id": "x", "start": "99:99",
                       "end": "10:00", "days": [0]}],
        })
        r3 = await c.put("/api/editor/autoswitch", cookies=cookies, json={
            "enabled": True,
            "rules": [{"preset_id": "123e4567-e89b-12d3-a456-426614174000",
                       "start": "10:00", "end": "10:00", "days": [0]}],
        })
    assert r1.status_code == 422 and r1.json()["detail"] == "invalid_timezone"
    assert r2.status_code == 422 and r2.json()["detail"] == "invalid_rule"
    assert r3.status_code == 422 and r3.json()["detail"] == "invalid_rule"


# ------------------------------------------------------- maybe_switch pg


async def test_switch_applies_matching_preset(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    pb = await _mk_preset(DID, "Night")
    await _apply(DID, "Day")
    # now = вечер → правило Night активно
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 23, 0))
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "22:00", "end": "02:00",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    assert calls["headless"] == 1  # первичный apply
    calls["headless"] = 0

    await eas.maybe_switch(DID, "https://discord.gg/test")
    row = await _presence()
    assert _conf_name(row) == "Night"
    assert calls["headless"] == 1
    st = await eas.get_settings(DID)
    assert st["active_preset_id"] == pb


async def test_switch_idempotent_same_preset(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    await _apply(DID, "Day")
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pa, "start": "09:00", "end": "18:00",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    calls["headless"] = 0
    await eas.maybe_switch(DID, None)
    assert calls.get("headless", 0) == 0  # тот же пресет — без публикации


async def test_switch_respects_states(pg, monkeypatch):
    """idle / boost_lost / paused_offline / failed / disabled —
    auto-switch ничего не делает."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    pb = await _mk_preset(DID, "Night")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))

    for state in ("idle", "boost_lost", "paused_offline", "failed"):
        await pdb.execute(
            """INSERT INTO presence.editor_presence
                 (discord_id, config, state, version, config_hash)
               VALUES ($1, $2::jsonb, $3, 1, 'h')
               ON CONFLICT (discord_id) DO UPDATE
                 SET state = $3""",
            DID, json.dumps(_payload("Day")), state,
        )
        calls["headless"] = 0
        await eas.maybe_switch(DID, None)
        assert calls.get("headless", 0) == 0, state

    # disabled — тоже no-op
    await pdb.execute(
        "UPDATE presence.editor_autoswitch SET enabled = false WHERE discord_id = $1",
        DID,
    )
    await pdb.execute(
        "UPDATE presence.editor_presence SET state = 'active' WHERE discord_id = $1",
        DID,
    )
    await eas.maybe_switch(DID, None)
    assert calls.get("headless", 0) == 0


async def test_switch_uses_fallback(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Base")
    await _apply(DID, "Base")
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))
    # правило не совпадает (время вне интервала), fallback = pa →
    # но текущий конфиг уже pa → без публикации; сменим на другой
    # fallback через удаление: проще — fallback указывает на пресет,
    # который отличается от активного.
    pb = await _mk_preset(DID, "Fallback")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC", "rules": [],
        "fallback_preset_id": pb,
    })
    calls["headless"] = 0
    await eas.maybe_switch(DID, None)
    row = await _presence()
    assert _conf_name(row) == "Fallback"
    assert calls["headless"] == 1


async def test_manual_override_blocks_switch(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    pb = await _mk_preset(DID, "Night")
    await _apply(DID, "Day")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    # Ручное действие → override
    await eas.note_manual_action(DID)
    calls["headless"] = 0
    await eas.maybe_switch(DID, None)
    assert calls.get("headless", 0) == 0
    row = await _presence()
    assert _conf_name(row) == "Day"
    # Повторное сохранение настроек снимает override → переключает
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    await eas.maybe_switch(DID, None)
    assert calls.get("headless", 0) == 1


async def test_preset_delete_detaches_rules(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    await _apply(DID, "Day")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pa, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
        "fallback_preset_id": pa,
    })
    # «Удаляем» пресет + detach (как делает роутер)
    await pdb.execute(
        "DELETE FROM presence.editor_presets WHERE id = $1::uuid", pa)
    await eas.detach_preset(DID, pa)
    st = await eas.get_settings(DID)
    assert st["rules"] == [] and st["fallback_preset_id"] is None
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))
    calls["headless"] = 0
    await eas.maybe_switch(DID, None)
    assert calls.get("headless", 0) == 0


async def test_expected_hash_blocks_stale_apply(pg, monkeypatch):
    """Гонка: конфиг сменился после выбора → apply не публикует."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _apply(DID, "Day")
    row = await _presence()
    old_hash = row["config_hash"]
    # «Пользователь» применил другую конфигурацию
    await _apply(DID, "Other")
    calls["headless"] = 0
    # Auto-switch со старым expected_hash → abort без публикации
    state = await ep.apply_presence(
        DID, _payload("Night"), None, expected_hash=old_hash)
    assert calls.get("headless", 0) == 0
    row2 = await _presence()
    assert _conf_name(row2) == "Other"
    assert state["state"] == "active"


async def test_worker_tick_runs_autoswitch(pg, monkeypatch):
    """Сквозной путь: _tick → due_discord_ids → maybe_switch."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    pb = await _mk_preset(DID, "Night")
    await _apply(DID, "Day")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))
    calls["headless"] = 0
    await pworker._tick()
    row = await _presence()
    assert _conf_name(row) == "Night"


async def test_local_now_is_tz_aware():
    now = eas._local_now("Asia/Almaty")
    assert now.tzinfo is not None
    assert now.utcoffset() is not None
    # Битая tz → UTC fallback, без исключения
    assert eas._local_now("Invalid/Zone").tzinfo is not None


async def test_switch_idempotent_after_successful_switch(pg, monkeypatch):
    """Повторный тик после переключения не репаблишит тот же пресет."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    pb = await _mk_preset(DID, "Night")
    await _apply(DID, "Day")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))

    await eas.maybe_switch(DID, None)
    assert calls["headless"] == 2  # Day + Night
    calls["headless"] = 0
    await eas.maybe_switch(DID, None)
    assert calls.get("headless", 0) == 0
    st = await eas.get_settings(DID)
    assert st["active_preset_id"] == pb


@pytest.mark.parametrize("target", ["idle", "paused_offline", "boost_lost", "failed"])
async def test_switch_aborts_when_state_changes_after_selection(
    pg, monkeypatch, target
):
    """Stop/pause/boost_lost/failed между выбором и lock не воскрешаются."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    pb = await _mk_preset(DID, "Night")
    await _apply(DID, "Day")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))
    calls["headless"] = 0

    base_access = editor.evaluate_access

    async def access_then_change_state(discord_id):
        await pdb.execute(
            "UPDATE presence.editor_presence SET state = $2 "
            "WHERE discord_id = $1",
            discord_id,
            target,
        )
        return await base_access(discord_id)

    monkeypatch.setattr(editor, "evaluate_access", access_then_change_state)
    await eas.maybe_switch(DID, None)

    assert calls.get("headless", 0) == 0
    row = await _presence()
    assert row["state"] == target
    assert _conf_name(row) == "Day"


async def test_switch_aborts_when_settings_change_after_selection(pg, monkeypatch):
    """Ручной Apply/Stop до lock меняет updated_at → auto-switch отменяется."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    pb = await _mk_preset(DID, "Night")
    await _apply(DID, "Day")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))
    calls["headless"] = 0

    base_access = editor.evaluate_access

    async def access_then_manual(discord_id):
        await eas.note_manual_action(discord_id)
        return await base_access(discord_id)

    monkeypatch.setattr(editor, "evaluate_access", access_then_manual)
    await eas.maybe_switch(DID, None)

    assert calls.get("headless", 0) == 0
    row = await _presence()
    assert _conf_name(row) == "Day"
    st = await eas.get_settings(DID)
    assert st["active_preset_id"] is None


async def test_switch_aborts_when_preset_deleted_after_selection(pg, monkeypatch):
    """Удаление пресета между выбором payload и lock не публикует копию."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_preset(DID, "Day")
    pb = await _mk_preset(DID, "Night")
    await _apply(DID, "Day")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))
    calls["headless"] = 0

    base_access = editor.evaluate_access

    async def access_then_delete(discord_id):
        await pdb.execute(
            "DELETE FROM presence.editor_presets WHERE id = $1::uuid", pb)
        return await base_access(discord_id)

    monkeypatch.setattr(editor, "evaluate_access", access_then_delete)
    await eas.maybe_switch(DID, None)

    assert calls.get("headless", 0) == 0
    row = await _presence()
    assert _conf_name(row) == "Day"
    st = await eas.get_settings(DID)
    assert st["active_preset_id"] is None


async def test_detach_preset_normalizes_uuid_case(pg):
    await _mk_editor_auth()
    pa = await _mk_preset(DID, "Day")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pa, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
        "fallback_preset_id": pa,
    })
    await pdb.execute(
        "DELETE FROM presence.editor_presets WHERE id = $1::uuid", pa)
    await eas.detach_preset(DID, pa.upper())
    st = await eas.get_settings(DID)
    assert st["rules"] == []
    assert st["fallback_preset_id"] is None


async def test_manual_override_only_marks_enabled_settings(pg):
    await _mk_editor_auth()
    # Без строки autoswitch ручное действие не создаёт мусор.
    await eas.note_manual_action(DID)
    count = await pdb.fetch_val(
        "SELECT count(*) FROM presence.editor_autoswitch WHERE discord_id = $1",
        DID,
    )
    assert int(count) == 0

    await eas.save_settings(DID, {"enabled": False})
    await eas.note_manual_action(DID)
    st = await eas.get_settings(DID)
    assert st["manual_override"] is False

    await eas.save_settings(DID, {"enabled": True})
    await eas.note_manual_action(DID)
    st = await eas.get_settings(DID)
    assert st["manual_override"] is True


async def test_owner_isolation(pg, monkeypatch):
    """Настройки и выбор пресетов строго per-user."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth(DID)
    await _mk_editor_auth(DID2)
    pa = await _mk_preset(DID, "Mine")
    await _apply(DID, "Mine")
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pa, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    st2 = await eas.get_settings(DID2)
    assert st2["enabled"] is False and st2["rules"] == []
    assert await eas.due_discord_ids() == [DID]


# ------------------------------------------------- invalid config (5.8.1)


async def test_switch_invalid_preset_config_parks_failed(pg, monkeypatch):
    """Пресет с невалидным config.name (legacy-строка, обходящая
    валидацию API): auto-switch → 'failed', не 'publishing';
    повторных попыток и подавления template нет."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _apply(DID, "Good")
    # Пресет с пустым config.name — пишем напрямую, как legacy-строка.
    row = await pdb.fetch_one(
        """INSERT INTO presence.editor_presets (discord_id, name, config)
           VALUES ($1, $2, $3::jsonb) RETURNING id::text AS id""",
        DID, "Broken", json.dumps(_payload(""), ensure_ascii=False),
    )
    bad_pid = row["id"]
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 12, 0))
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": bad_pid, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    calls["headless"] = 0

    await eas.maybe_switch(DID, "https://discord.gg/test")
    pres = await _presence()
    assert pres["state"] == "failed"
    assert pres["last_error"] == "empty_name"
    assert calls.get("headless", 0) == 0  # Discord не вызывался

    # Повторный тик: 'failed' → maybe_switch no-op; heartbeat не
    # репаблишит (next_retry ~сутки). Template не подавляется.
    await eas.maybe_switch(DID, "https://discord.gg/test")
    assert calls.get("headless", 0) == 0
    state = await ep.heartbeat_presence(DID, "https://discord.gg/test")
    assert state["state"] == "failed"
    assert calls.get("headless", 0) == 0
    assert await ep.custom_presence_suppresses(DID) is False


async def test_switch_local_time_uses_stored_timezone(pg, monkeypatch):
    """Пресет без settings.timezone + timer local_time: maybe_switch
    подставляет timezone из последнего применённого конфига —
    полночь считается в timezone пользователя, не сервера/UTC."""
    activities: list[dict] = []

    async def fake_headless(access, activity, session_token):
        activities.append(activity)
        return discord_api.HeadlessResult(
            ok=True, session_token="csess-x", status=200)

    async def fake_delete(access, session_token):
        return True

    async def fake_access(discord_id):
        return MEMBER_OK

    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(editor, "evaluate_access", fake_access)
    await _mk_editor_auth()

    # «Сейчас» зафиксировано: 2026-12-21 12:00 UTC (пн).
    frozen = datetime(2026, 12, 21, 12, 0, tzinfo=ZoneInfo("UTC"))
    class FrozenDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen if tz is None else frozen.astimezone(tz)
    monkeypatch.setattr(ep, "datetime", FrozenDT)
    _freeze_now(monkeypatch, frozen)

    # Ручной Apply с timezone Asia/Almaty (UTC+5) в settings.
    applied = _payload("Base")
    applied["settings"]["timezone"] = "Asia/Almaty"
    await ep.apply_presence(DID, applied, "https://discord.gg/test")
    assert activities[-1]["name"] == "Base"

    # Пресет с local_time и БЕЗ timezone в settings.
    local_cfg = _cfg("Local")
    local_cfg["timer"] = {
        "mode": "local_time", "elapsedSeconds": 0,
        "durationSeconds": 0, "endAt": "",
    }
    preset_payload = {"config": local_cfg, "settings": {"hideWhenOffline": True}}
    row = await pdb.fetch_one(
        """INSERT INTO presence.editor_presets (discord_id, name, config)
           VALUES ($1, $2, $3::jsonb) RETURNING id::text AS id""",
        DID, "Local", json.dumps(preset_payload, ensure_ascii=False),
    )
    pid = row["id"]
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pid, "start": "00:00", "end": "23:59",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })

    await eas.maybe_switch(DID, "https://discord.gg/test")
    activity = activities[-1]
    # 2026-12-21 12:00 UTC = 17:00 Almaty → полночь 2026-12-20 19:00 UTC.
    expected = int(
        datetime(2026, 12, 20, 19, 0, tzinfo=ZoneInfo("UTC")).timestamp() * 1000
    )
    assert activity["timestamps"]["start"] == str(expected)


async def test_switch_blocked_by_kill_switch(pg, monkeypatch):
    """Kill switch: maybe_switch → apply_presence отклоняет публикацию,
    применённый пресет и состояние не меняются."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_preset(DID, "Day")
    pb = await _mk_preset(DID, "Night")
    await _apply(DID, "Day")
    _freeze_now(monkeypatch, datetime(2026, 12, 21, 23, 0))
    await eas.save_settings(DID, {
        "enabled": True, "timezone": "UTC",
        "rules": [{"preset_id": pb, "start": "22:00", "end": "02:00",
                   "days": [0, 1, 2, 3, 4, 5, 6]}],
    })
    await pdb.kv_set("kill_switch", True)
    try:
        await eas.maybe_switch(DID, "https://discord.gg/test")
    finally:
        await pdb.kv_set("kill_switch", False)
    row = await _presence()
    assert _conf_name(row) == "Day"  # конфиг не переключился
    assert row["state"] == "active"
    st = await eas.get_settings(DID)
    assert st["active_preset_id"] != pb
    assert calls.get("headless", 0) == 1  # только первичный apply
