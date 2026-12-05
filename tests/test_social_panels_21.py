"""SESSION 21 completion-pass tests: panels, role self-assign,
channel routing, app emoji provider, pending-op tri-state.

Моки Discord-объектов; PG не требуется (store-уровень покрыт
в test_financial_ui_21 / test_case_store*).
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


# ---------------------------------------------------------------------------
# Panels — спецификация 8 карточек / 6 kinds здесь
# ---------------------------------------------------------------------------

def test_panel_specs_cover_approved_set():
    from services import social_panels as sp

    keys = {s.key for s in sp.all_specs()}
    assert keys == {
        "profile", "economy", "social",
        "shop", "collection", "role",
    }
    kinds = [s.kind for s in sp.all_specs()]
    assert len(kinds) == len(set(kinds))  # независимые bindings
    # profile/economy/social → #профиль; shop/collection → #магазин
    by_key = {s.key: s for s in sp.all_specs()}
    assert by_key["profile"].route == "profile"
    assert by_key["economy"].route == "profile"
    assert by_key["social"].route == "profile"
    assert by_key["shop"].route == "shop"
    assert by_key["collection"].route == "shop"
    assert by_key["role"].route == "roles"
    # role panel — без select (кнопки DynamicItem)
    assert by_key["role"].select_id is None
    for k in ("profile", "economy", "social", "shop", "collection"):
        assert by_key[k].select_id


def test_legacy_world_panel_not_publishable():
    from services import social_panels as sp

    assert "world" not in {s.key for s in sp.all_specs()}
    legacy = {s.key: s for s in sp.legacy_specs()}
    assert legacy["world"].kind == "world_panel"
    # legacy kind не пересекается с новыми kinds
    new_kinds = {s.kind for s in sp.all_specs()}
    assert "world_panel" not in new_kinds


def test_panel_select_ids_unique():
    from services import social_panels as sp

    ids = [s.select_id for s in sp.all_specs() if s.select_id]
    assert len(ids) == len(set(ids))


def test_panel_body_profile_has_weekly_previews():
    from services import social_panels as sp

    spec = sp.panel_spec("profile")
    data = {
        "community": {"players": 5, "matches": 12},
        "weekly": {
            "elo": [{"rank": 1, "name": "A", "metric": 30}],
            "ult_elo": [],
            "xp": [{"rank": 1, "name": "B", "metric": 100}],
        },
    }
    body = "\n".join(sp._panel_body(spec, data))
    assert "player profile" in body
    assert "5" in body and "12" in body
    assert "Classic" in body and "XP" in body


def test_panel_body_social_uses_social_services():
    from services import social_panels as sp

    spec = sp.panel_spec("social")
    data = {
        "social": {"marriages": 2, "rep_users": 7},
        "weekly": {"rep": [{"rank": 1, "name": "R", "metric": 5}]},
    }
    body = "\n".join(sp._panel_body(spec, data))
    assert "social" in body.lower()
    assert "Браков" in body or "2" in body


# ---------------------------------------------------------------------------
# Role Selection — fail closed
# ---------------------------------------------------------------------------

def _fake_member(uid=42):
    m = MagicMock()
    m.id = uid
    m.bot = False
    m.roles = []
    m.add_roles = AsyncMock()
    m.remove_roles = AsyncMock()
    return m


def _fake_guild(roles=None, members=None):
    members = members if members is not None else {42: _fake_member()}
    guild = MagicMock()
    guild.id = 123
    guild.get_role.side_effect = (
        lambda rid: (roles or {}).get(rid))
    guild.get_member.side_effect = (
        lambda uid: members.get(uid))
    guild.fetch_member = AsyncMock(
        side_effect=lambda uid: members.get(uid))
    guild.me = SimpleNamespace(
        top_role=SimpleNamespace(__gt__=lambda s, o: True),
        guild_permissions=SimpleNamespace(manage_roles=True),
    )
    return guild


def _fake_interaction(guild):
    inter = MagicMock()
    inter.guild = guild
    inter.guild_id = int(guild.id)
    inter.user = SimpleNamespace(id=42, display_name="U", bot=False)
    return inter


@pytest.mark.asyncio
async def test_role_toggle_missing_allowlist_fails_closed(
        monkeypatch):
    from services import role_selection as rs

    async def _empty(gid):
        return []
    monkeypatch.setattr(rs, "allowlist", _empty)
    role = SimpleNamespace(
        id=9, name="vip", managed=False, is_default=lambda: False,
        permissions=SimpleNamespace(**{
            p: False for p in (
                "administrator", "manage_guild", "manage_roles",
                "manage_channels", "manage_webhooks", "manage_messages",
                "manage_nicknames", "manage_emojis", "manage_events",
                "moderate_members", "mention_everyone",
                "ban_members", "kick_members", "view_audit_log",
                "priority_speaker", "stream", "mute_members",
                "deafen_members", "move_members")}))
    guild = _fake_guild(roles={9: role})
    inter = _fake_interaction(guild)
    changed, msg = await rs.toggle_role(inter, 9)
    assert changed is False
    assert "не доступна" in msg or "не найден" in msg.lower() \
        or "недоступна" in msg.lower()


@pytest.mark.asyncio
async def test_role_toggle_dangerous_role_rejected(monkeypatch):
    from services import role_selection as rs

    async def _allow(gid):
        return [{"role_id": 9, "label": "Admin", "description": ""}]
    monkeypatch.setattr(rs, "allowlist", _allow)
    perms = {p: False for p in (
        "administrator", "manage_guild", "manage_roles",
        "manage_channels", "manage_webhooks", "manage_messages",
        "manage_nicknames", "manage_emojis", "manage_events",
        "moderate_members", "mention_everyone", "ban_members",
        "kick_members", "view_audit_log", "priority_speaker",
        "stream", "mute_members", "deafen_members", "move_members")}
    perms["administrator"] = True
    role = MagicMock()
    role.id = 9
    role.name = "admin"
    role.managed = False
    role.is_default.return_value = False
    role.permissions = SimpleNamespace(**perms)
    guild = _fake_guild(roles={9: role})
    inter = _fake_interaction(guild)
    changed, msg = await rs.toggle_role(inter, 9)
    assert changed is False
    assert "недоступна" in msg


@pytest.mark.asyncio
async def test_role_toggle_happy_path(monkeypatch):
    from services import role_selection as rs

    async def _allow(gid):
        return [{"role_id": 9, "label": "VIP", "description": ""}]
    monkeypatch.setattr(rs, "allowlist", _allow)
    perms = {p: False for p in (
        "administrator", "manage_guild", "manage_roles",
        "manage_channels", "manage_webhooks", "manage_messages",
        "manage_nicknames", "manage_emojis", "manage_events",
        "moderate_members", "mention_everyone", "ban_members",
        "kick_members", "view_audit_log", "priority_speaker",
        "stream", "mute_members", "deafen_members",
        "move_members")}
    role = MagicMock()
    role.id = 9
    role.name = "vip"
    role.managed = False
    role.is_default.return_value = False
    role.permissions = SimpleNamespace(**perms)
    role.__ge__.return_value = False  # ниже top_role бота
    member = _fake_member()
    guild = _fake_guild(roles={9: role}, members={42: member})
    inter = _fake_interaction(guild)
    changed, msg = await rs.toggle_role(inter, 9)
    assert changed is True
    member.add_roles.assert_awaited_once()


# ---------------------------------------------------------------------------
# Channel routing — fail closed
# ---------------------------------------------------------------------------

def _guild_no_channels():
    guild = MagicMock()
    guild.id = 55
    guild.text_channels = []
    guild.get_channel.return_value = None
    guild.fetch_channel = AsyncMock(side_effect=Exception("nf"))
    return guild


@pytest.mark.asyncio
async def test_resolve_route_fail_closed(monkeypatch):
    from services import channel_routing as cr

    guild = _guild_no_channels()
    ch = await cr.resolve_route(guild, "profile")
    assert ch is None  # нет настроенного ID и канала по имени


@pytest.mark.asyncio
async def test_resolve_route_by_name(monkeypatch):
    from services import channel_routing as cr

    ch = MagicMock(spec=__import__("discord").TextChannel)
    ch.name = "профиль"
    guild = _guild_no_channels()
    guild.text_channels = [ch]
    got = await cr.resolve_route(guild, "profile")
    assert got is ch


def test_route_matrix_covers_spec():
    from services.channel_routing import route_matrix

    keys = {r["key"] for r in route_matrix()}
    assert keys == {
        "info", "social", "games", "recruitment",
        "profile", "shop", "roles", "squad"}


# ---------------------------------------------------------------------------
# Application Emoji provider
# ---------------------------------------------------------------------------

def _emoji(name, eid, animated=False):
    return SimpleNamespace(name=name, id=eid, animated=animated)


@pytest.mark.asyncio
async def test_app_emoji_warm_and_get():
    from services import app_emoji_provider as prov

    prov.reset()
    client = MagicMock()
    client.fetch_application_emojis = AsyncMock(return_value=[
        _emoji("rz_coin", 123456789012345678, False),
        _emoji("bad name!", 123456789012345678),   # invalid → dropped
        _emoji("rz_case", 123456789012345679, True),
    ])
    count = await prov.warm(client)
    assert count == 2
    e = prov.get("rz_coin")
    assert e is not None and e.id == 123456789012345678
    assert prov.get("rz_missing") is None
    prov.reset()


@pytest.mark.asyncio
async def test_app_emoji_warm_failure_safe():
    from services import app_emoji_provider as prov

    prov.reset()
    client = MagicMock()
    client.fetch_application_emojis = AsyncMock(
        side_effect=Exception("api down"))
    count = await prov.warm(client)
    assert count == 0
    assert prov.get("rz_coin") is None
    prov.reset()


@pytest.mark.asyncio
async def test_app_emoji_bounded_refresh():
    from services import app_emoji_provider as prov

    prov.reset()
    client = MagicMock()
    client.fetch_application_emojis = AsyncMock(return_value=[
        _emoji("rz_x", 123456789012345680)])
    await prov.warm(client)
    # Сразу после warm — TTL не истёк → refresh пропускается.
    assert await prov.maybe_refresh(client) is False
    prov.reset()


@pytest.mark.asyncio
async def test_app_emoji_refresh_throttles_failures():
    """Сбойный fetch тоже занимает TTL-слот — нет retry-storm."""
    from services import app_emoji_provider as prov

    prov.reset()
    client = MagicMock()
    client.fetch_application_emojis = AsyncMock(
        side_effect=Exception("down"))
    assert await prov.maybe_refresh(client) is False
    # Повторный вызов в пределах TTL — попытка НЕ повторяется.
    assert await prov.maybe_refresh(client) is False
    assert client.fetch_application_emojis.await_count == 1
    prov.reset()


def test_rz_resolution_uses_app_emoji(monkeypatch):
    """resolve_rz_emoji: app emoji → custom PartialEmoji text,
    без guild.emojis."""
    import utils.design.emojis as E
    from services import app_emoji_provider as prov

    prov.reset()
    prov._store([_emoji("rz_wallet", 123456789012345681)])
    try:
        res = E.resolve_rz_emoji("wallet")
        assert res.custom is True
        assert res.source == "app_emoji"
        assert res.discord_name == "rz_wallet"
        assert "<:rz_wallet:123456789012345681>" == res.text
        # guild без этого emoji — app emoji всё равно резолвится.
        guild = MagicMock()
        guild.emojis = []
        res2 = E.resolve_rz_emoji("wallet", guild=guild)
        assert res2.custom is True
        # emoji_component → PartialEmoji для кнопок/selects.
        comp = E.emoji_component("rz_wallet", guild=guild)
        assert comp is not None
        assert getattr(comp, "name", None) == "rz_wallet"
    finally:
        prov.reset()


def test_rz_resolution_fallback_when_no_app_emoji():
    import utils.design.emojis as E
    from services import app_emoji_provider as prov

    prov.reset()
    res = E.resolve_rz_emoji("wallet")
    # Нет override и app emoji → unicode fallback spec.
    spec = E.RZ_EMOJI_SPECS.get("rz_wallet") or \
        E.RZ_EMOJI_SPECS.get(E._RZ_ALIASES.get("wallet", ""))
    assert spec is not None
    assert res.text == spec.fallback or res.custom is False
    prov.reset()


# ---------------------------------------------------------------------------
# pending_for — bounded tri-state lookup (JSON store path)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_pending_for_json_store(monkeypatch):
    from storage.shop_purchase_ops_store import (
        ShopPurchaseOpsStore, PENDING_STATUSES)

    store = ShopPurchaseOpsStore()
    store._use_db = False
    store._json_ops["op1"] = {
        "op_id": "op1", "guild_id": 1, "user_id": 2,
        "kind": "case", "item_id": "c1", "status": "charged",
        "payload": {"case_id": "c1"},
    }
    op = await store.pending_for(1, 2, "case", "c1")
    assert op is not None and op["op_id"] == "op1"
    # Другой кейс — нет.
    assert await store.pending_for(1, 2, "case", "c2") is None
    # Терминальный статус не считается unresolved.
    store._json_ops["op1"]["status"] = "done"
    assert await store.pending_for(1, 2, "case", "c1") is None
    # review включается только с include_review.
    store._json_ops["op1"]["status"] = "review"
    assert await store.pending_for(
        1, 2, "case", "c1", include_review=True) is not None
    assert await store.pending_for(
        1, 2, "case", "c1", include_review=False) is None


@pytest.mark.asyncio
async def test_pending_case_op_tri_state(monkeypatch):
    from services import shop_purchase_service as svc

    # none
    async def _none(*a, **k):
        return None
    monkeypatch.setattr(
        svc.purchase_ops_store, "pending_for", _none)
    assert await svc._pending_case_op(1, 2, "c") == ("none", None, None)

    # unresolved + review distinction
    async def _rev(*a, **k):
        return {"op_id": "o9", "status": "review"}
    monkeypatch.setattr(
        svc.purchase_ops_store, "pending_for", _rev)
    st, oid, ostat = await svc._pending_case_op(1, 2, "c")
    assert (st, oid, ostat) == ("unresolved", "o9", "review")

    # unavailable — store exception
    async def _boom(*a, **k):
        raise RuntimeError("pg down")
    monkeypatch.setattr(
        svc.purchase_ops_store, "pending_for", _boom)
    assert await svc._pending_case_op(1, 2, "c") == (
        "unavailable", None, None)
