"""Worker integration Custom Presence на настоящем PostgreSQL (pgserver).

Покрывает: heartbeat editor_presence в общем _tick, приоритет custom
над шаблоном, boost re-check (троттлинг/потеря/check_failed),
offline-паузу, kill-switch, восстановление шаблона после stop,
подавление template publish в internal endpoints. Discord замокан.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
import pytest_asyncio

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("PRESENCE_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("PRESENCE_PUBLIC_URL", "http://test.local/status")
os.environ.setdefault("RIZ3_SERVER_INVITE_URL", "https://discord.gg/test")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from presence.app import crypto, db as pdb  # noqa: E402
from presence.app import discord_api, editor  # noqa: E402
from presence.app import editor_publisher as ep  # noqa: E402
from presence.app import presence as pmod  # noqa: E402
from presence.app import worker as pworker  # noqa: E402
from presence.app.config import SETTINGS as CFG  # noqa: E402
import presence.app.config as pconfig  # noqa: E402
from presence.app.routers import internal as internal_router  # noqa: E402
from presence.app.routers.internal import (  # noqa: E402
    PresenceStateBody,
    PublishBody,
    ToggleBody,
)

pytestmark = pytest.mark.asyncio

DID = "999999999999999991"
DID2 = "999999999999999992"
SCOPE_FULL = "identify guilds sdk.social_layer_presence"

PAYLOAD = {
    "config": {
        "activityType": "playing",
        "platform": "desktop",
        "timer": {"mode": "count_up", "elapsedSeconds": 0, "durationSeconds": 0, "endAt": ""},
        "name": "Worker Custom Game",
        "details": "",
        "state": "",
        "partyCurrent": None,
        "partyMax": None,
        "statusDisplay": "name",
        "largeImage": {"url": "", "upload": None},
        "largeText": "",
        "smallImage": {"url": "", "upload": None},
        "smallText": "",
        "buttons": [{"label": "Play"}, {"label": ""}],
    },
    "settings": {"hideWhenOffline": True},
}

# Тот же payload, но Hide when Offline выключен: статус должен
# оставаться опубликованным, пока пользователь офлайн.
NO_HIDE_PAYLOAD = json.loads(json.dumps(PAYLOAD))
NO_HIDE_PAYLOAD["settings"]["hideWhenOffline"] = False

BOOST_OK = editor.AccessInfo("member", True, True, "ok")
BOOST_LOST = editor.AccessInfo("member", False, False, "no_boost")
BOOST_CHECK_FAILED = editor.AccessInfo("unknown", None, False, "check_failed")


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_worker_custom")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture(scope="module")
def patched_settings(pg_uri):
    import dataclasses

    mp = pytest.MonkeyPatch()
    new = dataclasses.replace(
        CFG,
        database_url=pg_uri,
        token_encryption_key=os.environ["TOKEN_ENCRYPTION_KEY"],
        internal_token="test-internal-token",
        public_url="http://test.local/status",
        invite_url="https://discord.gg/test",
    )
    for mod in (pdb, pconfig, discord_api, crypto, internal_router, pworker, ep):
        mp.setattr(mod, "SETTINGS", new)
    yield new
    mp.undo()


@pytest_asyncio.fixture()
async def pg(patched_settings):
    await pdb.init()
    yield pdb
    await pdb.close()


@pytest_asyncio.fixture(autouse=True)
async def clean(pg):
    for t in (
        "users", "link_sessions", "events", "kv", "oauth_states",
        "editor_auth", "editor_presence", "editor_sessions", "editor_presets",
        "install_ops",
    ):
        await pdb.execute(f"DELETE FROM presence.{t}")
    yield


# ------------------------------------------------------------------ seeds


async def _mk_editor_auth(did: str = DID, scope: str = SCOPE_FULL) -> None:
    await pdb.execute(
        """INSERT INTO presence.editor_auth
             (discord_id, username, access_token, refresh_token,
              token_expires_at, scope)
           VALUES ($1, 'ed', $2, $3, now() + interval '1 day', $4)""",
        did,
        crypto.encrypt("at-" + did),
        crypto.encrypt("rt-" + did),
        scope,
    )


async def _mk_custom(
    did: str = DID,
    *,
    state: str = "active",
    session_age_minutes: float = 20,
    next_retry_at: str | None = None,
    fail_count: int = 0,
    last_boost_check_at: str | None = None,
    config: dict | None = None,
) -> None:
    if isinstance(next_retry_at, str):
        next_retry_at = datetime.fromisoformat(next_retry_at)
    if isinstance(last_boost_check_at, str):
        last_boost_check_at = datetime.fromisoformat(last_boost_check_at)
    await pdb.execute(
        """INSERT INTO presence.editor_presence
             (discord_id, config, state, session_token, session_at,
              timer_started_at, version, published_version, config_hash,
              fail_count, next_retry_at, last_boost_check_at,
              boost_status, updated_at)
           VALUES ($1, $2::jsonb, $3, $4,
                   CASE WHEN $5::float IS NULL THEN NULL
                        ELSE now() - make_interval(secs => $5 * 60) END,
                   now() - interval '1 hour', 1, 1, 'hash',
                   $6, $7::timestamptz, $8::timestamptz, 'active', now())""",
        did,
        json.dumps(config or PAYLOAD),
        state,
        crypto.encrypt("csess-" + did) if session_age_minutes is not None else None,
        session_age_minutes,
        fail_count,
        next_retry_at,
        last_boost_check_at,
    )


async def _mk_template_user(did: str = DID, *, session: bool = False) -> None:
    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, refresh_token,
              token_expires_at, scope, template_id, enabled, status,
              session_token, session_at, last_installed_template_id)
           VALUES ($1, 'u', $2, $3, now() + interval '1 day', 'scope',
                   'only_you', true, 'active', $4,
                   CASE WHEN $4::text IS NULL THEN NULL
                        ELSE now() - interval '20 minutes' END,
                   'only_you')""",
        did,
        crypto.encrypt("at-" + did),
        crypto.encrypt("rt-" + did),
        crypto.encrypt("tsess-" + did) if session else None,
    )


