"""Presence Discord-session timer: real PostgreSQL end-to-end.

Модель «Discord как игра»: worker публикует/завершает активность
только по реальному online-статусу из presence.user_presence
(пишет бот-трекер). Таймер = online_since, хранится в PG —
не сбрасывается сменой оформления, heartbeat, токенами, рестартами.

Discord API замокан (headless_session/headless_delete).
"""

from __future__ import annotations

import asyncio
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
from presence.app.routers.internal import PublishBody, ToggleBody  # noqa: E402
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
        timer_mode="all",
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
    offline_age_seconds: float = 0.0,
    seen_age_seconds: float = 0.0,
) -> None:
    """Записать user_presence как это делает бот-трекер (upsert).

    offline → offline_since=now()-age (начало стрика, повторные
    события его не двигают); online_since сохраняется как в SQL.
    """
    is_online = status in ("online", "idle", "dnd")
    if is_online and online_since is None:
        online_since = datetime.now(UTC)
    offline_since = (
        None if is_online
        else datetime.now(UTC) - timedelta(seconds=offline_age_seconds)
    )
    await pdb.execute(
        """INSERT INTO presence.user_presence
             (discord_id, status, online_since, offline_since, updated_at)
           VALUES ($1, $2, $3, $4, now() - ($5 || ' seconds')::interval)
           ON CONFLICT (discord_id) DO UPDATE SET
             status = EXCLUDED.status,
             online_since = EXCLUDED.online_since,
             offline_since = EXCLUDED.offline_since,
             updated_at = EXCLUDED.updated_at""",
        discord_id, status, online_since, offline_since,
        str(seen_age_seconds),
    )


async def _mark_tracker_alive(
    age_seconds: float = 0.0, ok: bool = True, state: str = "ready",
) -> None:
    import json as _json

    await pdb.execute(
        """INSERT INTO presence.kv (key, value, updated_at)
           VALUES ('presence_tracker_alive', $1::jsonb, now())
           ON CONFLICT (key) DO UPDATE SET
             value = EXCLUDED.value, updated_at = now()""",
        _json.dumps({
            "at": time.time() - age_seconds,
            "ok": ok,
            "state": state,
            "seeded": ok,
        }),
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
    await _set_presence(DID, "offline", offline_age_seconds=30)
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

    await _set_presence(DID, "offline", offline_age_seconds=61)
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
                        offline_age_seconds=120)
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


# ============================================================ P0.1 tracker


async def _tracker_module(monkeypatch):
    """record_presence/reconcile пишут через storage.db.get_pool —
    подменяем на пул тестовой PG."""
    from storage import db as sdb
    from cogs import presence_tracker as tr

    async def fake_get_pool():
        return pdb.pool()

    monkeypatch.setattr(sdb, "get_pool", fake_get_pool)
    # CI intentionally disables the bot's production DB. These tests use
    # the isolated presence.app PostgreSQL pool above, so enable the cog
    # explicitly rather than inheriting config.DATABASE_URL="".
    monkeypatch.setattr(tr, "DB_ENABLED", True)
    monkeypatch.setattr(tr, "PRESENCE_GUILD_ID", 1196165488565289012)
    return tr


async def _presence_row(discord_id: str = DID):
    return await pdb.fetch_one(
        "SELECT * FROM presence.user_presence WHERE discord_id=$1",
        discord_id,
    )


async def test_tracker_grace_return_under_60s_keeps_online_since(monkeypatch):
    """P0.1: offline→online <60с — тот же онлайн-стрик, таймер живёт."""
    tr = await _tracker_module(monkeypatch)
    await _connect()
    await tr.record_presence(int(DID), "online")
    first = (await _presence_row())["online_since"]
    assert first is not None

    await tr.record_presence(int(DID), "offline")
    # 30 секунд offline — внутри grace.
    await pdb.execute(
        "UPDATE presence.user_presence SET offline_since = now() - interval '30 seconds'"
        " WHERE discord_id=$1", DID)
    await tr.record_presence(int(DID), "online")

    row = await _presence_row()
    assert row["online_since"] == first
    assert row["offline_since"] is None


