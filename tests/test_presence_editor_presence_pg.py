"""editor_presence на настоящем PostgreSQL (pgserver).

Покрывает: схему и CHECK-констрейнт state, FK-каскад от editor_auth,
apply_presence end-to-end с мокнутым Discord (headless_session),
идемпотентность по config_hash, version guard, stop_presence.
"""

from __future__ import annotations

import asyncio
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
os.environ.setdefault("DISCORD_CLIENT_ID", "999999999999999999")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from presence.app import crypto, db as pdb  # noqa: E402
from presence.app import discord_api, editor_publisher as ep  # noqa: E402
from presence.app.config import SETTINGS as CFG  # noqa: E402
import presence.app.config as pconfig  # noqa: E402

pytestmark = pytest.mark.asyncio

DID = "777777777777777777"
SCOPE_FULL = "identify guilds sdk.social_layer_presence"
SCOPE_OLD = "identify guilds"

PAYLOAD = {
    "config": {
        "activityType": "playing",
        "platform": "desktop",
        "timer": {"mode": "off", "elapsedSeconds": 0, "durationSeconds": 0, "endAt": ""},
        "name": "PG Game",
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
    "settings": {"hideWhenOffline": False},
}


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_editor_presence")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture(scope="module")
def patched_settings(pg_uri):
    import dataclasses

    mp = pytest.MonkeyPatch()
    new = dataclasses.replace(CFG, database_url=pg_uri)
    mp.setattr(pdb, "SETTINGS", new)
    mp.setattr(pconfig, "SETTINGS", new)
    yield new
    mp.undo()


@pytest_asyncio.fixture()
async def pg(patched_settings):
    await pdb.init()
    await pdb.execute("DELETE FROM presence.editor_presence")
    await pdb.execute("DELETE FROM presence.editor_auth")
    yield
    await pdb.close()


async def _seed_auth(scope: str = SCOPE_FULL, did: str = DID) -> None:
    await pdb.execute(
        """INSERT INTO presence.editor_auth
             (discord_id, username, access_token, refresh_token,
              token_expires_at, scope)
           VALUES ($1, $2, $3, $4, to_timestamp($5), $6)""",
        did,
        "pguser",
        crypto.encrypt("access-token"),
        crypto.encrypt("refresh-token"),
        time.time() + 3600,
        scope,
    )


def _patch_discord(monkeypatch, calls):
    async def fake_headless(access, activity, session_token):
        calls.append({"activity": activity, "session": session_token})
        return discord_api.HeadlessResult(ok=True, session_token="sess-1", status=200)

    async def fake_delete(access, session_token):
        calls.append({"delete": session_token})
        return True

    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    # Токен свежий — refresh не нужен.
    monkeypatch.setattr(ep, "ensure_editor_token", _fresh_token)


async def _fresh_token(auth):
    return "access-token"


async def _row(did: str = DID):
    return await pdb.fetch_one(
        "SELECT * FROM presence.editor_presence WHERE discord_id = $1", did
    )


# ------------------------------------------------------------------ schema


async def test_schema_and_state_check(pg):
    await _seed_auth()
    row = await _row()
    assert row is None
    # Недопустимый state отклоняется CHECK-констрейнтом.
    with pytest.raises(Exception):
        await pdb.execute(
            """INSERT INTO presence.editor_presence (discord_id, config, state)
               VALUES ($1, '{}'::jsonb, 'bogus')""",
            DID,
        )


async def test_cascade_delete(pg):
    await _seed_auth()
    await pdb.execute(
        """INSERT INTO presence.editor_presence (discord_id, config, state)
           VALUES ($1, '{}'::jsonb, 'idle')""",
        DID,
    )
    await pdb.execute("DELETE FROM presence.editor_auth WHERE discord_id = $1", DID)
    assert await _row() is None


# --------------------------------------------------------------- apply


async def test_apply_success(pg, monkeypatch):
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)

    state = await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    assert state["state"] == "active"
    assert state["version"] == 1
    assert state["published_version"] == 1
    assert state["session_at"] is not None
    assert len(calls) == 1

    row = await _row()
    assert row["state"] == "active"
    assert row["version"] == 1
    # session_token зашифрован — plaintext в БД нет.
    assert "sess-1" not in (row["session_token"] or "")
    assert crypto.decrypt(row["session_token"]) == "sess-1"
    # activity — resolved payload.
    activity = row["activity"]
    if isinstance(activity, str):
        import json

        activity = json.loads(activity)
    assert activity["name"] == "PG Game"
    assert activity["application_id"] == ep.SETTINGS.discord_client_id
    assert activity["buttons"] == [{"label": "Play", "url": "https://discord.gg/riz3"}]


