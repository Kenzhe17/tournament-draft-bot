"""D8 permanent panels: slots, publishers, ratings, stores.

Real PostgreSQL через pgserver (как test_social_panels).
Discord-слой замокан: channel/guild/bot — простые фейки.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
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
from services import d8_panels, ratings_board  # noqa: E402
from services import profile_settings  # noqa: E402

pytestmark = pytest.mark.asyncio

GID = 1196165488565289012
CID = 555000111222333444
RID = 555000111222333445
ROLES_CID = 555000111222333446
CHAT_CID = 555000111222333447
MID = 999000111222333444
UID = 777000111222333444


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_d8_panels")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture(autouse=True)
async def pg(pg_uri, monkeypatch):
    monkeypatch.setattr(dbmod, "DATABASE_URL", pg_uri)
    monkeypatch.setattr(dbmod, "_pool", None)
    await bindings.install_schema()
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute("TRUNCATE ui_panel_bindings")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS reputation_transactions ("
            " id BIGSERIAL PRIMARY KEY, guild_id BIGINT NOT NULL,"
            " user_id BIGINT NOT NULL, source TEXT NOT NULL,"
            " amount INTEGER NOT NULL, actor_user_id BIGINT NOT NULL DEFAULT 0,"
            " subject_user_id BIGINT NOT NULL DEFAULT 0,"
            " event_key TEXT NOT NULL UNIQUE,"
            " created_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        await conn.execute("DELETE FROM reputation_transactions")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS banner_voice_daily ("
            " guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,"
            " day DATE NOT NULL, seconds INTEGER NOT NULL DEFAULT 0,"
            " PRIMARY KEY (guild_id, user_id, day))"
        )
        await conn.execute("DELETE FROM banner_voice_daily")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS panel_message_daily ("
            " guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,"
            " day DATE NOT NULL, count INTEGER NOT NULL DEFAULT 0,"
            " PRIMARY KEY (guild_id, user_id, day))"
        )
        await conn.execute("DELETE FROM panel_message_daily")
    yield
    await dbmod.close_pool()


# ---------------------------------------------------------------- slots


async def test_all_slots_registered():
    expected = {
        "info", "roles", "profile_hub", "shop_hub", "ticket_hub",
        "ratings_rep", "ratings_voice", "ratings_msgs", "org",
    }
    assert expected <= set(d8_panels.ALL_SLOTS)
    for slot in ("ratings_rep", "ratings_voice", "ratings_msgs"):
        assert d8_panels.PANEL_BUILDERS[slot]["route"] == "ratings"
    assert d8_panels.PANEL_BUILDERS["org"]["route"] == "org"


# ---------------------------------------------------------------- roles card


def _guild(*, description="Сообщество тестовое", booster=False):
    role = SimpleNamespace(id=1207709399016013887, name="Бустер")
    return SimpleNamespace(
        id=GID,
        description=description,
        get_member=lambda uid: SimpleNamespace(id=uid, display_name="T"),
        get_role=lambda rid: role if booster else None,
    )


def _collect_selects(view):
    """Select-компоненты LayoutView — to_components отдаёт dict-дерево."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            cid = node.get("custom_id") or ""
            if str(cid).startswith("rz3:roles:"):
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                walk(v)
        else:
            cid = getattr(node, "custom_id", "") or ""
            if str(cid).startswith("rz3:roles:"):
                found.append(node)
            for attr in ("children", "items", "components"):
                val = getattr(node, attr, None)
                if callable(val):
                    try:
                        val = val()
                    except Exception:
                        continue
                if isinstance(val, (list, tuple, dict)):
                    walk(val)

    walk(view.to_components())
    return found


def _is_disabled(item) -> bool:
    if isinstance(item, dict):
        return item.get("disabled") is True
    return getattr(item, "disabled", None) is True


async def test_roles_view_selects_disabled():
    view, reason = await d8_panels.build_slot_view(
        "roles", _guild(), CID)
    assert reason is None and view is not None
    selects = _collect_selects(view)
    assert len(selects) == 2  # цвет + уведомления; бустер-роли нет на guild
    assert all(_is_disabled(s) for s in selects)


async def test_roles_view_booster_select_when_role_exists():
    """I8.8: booster-секция — 5 эксклюзивных ЦВЕТОВЫХ ролей бустера.
    Без настроенного discord.role_map опций нет → секция не рендерится,
    селекты остаются disabled (owner freeze)."""
    view, reason = await d8_panels.build_slot_view(
        "roles", _guild(booster=True), CID)
    assert reason is None
    selects = _collect_selects(view)
    assert len(selects) == 2  # color + notif placeholders
    assert all(_is_disabled(s) for s in selects)
    assert not [s for s in selects
                if "boost" in str(s.get("custom_id", ""))]


