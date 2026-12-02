"""Player Hub (Session 06) — serialization fixtures, guards, sections.

Покрытие:
- публичная панель: 9 разделов, custom_id phub:*, CV2-сериализация;
- custom_id round-trip через utils/design/custom_ids;
- callback guards: DM/unknown guild, stale public binding,
  feature flag OFF (fail-closed deactivated), guild allowlist;
- разделы: баланс (PG-mock), daily status/claim (PG), team
  membership (PG-authoritative), rating, tournaments;
- publish: flag_off отказ без Discord-операций.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

import services.player_hub as phub
from services.response_renderer import serialize_layout_view
from utils.design.custom_ids import parse_custom_id

GUILD = 1196165488565289012
USER = 700000000000000001
CH = 1551167853741219880
MSG = 900000000000000001


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _Flags:
    def __init__(self, ephemeral: bool = False):
        self.ephemeral = ephemeral


class _FakeMessage:
    def __init__(self, *, ephemeral: bool = False):
        self.id = MSG
        self.channel = SimpleNamespace(id=CH)
        self.flags = _Flags(ephemeral=ephemeral)


class _FakeResponse:
    def __init__(self):
        self.is_done_value = False
        self.sent = []
        self.edited = []

    def is_done(self):
        return self.is_done_value

    async def defer(self, **kwargs):
        self.is_done_value = True
        self.deferred = kwargs

    async def send_message(self, *args, **kwargs):
        self.is_done_value = True
        self.sent.append((args, kwargs))

    async def edit_message(self, **kwargs):
        self.edited.append(kwargs)


class _FakeFollowup:
    def __init__(self):
        self.sent = []

    async def send(self, *args, **kwargs):
        self.sent.append((args, kwargs))


class _FakeInteraction:
    def __init__(self, *, guild_id=GUILD, user_id=USER,
                 ephemeral_message=False, message=None, guild=None):
        self.guild_id = guild_id
        self.guild = guild
        self.user = SimpleNamespace(id=user_id, display_name="Tester")
        self.message = (
            message
            if message is not None
            else _FakeMessage(ephemeral=ephemeral_message)
        )
        self.response = _FakeResponse()
        self.followup = _FakeFollowup()
        self.client = SimpleNamespace()


def _all_texts(view) -> str:
    return "\n".join(
        t for t in serialize_layout_view(view)["texts"] if isinstance(t, str)
    )


# ---------------------------------------------------------------------------
# Panel serialization / custom_id
# ---------------------------------------------------------------------------


def test_panel_has_nine_sections():
    view = phub.build_panel_view()
    ser = serialize_layout_view(view)
    buttons = ser["buttons"]
    assert len(buttons) == len(phub.SECTIONS) == 9
    ids = {b["custom_id"] for b in buttons}
    assert ids == {
        f"phub:{s.key}:open" for s in phub.SECTIONS
    }
    # ≤5 кнопок в ряду — ActionRow'ы собраны корректно
    for row in _action_rows(view):
        assert len(row.children) <= 5
    # публичная карточка — без ephemeral-флага у RenderResult нет,
    # но timeout=None (persistent)
    assert view.timeout is None


def _action_rows(view):
    """ActionRow'ы внутри Container DesignView."""
    container = getattr(view, "container", None)
    if container is None:
        return []
    return [
        comp for comp in container.children
        if isinstance(comp, discord.ui.ActionRow)
    ]


def _sent_views(ix) -> list:
    """Все view из response.send_message/edit_message/followup.send."""
    out = []
    for args, kwargs in getattr(ix.response, "sent", []):
        if kwargs.get("view") is not None:
            out.append(kwargs["view"])
    for kwargs in getattr(ix.response, "edited", []):
        if kwargs.get("view") is not None:
            out.append(kwargs["view"])
    for args, kwargs in getattr(ix.followup, "sent", []):
        if kwargs.get("view") is not None:
            out.append(kwargs["view"])
    return out


def test_panel_serialization_golden():
    view = phub.build_panel_view()
    ser = serialize_layout_view(view)
    assert ser["selects"] == []
    labels = [b["label"] for b in ser["buttons"]]
    assert labels == [
        "Профиль", "Моя команда", "Турниры", "Баланс", "Награда",
        "Магазин", "Рейтинг", "Инвентарь", "Развлечения",
    ]
    # custom_id парсятся обратно
    for b in ser["buttons"]:
        parsed = parse_custom_id(b["custom_id"])
        assert parsed is not None
        assert parsed.namespace == "phub"
        assert parsed.parts[0] in {s.key for s in phub.SECTIONS} | {"menu"}