async def test_apply_idempotent_same_config(pg, monkeypatch):
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)

    first = await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    second = await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    assert first["state"] == second["state"] == "active"
    assert second["version"] == first["version"]
    # Вторая идентичная публикация не создаёт новую сессию.
    assert len(calls) == 1


async def test_apply_changed_config_bumps_version(pg, monkeypatch):
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)

    await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    changed = {
        **PAYLOAD,
        "config": {**PAYLOAD["config"], "name": "PG Game 2"},
    }
    state = await ep.apply_presence(DID, changed, "https://discord.gg/riz3")
    assert state["version"] == 2
    assert state["published_version"] == 2
    assert len(calls) == 2
    # Старая session переиспользуется (token передан в payload).
    assert calls[1]["session"] == "sess-1"


async def test_apply_reuses_timer_anchor(pg, monkeypatch):
    """Повторная публикация того же config после stop сохраняет
    timer_started_at — отсчёт не сбрасывается."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    timer_payload = {
        **PAYLOAD,
        "config": {
            **PAYLOAD["config"],
            "timer": {"mode": "count_up", "elapsedSeconds": 0, "durationSeconds": 0, "endAt": ""},
        },
    }
    await ep.apply_presence(DID, timer_payload, "https://discord.gg/riz3")
    first_anchor = (await _row())["timer_started_at"]
    assert first_anchor is not None

    await ep.stop_presence(DID)
    await asyncio.sleep(0.05)
    await ep.apply_presence(DID, timer_payload, "https://discord.gg/riz3")
    second_anchor = (await _row())["timer_started_at"]
    assert second_anchor == first_anchor


async def test_apply_looping_timer_sets_cycle_retry(pg, monkeypatch):
    """countdown/progress_bar зациклены: activity получает окно
    текущего круга, а next_retry_at — на его конец, чтобы worker
    репаблишил ровно на границе цикла."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    loop_payload = {
        **PAYLOAD,
        "config": {
            **PAYLOAD["config"],
            "activityType": "listening",
            "timer": {"mode": "progress_bar", "elapsedSeconds": 0,
                      "durationSeconds": 210, "endAt": ""},
        },
    }
    state = await ep.apply_presence(DID, loop_payload, "https://discord.gg/riz3")
    assert state["state"] == "active"
    row = await _row()
    activity = json.loads(row["activity"])
    ts = activity["timestamps"]
    assert int(ts["end"]) - int(ts["start"]) == 210_000
    # next_retry_at — в пределах одного цикла от сейчас.
    retry_in = (row["next_retry_at"] - datetime.now(UTC)).total_seconds()
    assert 0 < retry_in <= 210


async def test_apply_old_scope_rejected(pg):
    await _seed_auth(scope=SCOPE_OLD)
    with pytest.raises(ep.PublishError) as exc:
        await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    assert exc.value.status_code == 403
    assert exc.value.detail == "reauthorization_required"
    # Никаких записей в editor_presence.
    assert await _row() is None


async def test_apply_no_auth_row(pg):
    with pytest.raises(ep.PublishError) as exc:
        await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    assert exc.value.status_code == 401