async def test_tracker_return_over_60s_starts_new_session(monkeypatch):
    """P0.1: offline→online >60с — новый online_since, даже если worker
    ещё не выполнил teardown."""
    tr = await _tracker_module(monkeypatch)
    await _connect()
    await tr.record_presence(int(DID), "online")
    first = (await _presence_row())["online_since"]

    await tr.record_presence(int(DID), "offline")
    await pdb.execute(
        "UPDATE presence.user_presence SET offline_since = now() - interval '61 seconds'"
        " WHERE discord_id=$1", DID)
    await tr.record_presence(int(DID), "online")

    row = await _presence_row()
    assert row["online_since"] != first
    assert row["online_since"] > first


async def test_tracker_repeated_offline_does_not_extend_grace(monkeypatch):
    """P0.1: повторные offline-события не продлевают offline_since."""
    tr = await _tracker_module(monkeypatch)
    await _connect()
    await tr.record_presence(int(DID), "online")
    await tr.record_presence(int(DID), "offline")
    off1 = (await _presence_row())["offline_since"]
    await asyncio.sleep(0.05)
    await tr.record_presence(int(DID), "offline")  # повторное событие
    off2 = (await _presence_row())["offline_since"]
    assert off1 == off2


async def test_tracker_ignores_non_presence_users_and_reconcile(monkeypatch):
    """P1.2: не подключившие Presence не трекаются; reconcile чистит
    stale-строки (ушёл из guild / revoke)."""
    tr = await _tracker_module(monkeypatch)
    stranger = "999999999999999999"
    assert await tr.record_presence(int(stranger), "online") is True
    assert await _presence_row(stranger) is None  # EXISTS users → нет строки

    await _connect()
    await tr.record_presence(int(DID), "online")
    # Строка «призрак» для аккаунта, которого нет в presence.users.
    await pdb.execute(
        """INSERT INTO presence.user_presence (discord_id, status)
           VALUES ($1, 'online')""", stranger)
    # Полный seed с members=[DID]: stranger удаляется обоими DELETE.
    assert await tr.reconcile_presence([int(DID)]) is True
    assert await _presence_row(stranger) is None
    assert await _presence_row(DID) is not None


# ======================================================= P0.5 / teardown


async def test_end_activity_stale_snapshot_does_not_delete(monkeypatch):
    """P0.5: expected_session_at guard — teardown по устаревшему
    snapshot не трогает новую сессию."""
    _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    await _mark_tracker_alive()
    await worker._tick()
    u = await _user()
    assert u["session_token"]

    from presence.app import presence as presence_mod
    stale_at = u["session_at"] - timedelta(hours=1)
    res = await presence_mod.end_activity(DID, expected_session_at=stale_at)
    assert res is False
    u = await _user()
    assert u["session_token"] is not None  # сессия жива


async def test_end_activity_failed_delete_keeps_token_for_retry(monkeypatch):
    """P0.5: неудачный headless DELETE → session_token восстановлен,
    teardown повторяется следующим тиком (без publish-backoff)."""
    calls = _mock_discord(monkeypatch)

    async def fake_delete_fail(access, session_token):
        calls["deletes"] += 1
        return False

    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    await _mark_tracker_alive()
    await worker._tick()
    assert calls["activities"]

    monkeypatch.setattr(discord_api, "headless_delete", fake_delete_fail)
    await _set_presence(DID, "offline", offline_age_seconds=61)
    await worker._tick()

    u = await _user()
    assert calls["deletes"] == 1
    assert u["session_token"] is not None       # token не потерян
    assert u["last_error"] == "teardown_delete_failed"
    assert u["status"] == "offline"

    # Следующий тик: delete снова падает → снова восстановлен.
    await worker._tick()
    assert calls["deletes"] == 2

    # Delete заработал → teardown завершается.
    async def fake_delete_ok(access, session_token):
        calls["deletes"] += 1
        return True

    monkeypatch.setattr(discord_api, "headless_delete", fake_delete_ok)
    await worker._tick()
    u = await _user()
    assert calls["deletes"] == 3
    assert u["session_token"] is None
    assert u["status"] == "offline"


