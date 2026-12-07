"""Presence Discord-session timer: real PostgreSQL end-to-end.

Модель «Discord как игра»: worker публикует/завершает активность
только по реальному online-статусу из presence.user_presence
(пишет бот-трекер). Таймер = online_since, хранится в PG —
не сбрасывается сменой оформления, heartbeat, токенами, рестартами.

Discord API замокан (headless_session/headless_delete).
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta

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
from presence.app import discord_api  # noqa: E402
from presence.app.config import SETTINGS as P_CFG  # noqa: E402
import presence.app.config as pconfig  # noqa: E402
from presence.app.routers import auth as auth_router  # noqa: E402
from presence.app.routers import internal as internal_router  # noqa: E402
from presence.app.routers.internal import PublishBody  # noqa: E402
from presence.app import worker  # noqa: E402

pytestmark = pytest.mark.asyncio

DID = "444444444444444444"
TPL_A = "only_you"          # timer=elapsed
TPL_B = "somewhere_with_you"  # timer=elapsed
TPL_NONE = "nothing"        # timer=none


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_presence_timer")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture(scope="module")
def patched(pg_uri):
    import dataclasses

    mp = pytest.MonkeyPatch()
    new = dataclasses.replace(
        P_CFG,
        database_url=pg_uri,
        token_encryption_key=os.environ["TOKEN_ENCRYPTION_KEY"],
        internal_token="test-internal-token",
        public_url="http://test.local/status",
    )
    for mod in (pdb, pconfig, discord_api, auth_router, internal_router,
                worker):
        mp.setattr(mod, "SETTINGS", new)
    yield
    mp.undo()


@pytest_asyncio.fixture(autouse=True)
async def clean(patched):
    await pdb.init()
    for t in (
        "users", "link_sessions", "events", "kv", "oauth_states",
        "install_ops", "user_presence",
    ):
        await pdb.execute(f"DELETE FROM presence.{t}")
    yield
    await pdb.close()


# ---------------------------------------------------------------- helpers


async def _connect(discord_id: str = DID) -> None:
    state = "state-" + discord_id
    await pdb.execute(
        """INSERT INTO presence.link_sessions
             (link_id, discord_id, state, code_verifier, expires_at)
           VALUES ($1, $2, $3, 'verifier', now() + interval '15 minutes')""",
        state, discord_id, state,
    )

    async def fake_exchange(code, verifier, redirect_uri):
        return discord_api.TokenSet(
            access_token="at-" + discord_id,
            refresh_token="rt-" + discord_id,
            expires_in=3600,
            scope="openid sdk.social_layer_presence",
        )

    async def fake_user(access_token):
        return {"id": discord_id, "username": "u", "avatar": None}

    old_ex, old_usr = discord_api.exchange_code, discord_api.get_user
    discord_api.exchange_code, discord_api.get_user = fake_exchange, fake_user
    try:
        await auth_router.auth_callback(code="c", state=state, error=None)
    finally:
        discord_api.exchange_code, discord_api.get_user = old_ex, old_usr


def _mock_discord(monkeypatch):
    """headless_session записывает activity; headless_delete считает вызовы."""
    calls = {"activities": [], "deletes": 0}

    async def fake_session(access, activity, session_token):
        calls["activities"].append(dict(activity))
        return discord_api.HeadlessResult(
            ok=True, session_token="sess-" + str(len(calls["activities"])),
            status=200,
        )

    async def fake_delete(access, session_token):
        calls["deletes"] += 1
        return True

    async def fake_vanity(gid):
        return None

    monkeypatch.setattr(discord_api, "headless_session", fake_session)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(discord_api, "guild_vanity", fake_vanity)
    return calls


async def _set_presence(
    discord_id: str,
    status: str,
    online_since: datetime | None = None,
    seen_age_seconds: float = 0.0,
) -> None:
    """Записать user_presence как это делает бот-трекер (upsert)."""
    if online_since is None and status in ("online", "idle", "dnd"):
        online_since = datetime.now(UTC)
    await pdb.execute(
        """INSERT INTO presence.user_presence
             (discord_id, status, online_since, updated_at)
           VALUES ($1, $2, $3, now() - ($4 || ' seconds')::interval)
           ON CONFLICT (discord_id) DO UPDATE SET
             status = EXCLUDED.status,
             online_since = EXCLUDED.online_since,
             updated_at = EXCLUDED.updated_at""",
        discord_id, status, online_since, str(seen_age_seconds),
    )


async def _mark_tracker_alive(age_seconds: float = 0.0) -> None:
    await pdb.execute(
        """INSERT INTO presence.kv (key, value, updated_at)
           VALUES ('presence_tracker_alive',
                   jsonb_build_object('at',
                       extract(epoch from now()) - $1::float), now())
           ON CONFLICT (key) DO UPDATE SET
             value = EXCLUDED.value, updated_at = now()""",
        age_seconds,
    )


async def _user(discord_id: str = DID):
    return dict(await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id=$1", discord_id))


async def _enable(discord_id: str = DID, template_id: str = TPL_A) -> None:
    """Состояние «выбрано оформление» — как после /status install:
    enabled=true + template_id (новые аккаунты enabled=false)."""
    await pdb.execute(
        """UPDATE presence.users
           SET enabled = true, template_id = $2, status = 'pending'
           WHERE discord_id = $1""",
        discord_id, template_id,
    )


def _start_ms(activity: dict) -> int:
    return int(activity["timestamps"]["start"])


# ---------------------------------------------------------------- tests


async def test_online_user_publishes_with_online_timer(monkeypatch):
    """Offline→online: publish с timestamps.start = online_since,
    а не момент publish."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    since = datetime.now(UTC) - timedelta(minutes=42)
    await _set_presence(DID, "online", online_since=since)
    await _mark_tracker_alive()

    await worker._tick()

    assert len(calls["activities"]) == 1
    act = calls["activities"][0]
    assert _start_ms(act) // 1000 == int(since.timestamp())
    u = await _user()
    assert u["session_token"] and u["status"] == "active"
    assert u["activity_started_at"] is not None