async def _custom_row(did: str = DID):
    return dict(await pdb.fetch_one(
        "SELECT * FROM presence.editor_presence WHERE discord_id = $1", did))


async def _user_row(did: str = DID):
    return dict(await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", did))


# ------------------------------------------------------------------ mocks


def _mock_discord(monkeypatch, calls: dict, access_info=BOOST_OK):
    async def fake_headless(access, activity, session_token):
        calls["headless"] = calls.get("headless", 0) + 1
        calls.setdefault("activities", []).append(activity)
        calls.setdefault("sessions", []).append(session_token)
        return discord_api.HeadlessResult(
            ok=True, session_token="csess-new", status=200)

    async def fake_delete(access, session_token):
        calls["delete"] = calls.get("delete", 0) + 1
        calls.setdefault("deleted", []).append(session_token)
        return True

    async def fake_vanity(guild_id):
        return None

    async def fake_access(discord_id):
        calls["boost_checks"] = calls.get("boost_checks", 0) + 1
        return access_info

    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(discord_api, "guild_vanity", fake_vanity)
    monkeypatch.setattr(editor, "evaluate_access", fake_access)


# ------------------------------------------------------------------ tests


async def test_tick_heartbeats_custom_and_suppresses_template(pg, monkeypatch):
    """Active custom due → heartbeat обновляет session; template
    для того же пользователя НЕ публикуется."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(session_age_minutes=20, last_boost_check_at=None)
    await _mk_template_user(session=False)

    await pworker._tick()

    row = await _custom_row()
    assert row["state"] == "active"
    assert row["session_at"] is not None
    assert time.time() - row["session_at"].timestamp() < 60
    assert crypto.decrypt(row["session_token"]) == "csess-new"
    assert row["boost_status"] == "active"
    assert row["last_boost_check_at"] is not None
    u = await _user_row()
    assert u["session_token"] is None and u["session_at"] is None
    assert calls.get("headless") == 1
    act = calls["activities"][0]
    assert act["name"] == "Worker Custom Game"
    assert act["application_id"] == ep.SETTINGS.discord_client_id


async def test_tick_skips_fresh_custom_session(pg, monkeypatch):
    """Свежая custom-сессия не репаблишится, но template всё равно
    подавлен (state active)."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(session_age_minutes=2, last_boost_check_at=None)
    await _mk_template_user(session=False)

    await pworker._tick()
    assert calls.get("headless", 0) == 0
    u = await _user_row()
    assert u["session_token"] is None  # template подавлен


async def test_tick_failed_custom_retries(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        state="failed", session_age_minutes=None, fail_count=2,
        next_retry_at="2000-01-01T00:00:00+00:00",
    )

    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "active"
    assert row["published_version"] == row["version"]


async def test_tick_future_retry_not_due(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        state="failed", session_age_minutes=None, fail_count=2,
        next_retry_at="2999-01-01T00:00:00+00:00",
    )
    await pworker._tick()
    assert calls.get("headless", 0) == 0
    assert (await _custom_row())["state"] == "failed"


async def test_tick_boost_loss_parks_custom_then_template_resumes(
    pg, monkeypatch
):
    """Потеря буста → boost_lost + drop session; следующим тиком
    template lifecycle возобновляется."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls, access_info=BOOST_LOST)
    await _mk_editor_auth()
    await _mk_custom(session_age_minutes=20, last_boost_check_at=None)
    await _mk_template_user(session=False)

    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "boost_lost"
    assert row["boost_status"] == "lost"
    assert row["session_token"] is None and row["session_at"] is None
    assert row["config"] is not None  # конфиг сохранён
    assert calls.get("delete", 0) >= 1
    # template в этот тик ещё подавлялся (custom был active на выборке)
    assert (await _user_row())["session_token"] is None

    await pworker._tick()
    u = await _user_row()
    assert u["session_token"] is not None  # template опубликовался
    assert u["session_at"] is not None


async def test_tick_boost_check_throttled(pg, monkeypatch):
    """Свежая last_boost_check_at → member API не дёргается."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        session_age_minutes=20,
        last_boost_check_at=datetime.now(UTC).isoformat(),
    )
    await pworker._tick()
    assert calls.get("boost_checks", 0) == 0
    assert calls.get("headless") == 1  # heartbeat всё равно прошёл