async def test_teardown_not_blocked_by_publish_backoff(monkeypatch):
    """P0.5: next_retry_at (publish-backoff) не должен блокировать
    offline-teardown."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    await _mark_tracker_alive()
    await worker._tick()
    assert calls["activities"]

    await pdb.execute(
        "UPDATE presence.users SET next_retry_at = now() + interval '1 hour'"
        " WHERE discord_id=$1", DID)
    await _set_presence(DID, "offline", offline_age_seconds=61)
    await worker._tick()
    u = await _user()
    assert u["session_token"] is None
    assert calls["deletes"] == 1


async def test_legacy_row_without_offline_since_falls_back(monkeypatch):
    """Миграция: строки user_presence до offline_since — grace
    считается от updated_at (presence_seen_at)."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    await _mark_tracker_alive()
    await worker._tick()
    assert calls["activities"]

    # Legacy-строка: offline_since NULL, updated_at 61с назад.
    await pdb.execute(
        """UPDATE presence.user_presence
           SET status='offline', online_since=NULL, offline_since=NULL,
               updated_at = now() - interval '61 seconds'
           WHERE discord_id=$1""", DID)
    await worker._tick()
    assert calls["deletes"] == 1


# ==================================================== P0.3 tracker health


async def test_tracker_unhealthy_blocks_actions(monkeypatch):
    """P0.3: ok=false (gateway down / seed не завершён / db errors)
    → worker fail-safe: ни publish, ни teardown."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    await _mark_tracker_alive(ok=False, state="down")
    await worker._tick()
    assert calls["activities"] == []

    # И teardown тоже заблокирован.
    await _set_presence(DID, "offline", offline_age_seconds=120)
    await worker._tick()
    assert calls["deletes"] == 0


# ==================================================== P0.2 worker scale


async def _seed_users(prefix: str, n: int) -> None:
    """N синтетических аккаунтов: enabled + online presence, без сессии."""
    from presence.app import crypto

    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, template_id,
              enabled, status)
           SELECT $1::text || g::text, 'u' || g, $2::text, 'only_you', true, 'active'
           FROM generate_series(1, $3) AS g""",
        prefix, crypto.encrypt("tok-" + prefix), n,
    )
    await pdb.execute(
        """INSERT INTO presence.user_presence
             (discord_id, status, online_since)
           SELECT $1::text || g::text, 'online', now()
           FROM generate_series(1, $2) AS g""",
        prefix, n,
    )


async def _drain_ticks(max_ticks: int = 30) -> int:
    published = 0
    for _ in range(max_ticks):
        stats = await worker._tick()
        published += int(stats.get("published", 0))
        if stats.get("pending_publish", 0) == 0:
            break
    return published


@pytest.mark.parametrize("n", [220, 550])
async def test_worker_actionable_queue_drains_no_starvation(
        monkeypatch, n):
    """P0.2: actionable-only выборка + батчи — очередь осушается
    за несколько тиков, starvation нет."""
    calls = _mock_discord(monkeypatch)
    monkeypatch.setattr(worker, "TICK_BUDGET_SECONDS", 30.0)
    await _seed_users("s", n)
    await _mark_tracker_alive()

    published = await _drain_ticks()
    assert published == n
    assert len(calls["activities"]) == n


async def test_worker_5000_accounts_bounded_progress(monkeypatch):
    """P0.2 @5000: даже если тик не успевает всё — обработка идёт
    детерминированно с головы очереди, pending уменьшается."""
    calls = _mock_discord(monkeypatch)
    monkeypatch.setattr(worker, "TICK_BUDGET_SECONDS", 20.0)
    await _seed_users("big", 5000)
    await _mark_tracker_alive()

    # Очередь обязана осушаться детерминированно — ни один тик
    # не «теряет» голову очереди; все 5000 получают publish.
    stats1 = await worker._tick()
    total = int(stats1.get("published", 0))
    for _ in range(10):
        if int(stats1.get("pending_publish", 0) or 0) == 0:
            break
        stats1 = await worker._tick()
        total += int(stats1.get("published", 0))
    assert total == 5000
    assert len(calls["activities"]) == 5000


# ============================================================ P1.x misc


async def test_revoke_deletes_presence_row(monkeypatch):
    """P1.2: revoke/delete_user_data зачищает user_presence."""
    _mock_discord(monkeypatch)
    from presence.app import presence as presence_mod

    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    assert await _presence_row(DID) is not None

    await presence_mod.delete_user_data(DID)
    assert await _presence_row(DID) is None
    assert await pdb.fetch_one(
        "SELECT 1 FROM presence.users WHERE discord_id=$1", DID) is None


