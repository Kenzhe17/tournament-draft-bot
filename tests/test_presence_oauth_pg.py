"""Real-PostgreSQL regression tests: Presence OAuth hotfix.

Покрывает первый/повторный OAuth callback, account mismatch,
replay state, publish после явного выбора шаблона и kill-switch —
настоящий PostgreSQL через pgserver, без моков БД.
Discord API (exchange_code/get_user/headless_session) замокан.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

# env до импорта presence-модулей (config/crypto читают при импорте)
os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",  # валидный Fernet-ключ (тестовый)
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("PRESENCE_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("PRESENCE_PUBLIC_URL", "http://test.local/status")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

from presence.app import db as pdb  # noqa: E402
from presence.app import crypto, discord_api  # noqa: E402
from presence.app.config import SETTINGS as CFG  # noqa: E402
import presence.app.config as pconfig  # noqa: E402
from presence.app.routers import auth as auth_router  # noqa: E402
from presence.app.routers import internal as internal_router  # noqa: E402
from presence.app.routers.internal import (  # noqa: E402
    LinkFinishBody,
    LinkStartBody,
    PublishBody,
    ToggleBody,
)

pytestmark = pytest.mark.asyncio

DID_A = "111111111111111111"
DID_B = "222222222222222222"


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_presence_oauth")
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
    mp.setattr(auth_router, "SETTINGS", new)
    mp.setattr(internal_router, "SETTINGS", new)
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


async def _mk_link(discord_id: str = DID_A, state: str = "state-" + DID_A) -> str:
    await pdb.execute(
        """INSERT INTO presence.link_sessions
             (link_id, discord_id, state, code_verifier, expires_at)
           VALUES ($1, $2, $3, 'verifier', now() + interval '15 minutes')""",
        state,
        discord_id,
        state,
    )
    return state


def _mock_discord(monkeypatch, oauth_id: str, calls: dict | None = None):
    async def fake_exchange(code, verifier, redirect_uri):
        if calls is not None:
            calls["exchange"] = calls.get("exchange", 0) + 1
        return discord_api.TokenSet(
            access_token="at-" + oauth_id,
            refresh_token="rt-" + oauth_id,
            expires_in=3600,
            scope="openid sdk.social_layer_presence",
        )

    async def fake_user(access_token):
        return {"id": oauth_id, "username": "user" + oauth_id[-2:], "avatar": None}

    async def fake_headless(access, activity, session_token):
        if calls is not None:
            calls["headless"] = calls.get("headless", 0) + 1
        return discord_api.HeadlessResult(ok=True, session_token="sess-1", status=200)

    monkeypatch.setattr(discord_api, "exchange_code", fake_exchange)
    monkeypatch.setattr(discord_api, "get_user", fake_user)
    monkeypatch.setattr(discord_api, "headless_session", fake_headless)


# ---------------------------------------------------------------- tests


async def test_first_auth_creates_pending_user_without_publish(pg, monkeypatch):
    """Первое подключение: аккаунт создан, enabled=false, template NULL,
    headless publish НЕ вызывался."""
    calls: dict = {}
    _mock_discord(monkeypatch, DID_A, calls)
    state = await _mk_link(DID_A)

    resp = await auth_router.auth_callback(code="c", state=state, error=None)
    assert resp.status_code == 200

    row = await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", DID_A
    )
    assert row is not None
    assert row["enabled"] is False
    assert row["template_id"] is None
    assert row["status"] == "pending"
    assert row["session_token"] is None
    assert calls.get("headless", 0) == 0  # нет публикации до выбора шаблона

    link = await pdb.fetch_one(
        "SELECT status, oauth_discord_id FROM presence.link_sessions WHERE state = $1",
        state,
    )
    assert link["status"] == "authorized"
    assert link["oauth_discord_id"] == DID_A


async def test_reauth_preserves_disabled_status(pg, monkeypatch):
    """Повторная авторизация отключённого аккаунта не реактивирует его."""
    calls: dict = {}
    _mock_discord(monkeypatch, DID_A, calls)
    # заранее «отключённый» пользователь с выбранным шаблоном
    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, refresh_token, token_expires_at,
              scope, template_id, enabled, status)
           VALUES ($1, 'old', 'enc-old', 'enc-rt', now() + interval '1 day',
                   'scope', 'only_you', false, 'disabled')""",
        DID_A,
    )
    state = await _mk_link(DID_A, "state-reauth")

    resp = await auth_router.auth_callback(code="c", state=state, error=None)
    assert resp.status_code == 200

    row = await pdb.fetch_one(
        "SELECT enabled, status, template_id, session_token FROM presence.users WHERE discord_id = $1",
        DID_A,
    )
    assert row["enabled"] is False
    assert row["status"] == "disabled"
    assert row["template_id"] == "only_you"
    assert row["session_token"] is None
    assert calls.get("headless", 0) == 0