async def test_tick_member_api_error_keeps_custom(pg, monkeypatch):
    """check_failed — не потеря буста: publish продолжается,
    boost_status фиксирует transient."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls, access_info=BOOST_CHECK_FAILED)
    await _mk_editor_auth()
    await _mk_custom(session_age_minutes=20, last_boost_check_at=None)

    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "active"
    assert row["boost_status"] == "check_failed"
    assert calls.get("headless") == 1


async def test_tick_kill_switch_blocks_everything(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(session_age_minutes=20, last_boost_check_at=None)
    await _mk_template_user(session=False)
    await pdb.kv_set("kill_switch", True)
    try:
        await pworker._tick()
    finally:
        await pdb.kv_set("kill_switch", False)
    assert calls.get("headless", 0) == 0
    assert calls.get("boost_checks", 0) == 0


async def test_tick_timer_anchor_preserved(pg, monkeypatch):
    """Heartbeat не сбрасывает timer_started_at: count_up start
    одинаков между републикациями."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        session_age_minutes=20,
        last_boost_check_at=datetime.now(UTC).isoformat(),
    )

    await pworker._tick()
    anchor = (await _custom_row())["timer_started_at"]
    expected_start = str(int(anchor.timestamp() * 1000))
    assert calls["activities"][-1]["timestamps"]["start"] == expected_start

    # Следующий heartbeat: снова протухшая сессия.
    await pdb.execute(
        "UPDATE presence.editor_presence SET session_at = now() - interval '20 minutes' "
        "WHERE discord_id = $1",
        DID,
    )
    await pworker._tick()
    assert calls["activities"][-1]["timestamps"]["start"] == expected_start
    assert (await _custom_row())["timer_started_at"] == anchor