async def test_roles_view_interactive_when_role_map_configured(
        monkeypatch):
    """I8.8: настроенный discord.role_map → селекты активны,
    опции = self-assign роли каталога с подтверждёнными ID."""
    role_map = {
        "iskra": 111, "yantar": 112, "moonlight": 211,
        "events": 311, "news": 312, "boy": 411, "girl": 412,
        "organizer": 511, "admin": 512, "bot": 513, "member": 514,
    }
    from services import role_catalog
    monkeypatch.setattr(
        role_catalog, "role_map", lambda gid: dict(role_map))
    view, reason = await d8_panels.build_slot_view(
        "roles", _guild(booster=True), CID)
    assert reason is None
    selects = _collect_selects(view)
    cids = [str(s.get("custom_id", "")) for s in selects]
    assert any(c.endswith(":color") for c in cids)
    assert any(c.endswith(":notif") for c in cids)
    assert any(c.endswith(":boost") for c in cids)
    assert any(c.endswith(":gender") for c in cids)
    # admin-only функциональные роли НЕ попадают в селекты
    blob = str(selects)
    assert "organizer" not in blob and '"admin"' not in blob
    # активные (не disabled) — interactive mode
    assert not all(_is_disabled(s) for s in selects)
    color = [s for s in selects if cids[selects.index(s)].endswith(":color")][0]
    assert "iskra" in str(color.get("options"))


# ---------------------------------------------------------------- info card


def _route_map(gid, route, **kw):
    return {
        "info": CID, "roles": ROLES_CID, "bots": CID, "tickets": CID,
        "ratings": CID, "org": CID, "rules": RID, "chat": CHAT_CID,
    }.get(route, 0)


async def test_info_view_fail_closed_without_channels(monkeypatch):
    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: 0,
    )
    view, reason = await d8_panels.build_slot_view(
        "info", _guild(), CID)
    assert view is None and reason == "no_rules_channel"


async def test_info_view_builds_links(monkeypatch):
    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id", _route_map)
    view, reason = await d8_panels.build_slot_view(
        "info", _guild(), CID)
    assert reason is None and view is not None
    text = str(view.to_components())
    assert f"/channels/{GID}/{RID}" in text  # правила — реальная ссылка
    assert f"/channels/{GID}/{ROLES_CID}" in text  # роли — реальная ссылка


def test_info_ticket_button_requires_confirmed_ticket_message():
    import discord

    def fresh_controls():
        # build_info binds controls into a LayoutView; each render needs new items.
        rules = discord.ui.Button(
            label="Правила", url=f"https://discord.com/channels/{GID}/{RID}")
        faq = discord.ui.Button(label="FAQ", custom_id="rz3:test:faq")
        return rules, faq

    rules, faq = fresh_controls()
    without_ticket = d8_panels.social_panel_style.build_info(
        rules, faq, guild_id=GID, roles_id=ROLES_CID,
        description="добро пожаловать на наш сервер!",
        ticket_channel_id=None, ticket_message_id=None)
    without_text = str(without_ticket.to_components())
    assert "Правила" in without_text
    assert "Роли ↗" in without_text
    assert "FAQ" in without_text
    assert "Тикет" not in without_text

    rules, faq = fresh_controls()
    partial_ticket = d8_panels.social_panel_style.build_info(
        rules, faq, guild_id=GID, roles_id=ROLES_CID,
        description="добро пожаловать на наш сервер!",
        ticket_channel_id=CID, ticket_message_id=None)
    assert "Тикет" not in str(partial_ticket.to_components())

    rules, faq = fresh_controls()
    with_ticket = d8_panels.social_panel_style.build_info(
        rules, faq, guild_id=GID, roles_id=ROLES_CID,
        description="добро пожаловать на наш сервер!",
        ticket_channel_id=CID, ticket_message_id=MID)
    with_text = str(with_ticket.to_components())
    assert "Тикет ↗" in with_text
    assert f"/channels/{GID}/{CID}/{MID}" in with_text


# ---------------------------------------------------------------- publish


def _bot():
    return SimpleNamespace(user=SimpleNamespace(id=42))


def _patch_channel(monkeypatch, sent):
    async def fake_resolve(guild, cid, send=False):
        return SimpleNamespace(
            id=cid,
            send=lambda **kw: _send(kw, sent),
            fetch_message=lambda mid: _raise(),
        )

    async def _send(kw, sent):
        sent.update(kw)
        return SimpleNamespace(id=MID, author=SimpleNamespace(id=42))

    async def _raise(mid):
        raise Exception("gone")

    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id", _route_map)
    monkeypatch.setattr(
        d8_panels.channel_routing, "resolve_explicit", fake_resolve)