def test_menu_view_ephemeral_sections():
    view = phub.build_menu_view()
    ser = serialize_layout_view(view)
    assert len(ser["buttons"]) == 9
    # кнопка «Назад» добавляется к разделам — её custom_id валиден
    parsed = parse_custom_id(phub.section_custom_id("daily", "claim"))
    assert parsed.parts == ("daily", "claim")


def test_dynamic_item_template_matches():
    rx = phub.PHUB_CUSTOM_ID_RE
    for s in phub.SECTIONS:
        assert rx.match(f"phub:{s.key}:open")
    assert rx.match("phub:menu:open")
    assert rx.match("phub:daily:claim")
    assert not rx.match("phub:bad section:open")
    assert not rx.match("other:profile:open")


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dm_rejected():
    ix = _FakeInteraction(guild_id=None, message=None)
    ix.message = None
    await phub.handle_action(ix, "profile", "open")
    assert ix.response.sent or ix.followup.sent
    text = str(ix.response.sent + ix.followup.sent)
    assert "только на сервере" in text


@pytest.mark.asyncio
async def test_guild_not_allowed_rejected(monkeypatch):
    import config

    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", {999})
    ix = _FakeInteraction(ephemeral_message=True)
    await phub.handle_action(ix, "profile", "open")
    text = str(ix.response.sent + ix.followup.sent)
    assert "недоступен" in text


@pytest.mark.asyncio
async def test_flag_off_deactivated(monkeypatch):
    """Default OFF: callback отдаёт deactivated, секция не открывается."""
    ix = _FakeInteraction(ephemeral_message=True)
    await phub.handle_action(ix, "balance", "open")
    # flag default False → ensure_panel_enabled отправил deactivated
    views = _sent_views(ix)
    assert views, "expected deactivated response"
    assert "Панель отключена" in _all_texts(views[0])


@pytest.mark.asyncio
async def test_stale_public_panel_rejected(monkeypatch):
    """Публичное сообщение без актуального binding → reject."""
    # bindings store без записей → любое публичное сообщение stale
    ix = _FakeInteraction(ephemeral_message=False)
    await phub.handle_action(ix, "profile", "open")
    text = str(ix.response.sent + ix.followup.sent)
    assert "устарела" in text


@pytest.mark.asyncio
async def test_current_binding_passes_guard(monkeypatch):
    """Актуальный binding + flag ON → секция открывается ephemeral."""
    import services.response_renderer as rr

    async def _enabled(ix, key, **kw):
        return True

    monkeypatch.setattr(rr, "panel_enabled",
                        AsyncMock(return_value=True))
    # ensure_panel_enabled вызывает panel_enabled — она в модуле rr
    from storage.ui_bindings_store import ui_bindings_store

    # bindings store: memory fallback (DATABASE_URL пуст в тестах)
    await ui_bindings_store.upsert(GUILD, phub.HUB_KIND, CH, MSG)
    ix = _FakeInteraction(ephemeral_message=False)
    # баланс без PG → ошибка секции, но guard пройден: был defer
    await phub.handle_action(ix, "balance", "open")
    assert ix.response.deferred.get("ephemeral") is True


@pytest.mark.asyncio
async def test_ephemeral_message_skips_binding(monkeypatch):
    """Ephemeral-разделы не требуют binding — только flag."""
    import services.response_renderer as rr

    monkeypatch.setattr(rr, "panel_enabled",
                        AsyncMock(return_value=True))
    ix = _FakeInteraction(ephemeral_message=True)
    await phub.handle_action(ix, "menu", "open")
    # menu → defer + followup с меню
    assert ix.response.deferred.get("ephemeral") is True
    assert ix.followup.sent
    view = ix.followup.sent[0][1].get("view")
    assert view is not None
    assert len(serialize_layout_view(view)["buttons"]) == 9


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_balance_section(monkeypatch):
    from storage.user_balance_store import user_balance_store
    from storage.user_bank_store import user_bank_store

    async def _bal(g, u):
        return 1234

    async def _bank(g, u):
        return 500

    monkeypatch.setattr(user_balance_store, "get_balance", _bal)
    monkeypatch.setattr(user_bank_store, "get_bank_balance", _bank)
    ix = _FakeInteraction(ephemeral_message=True)
    view = await phub._section_balance(ix)
    text = _all_texts(view).replace(" ", "").replace("\u00a0", "")
    assert "**1**234" in text.replace("*", "") or "1234" in text
    assert "1734" in text


