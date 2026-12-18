"""Real-PostgreSQL regression tests: Enhanced Presence timer + online state.

Покрывает стабильный elapsed-таймер (timer_started_at), паузу
офлайн/возобновление (paused_seconds/paused_at), drop_session,
эндпоинты /presence-state и /presence-state/bulk — на настоящем
PostgreSQL через pgserver. Discord API замокан.
"""

from __future__ import annotations

import os
import time

import pytest
import pytest_asyncio

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("PRESENCE_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("PRESENCE_PUBLIC_URL", "http://test.local/status")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

from presence.app import db as pdb  # noqa: E402
from presence.app import crypto, discord_api  # noqa: E402
from presence.app import presence as pmod  # noqa: E402
from presence.app import worker as pworker  # noqa: E402
from presence.app.config import SETTINGS as CFG  # noqa: E402
import presence.app.config as pconfig  # noqa: E402
from presence.app.routers import internal as internal_router  # noqa: E402
from presence.app.routers.internal import (  # noqa: E402
    PresenceStateBody,
    PresenceStateBulkBody,
)

pytestmark = pytest.mark.asyncio

DID_A = "333333333333333333"
DID_B = "444444444444444444"


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_presence_state")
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
    )
    mp.setattr(pdb, "SETTINGS", new)
    mp.setattr(pconfig, "SETTINGS", new)
    mp.setattr(discord_api, "SETTINGS", new)
    mp.setattr(crypto, "SETTINGS", new)
    mp.setattr(internal_router, "SETTINGS", new)
    mp.setattr(pworker, "SETTINGS", new)
    yield new
    mp.undo()


@pytest_asyncio.fixture()
async def pg(patched_settings):
    await pdb.init()
    yield pdb
    await pdb.close()


@pytest_asyncio.fixture(autouse=True)
async def clean(pg):
    for t in ("users", "link_sessions", "events", "kv", "oauth_states"):
        await pdb.execute(f"DELETE FROM presence.{t}")
    yield


# ---------------------------------------------------------------- helpers


async def _mk_user(
    discord_id: str = DID_A,
    template_id: str = "only_you",
    *,
    session: bool = True,
    gateway_online: bool | None = None,
) -> None:
    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, refresh_token,
              token_expires_at, scope, template_id, enabled, status,
              session_token, session_at, last_installed_template_id,
              gateway_online)
           VALUES ($1, 'u', $2, $3, now() + interval '1 day', 'scope',
                   $4, true, 'active', $5,
                   CASE WHEN $5::text IS NULL THEN NULL
                        ELSE now() - interval '20 minutes' END,
                   $4, $6)""",
        discord_id,
        crypto.encrypt("at-" + discord_id),
        crypto.encrypt("rt-" + discord_id),
        template_id,
        crypto.encrypt("sess-" + discord_id) if session else None,
        gateway_online,
    )


def _mock_discord(monkeypatch, calls: dict | None = None):
    async def fake_headless(access, activity, session_token):
        if calls is not None:
            calls["headless"] = calls.get("headless", 0) + 1
            calls.setdefault("activities", []).append(activity)
        return discord_api.HeadlessResult(
            ok=True, session_token="sess-new", status=200)

    async def fake_delete(access, session_token):
        if calls is not None:
            calls["delete"] = calls.get("delete", 0) + 1
        return True

    async def fake_vanity(guild_id):
        return None

    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(discord_api, "guild_vanity", fake_vanity)


async def _fake_vanity(guild_id):
    return None

async def _row(discord_id: str = DID_A):
    return dict(await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id))


# ---------------------------------------------------------------- tests


async def test_build_activity_uses_start_ts(pg):
    """build_activity(start_ts=...) — стабильный start для elapsed-таймера."""
    user = {"template_id": "only_you"}
    ts = 1_700_000_000.5
    act = pmod.build_activity(user, "http://test.local", None, start_ts=ts)
    assert act["timestamps"]["start"] == str(int(ts * 1000))
    # Без start_ts — текущее время (heartbeat не должен так вызываться)
    act2 = pmod.build_activity(user, "http://test.local", None)
    assert abs(int(act2["timestamps"]["start"]) / 1000 - time.time()) < 60


async def test_publish_keeps_timer_started_at(pg, monkeypatch):
    """Heartbeat не сбрасывает timer_started_at: два publish подряд
    оставляют одно и то же базовое время и один start в activity."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_user()

    r1 = await pmod.publish_user(await _row(), "http://test.local")
    assert r1["ok"] is True
    row1 = await _row()
    assert row1["timer_started_at"] is not None

    await asyncio_sleep(1.2)
    r2 = await pmod.publish_user(await _row(), "http://test.local")
    assert r2["ok"] is True
    row2 = await _row()
    assert row2["timer_started_at"] == row1["timer_started_at"]

    starts = {a["timestamps"]["start"] for a in calls["activities"]}
    assert len(starts) == 1  # Discord видит один и тот же start