async def test_publish_roles_binds_slot(pg, monkeypatch):
    sent = {}
    _patch_channel(monkeypatch, sent)
    status = await d8_panels.publish_panel(_bot(), _guild(), "roles")
    assert status == "published"
    b = await bindings.get(GID, "roles")
    assert b.active and b.channel_id == ROLES_CID and b.message_id == MID
    # I9.6: утверждённые иллюстрации прикрепляются к публикации.
    files = sent.get("files") or ([sent["file"]] if "file" in sent else [])
    names = sorted(getattr(f, "filename", "") for f in files)
    assert names == ["roles_bottom.webp", "roles_top.webp"]
    comps = str(sent["view"].to_components())
    assert "attachment://roles_top.webp" in comps
    assert "attachment://roles_bottom.webp" in comps


async def test_publish_info_binds_slot(pg, monkeypatch):
    sent = {}
    _patch_channel(monkeypatch, sent)
    status = await d8_panels.publish_panel(_bot(), _guild(), "info")
    assert status == "published"
    b = await bindings.get(GID, "info")
    assert b.active and b.channel_id == CID and b.message_id == MID
    files = sent.get("files") or ([sent["file"]] if "file" in sent else [])
    assert [getattr(f, "filename", "") for f in files] == ["info.webp"]
    assert "attachment://info.webp" in str(sent["view"].to_components())


async def test_publish_no_channel_fail_closed(pg, monkeypatch):
    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: 0,
    )
    status = await d8_panels.publish_panel(_bot(), _guild(), "roles")
    assert status == "no_channel"


async def test_publish_ratings_binds_and_paginates(pg, monkeypatch):
    sent = {}
    _patch_channel(monkeypatch, sent)
    status = await d8_panels.publish_panel(_bot(), _guild(), "ratings_rep")
    assert status == "published"
    b = await bindings.get(GID, "ratings_rep")
    assert b.active and b.channel_id == CID
    comps = str(sent["view"].to_components())
    assert "rz3:rt:rep:" in comps
    assert "attachment://rank_rep.webp" in comps
    files = sent.get("files") or ([sent["file"]] if "file" in sent else [])
    assert [getattr(f, "filename", "") for f in files] == ["rank_rep.webp"]


async def test_publish_unknown_slot(pg, monkeypatch):
    status = await d8_panels.publish_panel(_bot(), _guild(), "nope")
    assert status == "unknown_slot"


# ---------------------------------------------------------------- ratings


def _rating_guild():
    member = SimpleNamespace(id=UID, display_name="Top")
    return SimpleNamespace(
        id=GID,
        get_member=lambda uid: member if uid == UID else None,
    )


async def test_ratings_week_start_almaty():
    from datetime import datetime, timezone
    # Среда 15.10.2025 → понедельник 13.10.2025
    d = ratings_board.week_start_almaty(
        datetime(2025, 10, 15, 12, 0, tzinfo=timezone.utc))
    assert d == date(2025, 10, 13)


async def test_ratings_rep_weekly_real_source(pg):
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO reputation_transactions"
            " (guild_id, user_id, source, amount, event_key, created_at)"
            " VALUES ($1,$2,'MANUAL',50,'k1', now()),"
            "        ($1,$2,'BOOST',30,'k2', now()),"
            "        ($1,$3,'MANUAL',-10,'k3', now()),"
            "        ($1,$3,'MANUAL',999,'k4',"
            "          now() - interval '30 days')",
            GID, UID, UID + 1,
        )
    view = await ratings_board.render_card("rep", _rating_guild(), 0)
    text = str(view.to_components())
    assert "+80 REP" in text         # только положительные за неделю
    assert "attachment://rank_rep.webp" in text
    assert "999" not in text         # старые начисления не входят
    assert "-10" not in text


async def test_ratings_voice_and_msgs(pg):
    from storage.message_activity_store import message_activity_store

    start = ratings_board.week_start_almaty()
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO banner_voice_daily"
            " (guild_id, user_id, day, seconds) VALUES ($1,$2,$3,$4)",
            GID, UID, start, 5400,
        )
    await message_activity_store.add_batch(
        GID, start, [(UID, 7), (UID + 1, 3)])
    await message_activity_store.add_batch(
        GID, start - timedelta(days=14), [(UID + 2, 100)])

    voice = await ratings_board.render_card("voice", _rating_guild(), 0)
    assert "1ч 30м" in str(voice.to_components())
    assert "attachment://rank_voice.webp" in str(voice.to_components())
    assert "ⓘ" in str(voice.to_components())
    msgs = await ratings_board.render_card("msgs", _rating_guild(), 0)
    mtext = str(msgs.to_components())
    assert "7 сообщ." in mtext
    assert "100 сообщ." not in mtext  # прошлая неделя не считается
    assert "attachment://rank_msg.webp" in mtext
    assert "ⓘ" in mtext