@pytest.mark.asyncio
async def test_balance_section_db_error(monkeypatch):
    from storage.user_balance_store import user_balance_store

    async def _boom(g, u):
        raise RuntimeError("pg down")

    monkeypatch.setattr(user_balance_store, "get_balance", _boom)
    ix = _FakeInteraction(ephemeral_message=True)
    with pytest.raises(phub.HubSectionError) as ei:
        await phub._section_balance(ix)
    assert ei.value.retryable is True


@pytest.mark.asyncio
async def test_daily_status_read_only(monkeypatch):
    """get_daily_status не вызывает claim — только SELECT."""
    called = {"claim": False}

    import storage.daily_bonus as db

    async def _claim(*a, **kw):
        called["claim"] = True
        raise AssertionError("status must not claim")

    monkeypatch.setattr(db, "claim_daily_bonus", _claim)
    # без DATABASE_URL → None (PG не настроен)
    import config
    monkeypatch.setattr(config, "DATABASE_URL", "")
    assert await phub.get_daily_status(GUILD, USER) is None
    assert called["claim"] is False


@pytest.mark.asyncio
async def test_daily_section_claimable(monkeypatch):
    monkeypatch.setattr(
        phub,
        "get_daily_status",
        AsyncMock(
            return_value=phub.DailyStatus(
                claimable=True, streak=3, next_available_ts=0
            )
        ),
    )
    ix = _FakeInteraction(ephemeral_message=True)
    view = await phub._section_daily(ix)
    ser = serialize_layout_view(view)
    claim_btn = [
        b for b in ser["buttons"]
        if b["custom_id"] == "phub:daily:claim"
    ]
    assert claim_btn and claim_btn[0]["disabled"] is False
    assert "3" in _all_texts(view)


@pytest.mark.asyncio
async def test_daily_section_cooldown(monkeypatch):
    ts = int((datetime.now() + timedelta(hours=5)).timestamp())
    monkeypatch.setattr(
        phub,
        "get_daily_status",
        AsyncMock(
            return_value=phub.DailyStatus(
                claimable=False, streak=2, next_available_ts=ts
            )
        ),
    )
    ix = _FakeInteraction(ephemeral_message=True)
    view = await phub._section_daily(ix)
    ser = serialize_layout_view(view)
    claim_btn = [
        b for b in ser["buttons"]
        if b["custom_id"] == "phub:daily:claim"
    ]
    assert claim_btn and claim_btn[0]["disabled"] is True


@pytest.mark.asyncio
async def test_daily_claim_success(monkeypatch):
    import storage.daily_bonus as db

    claim = db.DailyClaim(
        granted=True, reward=200, streak=2, balance=700,
        next_available_ts=123,
    )
    monkeypatch.setattr(
        db, "claim_daily_bonus", AsyncMock(return_value=claim)
    )
    # handle_action → flag on
    import services.response_renderer as rr
    monkeypatch.setattr(rr, "panel_enabled", AsyncMock(return_value=True))
    ix = _FakeInteraction(ephemeral_message=True)
    await phub.handle_action(ix, "daily", "claim")
    assert ix.response.deferred.get("ephemeral") is True
    # результат — ephemeral followup
    assert ix.followup.sent
    kwargs = ix.followup.sent[0][1]
    assert kwargs.get("ephemeral") is True
    text = _all_texts(kwargs["view"])
    assert "200" in text


@pytest.mark.asyncio
async def test_daily_claim_error_no_blind_retry(monkeypatch):
    import storage.daily_bonus as db

    monkeypatch.setattr(
        db,
        "claim_daily_bonus",
        AsyncMock(side_effect=RuntimeError("commit unknown")),
    )
    import services.response_renderer as rr
    monkeypatch.setattr(rr, "panel_enabled", AsyncMock(return_value=True))
    ix = _FakeInteraction(ephemeral_message=True)
    await phub.handle_action(ix, "daily", "claim")
    kwargs = ix.followup.sent[0][1]
    text = _all_texts(kwargs["view"])
    assert "не удалось подтвердить" in text.lower() or "награды" in text