async def test_template_switch_resets_pause(pg, monkeypatch):
    """Смена шаблона обнуляет накопленные паузы (by design)."""
    _mock_discord(monkeypatch)
    await _mk_user()
    await pdb.execute(
        "UPDATE presence.users SET paused_seconds = 500, paused_at = NULL "
        "WHERE discord_id = $1", DID_A)
    row = await _row()
    row["template_id"] = "daydream"
    await pmod.publish_user(row, "http://test.local")
    new = await _row()
    assert new["paused_seconds"] == 0
    assert new["paused_at"] is None


async def test_presence_state_offline_full_reset(pg, monkeypatch):
    """Offline: ПОЛНЫЙ сброс — headless-сессия удаляется, таймер
    обнуляется (timer_started_at/paused_*), gateway_online=false.
    OAuth-токены, шаблон и настройки сохраняются."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_user(gateway_online=True)
    await pdb.execute(
        """UPDATE presence.users
           SET timer_started_at = now() - interval '1 hour',
               paused_seconds = 100, paused_at = now(),
               status_text = 'мой статус'
           WHERE discord_id = $1""", DID_A)

    resp = await internal_router.presence_state(
        PresenceStateBody(discord_id=DID_A, online=False))
    assert resp["ok"] is True

    row = await _row()
    assert row["gateway_online"] is False
    assert row["timer_started_at"] is None
    assert row["paused_seconds"] == 0
    assert row["paused_at"] is None
    assert row["session_token"] is None
    assert row["session_at"] is None
    assert calls.get("delete") == 1
    # OAuth/шаблон/настройки не тронуты
    assert row["access_token"]
    assert row["refresh_token"]
    assert row["enabled"] is True
    assert row["template_id"] == "only_you"
    assert row["status_text"] == "мой статус"


async def test_offline_then_online_new_timer(pg, monkeypatch):
    """Offline → Online: создаётся новая активность, таймер
    начинается с нуля (timer_started_at ≈ сейчас)."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_user(gateway_online=True)
    await pdb.execute(
        "UPDATE presence.users SET timer_started_at = now() - interval '2 hours' "
        "WHERE discord_id = $1", DID_A)

    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID_A, online=False))
    row = await _row()
    assert row["timer_started_at"] is None

    before = time.time()
    resp = await internal_router.presence_state(
        PresenceStateBody(discord_id=DID_A, online=True))
    assert resp["ok"] is True
    after = time.time()

    row = await _row()
    assert row["gateway_online"] is True
    assert row["session_token"] is not None
    base_ts = row["timer_started_at"].timestamp()
    assert before - 2 <= base_ts <= after + 2
    # start в activity ≈ сейчас, а не 2 часа назад
    start_s = int(calls["activities"][-1]["timestamps"]["start"]) / 1000
    assert before - 2 <= start_s <= after + 2