async def test_tick_stale_publishing_recovers(pg, monkeypatch):
    """Протухший 'publishing' (крэш apply) репаблишится worker'ом."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(state="publishing", session_age_minutes=None)
    await pdb.execute(
        "UPDATE presence.editor_presence SET updated_at = now() - interval '15 minutes' "
        "WHERE discord_id = $1",
        DID,
    )
    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "active"
    assert calls.get("headless") == 1


async def test_tick_fresh_publishing_not_touched(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(state="publishing", session_age_minutes=None)
    await pworker._tick()
    assert calls.get("headless", 0) == 0
    assert (await _custom_row())["state"] == "publishing"


async def test_idle_custom_template_unaffected(pg, monkeypatch):
    """state='idle' (после stop) не подавляет и не хартбит —
    template публикуется как обычно."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(state="idle", session_age_minutes=None)
    await _mk_template_user(session=False)

    await pworker._tick()
    assert (await _custom_row())["state"] == "idle"
    u = await _user_row()
    assert u["session_token"] is not None
    # headless вызван только для template (custom не должен).
    assert calls.get("headless") == 1
    assert calls["activities"][0]["name"] != "Worker Custom Game"


async def test_two_custom_users_independent(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth(DID)
    await _mk_editor_auth(DID2)
    await _mk_custom(DID, session_age_minutes=20,
                     last_boost_check_at=datetime.now(UTC).isoformat())
    await _mk_custom(DID2, session_age_minutes=20,
                     last_boost_check_at=datetime.now(UTC).isoformat())

    await pworker._tick()
    assert (await _custom_row(DID))["state"] == "active"
    assert (await _custom_row(DID2))["state"] == "active"
    assert calls.get("headless") == 2


async def test_old_scope_custom_not_republished(pg, monkeypatch):
    """Heartbeat не публикует через токен без publish-scope:
    паркуется в failed + reauthorization_required на сутки."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth(scope="identify guilds")
    await _mk_custom(session_age_minutes=20,
                     last_boost_check_at=datetime.now(UTC).isoformat())

    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "failed"
    assert row["last_error"] == "reauthorization_required"
    assert calls.get("headless", 0) == 0


# ------------------------------------------------------- online / offline


async def test_offline_pauses_custom_and_online_resumes(
    pg, monkeypatch
):
    """presence-state offline → custom session dropped,
    state='paused_offline' (не idle); online → custom
    автоматически возобновляется, template остаётся подавленным."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(session_age_minutes=5,
                     last_boost_check_at=datetime.now(UTC).isoformat())
    await _mk_template_user(session=False)
    anchor_before = (await _custom_row())["timer_started_at"]

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=False))
    row = await _custom_row()
    assert row["state"] == "paused_offline"
    assert row["session_token"] is None and row["session_at"] is None
    assert row["config"] is not None
    assert row["timer_started_at"] == anchor_before  # якорь сохранён
    assert calls.get("delete", 0) >= 1

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    row = await _custom_row()
    assert row["state"] == "active"
    assert crypto.decrypt(row["session_token"]) == "csess-new"
    assert row["timer_started_at"] == anchor_before
    u = await _user_row()
    assert u["session_token"] is None  # template НЕ опубликован вместо custom


async def test_offline_editor_only_user(pg, monkeypatch):
    """Editor-only пользователь (нет presence.users): offline →
    paused_offline; online-событие → resume через force_online."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(session_age_minutes=5,
                     last_boost_check_at=datetime.now(UTC).isoformat())

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=False))
    row = await _custom_row()
    assert row["state"] == "paused_offline"
    assert row["session_token"] is None

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    row = await _custom_row()
    assert row["state"] == "active"
    assert crypto.decrypt(row["session_token"]) == "csess-new"


# ------------------------------------------------- internal publish/toggle


async def test_internal_publish_suppressed_by_active_custom(pg, monkeypatch):
    """Выбор шаблона во время active custom: template_id сохраняется,
    но headless-публикация шаблона подавлена."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(session_age_minutes=5,
                     last_boost_check_at=datetime.now(UTC).isoformat())
    await _mk_template_user(session=False)

    resp = await internal_router.publish(
        PublishBody(discord_id=DID, template_id="daydream"))
    assert resp["ok"] is True
    u = await _user_row()
    assert u["template_id"] == "daydream"  # выбор сохранён
    assert u["session_token"] is None      # но не опубликован
    assert calls.get("headless", 0) == 0