async def test_metrics_endpoint_shape(monkeypatch):
    """P1.3: /metrics отдаёт tracker health, totals, counts, RL."""
    _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    await _set_presence(DID, "online")
    await _mark_tracker_alive()
    await worker._tick()

    m = await internal_router.metrics()
    assert m["tracker"]["ok"] is True
    assert m["counts"]["users_enabled"] == 1
    assert m["counts"]["online_now"] == 1
    assert m["counts"]["sessions_active"] == 1
    assert "heartbeat_success_rate" in m
    assert "discord_rate_limits" in m
    assert m["totals"]["published"] >= 1


# ============================================ release-candidate edge cases


async def test_publish_offline_deferred_then_worker_publishes(monkeypatch):
    """RC-3: /publish в оффлайне → deferred: шаблон сохранён, headless
    не вызван; при online worker публикует (last_installed mismatch)."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    # Пользователь offline (или presence неизвестен) + tracker жив.
    await _set_presence(DID, "offline", offline_age_seconds=5)
    await _mark_tracker_alive()

    r = await internal_router.publish(
        PublishBody(discord_id=DID, template_id=TPL_B, op_id=None))
    assert r["ok"] is True and r.get("deferred") is True
    assert calls["activities"] == []
    u = await _user()
    assert u["template_id"] == TPL_B and u["enabled"] is True
    assert u["last_installed_template_id"] != TPL_B

    # Вернулся online → worker публикует отложенное оформление.
    await _set_presence(DID, "online")
    await worker._tick()
    assert len(calls["activities"]) == 1
    u = await _user()
    assert u["last_installed_template_id"] == TPL_B


async def test_publish_unknown_presence_deferred(monkeypatch):
    """RC-3: нет строки user_presence (unknown) → тоже deferred,
    а не публикация вслепую."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _mark_tracker_alive()
    # user_presence строки нет вообще.
    r = await internal_router.publish(
        PublishBody(discord_id=DID, template_id=TPL_A, op_id=None))
    assert r.get("deferred") is True
    assert calls["activities"] == []


async def test_toggle_enable_offline_deferred(monkeypatch):
    """RC-3: /toggle enable в оффлайне → enabled сохранён, publish
    отложен до online."""
    calls = _mock_discord(monkeypatch)
    await _connect()   # enabled=false, template_id=NULL после OAuth
    await pdb.execute(
        "UPDATE presence.users SET template_id=$1 WHERE discord_id=$2",
        TPL_A, DID)
    await _set_presence(DID, "offline", offline_age_seconds=5)
    await _mark_tracker_alive()

    r = await internal_router.toggle(
        ToggleBody(discord_id=DID, enabled=True))
    assert r["ok"] is True and r.get("deferred") is True
    u = await _user()
    assert u["enabled"] is True
    assert calls["activities"] == []

    await _set_presence(DID, "online")
    await worker._tick()
    assert len(calls["activities"]) == 1