async def test_ratings_stale_page_clamps_and_refetches_last_page(monkeypatch):
    calls = []

    async def fake_rows(kind, guild_id, start, limit, offset):
        calls.append(offset)
        all_rows = [(100 + i, 1000 - i)
                      for i in range(ratings_board.PAGE_SIZE + 2)]
        return all_rows[offset:offset + limit], len(all_rows)

    monkeypatch.setattr(ratings_board, "_rows", fake_rows)
    view = await ratings_board.render_card(
        "rep", _rating_guild(), page=99)
    payload = str(view.to_components())

    assert calls == [99 * ratings_board.PAGE_SIZE,
                     ratings_board.PAGE_SIZE]
    assert f"страница 2/2" in payload
    assert "1000" not in payload
    assert "990" in payload


async def test_ratings_pagination_bounds(pg):
    view = await ratings_board.render_card("msgs", _rating_guild(), 5)
    text = str(view.to_components())
    # страниц нет → clamp к 0, «следующая» disabled
    assert "страница 1/1" in text
    info = await ratings_board.render_card(
        "rep", _rating_guild(), 0, show_info=True)
    info_text = str(info.to_components())
    assert "Сумма начисленной за неделю REP" in info_text
    assert "rz3:rt:info:rep:0:1" in info_text


# ---------------------------------------------------------------- misc


async def test_message_activity_batch_and_week(pg):
    from storage.message_activity_store import message_activity_store

    day = date(2025, 10, 14)
    await message_activity_store.add_batch(GID, day, [(UID, 2), (UID, 3)])
    await message_activity_store.add_batch(GID, day, [(UID, 4)])
    rows, total = await message_activity_store.weekly_leaderboard(
        GID, day - timedelta(days=day.weekday()))
    assert (UID, 9) in rows and total >= 1


async def test_profile_settings_validation():
    assert await profile_settings.set_description(
        GID, UID, "T", "") == (False, "Описание не может быть пустым.")
    ok, _ = await profile_settings.set_description(
        GID, UID, "T", "x" * (profile_settings.BIO_MAX + 1))
    assert ok is False
    ok, _ = await profile_settings.set_birthday(GID, UID, "T", "32.13.2020")
    assert ok is False


async def test_role_menu_uses_verified_approved_custom_emoji(monkeypatch):
    from services import role_catalog
    from services.settings_service import settings_service
    import config

    assets = [a for a in role_catalog.load_catalog() if a.self_assign]
    assert len(assets) == 25
    names = {a.id: ("badge_" if a.group in role_catalog.COLOR_GROUPS
                    else "role_menu_") + a.id for a in assets}
    mapping = {n: str(900000 + i) for i, n in enumerate(names.values())}
    monkeypatch.setattr(role_catalog, "role_map",
                        lambda gid: {a.id: i + 100 for i, a in enumerate(assets)})
    monkeypatch.setattr(config, "BADGE_EMOJIS", {})
    monkeypatch.setattr(settings_service, "peek",
                        lambda gid, key: mapping if key == "discord.asset_emoji_map" else None)
    guild = _guild(booster=True)
    async def fetch():
        return [SimpleNamespace(id=int(eid), name=name, animated=False,
                                available=True, roles=[])
                for name, eid in mapping.items()]
    guild.fetch_emojis = fetch
    view, reason = await d8_panels.build_slot_view("roles", guild, CID)
    assert reason is None
    options = [o for select in _collect_selects(view) for o in select.get("options", [])]
    assert len(options) == 25
    for option in options:
        expected = names[option["value"]]
        assert option["emoji"]["name"] == expected
        assert int(option["emoji"]["id"]) == int(mapping[expected])

    # Stale or wrong-name emoji must never be serialized into a select.
    async def wrong():
        return [SimpleNamespace(id=int(mapping["badge_iskra"]), name="wrong",
                                animated=False, available=True, roles=[])]
    guild.fetch_emojis = wrong
    assert await d8_panels.role_menu_emojis(guild) == {}


async def test_hub_copy_original_art_and_no_visible_ids():
    for slot, filename, copy in (
        ("profile_hub", "profile.jpg", "твоя карточка и статистика"),
        ("shop_hub", "shop.png", "маленькие вещи для твоего профиля ・ предметы, коллекция и четыре кейса"),
    ):
        view, reason = await d8_panels.build_slot_view(slot, _guild(), CID)
        assert reason is None
        payload = str(view.to_components())
        assert copy in payload
        assert f"attachment://{filename}" in payload
        assert f"{slot}:{GID}" not in payload
        assert d8_panels._art_paths(slot)[0].name == filename