@pytest.mark.asyncio
async def test_daily_claim_cooldown_branch(monkeypatch):
    import storage.daily_bonus as db

    claim = db.DailyClaim(
        granted=False, next_available_ts=999, cooldown_remaining=100
    )
    monkeypatch.setattr(
        db, "claim_daily_bonus", AsyncMock(return_value=claim)
    )
    import services.response_renderer as rr
    monkeypatch.setattr(rr, "panel_enabled", AsyncMock(return_value=True))
    ix = _FakeInteraction(ephemeral_message=True)
    await phub.handle_action(ix, "daily", "claim")
    kwargs = ix.followup.sent[0][1]
    text = _all_texts(kwargs["view"])
    assert "уже получена" in text


@pytest.mark.asyncio
async def test_team_no_team(monkeypatch):
    from storage.team_store import team_store

    async def _none(g, u):
        return None

    monkeypatch.setattr(team_store, "get_membership", _none)
    ix = _FakeInteraction(ephemeral_message=True)
    view = await phub._section_team(ix)
    text = _all_texts(view)
    assert "не состоишь" in text


@pytest.mark.asyncio
async def test_team_membership_unknown(monkeypatch):
    from storage.team_store import TeamStoreError, team_store

    async def _err(g, u):
        raise TeamStoreError("membership_unknown", "db down")

    monkeypatch.setattr(team_store, "get_membership", _err)
    ix = _FakeInteraction(ephemeral_message=True)
    with pytest.raises(phub.HubSectionError) as ei:
        await phub._section_team(ix)
    assert ei.value.code == "membership_unknown"
    assert ei.value.retryable is True


@pytest.mark.asyncio
async def test_team_membership_conflict(monkeypatch):
    from storage.team_store import TeamStoreError, team_store

    async def _err(g, u):
        raise TeamStoreError("membership_conflict", "dup")

    monkeypatch.setattr(team_store, "get_membership", _err)
    ix = _FakeInteraction(ephemeral_message=True)
    with pytest.raises(phub.HubSectionError) as ei:
        await phub._section_team(ix)
    assert ei.value.severity == "warning"


@pytest.mark.asyncio
async def test_team_with_team(monkeypatch):
    from models.team import Team
    from services import squad_service
    from storage.team_store import team_store

    team = Team(
        team_id="t1", team_name="Стальные", captain_id=USER,
        guild_id=GUILD, members=[USER, 700000000000000002],
        join_mode="open", purpose="br",
    )

    async def _team(g, u):
        return team

    async def _sr(g, members, guild=None):
        return 12.5

    monkeypatch.setattr(team_store, "get_membership", _team)
    monkeypatch.setattr(squad_service, "team_avg_sr", _sr)
    ix = _FakeInteraction(ephemeral_message=True)
    view = await phub._section_team(ix)
    text = _all_texts(view)
    assert "Стальные" in text
    assert "12.5" in text or "12,5" in text


@pytest.mark.asyncio
async def test_rating_section(monkeypatch):
    from models.player_stats import PlayerStats
    from storage.player_stats_store import player_stats_store

    players = [
        PlayerStats(guild_id=GUILD, user_id=100 + i, name=f"P{i}",
                    elo=2000 - i * 10, games=5)
        for i in range(5)
    ]

    async def _lb(g, page, per_page):
        return players

    async def _get(g, u):
        return PlayerStats(guild_id=GUILD, user_id=u, name="Me",
                           elo=1500, games=3, wins=2)

    monkeypatch.setattr(player_stats_store, "get_leaderboard", _lb)
    monkeypatch.setattr(player_stats_store, "get", _get)
    ix = _FakeInteraction(ephemeral_message=True)
    view = await phub._section_rating(ix)
    text = _all_texts(view)
    assert "P0" in text and "2000" in text
    assert "1500" in text


@pytest.mark.asyncio
async def test_tournaments_section_no_data(monkeypatch):
    ix = _FakeInteraction(ephemeral_message=True)
    # json_store пуст в тестах → active=[]; PG нет → history error tolerated
    view = await phub._section_tournaments(ix)
    text = _all_texts(view)
    assert "Турниры" in text or "турнир" in text.lower()


@pytest.mark.asyncio
async def test_publish_flag_off_no_side_effects():
    bot = SimpleNamespace()
    guild = SimpleNamespace(id=GUILD)
    channel = SimpleNamespace(id=CH, send=AsyncMock())
    result = await phub.publish_panel(bot, guild, channel)
    assert result["ok"] is False
    assert result["error"] == "flag_off"
    channel.send.assert_not_called()
