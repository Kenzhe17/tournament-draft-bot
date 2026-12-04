"""SESSION 19 — Administration Hub: tier-модель, секции, fail-closed.

Покрывает: permission matrix (owner/admin/organizer/none),
guild-изоляцию выборок, отказы без sensitive-данных, лимиты
компонентов, custom_id-контракт и fail-closed коллекторы.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import admin_hub
from utils.design.custom_ids import parse_custom_id

# ----------------------------------------------------------------------
# Фейки Discord-объектов
# ----------------------------------------------------------------------

def _perms(admin: bool = False):
    return SimpleNamespace(administrator=admin)


def _member(uid: int, *, admin: bool = False, roles=()):
    return SimpleNamespace(id=uid, guild_permissions=_perms(admin),
                           roles=list(roles))


def _guild(gid: int = 100, owner_id: int = 1, roles=()):
    g = SimpleNamespace(id=gid, owner_id=owner_id, roles=list(roles),
                        owner=None)

    def _get_role(role_id):
        for r in g.roles:
            if getattr(r, "id", None) == role_id:
                return r
        return None

    g.get_role = _get_role
    return g


# ----------------------------------------------------------------------
# Tier-модель
# ----------------------------------------------------------------------

def test_tier_owner(monkeypatch):
    import config
    monkeypatch.setattr(config, "BOT_OWNER_ID", 42)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {42})
    assert admin_hub.resolve_tier(
        _member(42), _guild()) == admin_hub.TIER_OWNER


def test_tier_admin_by_permission(monkeypatch):
    import config
    monkeypatch.setattr(config, "BOT_OWNER_ID", 42)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())
    assert admin_hub.resolve_tier(
        _member(7, admin=True), _guild()) == admin_hub.TIER_ADMIN


def test_tier_admin_by_guild_owner(monkeypatch):
    import config
    monkeypatch.setattr(config, "BOT_OWNER_ID", 42)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())
    assert admin_hub.resolve_tier(
        _member(1), _guild(owner_id=1)) == admin_hub.TIER_ADMIN


def test_tier_admin_by_admin_ids(monkeypatch):
    import config
    monkeypatch.setattr(config, "BOT_OWNER_ID", 42)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {55})
    assert admin_hub.resolve_tier(
        _member(55), _guild()) == admin_hub.TIER_ADMIN


def test_tier_organizer_via_org_role(monkeypatch):
    import config
    monkeypatch.setattr(config, "BOT_OWNER_ID", 42)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())
    # Роль по имени "org" — не зависит от env ORG_*_ROLE_ID,
    # которые utils.permissions связывает при импорте.
    role = SimpleNamespace(id=900, name="org")
    guild = _guild(roles=[role])
    member = _member(10, roles=[role])
    assert admin_hub.resolve_tier(member, guild) == \
        admin_hub.TIER_ORGANIZER


def test_tier_none_regular_member(monkeypatch):
    import config
    monkeypatch.setattr(config, "BOT_OWNER_ID", 42)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())
    monkeypatch.setattr(config, "ORG_1_ROLE_ID", 0)
    monkeypatch.setattr(config, "ORG_2_ROLE_ID", 0)
    monkeypatch.setattr(config, "ORG_3_ROLE_ID", 0)
    assert admin_hub.resolve_tier(
        _member(10), _guild()) == admin_hub.TIER_NONE


def test_tier_none_on_error(monkeypatch):
    """Fail-closed: исключение внутри → TIER_NONE."""
    class _Bad:
        @property
        def id(self):
            raise RuntimeError("boom")
    assert admin_hub.resolve_tier(_Bad(), _guild()) == \
        admin_hub.TIER_NONE


# ----------------------------------------------------------------------
# Видимость разделов по tier
# ----------------------------------------------------------------------

def test_visible_sections_matrix():
    org_keys = {s.key for s in admin_hub.visible_sections(
        admin_hub.TIER_ORGANIZER)}
    admin_keys = {s.key for s in admin_hub.visible_sections(
        admin_hub.TIER_ADMIN)}
    owner_keys = {s.key for s in admin_hub.visible_sections(
        admin_hub.TIER_OWNER)}
    assert org_keys == {"participants", "tournaments",
                        "entertainment", "voice"}
    assert admin_keys == owner_keys == {s.key for s in
                                        admin_hub.SECTIONS}
    assert admin_hub.visible_sections(admin_hub.TIER_NONE) == []


def test_tier_ordering():
    assert admin_hub.tier_at_least(admin_hub.TIER_OWNER,
                                   admin_hub.TIER_ADMIN)
    assert not admin_hub.tier_at_least(admin_hub.TIER_ORGANIZER,
                                       admin_hub.TIER_ADMIN)
    assert admin_hub.tier_at_least(admin_hub.TIER_ADMIN,
                                   admin_hub.TIER_ORGANIZER)


# ----------------------------------------------------------------------
# custom_id контракт
# ----------------------------------------------------------------------

def test_hub_custom_id_roundtrip():
    from views.admin_hub_view import PICK_CUSTOM_ID
    parsed = parse_custom_id(PICK_CUSTOM_ID)
    assert parsed is not None
    assert parsed.namespace == "ahub"
    assert parsed.parts == ("pick",)


def test_foreign_custom_id_not_managed():
    from views.admin_hub_view import PICK_CUSTOM_ID  # noqa: F401
    assert parse_custom_id("legacy:button:1") is None
    assert parse_custom_id("ahub") is None


# ----------------------------------------------------------------------
# Авторизация callback (authorize)
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_authorize_dm_denied():
    from views.admin_hub_view import authorize
    ix = SimpleNamespace(guild=None, guild_id=None, user=None)
    assert await authorize(ix) is None


@pytest.mark.asyncio
async def test_authorize_member_fetch(monkeypatch):
    """Не- Member user → fetch_member; сбой → None (fail closed)."""
    import config
    monkeypatch.setattr(config, "BOT_OWNER_ID", 42)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())
    monkeypatch.setattr(config, "ORG_1_ROLE_ID", 0)
    monkeypatch.setattr(config, "ORG_2_ROLE_ID", 0)
    monkeypatch.setattr(config, "ORG_3_ROLE_ID", 0)
    from views.admin_hub_view import authorize

    guild = _guild()
    member = _member(7, admin=True)
    guild.fetch_member = AsyncMock(return_value=member)
    ix = SimpleNamespace(
        guild=guild, guild_id=100,
        user=SimpleNamespace(id=7))
    assert await authorize(ix) == admin_hub.TIER_ADMIN

    guild.fetch_member = AsyncMock(side_effect=Exception("nope"))
    ix2 = SimpleNamespace(
        guild=guild, guild_id=100,
        user=SimpleNamespace(id=8))
    assert await authorize(ix2) is None


# ----------------------------------------------------------------------
# build_section_card — tier-gating и сбор данных
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_section_card_denies_low_tier(monkeypatch):
    import config
    monkeypatch.setattr(config, "BOT_OWNER_ID", 42)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())
    monkeypatch.setattr(config, "ORG_1_ROLE_ID", 0)
    monkeypatch.setattr(config, "ORG_2_ROLE_ID", 0)
    monkeypatch.setattr(config, "ORG_3_ROLE_ID", 0)
    from views.admin_hub_view import build_section_card

    guild = _guild()
    member = _member(10)  # regular → TIER_NONE
    guild.fetch_member = AsyncMock(return_value=member)
    ix = SimpleNamespace(
        guild=guild, guild_id=100,
        user=SimpleNamespace(id=10), client=None)
    # economy требует admin — organizer тоже не должен пройти
    org_role = SimpleNamespace(id=1, name="org")
    guild2 = _guild(roles=[org_role])
    member2 = _member(11, roles=[org_role])
    guild2.fetch_member = AsyncMock(return_value=member2)
    ix2 = SimpleNamespace(
        guild=guild2, guild_id=100,
        user=SimpleNamespace(id=11), client=None)
    assert await build_section_card(ix, "economy") is None
    assert await build_section_card(ix2, "economy") is None
    # organizer видит tournaments
    monkeypatch.setattr(
        admin_hub, "collect_section",
        AsyncMock(return_value=["- ok"]))
    card = await build_section_card(ix2, "tournaments")
    assert card is not None


@pytest.mark.asyncio
async def test_section_card_unknown_key():
    from views.admin_hub_view import build_section_card
    member = _member(1, admin=True)
    g = _guild()
    g.fetch_member = AsyncMock(return_value=member)
    ix = SimpleNamespace(guild=g, guild_id=100,
                         user=SimpleNamespace(id=1), client=None)
    assert await build_section_card(ix, "nope") is None


# ----------------------------------------------------------------------
# Коллекторы — fail closed
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_collect_section_fail_closed(monkeypatch):
    """Падение коллектора → явная строка, не исключение."""
    async def _boom(bot, guild):
        raise RuntimeError("store down")
    monkeypatch.setitem(admin_hub._COLLECTORS, "collect_system", _boom)
    lines = await admin_hub.collect_section(
        None, _guild(), "system")
    assert lines and "недоступен" in lines[0]


@pytest.mark.asyncio
async def test_collect_economy_guild_isolation(monkeypatch):
    """Pending-операции чужих guild не попадают в счётчики."""
    gid = 100
    ops = [
        {"guild_id": gid, "status": "pending"},
        {"guild_id": gid, "status": "pending"},
        {"guild_id": gid, "status": "review"},
        {"guild_id": 999, "status": "pending"},
        {"guild_id": 999, "status": "done"},
    ]

    class _Store:
        async def pending(self, include_review=False, guild_id=None):
            # Эмулирует SQL-фильтр guild_id authoritative store.
            return [o for o in ops
                    if guild_id is None
                    or int(o.get("guild_id") or 0) == int(guild_id)]

    import storage.shop_purchase_ops_store as ops_mod
    monkeypatch.setattr(
        ops_mod, "purchase_ops_store", _Store())

    # Остальные источники economy уроняем — _safe их изолирует.
    import storage.item_reservations as ir
    async def _rev_fail(limit=200, guild_id=None):
        raise RuntimeError("no db")
    monkeypatch.setattr(ir, "pending_reviews", _rev_fail)

    import storage.admin_config_store as acs
    async def _audit_fail(**kw):
        raise RuntimeError("no db")
    monkeypatch.setattr(acs, "list_audit", _audit_fail)

    lines = await admin_hub.collect_economy(None, _guild(gid=gid))
    joined = "\n".join(lines)
    # Только 2 pending + 1 review этого guild (3 ops из 5).
    assert "`pending`=2" in joined
    assert "`review`=1" in joined
    assert "`done`" not in joined


@pytest.mark.asyncio
async def test_collect_settings_no_secret_values(monkeypatch):
    """Вывод настроек не содержит значений не-флаг ключей."""
    import config
    monkeypatch.setattr(config, "BOT_OWNER_ID", 0)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())

    class _Svc:
        async def get(self, gid, key):
            return key != "migration.operations_enabled"

    import services.settings_service as ss
    monkeypatch.setattr(ss, "settings_service", _Svc())

    lines = await admin_hub.collect_settings(None, _guild())
    joined = "\n".join(lines)
    # Только имена feature-ключей и счётчики модулей — без
    # сериализованных значений economy/reputation/json.
    assert "economy.max_balance" not in joined or "`" in joined
    assert "secret" not in joined.lower()
    assert "token" not in joined.lower()
    assert "Migration gate" in joined


# ----------------------------------------------------------------------
# Компонентные лимиты
# ----------------------------------------------------------------------

def test_select_options_within_limit():
    from views.admin_hub_view import section_options
    opts = section_options()
    assert 0 < len(opts) <= 25
    assert len({o.value for o in opts}) == len(opts)


def test_hub_card_component_limits():
    """Discord: ≤5 ActionRow, ≤25 components на сообщении."""
    from views.admin_hub_view import build_hub_card
    card = build_hub_card()
    total_items = 0
    action_rows = 0

    def _walk(node):
        nonlocal total_items, action_rows
        for child in getattr(node, "children", []) or []:
            total_items += 1
            if child.__class__.__name__ == "ActionRow":
                action_rows += 1
            _walk(child)

    _walk(card)
    assert action_rows <= 5
    assert total_items <= 25


def test_persistent_view_custom_ids():
    from views.admin_hub_view import PICK_CUSTOM_ID, AdminHubPersistentView
    view = AdminHubPersistentView()
    ids = [getattr(i, "custom_id", None)
           for i in view.children]
    assert PICK_CUSTOM_ID in ids