async def test_soft_info_copy_without_legacy_description(monkeypatch):
    from services.settings_service import settings_service
    from utils.design import social_style
    monkeypatch.setattr(d8_panels.channel_routing, "configured_id", _route_map)
    monkeypatch.setattr(settings_service, "peek",
                        lambda gid, key: d8_panels.SOFT_INFO_COPY if key == "discord.soft_info_copy" else None)
    monkeypatch.setattr(social_style, "icon", lambda *args, **kwargs: "♡")
    view, reason = await d8_panels.build_slot_view("info", _guild(), CID)
    assert reason is None
    payload = str(view.to_components())
    assert "добро пожаловать на наш сервер!" in payload
    assert "Сообщество тестовое" not in payload
    assert "временный запрет" not in payload
    assert f"info:{GID}" not in payload


async def test_info_defaults_to_approved_copy_without_vac(monkeypatch):
    from services.settings_service import settings_service
    from utils.design import social_style

    async def no_binding(gid, slot):
        return None

    monkeypatch.setattr(d8_panels.channel_routing, "configured_id", _route_map)
    monkeypatch.setattr(settings_service, "peek", lambda gid, key: None)
    monkeypatch.setattr(social_style, "icon", lambda *args, **kwargs: "♡")
    monkeypatch.setattr(d8_panels.ui_bindings_store, "get", no_binding)

    view, reason = await d8_panels.build_slot_view("info", _guild(), CID)

    assert reason is None and view is not None
    payload = str(view.to_components())
    assert "добро пожаловать на наш сервер!" in payload
    assert "место, где можно найти своих людей" in payload
    assert "Сообщество тестовое" not in payload
    assert "временный запрет" not in payload


async def test_info_ticket_link_targets_ticket_card_in_bots(monkeypatch):
    from services.settings_service import settings_service
    from utils.design import social_style

    bots_channel_id = CID + 50

    def routes(gid, route, **kw):
        if route == "bots":
            return bots_channel_id
        return _route_map(gid, route, **kw)

    async def binding(gid, slot):
        if slot == "ticket_hub":
            return SimpleNamespace(
                active=True, channel_id=bots_channel_id, message_id=MID)
        return None

    monkeypatch.setattr(d8_panels.channel_routing, "configured_id", routes)
    monkeypatch.setattr(settings_service, "peek", lambda gid, key: None)
    monkeypatch.setattr(social_style, "icon", lambda *args, **kwargs: "♡")
    monkeypatch.setattr(d8_panels.ui_bindings_store, "get", binding)

    view, reason = await d8_panels.build_slot_view("info", _guild(), CID)

    assert reason is None and view is not None
    payload = str(view.to_components())
    assert f"https://discord.com/channels/{GID}/{bots_channel_id}/{MID}" in payload
    assert "ticket_panel" not in payload


async def test_ticket_private_reply_uses_ticket_panel_binding(monkeypatch):
    from services import channel_routing, panel_factories
    from storage import ui_bindings_store

    ticket_channel_id = CID + 70
    channel_calls = []

    def routes(gid, route, **kw):
        assert route != "ticket"  # no legacy channel-only shortcut
        return ticket_channel_id if route == "tickets" else 0

    async def fetch_panel(message_id):
        assert message_id == MID
        return SimpleNamespace(
            id=MID, author=SimpleNamespace(id=42))

    async def resolve(guild, cid, *, send=False):
        channel_calls.append((guild.id, cid, send))
        return SimpleNamespace(id=cid, fetch_message=fetch_panel)

    async def binding(gid, slot):
        assert slot == "ticket_panel"
        return SimpleNamespace(
            active=True, channel_id=ticket_channel_id, message_id=MID)

    monkeypatch.setattr(channel_routing, "configured_id", routes)
    monkeypatch.setattr(channel_routing, "resolve_explicit", resolve)
    monkeypatch.setattr(ui_bindings_store, "get", binding)

    interaction = SimpleNamespace(
        guild_id=GID, guild=_guild(),
        client=SimpleNamespace(user=SimpleNamespace(id=42)))
    result = await panel_factories.factory_ticket_open(interaction)

    payload = str(result["view"].to_components())
    assert f"https://discord.com/channels/{GID}/{ticket_channel_id}/{MID}" in payload
    assert channel_calls == [(_guild().id, ticket_channel_id, False)]