async def test_reauth_enabled_user_republishes(pg, monkeypatch):
    """Повторная авторизация включённого пользователя обновляет сессию."""
    calls: dict = {}
    _mock_discord(monkeypatch, DID_A, calls)
    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, refresh_token, token_expires_at,
              scope, template_id, enabled, status)
           VALUES ($1, 'old', 'enc', 'enc', now() + interval '1 day',
                   'scope', 'only_you', true, 'active')""",
        DID_A,
    )
    state = await _mk_link(DID_A, "state-enabled")
    resp = await auth_router.auth_callback(code="c", state=state, error=None)
    assert resp.status_code == 200
    assert calls.get("headless", 0) >= 1


async def test_account_mismatch_no_token_storage(pg, monkeypatch):
    """OAuth под чужим аккаунтом: токены НЕ сохраняются, link failed."""
    calls: dict = {}
    _mock_discord(monkeypatch, DID_B, calls)  # OAuth вернёт DID_B
    state = await _mk_link(DID_A, "state-mismatch")

    resp = await auth_router.auth_callback(code="c", state=state, error=None)
    assert resp.status_code == 400

    row_b = await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", DID_B
    )
    row_a = await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", DID_A
    )
    assert row_b is None  # чужие токены не сохранены
    assert row_a is None

    link = await pdb.fetch_one(
        "SELECT status FROM presence.link_sessions WHERE state = $1", state
    )
    assert link["status"] == "failed"


async def test_state_replay_rejected(pg, monkeypatch):
    """Повторный callback с тем же state отклоняется (одноразовость)."""
    calls: dict = {}
    _mock_discord(monkeypatch, DID_A, calls)
    state = await _mk_link(DID_A, "state-replay")

    r1 = await auth_router.auth_callback(code="c", state=state, error=None)
    assert r1.status_code == 200
    exchanges = calls.get("exchange", 0)

    r2 = await auth_router.auth_callback(code="c", state=state, error=None)
    assert r2.status_code == 400  # «ссылка устарела»
    assert calls.get("exchange", 0) == exchanges  # обмен не повторялся


async def test_link_finish_account_mismatch(pg, monkeypatch):
    """finish с чужим discord_id → 409, сессия не выдаётся."""
    state = await _mk_link(DID_A, "state-finish")
    await pdb.execute(
        "UPDATE presence.link_sessions SET status='authorized', oauth_discord_id=$2 WHERE state=$1",
        state, DID_A,
    )
    await pdb.execute(
        """INSERT INTO presence.users (discord_id, username, access_token, template_id, enabled, status)
           VALUES ($1, 'u', 'enc', NULL, false, 'pending')""",
        DID_A,
    )
    with pytest.raises(Exception) as ei:
        await internal_router.link_finish(
            LinkFinishBody(link_id=state, discord_id=DID_B)
        )
    assert getattr(ei.value, "status_code", None) == 409

    ok = await internal_router.link_finish(
        LinkFinishBody(link_id=state, discord_id=DID_A)
    )
    # linked=true, connected=false (ещё не установлена активность)
    assert ok["linked"] is True and ok["connected"] is False


async def test_publish_enables_and_sets_template(pg, monkeypatch):
    """Явная установка шаблона: template_id + enabled=true + publish."""
    calls: dict = {}
    _mock_discord(monkeypatch, DID_A, calls)
    await pdb.execute(
        """INSERT INTO presence.users (discord_id, username, access_token, template_id, enabled, status)
           VALUES ($1, 'u', $2, NULL, false, 'pending')""",
        DID_A,
        crypto.encrypt("at-publish"),
    )
    res = await internal_router.publish(
        PublishBody(discord_id=DID_A, template_id="only_you")
    )
    assert res["ok"] is True
    row = await pdb.fetch_one(
        "SELECT enabled, template_id, status, session_token FROM presence.users WHERE discord_id=$1",
        DID_A,
    )
    assert row["enabled"] is True
    assert row["template_id"] == "only_you"
    assert row["status"] == "active"
    assert row["session_token"] is not None


async def test_toggle_enable_requires_template(pg):
    """toggle enabled=true без шаблона → 409 no_template."""
    await pdb.execute(
        """INSERT INTO presence.users (discord_id, username, access_token, template_id, enabled, status)
           VALUES ($1, 'u', 'enc', NULL, false, 'pending')""",
        DID_A,
    )
    with pytest.raises(Exception) as ei:
        await internal_router.toggle(ToggleBody(discord_id=DID_A, enabled=True))
    assert getattr(ei.value, "status_code", None) == 409


async def test_kill_switch_blocks_link_and_publish(pg):
    """kill_switch=true: link/start и publish → 503; false → работают."""
    await pdb.kv_set("kill_switch", True)
    try:
        with pytest.raises(Exception) as ei1:
            await internal_router.link_start(LinkStartBody(discord_id=DID_A))
        assert getattr(ei1.value, "status_code", None) == 503

        await pdb.execute(
            """INSERT INTO presence.users (discord_id, username, access_token, template_id, enabled, status)
               VALUES ($1, 'u', 'enc', 'only_you', true, 'active')""",
            DID_A,
        )
        with pytest.raises(Exception) as ei2:
            await internal_router.publish(
                PublishBody(discord_id=DID_A, template_id="only_you")
            )
        assert getattr(ei2.value, "status_code", None) == 503
    finally:
        await pdb.kv_set("kill_switch", False)

    # после снятия — link/start работает
    res = await internal_router.link_start(LinkStartBody(discord_id=DID_A))
    assert res["link_id"] and "oauth2/authorize" in res["url"]


async def test_catalog_usage_counts(pg):
    """usage: считаются пользователи с установленным Presence
    (enabled + шаблон, не disabled, OAuth жив) — независимо от
    online/session/paused. Один агрегат на все шаблоны,
    без идентификаторов в ответе."""
    internal_router._usage_cache.update({"ts": 0.0, "data": None})
    await pdb.kv_set("invite_url", "https://discord.gg/test-invite")
    base = """INSERT INTO presence.users
        (discord_id, username, access_token, template_id, enabled, status, session_at)
        VALUES ($1, 'u', 'enc', $2, $3, $4, $5)"""
    await pdb.execute(base, DID_A, "only_you", True, "active", datetime.now(UTC))
    await pdb.execute(base, DID_B, "only_you", True, "active", datetime.now(UTC))
    # pending без сессии — установка есть, публикация ещё нет: считается
    await pdb.execute(base, "333333333333333333", "only_you", True, "pending", None)
    # enabled=false — установка удалена: не считается
    await pdb.execute(base, "444444444444444444", "only_you", False, "active", datetime.now(UTC))
    # status=error без no_access_token (http_400 и пр.) — установка есть
    await pdb.execute(base, "555555555555555555", "meow_meow", True, "error", datetime.now(UTC))
    await pdb.execute(base, "666666666666666666", "meow_meow", True, "active", datetime.now(UTC))
    # Пользователь с шаблоном, удалённым из каталога: резолвится
    # через fallback в DEFAULT_TEMPLATE и попадает в total_users.
    await pdb.execute(base, "777777777777777777", "rainroom", True, "active", datetime.now(UTC))

    cat = await internal_router.get_catalog()
    by_id = {t["id"]: t for t in cat["templates"]}
    assert len(cat["templates"]) == 16
    assert by_id["only_you"]["users"] == 3
    assert by_id["meow_meow"]["users"] == 2
    assert by_id["fallen_angel"]["users"] == 0
    # moonlight = DEFAULT_TEMPLATE: stale id rainroom резолвится сюда
    assert by_id["moonlight"]["users"] == 1
    # total_users = DISTINCT discord_id с установкой:
    # only_you(3) + meow_meow(2) + rainroom→moonlight(1) = 6.
    assert cat["total_users"] == 6
    # в ответе нет discord_id
    assert all("discord_id" not in t for t in cat["templates"])
    # сумма per-template users == total_users
    assert sum(t["users"] for t in cat["templates"]) == cat["total_users"]
    # кэш заполнен — повторный вызов не ходит в БД
    assert internal_router._usage_cache["data"] is not None


async def test_catalog_usage_resolves_stale_template_ids(pg):
    """Устаревшие template_id резолвятся через catalog fallback:
    их пользователи попадают в статистику DEFAULT_TEMPLATE,
    сумма per-template users равна total_users."""
    internal_router._usage_cache.update({"ts": 0.0, "data": None})
    await pdb.kv_set("invite_url", "https://discord.gg/test-invite")
    base = """INSERT INTO presence.users
        (discord_id, username, access_token, template_id, enabled, status, session_at)
        VALUES ($1, 'u', 'enc', $2, true, 'active', now())"""
    # 7 пользователей на актуальных шаблонах
    current = ["fallen_angel"] * 2 + ["daydream", "gta_vi", "hell_sings",
                                      "my_heart", "silver_bloom"]
    stale = ["nothing"] * 2 + ["rainroom", "lost_in_stars", "somewhere_with_you"]
    did = 800000000000000000
    for tid in current + stale:
        did += 1
        await pdb.execute(base, str(did), tid)

    cat = await internal_router.get_catalog()
    by_id = {t["id"]: t for t in cat["templates"]}
    # stale id -> DEFAULT_TEMPLATE (moonlight): 5 пользователей
    assert by_id["moonlight"]["users"] == 5
    # актуальные id считаются без изменений
    assert by_id["fallen_angel"]["users"] == 2
    assert by_id["daydream"]["users"] == 1
    assert by_id["gta_vi"]["users"] == 1
    assert by_id["hell_sings"]["users"] == 1
    assert by_id["my_heart"]["users"] == 1
    assert by_id["silver_bloom"]["users"] == 1
    # total_users = 12, сумма по Select Menu = total_users
    assert cat["total_users"] == 12
    assert sum(t["users"] for t in cat["templates"]) == cat["total_users"]


async def test_catalog_usage_counts_installed_not_online(pg):
    """Счётчик = факт установки, а не факт публикации:
    offline/paused считаются; disabled и мёртвый OAuth — нет;
    смена шаблона переносит пользователя между счётчиками."""
    internal_router._usage_cache.update({"ts": 0.0, "data": None})
    await pdb.kv_set("invite_url", "https://discord.gg/test-invite")
    ins = """INSERT INTO presence.users
        (discord_id, username, access_token, template_id, enabled,
         status, session_at, paused_at, last_error)
        VALUES ($1, 'u', 'enc', $2, $3, $4, $5, $6, $7)"""
    now = datetime.now(UTC)
    # онлайн с сессией
    await pdb.execute(ins, "910000000000000001", "only_you", True, "active", now, None, None)
    # оффлайн: enabled, paused_at, session удалён — всё ещё установка
    await pdb.execute(ins, "910000000000000002", "only_you", True, "active", None,
                      now, None)
    # offline grace / pending без сессии
    await pdb.execute(ins, "910000000000000003", "daydream", True, "pending", None,
                      now, None)
    # мёртвый OAuth: error + no_access_token — доступ отозван, не считаем
    await pdb.execute(ins, "910000000000000004", "daydream", True, "error", None,
                      None, "no_access_token")
    # http_400-парковка: error, но last_error не OAuth — установка есть
    await pdb.execute(ins, "910000000000000005", "fallen_angel", True, "error", now,
                      None, "http_400: code=50035")
    # disabled — удалено
    await pdb.execute(ins, "910000000000000006", "fallen_angel", False, "disabled",
                      None, None, None)
    # смена шаблона: был only_you → стал silver_bloom
    await pdb.execute(ins, "910000000000000007", "silver_bloom", True, "active", now,
                      None, None)

    cat = await internal_router.get_catalog()
    by_id = {t["id"]: t for t in cat["templates"]}
    assert by_id["only_you"]["users"] == 2      # онлайн + оффлайн
    assert by_id["daydream"]["users"] == 1      # pending; oauth-dead исключён
    assert by_id["fallen_angel"]["users"] == 1  # http_400 считается; disabled нет
    assert by_id["silver_bloom"]["users"] == 1  # смена шаблона
    assert cat["total_users"] == 5
    assert sum(t["users"] for t in cat["templates"]) == cat["total_users"]


async def test_presence_state_pause_resume_timer(pg, monkeypatch):
    """Offline → сессия удаляется и ставится paused_at; online → пауза
    закрывается в paused_seconds и publish сдвигает timestamps.start
    на длительность оффлайна — elapsed считает только online-время."""
    captured: dict = {}

    async def fake_headless(access, activity, session_token):
        captured["activity"] = activity
        return discord_api.HeadlessResult(
            ok=True, session_token="sess-1", status=200)

    async def fake_delete(access, session_token):
        captured["deleted"] = session_token
        return True

    _mock_discord(monkeypatch, DID_A)
    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)

    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, template_id, enabled, status)
           VALUES ($1, 'u', $2, NULL, false, 'pending')""",
        DID_A, crypto.encrypt("at-pause"),
    )
    await internal_router.publish(
        PublishBody(discord_id=DID_A, template_id="only_you"))
    row = await pdb.fetch_one(
        "SELECT session_token, timer_started_at FROM presence.users "
        "WHERE discord_id=$1", DID_A)
    assert row["session_token"] is not None
    start_online = int(captured["activity"]["timestamps"]["start"]) // 1000

    # Оффлайн: пауза фиксируется, headless-сессия удаляется.
    await internal_router._apply_online_state(DID_A, False)
    row = await pdb.fetch_one(
        "SELECT paused_at, session_token FROM presence.users "
        "WHERE discord_id=$1", DID_A)
    assert row["paused_at"] is not None
    assert row["session_token"] is None
    assert captured.get("deleted") == "sess-1"

    # Минуты оффлайна «проходят»: отматываем paused_at на 10 минут.
    await pdb.execute(
        "UPDATE presence.users SET paused_at = now() - interval '10 minutes' "
        "WHERE discord_id=$1", DID_A)

    # Онлайн: пауза закрывается, publish репаблишит сессию.
    await internal_router._apply_online_state(DID_A, True, republish=True)
    row = await pdb.fetch_one(
        "SELECT paused_at, paused_seconds, session_token FROM presence.users "
        "WHERE discord_id=$1", DID_A)
    assert row["paused_at"] is None
    assert row["paused_seconds"] >= 590
    assert row["session_token"] is not None

    # timestamps.start сдвинулся вперёд на ~10 минут: Discord покажет
    # elapsed = online-время, а не полное время с установки.
    start_after = int(captured["activity"]["timestamps"]["start"]) // 1000
    assert 560 <= start_after - start_online <= 700