async def test_repeat_offline_idempotent(pg, monkeypatch):
    """Повторный Offline не вызывает повторного сброса и лишних
    API-запросов (сессии уже нет — delete не вызывается)."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_user(gateway_online=True)

    for _ in range(2):
        await internal_router.presence_state(
            PresenceStateBody(discord_id=DID_A, online=False))
    assert calls.get("delete") == 1  # только первый раз
    row = await _row()
    assert row["timer_started_at"] is None
    assert row["gateway_online"] is False


async def test_repeat_online_no_duplicate_session(pg, monkeypatch):
    """Повторный Online не создаёт дублирующую сессию: publish идёт
    с существующим session_token (update), delete не вызывается."""
    calls: dict = {"tokens": []}

    async def fake_headless(access, activity, session_token):
        calls["tokens"].append(session_token)
        return discord_api.HeadlessResult(
            ok=True, session_token=session_token or "sess-1", status=200)

    async def fake_delete(access, session_token):
        calls["delete"] = calls.get("delete", 0) + 1
        return True

    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(discord_api, "guild_vanity", _fake_vanity)

    await _mk_user(session=False, gateway_online=False)
    # Первый online → publish создаёт сессию
    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID_A, online=True))
    row1 = await _row()
    assert row1["session_token"] is not None
    # Второй online (дубль события) → republish обновляет ту же сессию
    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID_A, online=True))
    row2 = await _row()
    # session_token хранится зашифрованным (Fernet IV) — сравниваем
    # расшифрованное значение.
    assert crypto.decrypt(row2["session_token"]) == crypto.decrypt(
        row1["session_token"])
    assert calls.get("delete", 0) == 0
    # Оба publish шли с одним session_token (update, не create-дубль)
    assert len(calls["tokens"]) == 2


async def test_offline_delete_failure_preserves_session(pg, monkeypatch):
    """Ошибка Discord API при удалении: session_token НЕ теряется
    до подтверждения удаления; следующий offline-репорт повторяет."""
    calls = {"delete": 0, "fail": True}

    async def fake_headless(access, activity, session_token):
        return discord_api.HeadlessResult(ok=True, session_token="s", status=200)

    async def fake_delete(access, session_token):
        calls["delete"] += 1
        return not calls["fail"]

    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(discord_api, "guild_vanity", _fake_vanity)

    await _mk_user(gateway_online=True)
    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID_A, online=False))
    row = await _row()
    # Сессия не подтверждённо удалена → токен сохранён для retry
    assert row["session_token"] is not None
    assert row["last_error"] == "session_delete_failed"
    # Таймер при этом всё равно обнулён — offline-семантика не зависит
    # от успешности delete.
    assert row["timer_started_at"] is None
    assert row["gateway_online"] is False

    # API «починился» → повторный offline-репорт дочищает сессию
    calls["fail"] = False
    await internal_router.presence_state(
        PresenceStateBody(discord_id=DID_A, online=False))
    assert calls["delete"] == 2
    row = await _row()
    assert row["session_token"] is None


async def test_publish_blocked_for_offline_user(pg, monkeypatch):
    """Гонка: publish для пользователя, уже offline — сессия не
    сохраняется, созданная на Discord сессия удаляется (cleanup)."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_user(session=False, gateway_online=False)

    r = await pmod.publish_user(await _row(), "http://test.local")
    assert r["ok"] is False
    assert r["error"] == "user_offline"
    row = await _row()
    assert row["session_token"] is None
    # headless_session был вызван, но cleanup delete тоже
    assert calls.get("headless", 0) == 1
    assert calls.get("delete", 0) >= 1


async def test_worker_skips_offline_user(pg, monkeypatch):
    """Worker не публикует пользователя с gateway_online=false
    (offline/invisible), даже если сессия «протухла»."""
    published: list[str] = []

    async def fake_publish(user, public_url, record=True, invite_url=None):
        published.append(user["discord_id"])
        return {"ok": True}

    monkeypatch.setattr(pmod, "publish_user", fake_publish)
    await _mk_user(DID_A, gateway_online=False)
    await _mk_user(DID_B, gateway_online=True)

    await pworker._tick()
    assert published == [DID_B]


async def test_member_online_mapping():
    """Online/Idle/DND = активны; Offline/Invisible = неактивны."""
    import discord as dpy
    from types import SimpleNamespace
    from cogs.presence import PresenceCog

    f = PresenceCog._member_online
    for st in (dpy.Status.online, dpy.Status.idle, dpy.Status.dnd):
        assert f(SimpleNamespace(status=st, bot=False)) is True
    for st in (dpy.Status.offline, dpy.Status.invisible):
        assert f(SimpleNamespace(status=st, bot=False)) is False


async def test_presence_state_ignores_unknown_user(pg):
    resp = await internal_router.presence_state(
        PresenceStateBody(discord_id="999999999999999999", online=False))
    assert resp["ok"] is True  # молча пропускаем несуществующих