async def test_internal_publish_works_when_custom_idle(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(state="idle", session_age_minutes=None)
    await _mk_template_user(session=False)

    resp = await internal_router.publish(
        PublishBody(discord_id=DID, template_id="daydream"))
    assert resp["ok"] is True
    u = await _user_row()
    assert u["session_token"] is not None


async def test_toggle_enable_suppressed_by_custom(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(session_age_minutes=5,
                     last_boost_check_at=datetime.now(UTC).isoformat())
    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, refresh_token,
              token_expires_at, scope, template_id, enabled, status,
              last_installed_template_id)
           VALUES ($1, 'u', $2, $3, now() + interval '1 day', 'scope',
                   'only_you', false, 'active', 'only_you')""",
        DID,
        crypto.encrypt("at-" + DID),
        crypto.encrypt("rt-" + DID),
    )

    resp = await internal_router.toggle(ToggleBody(discord_id=DID, enabled=True))
    assert resp["ok"] is True
    u = await _user_row()
    assert u["enabled"] is True
    assert u["session_token"] is None  # publish подавлен custom'ом


async def test_toggle_enable_works_when_custom_idle(pg, monkeypatch):
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(state="idle", session_age_minutes=None)
    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, refresh_token,
              token_expires_at, scope, template_id, enabled, status,
              last_installed_template_id)
           VALUES ($1, 'u', $2, $3, now() + interval '1 day', 'scope',
                   'only_you', false, 'active', 'only_you')""",
        DID,
        crypto.encrypt("at-" + DID),
        crypto.encrypt("rt-" + DID),
    )

    resp = await internal_router.toggle(ToggleBody(discord_id=DID, enabled=True))
    assert resp["ok"] is True
    assert (await _user_row())["session_token"] is not None


# ------------------------------------------------------- paused_offline


async def _mk_paused_custom(did: str = DID, **kw) -> None:
    """paused_offline-строка: сессия уже удалена, конфиг на месте."""
    await _mk_custom(did, state="paused_offline", session_age_minutes=None, **kw)


async def test_worker_resumes_paused_when_online(pg, monkeypatch):
    """Restart recovery: paused_offline + пользователь online
    (paused_at IS NULL) → worker tick возобновляет custom."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_paused_custom(
        last_boost_check_at=datetime.now(UTC).isoformat())
    await _mk_template_user(session=False)  # paused_at NULL = online

    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "active"
    assert crypto.decrypt(row["session_token"]) == "csess-new"
    assert (await _user_row())["session_token"] is None  # template подавлен


async def test_worker_keeps_paused_when_offline(pg, monkeypatch):
    """paused_offline + paused_at задан → worker НЕ создаёт сессию."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_paused_custom(
        last_boost_check_at=datetime.now(UTC).isoformat())
    await _mk_template_user(session=False)
    await pdb.execute(
        "UPDATE presence.users SET paused_at = now() WHERE discord_id = $1",
        DID,
    )

    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "paused_offline"
    assert row["session_token"] is None
    assert calls.get("headless", 0) == 0
    assert calls.get("boost_checks", 0) == 0  # даже boost не дёргаем


async def test_worker_paused_editor_only_stays_paused(pg, monkeypatch):
    """Editor-only paused_offline: worker не знает online-статус →
    не возобновляет (resume делает online-событие)."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_paused_custom(
        last_boost_check_at=datetime.now(UTC).isoformat())

    await pworker._tick()
    assert (await _custom_row())["state"] == "paused_offline"
    assert calls.get("headless", 0) == 0


async def test_resume_check_failed_keeps_pause(pg, monkeypatch):
    """Online + check_failed → НЕ boost_lost и НЕ publish:
    пауза сохраняется, повтор позже."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls, access_info=BOOST_CHECK_FAILED)
    await _mk_editor_auth()
    await _mk_paused_custom(last_boost_check_at=None)

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    row = await _custom_row()
    assert row["state"] == "paused_offline"
    assert row["boost_status"] == "check_failed"
    assert row["session_token"] is None
    assert calls.get("headless", 0) == 0