async def test_ticket_private_reply_fails_closed_without_panel_binding(monkeypatch):
    from services import channel_routing, panel_factories
    from storage import ui_bindings_store

    ticket_channel_id = CID + 70

    def routes(gid, route, **kw):
        return ticket_channel_id if route == "tickets" else 0

    async def resolve(guild, cid, *, send=False):
        return SimpleNamespace(id=cid)

    async def no_binding(gid, slot):
        return None

    monkeypatch.setattr(channel_routing, "configured_id", routes)
    monkeypatch.setattr(channel_routing, "resolve_explicit", resolve)
    monkeypatch.setattr(ui_bindings_store, "get", no_binding)

    interaction = SimpleNamespace(guild_id=GID, guild=_guild())
    result = await panel_factories.factory_ticket_open(interaction)

    payload = str(result["view"].to_components())
    assert "тикеты пока не настроены" in payload
    assert "https://discord.com/channels/" not in payload


async def test_existing_only_never_sends(monkeypatch):
    sent = {}
    _patch_channel(monkeypatch, sent)
    assert await d8_panels.publish_panel(_bot(), _guild(), "profile_hub", existing_only=True) == "missing_existing_message"
    assert not sent


async def test_ticket_hub_is_part_of_bots_bundle():
    assert d8_panels.PANEL_BUILDERS["profile_hub"]["route"] == "bots"
    assert d8_panels.PANEL_BUILDERS["shop_hub"]["route"] == "bots"
    assert d8_panels.PANEL_BUILDERS["ticket_hub"]["route"] == "bots"


async def test_publish_bots_bundle_uses_approved_order(pg, monkeypatch):
    calls = []

    async def fake_publish(bot, guild, slot, *, recreate=False,
                           existing_only=False):
        calls.append((slot, recreate))
        return "published"

    monkeypatch.setattr(d8_panels.channel_routing, "configured_id",
                        _route_map)
    monkeypatch.setattr(d8_panels, "publish_panel", fake_publish)

    status = await d8_panels.publish_bots_bundle(_bot(), _guild())

    assert status == "recreated: Профиль → Магазин → Тикет"
    assert calls == [
        ("profile_hub", True),
        ("shop_hub", True),
        ("ticket_hub", True),
    ]


async def test_recreate_deletes_only_verified_bot_message(pg, monkeypatch):
    import discord

    await bindings.bind(GID, "profile_hub", CID, MID,
                        expected_generation=0)
    deleted = []
    sent = {}
    fetch_count = 0

    old_message = SimpleNamespace(
        id=MID,
        author=SimpleNamespace(id=42),
        delete=lambda: _mark_deleted(deleted),
    )

    async def _mark_deleted(items):
        items.append(MID)

    async def _fetch_message(message_id):
        nonlocal fetch_count
        assert message_id == MID
        fetch_count += 1
        if fetch_count == 1:
            return old_message
        raise discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            "message deleted by rebuild",
        )

    async def _send(**kwargs):
        sent.update(kwargs)
        return SimpleNamespace(
            id=MID + 1, author=SimpleNamespace(id=42),
            delete=_mark_new_deleted,
        )

    async def _mark_new_deleted():
        return None

    channel = SimpleNamespace(
        id=CID, fetch_message=_fetch_message, send=_send,
    )

    async def _resolve(guild, channel_id, *, send=False):
        assert channel_id == CID
        return channel

    monkeypatch.setattr(d8_panels.channel_routing, "configured_id",
                        _route_map)
    monkeypatch.setattr(d8_panels.channel_routing, "resolve_explicit",
                        _resolve)

    status = await d8_panels.publish_panel(
        _bot(), _guild(), "profile_hub", recreate=True)

    binding = await bindings.get(GID, "profile_hub")
    assert status == "published"
    assert deleted == [MID]
    assert binding.active and binding.message_id == MID + 1
    assert binding.generation == 2
    assert "view" in sent


async def test_recreate_refuses_foreign_message(pg, monkeypatch):
    await bindings.bind(GID, "profile_hub", CID, MID,
                        expected_generation=0)
    sent = []
    deleted = []
    foreign = SimpleNamespace(
        id=MID, author=SimpleNamespace(id=999),
        delete=lambda: _mark(deleted),
    )

    async def _mark(items):
        items.append(MID)

    async def _fetch(_mid):
        return foreign

    async def _send(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id=MID + 1, author=SimpleNamespace(id=42))

    channel = SimpleNamespace(id=CID, fetch_message=_fetch, send=_send)

    async def _resolve(guild, channel_id, *, send=False):
        return channel

    monkeypatch.setattr(d8_panels.channel_routing, "configured_id",
                        _route_map)
    monkeypatch.setattr(d8_panels.channel_routing, "resolve_explicit",
                        _resolve)

    status = await d8_panels.publish_panel(
        _bot(), _guild(), "profile_hub", recreate=True)

    binding = await bindings.get(GID, "profile_hub")
    assert status == "foreign_message"
    assert not sent and not deleted
    assert binding.message_id == MID and binding.generation == 1