async def test_presence_state_bulk(pg, monkeypatch):
    """Bulk-ресинк: offline для A, online для B без репаблиша."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_user(DID_A)
    await _mk_user(DID_B)

    resp = await internal_router.presence_state_bulk(
        PresenceStateBulkBody(states={DID_A: False, DID_B: True}))
    assert resp["ok"] is True
    assert resp["count"] == 2

    row_a = await _row(DID_A)
    assert row_a["gateway_online"] is False
    assert row_a["session_token"] is None
    assert row_a["timer_started_at"] is None
    row_b = await _row(DID_B)
    assert row_b["gateway_online"] is True
    assert row_b["session_token"] is not None  # не репаблишился — сессия жива


async def test_worker_skips_paused_user(pg, monkeypatch):
    """Worker не публикует пользователя на паузе."""
    published: list[str] = []

    async def fake_publish(user, public_url, record=True, invite_url=None):
        published.append(user["discord_id"])
        return {"ok": True}

    monkeypatch.setattr(pmod, "publish_user", fake_publish)
    await _mk_user(DID_A)
    await _mk_user(DID_B)
    await pdb.execute(
        "UPDATE presence.users SET paused_at = now() WHERE discord_id = $1",
        DID_A)

    await pworker._tick()
    assert published == [DID_B]


async def test_disable_user_resets_timer(pg):
    """disable_user обнуляет timer/паузы — как в Enhanced."""
    await _mk_user()
    await pdb.execute(
        "UPDATE presence.users SET timer_started_at = now(), "
        "paused_seconds = 100, paused_at = now() WHERE discord_id = $1",
        DID_A)
    await pmod.disable_user(DID_A)
    row = await _row()
    assert row["enabled"] is False
    assert row["timer_started_at"] is None
    assert row["paused_seconds"] == 0
    assert row["paused_at"] is None


async def test_template_switch_after_pauses_resets_timer(pg, monkeypatch):
    """Смена шаблона после накопленных оффлайн-пауз: новый elapsed-
    таймер начинается с текущего времени, старые paused_seconds/
    paused_at не влияют на новый отсчёт."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_user(template_id="only_you")
    # Имитация: старый шаблон проработал сутки, накоплено 500с пауз
    # и текущая пауза 60с.
    await pdb.execute(
        """UPDATE presence.users
           SET timer_started_at = now() - interval '1 day',
               paused_seconds = 500,
               paused_at = now() - interval '60 seconds'
           WHERE discord_id = $1""",
        DID_A)
    # Пользователь переключился на другой шаблон.
    await pdb.execute(
        "UPDATE presence.users SET template_id = 'daydream' "
        "WHERE discord_id = $1", DID_A)

    before = time.time()
    r = await pmod.publish_user(await _row(), "http://test.local")
    assert r["ok"] is True
    after = time.time()

    row = await _row()
    # Базовое время — «сейчас», а не сутки назад.
    base_ts = row["timer_started_at"].timestamp()
    assert before - 2 <= base_ts <= after + 2
    # Старые паузы обнулены.
    assert row["paused_seconds"] == 0
    assert row["paused_at"] is None
    # Discord start ≈ сейчас — без сдвига на старые паузы.
    start_ms = int(calls["activities"][-1]["timestamps"]["start"])
    assert before - 2 <= start_ms / 1000 <= after + 2


async def test_same_template_keeps_pause_compensation(pg, monkeypatch):
    """Тот же шаблон: таймер стабилен, оффлайн-пауза компенсируется —
    Discord start = timer_started_at + paused_seconds + текущая пауза."""
    calls: dict = {}
    _mock_discord(monkeypatch, calls)
    await _mk_user(template_id="only_you")
    await pdb.execute(
        """UPDATE presence.users
           SET timer_started_at = now() - interval '1 hour',
               paused_seconds = 100,
               paused_at = now() - interval '50 seconds'
           WHERE discord_id = $1""",
        DID_A)

    r = await pmod.publish_user(await _row(), "http://test.local")
    assert r["ok"] is True

    row = await _row()
    base_ts = row["timer_started_at"].timestamp()
    # timer_started_at не изменился (стабильный heartbeat).
    assert abs(base_ts - (time.time() - 3600)) < 10
    # start = base + 100 (накоплено) + ~50 (текущая пауза).
    start_s = int(calls["activities"][-1]["timestamps"]["start"]) / 1000
    expected = base_ts + 150
    assert abs(start_s - expected) < 10


async def asyncio_sleep(seconds: float) -> None:
    import asyncio
    await asyncio.sleep(seconds)