async def test_apply_discord_failure_marks_failed(pg, monkeypatch):
    await _seed_auth()

    async def fake_headless(access, activity, session_token):
        return discord_api.HeadlessResult(
            ok=False, status=500, error="http_500", retry_after=0
        )

    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(ep, "ensure_editor_token", _fresh_token)

    state = await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    assert state["state"] == "failed"
    assert state["last_error"]
    row = await _row()
    assert row["config"] is not None  # конфиг сохранён


# ------------------------------------------- invalid config → failed (5.8.1)


def _payload_with_name(name):
    cfg = dict(PAYLOAD["config"])
    if name is None:
        cfg.pop("name", None)
    else:
        cfg["name"] = name
    return {**PAYLOAD, "config": cfg}


async def test_apply_blank_name_parks_failed(pg, monkeypatch):
    """Пустое config.name: 'failed' (не вечный 'publishing'), Discord
    не вызывается, template не подавляется."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)

    state = await ep.apply_presence(
        DID, _payload_with_name("   "), "https://discord.gg/riz3"
    )
    assert state["state"] == "failed"
    assert state["last_error"] == "empty_name"
    assert calls == []
    row = await _row()
    assert row["state"] == "failed"
    assert row["next_retry_at"] is not None
    assert await ep.custom_presence_suppresses(DID) is False


async def test_apply_missing_name_parks_failed(pg, monkeypatch):
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)

    state = await ep.apply_presence(
        DID, _payload_with_name(None), "https://discord.gg/riz3"
    )
    assert state["state"] == "failed"
    assert state["last_error"] == "empty_name"
    assert calls == []


async def test_apply_recovers_after_fixing_name(pg, monkeypatch):
    """После исправления конфига повторный Apply публикует успешно."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)

    bad = await ep.apply_presence(
        DID, _payload_with_name(""), "https://discord.gg/riz3"
    )
    assert bad["state"] == "failed"

    good = await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    assert good["state"] == "active"
    assert good["version"] == 2
    assert len(calls) == 1


async def test_stale_publishing_invalid_config_parks_failed(pg, monkeypatch):
    """Строка, застрявшая в 'publishing' с невалидным конфигом
    (крэш/legacy до фикса): heartbeat → 'failed', а не зацикленный
    stale-recovery; Discord не вызывается."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    bad = _payload_with_name("")
    await pdb.execute(
        """INSERT INTO presence.editor_presence
             (discord_id, config, state, version, config_hash,
              timer_started_at, last_boost_check_at, boost_status, updated_at)
           VALUES ($1, $2::jsonb, 'publishing', 1, 'stale-hash',
                   now() - interval '1 hour', now(), 'active',
                   now() - interval '11 minutes')""",
        DID,
        json.dumps(bad, ensure_ascii=False),
    )

    state = await ep.heartbeat_presence(DID, "https://discord.gg/riz3")
    assert state["state"] == "failed"
    assert state["last_error"] == "empty_name"
    assert calls == []
    row = await _row()
    assert row["state"] == "failed"
    # Парковка: повторный heartbeat не_due (next_retry ~сутки).
    again = await ep.heartbeat_presence(DID, "https://discord.gg/riz3")
    assert again["state"] == "failed"
    assert calls == []
    assert await ep.custom_presence_suppresses(DID) is False


async def test_heartbeat_invalid_config_stored_parks_failed(pg, monkeypatch):
    """Активная строка, чей сохранённый конфиг повреждён (пустое имя),
    на heartbeat → 'failed', template не блокируется."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    bad = _payload_with_name(None)
    await pdb.execute(
        """INSERT INTO presence.editor_presence
             (discord_id, config, state, version, config_hash,
              timer_started_at, last_boost_check_at, boost_status,
              session_at, next_retry_at, updated_at)
           VALUES ($1, $2::jsonb, 'active', 1, 'h',
                   now() - interval '1 hour', now(), 'active',
                   now() - interval '20 minutes', NULL, now())""",
        DID,
        json.dumps(bad, ensure_ascii=False),
    )
    state = await ep.heartbeat_presence(DID, "https://discord.gg/riz3")
    assert state["state"] == "failed"
    assert calls == []