async def test_profile_hub_matches_approved_profile_and_settings(monkeypatch):
    from datetime import datetime, timezone
    from services import panel_factories, profile_card
    from views.profile_view import _personal_lines

    guild = SimpleNamespace(id=GID)
    user = SimpleNamespace(
        id=UID,
        display_name="lumi",
        joined_at=datetime(2025, 8, 14, tzinfo=timezone.utc),
        display_avatar=SimpleNamespace(
            url="https://cdn.discordapp.com/avatars/1/profile.png"),
    )
    data = {
        "name": "lumi",
        "elo": 1842,
        "last_elo_change": 24,
        "skill_rating": 6.8,
        "description": "люблю ночные разговоры",
        "partner": "aster",
        "birthday": "18.09.2008",
        "level": 54,
        "reputation": 128,
    }

    async def collect(_guild, _user):
        return dict(data)

    monkeypatch.setattr(profile_card, "collect_profile_data", collect)
    main = await panel_factories._build_profile_hub(guild, user, tab="profile")
    main_text = str(main["view"].to_components())
    assert "1 842 ELO" in main_text
    assert "SR 6.8" in main_text
    assert "на нашем сервере с 14 августа 2025" in main_text
    assert "люблю ночные разговоры" in main_text
    assert "♡ отношения ・ aster" in main_text or "отношения ・ aster" in main_text
    assert "✿ день рождения ・ 18 сентября" in main_text or "день рождения ・ 18 сентября" in main_text
    assert "уровень ・ 54" in main_text
    assert "репутация ・ 128 REP" in main_text
    assert "Настройки" in main_text
    assert "'value': 'main'" in main_text
    assert "'value': 'settings'" in main_text
    assert "'default': True" in main_text
    assert "◜ настройки" not in main_text
    assert "18.09.2008" not in main_text

    settings = await panel_factories._build_profile_hub(
        guild, user, tab="settings")
    settings_text = str(settings["view"].to_components())
    # Settings append below the still-visible public profile.
    assert "1 842 ELO" in settings_text
    assert "на нашем сервере с 14 августа 2025" in settings_text
    assert "люблю ночные разговоры" in settings_text
    assert "◜ настройки" in settings_text
    assert "◉ видно только тебе" in settings_text
    assert "публично видны только день и месяц" in settings_text
    assert "каждое поле можно менять раз в 7 дней" in settings_text
    assert "Описание" in settings_text and "Дата рождения" in settings_text
    assert "18.09.2008" not in settings_text

    # Legacy /player profile keeps its established full-date contract;
    # the D8 private card above intentionally shows only day and month.


async def test_bots_shop_hub_matches_preview_button_count():
    view, reason = await d8_panels.build_slot_view(
        "shop_hub", _guild(), CID)
    assert reason is None
    payload = str(view.to_components())
    assert "Магазин" in payload
    assert "Кошелёк" in payload
    assert "Инвентарь" not in payload


def test_ratings_voice_format_converts_database_seconds_to_hours():
    assert ratings_board._fmt_preview_voice(3128) == "0ч 52м"
    assert ratings_board._fmt_preview_voice(5400) == "1ч 30м"
    assert ratings_board._fmt_preview_voice(0) == "0ч 00м"


async def test_profile_and_shop_hubs_use_approved_thumbnails_and_actions(monkeypatch):
    captured = {}

    def fake_build_hub(kind, buttons, **kwargs):
        captured.update(kind=kind, buttons=buttons, **kwargs)
        return object()

    monkeypatch.setattr(
        d8_panels, "_buttons_for",
        lambda slot, surface, pairs, **kwargs: tuple(pairs))
    monkeypatch.setattr(
        d8_panels.social_panel_style, "build_hub", fake_build_hub)

    profile = d8_panels._hub_view(
        "profile_hub", "bots", "profile",
        (("profile", "Мой профиль"), ("stats", "Статистика")),
        123, 456)
    assert profile is not None
    assert captured["kind"] == "profile"
    assert captured["thumb"] == "attachment://profile.jpg"
    assert captured["buttons"] == (
        ("profile", "Мой профиль"), ("stats", "Статистика"))

    captured.clear()
    shop = d8_panels._hub_view(
        "shop_hub", "bots", "shop",
        (("shop", "Магазин"), ("wallet", "Кошелёк")),
        123, 456)
    assert shop is not None
    assert captured["kind"] == "shop"
    assert captured["thumb"] == "attachment://shop.png"
    assert captured["buttons"] == (
        ("shop", "Магазин"), ("wallet", "Кошелёк"))