async def test_presence_state_duplicate_events(pg, monkeypatch):
    """Повторные offline/online события идемпотентны: пауза не
    начисляется дважды, дублей сессий нет, online при paused_at=NULL
    не трогает paused_seconds."""
    calls = {"headless": 0, "delete": 0}

    async def fake_headless(access, activity, session_token):
        calls["headless"] += 1
        return discord_api.HeadlessResult(
            ok=True, session_token=session_token or "sess-1", status=200)

    async def fake_delete(access, session_token):
        calls["delete"] += 1
        return True

    _mock_discord(monkeypatch, DID_A)
    monkeypatch.setattr(discord_api, "headless_session", fake_headless)
    monkeypatch.setattr(discord_api, "headless_delete", fake_delete)

    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, template_id, enabled, status)
           VALUES ($1, 'u', $2, NULL, false, 'pending')""",
        DID_A, crypto.encrypt("at-dup"),
    )
    await internal_router.publish(
        PublishBody(discord_id=DID_A, template_id="only_you"))

    # Двойной offline: paused_at ставится один раз, delete — один раз
    # (второй раз session_token уже NULL).
    await internal_router._apply_online_state(DID_A, False)
    await internal_router._apply_online_state(DID_A, False)
    row = await pdb.fetch_one(
        "SELECT paused_at, session_token FROM presence.users "
        "WHERE discord_id=$1", DID_A)
    assert row["paused_at"] is not None
    assert row["session_token"] is None
    assert calls["delete"] == 1

    # Online → закрытие паузы; повторный online не должен
    # доначислить paused_seconds (paused_at уже NULL).
    await pdb.execute(
        "UPDATE presence.users SET paused_at = now() - interval '5 minutes' "
        "WHERE discord_id=$1", DID_A)
    await internal_router._apply_online_state(DID_A, True, republish=True)
    row = await pdb.fetch_one(
        "SELECT paused_seconds FROM presence.users WHERE discord_id=$1",
        DID_A)
    first_ps = row["paused_seconds"]
    assert 280 <= first_ps <= 320

    await internal_router._apply_online_state(DID_A, True, republish=True)
    row = await pdb.fetch_one(
        "SELECT paused_seconds FROM presence.users WHERE discord_id=$1",
        DID_A)
    assert row["paused_seconds"] == first_ps
    # headless вызывался на каждый republish, но session_token
    # переиспользуется — дублей сессий на стороне Discord нет.
    assert calls["headless"] >= 3


# ---------------------------------------------------------------- reconnect (no_access_token)


async def test_user_state_needs_reauth_flag(pg):
    """needs_reauth=true только для enabled+error+no_access_token;
    http_403 и transient-ошибки флаг не ставят."""
    async def _insert(did, status, err):
        await pdb.execute(
            """INSERT INTO presence.users
                 (discord_id, username, access_token, template_id,
                  enabled, status, last_error)
               VALUES ($1, 'u', 'enc', 'only_you', true, $2, $3)""",
            did, status, err)

    await _insert(DID_A, "error", "no_access_token")
    await _insert(DID_B, "error", "http_403: code=40002")
    await _insert("333333333333333333", "error", None)
    await _insert("444444444444444444", "active", None)

    st = internal_router._user_state
    row_a = await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id=$1", DID_A)
    assert st(row_a)["needs_reauth"] is True
    row_b = await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id=$1", DID_B)
    assert st(row_b)["needs_reauth"] is False
    row_c = await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id=$1",
        "333333333333333333")
    assert st(row_c)["needs_reauth"] is False
    row_d = await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id=$1",
        "444444444444444444")
    assert st(row_d)["needs_reauth"] is False


async def test_reconnect_dead_oauth_restores_install(pg, monkeypatch):
    """Reconnect пользователя с no_access_token: токены обновляются,
    template_id/timer/паузы сохраняются, статус восстанавливается
    после успешной публикации, дублей нет."""
    calls: dict = {}
    _mock_discord(monkeypatch, DID_A, calls)
    started = datetime.now(UTC) - timedelta(hours=2)
    await pdb.execute(
        """INSERT INTO presence.users
             (discord_id, username, access_token, refresh_token,
              token_expires_at, scope, template_id, enabled, status,
              last_error, fail_count, timer_started_at, paused_seconds,
              last_installed_template_id)
           VALUES ($1, 'old', $2, $3, now() - interval '1 day',
                   'scope', 'only_you', true, 'error', 'no_access_token',
                   248, $4, 3600, 'only_you')""",
        DID_A,
        crypto.encrypt("at-dead"), crypto.encrypt("rt-dead"), started)

    state = await _mk_link(DID_A, "state-reconnect")
    resp = await auth_router.auth_callback(code="c", state=state, error=None)
    assert resp.status_code == 200
    assert calls.get("headless", 0) >= 1  # автопубликация после reauth

    row = await pdb.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id=$1", DID_A)
    # Настройки и таймер нетронуты
    assert row["template_id"] == "only_you"
    assert row["enabled"] is True
    assert row["timer_started_at"] == started
    assert row["paused_seconds"] == 3600
    assert row["last_installed_template_id"] == "only_you"
    # Токены обновлены, ошибка сброшена публикацией
    assert crypto.decrypt(row["access_token"]) == "at-" + DID_A
    assert row["status"] == "active"
    assert row["last_error"] is None
    assert row["fail_count"] == 0
    # Дубликатов нет — одна строка на discord_id
    n = await pdb.fetch_val(
        "SELECT count(*) FROM presence.users WHERE discord_id=$1", DID_A)
    assert n == 1