# ------------------------------------------------------------------ stop


async def test_stop_idle_idempotent(pg, monkeypatch):
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    state = await ep.stop_presence(DID)
    assert state["state"] == "idle"
    assert calls == []


async def test_stop_active_drops_session(pg, monkeypatch):
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    calls.clear()

    state = await ep.stop_presence(DID)
    assert state["state"] == "idle"
    assert state["session_at"] is None
    # headless_delete вызван с расшифрованным session token.
    assert any(c.get("delete") == "sess-1" for c in calls)
    row = await _row()
    assert row["session_token"] is None
    # Конфиг сохранён.
    assert row["config"] is not None


async def test_two_users_isolated(pg, monkeypatch):
    did_b = "888888888888888888"
    await _seed_auth(did=DID)
    await _seed_auth(did=did_b)
    calls = []
    _patch_discord(monkeypatch, calls)

    await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    await ep.apply_presence(did_b, PAYLOAD, "https://discord.gg/riz3")
    assert len(calls) == 2
    s1 = await ep.get_state(DID)
    s2 = await ep.get_state(did_b)
    assert s1["state"] == s2["state"] == "active"
    assert s1["version"] == s2["version"] == 1


# ------------------------------------------------------- kill switch (5.8.2)


async def test_apply_blocked_by_kill_switch(pg, monkeypatch):
    """Ручной Apply при активном kill switch → 503, состояние не
    создаётся, Discord не вызывается."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    await pdb.kv_set("kill_switch", True)
    try:
        with pytest.raises(ep.PublishError) as exc:
            await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    finally:
        await pdb.kv_set("kill_switch", False)
    assert exc.value.status_code == 503
    assert exc.value.detail == "kill_switch"
    assert calls == []
    assert await _row() is None


async def test_apply_kill_switch_preserves_active_state(pg, monkeypatch):
    """Apply нового конфига при kill switch не меняет активную
    сессию и не публикует."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    changed = {**PAYLOAD, "config": {**PAYLOAD["config"], "name": "Other"}}
    await pdb.kv_set("kill_switch", True)
    try:
        with pytest.raises(ep.PublishError) as exc:
            await ep.apply_presence(DID, changed, "https://discord.gg/riz3")
    finally:
        await pdb.kv_set("kill_switch", False)
    assert exc.value.detail == "kill_switch"
    row = await _row()
    assert row["state"] == "active"
    assert row["version"] == 1
    assert len(calls) == 1


async def test_heartbeat_blocked_by_kill_switch(pg, monkeypatch):
    """Heartbeat/republish при kill switch не создаёт вызовов Discord,
    состояние не меняется."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    await pdb.execute(
        "UPDATE presence.editor_presence "
        "SET session_at = now() - interval '20 minutes' WHERE discord_id = $1",
        DID,
    )
    await pdb.kv_set("kill_switch", True)
    try:
        state = await ep.heartbeat_presence(DID, "https://discord.gg/riz3")
    finally:
        await pdb.kv_set("kill_switch", False)
    assert state["state"] == "active"
    assert len(calls) == 1  # только первичный apply


async def test_stale_publishing_blocked_by_kill_switch(pg, monkeypatch):
    """Stale recovery 'publishing' при kill switch не публикует."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    await pdb.execute(
        """INSERT INTO presence.editor_presence
             (discord_id, config, state, version, config_hash,
              timer_started_at, last_boost_check_at, boost_status, updated_at)
           VALUES ($1, $2::jsonb, 'publishing', 1, 'h',
                   now() - interval '1 hour', now(), 'active',
                   now() - interval '11 minutes')""",
        DID,
        json.dumps(PAYLOAD, ensure_ascii=False),
    )
    await pdb.kv_set("kill_switch", True)
    try:
        state = await ep.heartbeat_presence(DID, "https://discord.gg/riz3")
    finally:
        await pdb.kv_set("kill_switch", False)
    assert state["state"] == "publishing"
    assert calls == []