async def test_ticket_hub_uses_approved_ticket_thumbnail(monkeypatch):
    captured = {}

    def fake_build_hub(kind, buttons, **kwargs):
        captured.update(kind=kind, buttons=buttons, **kwargs)
        return object()

    monkeypatch.setattr(
        d8_panels, "_buttons_for",
        lambda *args, **kwargs: ("ticket-button",))
    monkeypatch.setattr(
        d8_panels.social_panel_style, "build_hub", fake_build_hub)

    result = d8_panels._hub_view(
        "ticket_hub", "tickets", "tickets",
        (("open", "Создать тикет"),), 123, 456)

    assert result is not None
    assert captured["kind"] == "tickets"
    assert captured["thumb"] == "attachment://ticket.webp"


async def test_recreate_recovers_after_old_card_deleted_but_send_fails(
        pg, monkeypatch):
    """Retry can recover a recreate interrupted between delete and send."""
    import discord

    await bindings.bind(GID, "profile_hub", CID, MID,
                        expected_generation=0)
    state = {"old_deleted": False, "send_attempts": 0}
    sent_ids = []

    async def _delete_old():
        state["old_deleted"] = True

    old_message = SimpleNamespace(
        id=MID, author=SimpleNamespace(id=42), delete=_delete_old)

    async def _fetch_message(message_id):
        assert message_id == MID
        if state["old_deleted"]:
            raise discord.NotFound(
                SimpleNamespace(status=404, reason="Not Found"),
                "old card was deleted by previous attempt",
            )
        return old_message

    async def _send(**kwargs):
        state["send_attempts"] += 1
        if state["send_attempts"] == 1:
            raise RuntimeError("simulated send failure after delete")
        new_id = MID + 2
        sent_ids.append(new_id)
        return SimpleNamespace(
            id=new_id, author=SimpleNamespace(id=42),
            delete=lambda: None,
        )

    channel = SimpleNamespace(
        id=CID, fetch_message=_fetch_message, send=_send)

    async def _resolve(guild, channel_id, *, send=False):
        assert channel_id == CID
        return channel

    monkeypatch.setattr(d8_panels.channel_routing, "configured_id",
                        _route_map)
    monkeypatch.setattr(d8_panels.channel_routing, "resolve_explicit",
                        _resolve)

    with pytest.raises(RuntimeError, match="simulated send failure"):
        await d8_panels.publish_panel(
            _bot(), _guild(), "profile_hub", recreate=True)

    unchanged = await bindings.get(GID, "profile_hub")
    assert unchanged.active and unchanged.message_id == MID
    assert unchanged.generation == 1

    status = await d8_panels.publish_panel(
        _bot(), _guild(), "profile_hub", recreate=True)

    recovered = await bindings.get(GID, "profile_hub")
    assert status == "published"
    assert state["send_attempts"] == 2
    assert sent_ids == [MID + 2]
    assert recovered.active and recovered.message_id == MID + 2
    assert recovered.generation == 2


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ("foreign", "foreign_message"),
        ("fetch_error", "old_message_unverified"),
        ("edit_error", "update_failed"),
    ],
)
async def test_org_publisher_fails_closed_instead_of_sending_duplicate(
        pg, monkeypatch, failure, expected):
    from types import SimpleNamespace
    from services import d8_panels
    from views import org_role_view

    state = SimpleNamespace(channel_id=CID, message_id=MID)
    monkeypatch.setattr(org_role_view, "load_state", lambda: state)
    monkeypatch.setattr(org_role_view, "OrgPanelView",
                        lambda **_kwargs: object())
    monkeypatch.setattr(org_role_view, "save_state", lambda _state: None)
    monkeypatch.setattr("utils.banner.banner_file", lambda: object())

    calls = {"edit": 0, "send": 0, "add_view": 0}

    async def edit(**_kwargs):
        calls["edit"] += 1
        if failure == "edit_error":
            raise RuntimeError("simulated Forbidden")

    message = SimpleNamespace(
        author=SimpleNamespace(id=999 if failure == "foreign" else 42),
        edit=edit,
    )

    async def fetch_message(_mid):
        if failure == "fetch_error":
            raise RuntimeError("simulated fetch failure")
        return message

    async def send(**_kwargs):
        calls["send"] += 1
        return SimpleNamespace(id=MID + 1)

    channel = SimpleNamespace(
        id=CID, fetch_message=fetch_message, send=send)
    bot = SimpleNamespace(
        user=SimpleNamespace(id=42),
        add_view=lambda _view: calls.__setitem__(
            "add_view", calls["add_view"] + 1))

    result = await d8_panels._publish_org(
        bot, _guild(), channel,
        SimpleNamespace(active=True, channel_id=CID, message_id=MID),
        expected=1,
    )

    assert result == expected
    assert calls["send"] == 0
    assert calls["add_view"] == 0
    assert calls["edit"] == (1 if failure == "edit_error" else 0)