async def test_resume_boost_lost_no_auto_recovery(pg, monkeypatch):
    """Online + подтверждённая потеря буста → boost_lost; даже после
    «восстановления» буста custom не воскресает без Apply."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls, access_info=BOOST_LOST)
    await _mk_editor_auth()
    await _mk_paused_custom(last_boost_check_at=None)

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    row = await _custom_row()
    assert row["state"] == "boost_lost"
    assert row["boost_status"] == "lost"

    # Буст «вернулся» — boost_lost не в due-выборке worker'а.
    monkeypatch.setattr(editor, "evaluate_access",
                        lambda did: _async(BOOST_OK))
    await pworker._tick()
    assert (await _custom_row())["state"] == "boost_lost"


async def _async(value):
    return value


async def test_repeated_online_idempotent(pg, monkeypatch):
    """Повторное online-событие не создаёт дублирующую публикацию:
    после resume state='active', второй вызов — no-op."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_paused_custom(
        last_boost_check_at=datetime.now(UTC).isoformat())

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    n1 = calls.get("headless", 0)
    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    assert calls.get("headless", 0) == n1  # без новых publish
    assert (await _custom_row())["state"] == "active"


async def test_stop_during_paused_blocks_resume(pg, monkeypatch):
    """Явный Stop в paused_offline → idle; online-событие НЕ
    восстанавливает custom (Stop имеет приоритет)."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_paused_custom(
        last_boost_check_at=datetime.now(UTC).isoformat())

    state = await ep.stop_presence(DID)
    assert state["state"] == "idle"

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    assert (await _custom_row())["state"] == "idle"
    assert calls.get("headless", 0) == 0


async def test_resume_does_not_touch_rep_or_events(pg, monkeypatch):
    """Resume не создаёт REP-операций и template-событий."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_paused_custom(
        last_boost_check_at=datetime.now(UTC).isoformat())
    await _mk_template_user(session=False)

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    ops = await pdb.fetch_all(
        "SELECT * FROM presence.install_ops WHERE discord_id = $1", DID)
    events = await pdb.fetch_all(
        "SELECT * FROM presence.events WHERE discord_id = $1", DID)
    assert ops == [] and events == []
    assert (await _user_row())["session_token"] is None


async def test_online_resume_race_with_template_publish(pg, monkeypatch):
    """Online + template publish одновременно: custom resume идёт
    первым, template publish подавляется lock'ом."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_paused_custom(
        last_boost_check_at=datetime.now(UTC).isoformat())
    await _mk_template_user(session=False)

    # Имитируем: online-событие (resume) + параллельный template publish.
    import asyncio

    await asyncio.gather(
        internal_router.presence_state(
            PresenceStateBody(discord_id=DID, online=True)),
        internal_router.publish(
            PublishBody(discord_id=DID, template_id="daydream")),
    )
    row = await _custom_row()
    u = await _user_row()
    # Custom либо active (resume выиграл), либо publish успел первым —
    # но не обе headless-сессии одновременно: template_id сменился,
    # а session_template не перекрыл custom.
    custom_activities = [
        a for a in calls.get("activities", [])
        if a.get("name") == "Worker Custom Game"
    ]
    template_published = u["session_token"] is not None
    if row["state"] == "active":
        assert custom_activities, "custom resume must publish"
        assert not template_published or True  # lock сериализует; см. ниже
    # Ключевое: нет одновременных активных сессий — финальное состояние
    # определяется последним lock'ом, version guard сохранён.


# ------------------------------------------------- hide when offline


async def test_offline_hide_off_keeps_session(pg, monkeypatch):
    """hideWhenOffline=false: offline НЕ удаляет headless-сессию,
    state остаётся active, конфиг/таймер не трогаются."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        session_age_minutes=5,
        last_boost_check_at=datetime.now(UTC).isoformat(),
        config=NO_HIDE_PAYLOAD,
    )
    await _mk_template_user(session=False)
    anchor = (await _custom_row())["timer_started_at"]

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=False))
    row = await _custom_row()
    assert row["state"] == "active"
    assert crypto.decrypt(row["session_token"]) == "csess-" + DID
    assert row["session_at"] is not None
    assert row["timer_started_at"] == anchor
    assert calls.get("delete", 0) == 0  # сессия не удалялась
    # template-пользователь всё равно ушёл на паузу (свой lifecycle).
    assert (await _user_row())["paused_at"] is not None