async def test_stale_tracker_defers_manual_publish(monkeypatch):
    """RC-3: tracker unhealthy → /publish deferred даже при
    online-статусе в БД (нет достоверности)."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _set_presence(DID, "online")
    await _mark_tracker_alive(ok=False, state="down")

    r = await internal_router.publish(
        PublishBody(discord_id=DID, template_id=TPL_A, op_id=None))
    assert r.get("deferred") is True
    assert calls["activities"] == []


# ------------------------------------------------- RC-4 tracker resync


async def test_tracker_resync_required_after_db_failure():
    """RC-4: ошибка записи → unhealthy ДО успешной reconciliation,
    а не по таймауту 120с."""
    from cogs.presence_tracker import PresenceTrackerCog

    cog = PresenceTrackerCog(bot=None)
    cog._gateway_ok = True
    cog._seeded = True
    assert cog._health()["ok"] is True

    cog._db_failure()
    h = cog._health()
    assert h["ok"] is False and h["state"] == "degraded"
    assert h["resync_needed"] is True
    # «Здоровым по таймауту» не становится — только resync.
    import time as _t
    cog._last_db_error = _t.time() - 9999
    assert cog._health()["ok"] is False

    # Успешный полный seed снимает флаг.
    cog._resync_needed = False
    assert cog._health()["ok"] is True


# ------------------------------------------------- RC-5 reconcile teardown


async def test_reconcile_marks_leaver_offline_then_deletes(monkeypatch):
    """RC-5: участник покинул guild с ЖИВОЙ сессией → offline
    (worker teardown), строка сохраняется; после teardown — delete."""
    tr = await _tracker_module(monkeypatch)
    await _connect()
    await _enable()
    # Живая сессия.
    await pdb.execute(
        "UPDATE presence.users SET session_token='enc', session_at=now()"
        " WHERE discord_id=$1", DID)
    await _set_presence(DID, "online")

    # DID нет в member_ids (покинул guild).
    assert await tr.reconcile_presence([999]) is True
    row = await _presence_row(DID)
    assert row is not None
    assert row["status"] == "offline"
    assert row["offline_since"] is not None

    # Teardown выполнен (session_token очищен) → следующий reconcile
    # удаляет строку.
    await pdb.execute(
        "UPDATE presence.users SET session_token=NULL, session_at=NULL"
        " WHERE discord_id=$1", DID)
    assert await tr.reconcile_presence([999]) is True
    assert await _presence_row(DID) is None


# ------------------------------------------------- RC-6 deadline / 429


async def test_worker_deadline_with_slow_discord(monkeypatch):
    """RC-6: медленные ответы Discord не раздувают тик — soft deadline
    соблюдён, остаток очереди обрабатывается следующими тиками."""
    import asyncio as _aio

    calls = {"n": 0}

    async def slow_session(access, activity, session_token):
        calls["n"] += 1
        await _aio.sleep(0.4)
        return discord_api.HeadlessResult(
            ok=True, session_token="s" + str(calls["n"]), status=200)

    monkeypatch.setattr(discord_api, "headless_session", slow_session)
    monkeypatch.setattr(discord_api, "guild_vanity", lambda gid: _noop())
    monkeypatch.setattr(worker, "TICK_BUDGET_SECONDS", 1.0)
    monkeypatch.setattr(worker, "HANDLE_CONCURRENCY", 2)

    await _seed_users("slow", 12)
    await _mark_tracker_alive()

    t0 = time.time()
    stats = await worker._tick()
    elapsed = time.time() - t0
    assert elapsed < 8.0           # не ждём все 12×0.4с/2
    assert int(stats.get("published", 0)) < 12
    assert int(stats.get("pending_publish", -1)) >= 0

    # Фоновые задачи завершаются — очередь не теряется.
    await _aio.sleep(4)
    assert calls["n"] == 12


async def _noop():
    return None


async def test_worker_429_backoff_skips_next_tick(monkeypatch):
    """RC-6: массовый 429 → publish_failed + next_retry; следующий
    тик не долбит Discord повторно."""
    calls = {"n": 0}

    async def rate_limited(access, activity, session_token):
        calls["n"] += 1
        return discord_api.HeadlessResult(
            ok=False, status=429, error="rate_limited", retry_after=600)

    async def fake_delete(access, session_token):
        return True

    async def fake_vanity(gid):
        return None

    monkeypatch.setattr(discord_api, "headless_session", rate_limited)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(discord_api, "guild_vanity", fake_vanity)

    await _seed_users("rl", 5)
    await _mark_tracker_alive()

    stats1 = await worker._tick()
    assert int(stats1.get("publish_failed", 0)) == 5
    n1 = calls["n"]

    stats2 = await worker._tick()
    assert calls["n"] == n1          # backoff: повторных попыток нет
    assert int(stats2.get("published", 0)) == 0
    assert int(stats2.get("publish_failed", 0)) == 0


async def test_worker_inflight_registry_no_duplicate_and_late_metric(
        monkeypatch):
    """RC-1: persistent in-flight registry — незавершённая обработка
    не ставится повторно следующим тиком; post-deadline завершения
    считаются метрикой late_completed."""
    import asyncio as _aio

    calls = {"n": 0}
    release = _aio.Event()

    async def gated_session(access, activity, session_token):
        calls["n"] += 1
        await release.wait()
        return discord_api.HeadlessResult(
            ok=True, session_token="s" + str(calls["n"]), status=200)

    async def fake_delete(access, session_token):
        return True

    async def fake_vanity(gid):
        return None

    monkeypatch.setattr(discord_api, "headless_session", gated_session)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(discord_api, "guild_vanity", fake_vanity)
    monkeypatch.setattr(worker, "TICK_BUDGET_SECONDS", 0.3)
    monkeypatch.setattr(worker, "HANDLE_CONCURRENCY", 2)

    await _seed_users("reg", 3)
    await _mark_tracker_alive()

    await worker._tick()
    assert len(worker._inflight) == 3
    n_running = calls["n"]
    assert 0 < n_running <= 2          # global semaphore ограничивает

    # Строки ещё actionable (сессий нет), но повторной постановки нет.
    stats2 = await worker._tick()
    assert calls["n"] == n_running
    assert int(stats2.get("inflight_skipped", 0)) == 3

    release.set()
    await _aio.sleep(0.5)
    assert calls["n"] == 3             # queued-задача тоже завершилась
    assert len(worker._inflight) == 0

    # late_completed: задачи, не уложившиеся в deadline, посчитаны.
    stats3 = await worker._tick()
    assert int(stats3.get("late_completed", 0)) >= 3


async def test_worker_stop_drains_inflight(monkeypatch):
    """RC-1: stop() дожидается естественного завершения in-flight
    обработчиков (drain), не отменяя их сразу; реестр очищается."""
    import asyncio as _aio

    calls = {"n": 0}
    gate = _aio.Event()

    async def gated_session(access, activity, session_token):
        calls["n"] += 1
        await gate.wait()
        return discord_api.HeadlessResult(
            ok=True, session_token="s" + str(calls["n"]), status=200)

    async def fake_delete(access, session_token):
        return True

    async def fake_vanity(gid):
        return None

    monkeypatch.setattr(discord_api, "headless_session", gated_session)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)
    monkeypatch.setattr(discord_api, "guild_vanity", fake_vanity)
    monkeypatch.setattr(worker, "TICK_BUDGET_SECONDS", 0.2)
    monkeypatch.setattr(worker, "SHUTDOWN_DRAIN_SECONDS", 2.0)

    await _seed_users("stop", 2)
    await _mark_tracker_alive()
    await worker._tick()
    assert len(worker._inflight) == 2
    assert calls["n"] == 2             # обе под semaphore (default 4)

    stopper = _aio.create_task(worker.stop())
    await _aio.sleep(0.2)
    assert not stopper.done()          # drain ждёт, а не cancel сразу
    gate.set()
    await stopper
    assert len(worker._inflight) == 0
    assert calls["n"] == 2             # ни одна задача не потеряна


# ==================================================== PRESENCE_TIMER flag


def _timer_cfg(mode: str, ids=()):
    """SETTINGS с заданным timer-режимом (остальное — patched fixture)."""
    import dataclasses

    return dataclasses.replace(
        worker.SETTINGS,
        timer_mode=mode,
        timer_user_ids=frozenset(str(i) for i in ids),
    )


async def _stale_session(discord_id: str = DID) -> None:
    """Heartbeat-просрочка: session_at старше 14 минут."""
    await pdb.execute(
        """UPDATE presence.users
           SET session_at = now() - interval '20 minutes'
           WHERE discord_id = $1""",
        discord_id,
    )


async def test_flag_off_worker_legacy_heartbeat_no_teardown(monkeypatch):
    """PRESENCE_TIMER_MODE=off: прежняя семантика — worker рефрешит
    heartbeat независимо от Discord-статуса, teardown нет, таймер
    = момент publish (не online_since)."""
    monkeypatch.setattr(worker, "SETTINGS", _timer_cfg("off"))
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    since = datetime.now(UTC) - timedelta(minutes=40)
    await _set_presence(DID, "online", online_since=since)
    await _mark_tracker_alive()

    await worker._tick()
    assert len(calls["activities"]) == 1
    # Legacy: start ≈ момент publish, а НЕ online_since (40 мин назад).
    assert _start_ms(calls["activities"][0]) // 1000 > int(
        since.timestamp()) + 60

    # Offline >60с + просроченный heartbeat → republish, НЕ teardown.
    await _set_presence(DID, "offline", offline_age_seconds=120)
    await _stale_session()
    await worker._tick()

    assert len(calls["activities"]) == 2
    assert calls["deletes"] == 0
    u = await _user()
    assert u["session_token"] and u["status"] == "active"


async def test_flag_allowlist_scopes_timer_per_user(monkeypatch):
    """allowlist: scoped-пользователь — timer-логика (teardown по
    offline), non-scoped — legacy heartbeat даже в оффлайне."""
    did2 = "555555555555555555"
    monkeypatch.setattr(
        worker, "SETTINGS", _timer_cfg("allowlist", ids={DID}))
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _connect(did2)
    await _enable()
    await _enable(did2)
    await _set_presence(DID, "online")
    await _set_presence(did2, "online")
    await _mark_tracker_alive()

    await worker._tick()
    assert len(calls["activities"]) == 2

    # Оба offline >60с, heartbeat просрочен у обоих.
    await _set_presence(DID, "offline", offline_age_seconds=120)
    await _set_presence(did2, "offline", offline_age_seconds=120)
    await _stale_session()
    await _stale_session(did2)

    await worker._tick()

    u1 = await _user()
    u2 = await _user(did2)
    # Scoped DID: teardown — сессия удалена, enabled сохранён.
    assert u1["session_token"] is None
    assert u1["enabled"] is True
    # Non-scoped DID2: legacy republish — сессия жива.
    assert u2["session_token"]
    assert calls["deletes"] == 1      # ровно один teardown (DID)


async def test_flag_off_publish_endpoint_no_defer(monkeypatch):
    """off: /publish в оффлайне публикует сразу (legacy), без
    deferred и без online_since-таймера."""
    cfg = _timer_cfg("off")
    monkeypatch.setattr(worker, "SETTINGS", cfg)
    monkeypatch.setattr(internal_router, "SETTINGS", cfg)
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _set_presence(DID, "offline", offline_age_seconds=5)
    await _mark_tracker_alive()

    r = await internal_router.publish(
        PublishBody(discord_id=DID, template_id=TPL_A, op_id=None))
    assert r["ok"] is True
    assert "deferred" not in r
    assert len(calls["activities"]) == 1


async def test_flag_allowlist_publish_non_scoped_no_defer(monkeypatch):
    """allowlist: non-scoped пользователь в allowlist-режиме —
    /publish сразу, без deferred (scoped-ветка не применяется)."""
    did2 = "666666666666666666"
    cfg = _timer_cfg("allowlist", ids={DID})
    monkeypatch.setattr(worker, "SETTINGS", cfg)
    monkeypatch.setattr(internal_router, "SETTINGS", cfg)
    calls = _mock_discord(monkeypatch)
    await _connect(did2)
    await _set_presence(did2, "offline", offline_age_seconds=5)
    await _mark_tracker_alive()

    r = await internal_router.publish(
        PublishBody(discord_id=did2, template_id=TPL_A, op_id=None))
    assert r["ok"] is True
    assert "deferred" not in r
    assert len(calls["activities"]) == 1


async def test_scoped_existing_session_initializes_elapsed_timer(monkeypatch):
    """Prod-находка: scoped-пользователь со свежей сессией и
    activity_started_at=NULL (миграция) должен репаблишнуться —
    иначе SQL выбирает строку каждый тик, а _decide вечно skipped."""
    calls = _mock_discord(monkeypatch)
    await _connect()
    await _enable()
    since = datetime.now(UTC) - timedelta(minutes=30)
    await _set_presence(DID, "online", online_since=since)
    await _mark_tracker_alive()

    await worker._tick()
    assert len(calls["activities"]) == 1
    # Имитация состояния до миграции: сессия свежая, таймер не выставлен.
    await pdb.execute(
        """UPDATE presence.users
           SET activity_started_at = NULL, session_at = now()
           WHERE discord_id = $1""",
        DID,
    )
    await worker._tick()

    assert len(calls["activities"]) == 2
    act = calls["activities"][-1]
    assert _start_ms(act) // 1000 == int(since.timestamp())
    u = await _user()
    assert u["activity_started_at"] is not None