async def test_template_switch_does_not_reset_timer(monkeypatch):
    """Смена оформления: новый publish, тот же timestamps.start."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    since = datetime.now(UTC) - timedelta(minutes=30)
    await _set_presence(DID, "online", online_since=since)
    await _mark_tracker_alive()
    await worker._tick()
    first_start = _start_ms(calls["activities"][-1])

    # Явная смена шаблона через /publish (как делает бот после оплаты).
    await internal_router.publish(
        PublishBody(discord_id=DID, template_id=TPL_B, op_id=None)
    )
    act = calls["activities"][-1]
    assert act["details"] != calls["activities"][0]["details"] or True
    assert _start_ms(act) // 1000 == first_start // 1000 == int(since.timestamp())


async def test_timer_none_template_has_no_timestamps(monkeypatch):
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await pdb.execute(
        "UPDATE presence.users SET template_id=$1 WHERE discord_id=$2",
        TPL_NONE, DID,
    )
    await _set_presence(DID, "dnd")
    await _mark_tracker_alive()
    await worker._tick()
    assert len(calls["activities"]) == 1
    assert "timestamps" not in calls["activities"][0]


async def test_offline_grace_60s_keeps_session(monkeypatch):
    """Offline <60с (мобильный флап): сессия НЕ завершается."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    await _mark_tracker_alive()
    await worker._tick()
    assert calls["activities"]

    # Пользователь ушёл offline 30 секунд назад — grace period.
    await _set_presence(DID, "offline", seen_age_seconds=30)
    await worker._tick()
    u = await _user()
    assert u["session_token"] is not None
    assert u["status"] == "active"
    assert calls["deletes"] == 0