async def test_failed_retry_blocked_by_kill_switch(pg, monkeypatch):
    """Retry 'failed' при kill switch не публикует."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    await pdb.execute(
        """INSERT INTO presence.editor_presence
             (discord_id, config, state, version, config_hash,
              timer_started_at, last_boost_check_at, boost_status,
              next_retry_at, updated_at)
           VALUES ($1, $2::jsonb, 'failed', 1, 'h',
                   now(), now(), 'active',
                   now() - interval '1 minute', now())""",
        DID,
        json.dumps(PAYLOAD, ensure_ascii=False),
    )
    await pdb.kv_set("kill_switch", True)
    try:
        state = await ep.heartbeat_presence(DID, "https://discord.gg/riz3")
    finally:
        await pdb.kv_set("kill_switch", False)
    assert state["state"] == "failed"
    assert calls == []


async def test_kill_switch_off_allows_apply_again(pg, monkeypatch):
    """После выключения kill switch Apply работает; остановленные
    сессии сами не воскресают."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    await pdb.kv_set("kill_switch", True)
    try:
        with pytest.raises(ep.PublishError):
            await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    finally:
        await pdb.kv_set("kill_switch", False)
    state = await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    assert state["state"] == "active"
    assert len(calls) == 1


async def test_stop_works_during_kill_switch(pg, monkeypatch):
    """Stop — операция остановки, kill switch её не блокирует."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    await pdb.kv_set("kill_switch", True)
    try:
        state = await ep.stop_presence(DID)
    finally:
        await pdb.kv_set("kill_switch", False)
    assert state["state"] == "idle"
    assert any(c.get("delete") == "sess-1" for c in calls)


async def test_parallel_applies_blocked_by_kill_switch(pg, monkeypatch):
    """Два одновременных Apply при kill switch — оба отклонены,
    состояние не создано, Discord не вызывался."""
    await _seed_auth()
    calls = []
    _patch_discord(monkeypatch, calls)
    await pdb.kv_set("kill_switch", True)
    try:
        results = await asyncio.gather(
            ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3"),
            ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3"),
            return_exceptions=True,
        )
    finally:
        await pdb.kv_set("kill_switch", False)
    assert all(isinstance(r, ep.PublishError) for r in results)
    assert all(r.detail == "kill_switch" for r in results)
    assert calls == []
    assert await _row() is None


async def test_apply_stale_session_token_recreates(pg, monkeypatch):
    """50014 на headless-session может быть протухшим session token:
    после forced refresh access token сессия пересоздаётся
    (token=None в payload), publish завершается active."""
    await _seed_auth()
    calls = []
    n = {"i": 0}

    async def fake_headless(access, activity, session_token):
        calls.append(session_token)
        n["i"] += 1
        if n["i"] == 1:
            return discord_api.HeadlessResult(
                ok=True, session_token="sess-1", status=200
            )
        if n["i"] == 2:
            return discord_api.HeadlessResult(
                ok=False, status=400,
                error="http_400: code=50014; message=invalid",
                unauthorized=True,
            )
        return discord_api.HeadlessResult(
            ok=True, session_token="sess-2", status=200
        )

    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(ep, "ensure_editor_token", _fresh_token)

    await ep.apply_presence(DID, PAYLOAD, "https://discord.gg/riz3")
    changed = {
        **PAYLOAD,
        "config": {**PAYLOAD["config"], "name": "Игра 2"},
    }
    state = await ep.apply_presence(DID, changed, "https://discord.gg/riz3")
    assert state["state"] == "active"
    # Серия 2: сначала sess-1 → 50014, затем повтор БЕЗ session token.
    assert calls[1] == "sess-1"
    assert calls[2] is None
    row = await _row()
    assert row["state"] == "active"