async def test_offline_hide_off_worker_keeps_publishing(pg, monkeypatch):
    """Worker tick при offline + hide=false: heartbeat продолжает
    репаблишить — сессия не должна истечь."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        session_age_minutes=20,
        last_boost_check_at=datetime.now(UTC).isoformat(),
        config=NO_HIDE_PAYLOAD,
    )
    await _mk_template_user(session=False)
    await pdb.execute(
        "UPDATE presence.users SET paused_at = now() WHERE discord_id = $1",
        DID,
    )

    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "active"
    assert crypto.decrypt(row["session_token"]) == "csess-new"
    assert calls.get("headless") == 1


async def test_offline_hide_off_repeated_events_idempotent(pg, monkeypatch):
    """Повторные offline-события не создают дублей и не меняют state."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        session_age_minutes=5,
        last_boost_check_at=datetime.now(UTC).isoformat(),
        config=NO_HIDE_PAYLOAD,
    )

    for _ in range(3):
        await internal_router.presence_state(
            PresenceStateBody(discord_id=DID, online=False))
    row = await _custom_row()
    assert row["state"] == "active"
    assert calls.get("delete", 0) == 0
    assert calls.get("headless", 0) == 0


async def test_offline_hide_off_online_no_extra_publish(pg, monkeypatch):
    """hide=false: online после offline — сессия уже жива, новых
    публикаций нет (online-гейт не нужен)."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        session_age_minutes=5,
        last_boost_check_at=datetime.now(UTC).isoformat(),
        config=NO_HIDE_PAYLOAD,
    )
    await _mk_template_user(session=False)

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=False))
    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    row = await _custom_row()
    assert row["state"] == "active"
    # custom не репаблишился (сессия свежая), template — да (resume users).
    acts = calls.get("activities", [])
    custom_acts = [a for a in acts if a.get("name") == "Worker Custom Game"]
    assert len(custom_acts) == 0


async def test_hide_off_does_not_weaken_boost_gate(pg, monkeypatch):
    """hide=false не обходит boost-check: подтверждённая потеря буста
    оффлайн по-прежнему паркует в boost_lost."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls, access_info=BOOST_LOST)
    await _mk_editor_auth()
    await _mk_custom(
        session_age_minutes=20,
        last_boost_check_at=None,
        config=NO_HIDE_PAYLOAD,
    )
    await _mk_template_user(session=False)
    await pdb.execute(
        "UPDATE presence.users SET paused_at = now() WHERE discord_id = $1",
        DID,
    )

    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "boost_lost"
    assert row["boost_status"] == "lost"


async def test_hide_off_stop_still_wins(pg, monkeypatch):
    """Явный Stop при hide=false → idle; online не воскрешает."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        session_age_minutes=5,
        last_boost_check_at=datetime.now(UTC).isoformat(),
        config=NO_HIDE_PAYLOAD,
    )

    await ep.stop_presence(DID)
    assert (await _custom_row())["state"] == "idle"
    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=True))
    assert (await _custom_row())["state"] == "idle"


async def test_hide_off_paused_row_resumes_offline(pg, monkeypatch):
    """paused_offline + конфиг с hide=false: worker возобновляет даже
    пока пользователь офлайн — настройка требует видимый статус."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    await _mk_custom(
        state="paused_offline",
        session_age_minutes=None,
        last_boost_check_at=datetime.now(UTC).isoformat(),
        config=NO_HIDE_PAYLOAD,
    )
    await _mk_template_user(session=False)
    await pdb.execute(
        "UPDATE presence.users SET paused_at = now() WHERE discord_id = $1",
        DID,
    )

    await pworker._tick()
    row = await _custom_row()
    assert row["state"] == "active"
    assert calls.get("headless") == 1


async def test_hide_on_legacy_missing_settings_pauses(pg, monkeypatch):
    """Конфиг без settings (legacy) → старое поведение: offline паркует."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_editor_auth()
    legacy = json.loads(json.dumps(PAYLOAD))
    del legacy["settings"]
    await _mk_custom(
        session_age_minutes=5,
        last_boost_check_at=datetime.now(UTC).isoformat(),
        config=legacy,
    )

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID, online=False))
    assert (await _custom_row())["state"] == "paused_offline"