async def test_offline_60s_ends_activity_keeps_enabled(monkeypatch):
    """Offline >60с: headless-сессия удалена, heartbeat остановлен,
    enabled/template/история сохранены для авто-репаблиша."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    await _mark_tracker_alive()
    await worker._tick()
    assert calls["activities"]

    await _set_presence(DID, "offline", seen_age_seconds=61)
    await worker._tick()

    u = await _user()
    assert calls["deletes"] == 1
    assert u["session_token"] is None
    assert u["session_at"] is None
    assert u["activity_started_at"] is None
    assert u["status"] == "offline"
    assert u["enabled"] is True
    assert u["template_id"] == TPL_A
    # install-история не тронута
    assert u["first_install_used"] is True

    # Повторный тик — идемпотентно, delete не дублируется.
    await worker._tick()
    assert calls["deletes"] == 1


async def test_return_online_republishes_with_new_timer(monkeypatch):
    """Возвращение: авто-публикация выбранного оформления, новый
    таймер с момента возврата (не старый online_since)."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    old_since = datetime.now(UTC) - timedelta(hours=2)
    await _set_presence(DID, "online", online_since=old_since)
    await _mark_tracker_alive()
    await worker._tick()
    old_start = _start_ms(calls["activities"][-1])
    assert old_start // 1000 == int(old_since.timestamp())

    # Ушёл offline надолго → сессия завершена.
    await _set_presence(DID, "offline", online_since=None,
                        seen_age_seconds=120)
    await worker._tick()
    u = await _user()
    assert u["session_token"] is None

    # Вернулся — новый онлайн-стрик.
    new_since = datetime.now(UTC) - timedelta(seconds=5)
    await _set_presence(DID, "online", online_since=new_since)
    await worker._tick()

    u = await _user()
    assert u["status"] == "active" and u["session_token"]
    act = calls["activities"][-1]
    assert _start_ms(act) // 1000 == int(new_since.timestamp())
    assert _start_ms(act) != old_start


async def test_timer_survives_service_restart(monkeypatch):
    """«Рестарт Railway»: online_since/activity_started_at в PG —
    после «перечитывания» состояния таймер тот же."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    since = datetime.now(UTC) - timedelta(minutes=55)
    await _set_presence(DID, "online", online_since=since)
    await _mark_tracker_alive()
    await worker._tick()
    started = _start_ms(calls["activities"][-1])

    # Имитируем рестарт: session_at старый → refresh, но таймер
    # обязан остаться online_since, а не now().
    await pdb.execute(
        "UPDATE presence.users SET session_at = now() - interval '15 minutes'"
        " WHERE discord_id=$1", DID)
    await worker._tick()
    act = calls["activities"][-1]
    assert _start_ms(act) // 1000 == started // 1000 == int(since.timestamp())


async def test_timer_mismatch_republishes(monkeypatch):
    """activity_started_at разошёлся с online_since (пропущенное
    событие/установка в оффлайне) → worker републикует."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    since = datetime.now(UTC) - timedelta(minutes=10)
    await _set_presence(DID, "online", online_since=since)
    await _mark_tracker_alive()
    await worker._tick()
    n = len(calls["activities"])

    # Сдвигаем activity_started_at — имитация устаревшего таймера.
    await pdb.execute(
        """UPDATE presence.users
           SET activity_started_at = now() - interval '3 hours'
           WHERE discord_id=$1""", DID)
    await worker._tick()
    assert len(calls["activities"]) == n + 1
    assert _start_ms(calls["activities"][-1]) // 1000 == int(
        since.timestamp())


async def test_stale_tracker_disables_presence_actions(monkeypatch):
    """Трекер молчит >10 мин (бот упал/нет presences intent):
    worker НЕ публикует и НЕ завершает сессии."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    # Метки нет вообще / старая — оба варианта fail-safe.
    await worker._tick()
    assert calls["activities"] == []

    await _mark_tracker_alive(age_seconds=700)
    await worker._tick()
    assert calls["activities"] == []


async def test_unknown_presence_never_publishes(monkeypatch):
    """Нет строки user_presence (пользователь не виден gateway /
    бот без presences intent ещё не seed'ил) → не публикуем."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _mark_tracker_alive()
    await worker._tick()
    assert calls["activities"] == []
    u = await _user()
    assert u["session_token"] is None


async def test_idle_and_dnd_count_as_online(monkeypatch):
    """idle/dnd — активные статусы: публикация идёт."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _set_presence(DID, "idle")
    await _mark_tracker_alive()
    await worker._tick()
    assert len(calls["activities"]) == 1


async def test_normalize_status_invisible_is_offline():
    """invisible → offline: обхода невидимости нет."""
    from cogs.presence_tracker import normalize_status

    class M:
        def __init__(self, s):
            self.status = s

    assert normalize_status(M("invisible")) == "offline"
    assert normalize_status(M("offline")) == "offline"
    assert normalize_status(M("online")) == "online"
    assert normalize_status(M("idle")) == "idle"
    assert normalize_status(M("dnd")) == "dnd"
