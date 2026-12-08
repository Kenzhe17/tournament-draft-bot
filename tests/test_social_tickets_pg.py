"""D8 ticket system: real PostgreSQL store + config-gated activation.

Покрывает: install_schema (sql/social_tickets.sql), reserve/transition/
claim CAS, audit events, one-active-per-owner, policy permitted(),
config gating ensure_service (без настроек — fail-closed, без
угадывания ID).
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest
import pytest_asyncio

os.environ.setdefault(
    "DATABASE_URL", "postgresql://unused:unused@localhost/unused"
)

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

from storage import db as dbmod  # noqa: E402
from storage import ui_bindings_store as bindings  # noqa: E402
from services.social_ticket_store import (  # noqa: E402
    TicketStore,
    install_schema,
)
import services.social_ticket_store as ticket_store_mod  # noqa: E402
from services.social_ticket_policy import (  # noqa: E402
    Config,
    permitted,
    reason,
    transcript,
)
from cogs import social_tickets  # noqa: E402

pytestmark = pytest.mark.asyncio

GID = 1196165488565289012
UID = 555000111222333


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_tickets")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture(scope="module")
def patched(pg_uri):
    mp = pytest.MonkeyPatch()
    mp.setattr(dbmod, "DATABASE_URL", pg_uri)
    mp.setattr(dbmod, "_pool", None)
    yield
    mp.undo()


@pytest_asyncio.fixture(autouse=True)
async def clean(patched):
    pool = await dbmod.get_pool()
    ticket_store_mod._ddl_done = False
    await install_schema(pool)
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM social_ticket_events")
        await conn.execute("DELETE FROM social_tickets")
        await bindings.install_schema()
        await conn.execute(
            "DELETE FROM ui_panel_bindings WHERE guild_id=$1", GID)
    social_tickets._services.clear()
    yield
    social_tickets._services.clear()
    ticket_store_mod._ddl_done = False
    await dbmod.close_pool()


async def _mkstore() -> TicketStore:
    return TicketStore(await dbmod.get_pool())


# ---------------------------------------------------------------- store


async def test_schema_idempotent_and_reserve():
    pool = await dbmod.get_pool()
    await install_schema(pool)  # повтор — no-op
    store = await _mkstore()
    r = await store.reserve(GID, UID, "не работает магазин")
    assert r["state"] == "creating"
    assert r["guild_id"] == GID and r["owner_id"] == UID


async def test_one_active_ticket_per_owner():
    store = await _mkstore()
    r1 = await store.reserve(GID, UID, "первый")
    assert r1 is not None
    # Второй reserve — конфликт unique index → None, без исключения.
    r2 = await store.reserve(GID, UID, "второй")
    assert r2 is None
    active = await store.active(GID, UID)
    assert active["id"] == r1["id"]
    # Другой владелец — свой тикет.
    r3 = await store.reserve(GID, UID + 1, "чужой")
    assert r3 is not None


async def test_transition_lifecycle_and_audit():
    store = await _mkstore()
    r = await store.reserve(GID, UID, "причина")
    opened = await store.transition(r, UID, "creating", "open")
    assert opened["state"] == "open"
    # Недопустимый переход — ValueError, состояние не меняется.
    with pytest.raises(ValueError):
        await store.transition(opened, UID, "open", "open")
    with pytest.raises(ValueError):
        await store.transition(opened, UID, "open", "closed")
    # Audit: reserve + creating→open.
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        actions = await conn.fetch(
            "SELECT action FROM social_ticket_events "
            "WHERE ticket_id=$1 ORDER BY id", r["id"])
    assert [a["action"] for a in actions] == ["reserve", "open"]


async def test_claim_cas_single_winner():
    store = await _mkstore()
    r = await store.reserve(GID, UID, "причина")
    r = await store.transition(r, UID, "creating", "open")
    staff1, staff2 = UID + 10, UID + 20
    w1, w2 = await asyncio.gather(
        store.claim(r, staff1), store.claim(r, staff2))
    winners = [w for w in (w1, w2) if w]
    assert len(winners) == 1
    # unclaim — CAS по claimed_by из snapshot'а row: устаревшая
    # копия не может освободить чужой claim. Авторизация actor'а —
    # на уровне TicketService.execute (claimed_by == m.id).
    claimed = winners[0]
    claimer = claimed["claimed_by"]
    stale = {k: claimed[k] for k in claimed.keys()}
    stale["claimed_by"] = None  # snapshot до claim — CAS не пройдёт
    rel = await store.claim(stale, staff2, release=True)
    assert rel is None
    ok = await store.claim(claimed, claimer, release=True)
    assert ok is not None and ok["claimed_by"] is None
    # Финальное состояние в БД.
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT claimed_by FROM social_tickets WHERE id=$1",
            claimed["id"])
    assert row["claimed_by"] is None


# ---------------------------------------------------------------- policy


async def test_policy_permitted_matrix():
    assert permitted("claim", "open", staff=True) is True
    assert permitted("claim", "open", staff=True, claimed=True) is False
    assert permitted("claim", "closed", staff=True) is False
    assert permitted("close", "open", owner=True) is True
    assert permitted("close", "open") is False
    assert permitted("reopen", "closed", staff=True) is True
    assert permitted("reopen", "open", staff=True) is False
    assert permitted("bogus", "open", owner=True, staff=True) is False


async def test_config_validation():
    with pytest.raises(ValueError):
        Config(guild_id=GID, category_id=0, log_channel_id=1,
               staff_ids=(2,))
    with pytest.raises(ValueError):
        Config(guild_id=GID, category_id=1, log_channel_id=2,
               staff_ids=())
    with pytest.raises(ValueError):
        # Пересечение id — коллизия.
        Config(guild_id=1, category_id=2, log_channel_id=2,
               staff_ids=(3,))
    ok = Config(guild_id=GID, category_id=10, log_channel_id=20,
                staff_ids=(30,))
    assert ok.staff_ids == (30,)


async def test_reason_and_transcript_safety():
    with pytest.raises(ValueError):
        reason("   ")
    with pytest.raises(ValueError):
        reason("x" * 1001)
    assert reason("  ok  ") == "ok"
    html = transcript(7, [{
        "author": "<script>alert(1)</script>",
        "timestamp": "t",
        "content": "<b>bold</b>",
        "attachments": [{"name": "a<b>.png", "size": 3}],
    }])
    text = html.decode()
    assert "<script>" not in text and "&lt;script&gt;" in text
    assert "&lt;b&gt;bold&lt;/b&gt;" in text


# ---------------------------------------------------------------- gating


async def test_ensure_service_not_configured_without_settings():
    """Без discord.ticket_* настроек — fail-closed, сервис не создан."""
    fake_bot = SimpleNamespace(add_view=lambda v: None)
    guild = SimpleNamespace(id=GID)
    status = await social_tickets.ensure_service(fake_bot, guild)
    assert status == "not_configured"
    assert GID not in social_tickets._services


async def test_ensure_service_no_panel_binding(monkeypatch):
    """Настройки заданы, но карточка ticket_panel не опубликована —
    сервис не создаётся (panel binding required)."""
    import services.discord_cfg as discord_cfg

    monkeypatch.setattr(
        discord_cfg, "channel_id",
        lambda gid, key, default=0: {
            "discord.ticket_category_id": 111,
            "discord.ticket_log_channel_id": 222,
        }.get(key, default))
    monkeypatch.setattr(
        discord_cfg, "role_ids",
        lambda gid, key, default=None: [333])
    fake_bot = SimpleNamespace(add_view=lambda v: None)
    guild = SimpleNamespace(id=GID)
    status = await social_tickets.ensure_service(fake_bot, guild)
    assert status == "no_panel_binding"


async def test_ensure_service_enabled_with_binding(monkeypatch):
    """Полная конфигурация + активная привязка → сервис создан,
    views зарегистрированы, ticket_panel_view отдаёт panel view."""
    import services.discord_cfg as discord_cfg

    monkeypatch.setattr(
        discord_cfg, "channel_id",
        lambda gid, key, default=0: {
            "discord.ticket_category_id": 111,
            "discord.ticket_log_channel_id": 222,
        }.get(key, default))
    monkeypatch.setattr(
        discord_cfg, "role_ids",
        lambda gid, key, default=None: [333])
    pool = await dbmod.get_pool()
    await bindings.bind(GID, "ticket_panel", 444, 555,
                        expected_generation=0)
    views = []
    checked = []
    async def verified_config(self, guild):
        checked.append(guild.id)
    monkeypatch.setattr(social_tickets.TicketService, "config_objects", verified_config)
    fake_bot = SimpleNamespace(add_view=views.append)
    guild = SimpleNamespace(id=GID)
    status = await social_tickets.ensure_service(fake_bot, guild)
    assert checked == [GID]
    assert status == "enabled"
    service = social_tickets._services[GID]
    assert service.panel_channel_id == 444
    assert service.panel_message_id == 555
    assert len(views) == 2  # panel + row views
    view, reason = social_tickets.ticket_panel_view(guild, 444)
    assert view is not None and reason is None
    # Повторный ensure — идемпотентен.
    assert await social_tickets.ensure_service(fake_bot, guild) == "exists"
    assert len(views) == 2


async def test_service_restore_rejects_unverified_archive(monkeypatch):
    import services.discord_cfg as discord_cfg
    monkeypatch.setattr(discord_cfg, "channel_id", lambda gid, key, default=0:
                        {"discord.ticket_category_id": 111, "discord.ticket_log_channel_id": 222}.get(key, default))
    monkeypatch.setattr(discord_cfg, "role_ids", lambda *a, **k: [333])
    await bindings.bind(GID, "ticket_panel", 444, 555, expected_generation=0)
    async def denied(self, guild):
        raise PermissionError("archive ACL")
    monkeypatch.setattr(social_tickets.TicketService, "config_objects", denied)
    views = []
    with pytest.raises(PermissionError, match="archive ACL"):
        await social_tickets.ensure_service(SimpleNamespace(add_view=views.append), SimpleNamespace(id=GID))
    assert not views and GID not in social_tickets._services


async def test_illustrated_ticket_uses_real_create_control(monkeypatch):
    import discord
    service = SimpleNamespace()
    monkeypatch.setitem(social_tickets._services, GID, service)
    view, reason = social_tickets.ticket_panel_view(SimpleNamespace(id=GID), 444,
                                                     thumb="attachment://ticket.webp")
    assert reason is None and isinstance(view, discord.ui.LayoutView)
    payload = str(view.to_components())
    assert "rz3:ticket:v1:create" in payload
    assert "attachment://ticket.webp" in payload
    assert "Создать тикет" in payload
