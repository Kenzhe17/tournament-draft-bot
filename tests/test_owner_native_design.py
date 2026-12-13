"""Real discord.py checks; no Discord network or DB writes."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
import discord
from utils.tournament_names import short_nickname, needs_warning, player_nickname, player_display
from views.tournament_nickname_warning import NicknameWarning, show_warning


def test_nickname_10_11():
    assert short_nickname('MoonlightShadow') == 'MoonlightS'
    assert short_nickname('абвгдежзийкл') == 'абвгдежзий'
    assert not needs_warning('1234567890')
    assert needs_warning('12345678901')


def test_two_same_short_nicks_different_uids(monkeypatch):
    from utils import cosmetics
    monkeypatch.setattr(cosmetics, 'display_name_for', lambda gid, uid, fallback: 'MoonlightShadow' if uid == 100 else 'MoonlightStar')
    monkeypatch.setattr(cosmetics, 'format_player_name', lambda gid, uid, base: f'[TAG] {base} {uid}')
    ids = {'stored-a': 100, 'stored-b': 200}
    tournament = SimpleNamespace(guild_id=1, player_user_ids=ids)
    assert player_nickname(tournament, 'stored-a') == player_nickname(tournament, 'stored-b') == 'MoonlightS'
    assert player_display(tournament, 'stored-a') == '[TAG] MoonlightS 100'
    assert player_display(tournament, 'stored-b') == '[TAG] MoonlightS 200'
    assert ids == {'stored-a': 100, 'stored-b': 200}


def interaction(uid=100):
    return SimpleNamespace(user=SimpleNamespace(id=uid), guild_id=1, channel_id=2,
                           response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock()))


@pytest.mark.asyncio
async def test_warning_is_native_and_private():
    i = interaction()
    button = SimpleNamespace(_join=AsyncMock())
    await show_warning(i, button, 't1', 'MoonlightShadow')
    args = i.response.send_message.await_args.kwargs
    assert args['ephemeral'] is True
    assert args['allowed_mentions'].to_dict().get('parse') == []
    view = args['view']
    assert isinstance(view, discord.ui.LayoutView)
    payload = view.to_components()
    assert payload[0]['type'] == 17
    assert 'MoonlightS' in str(payload)
    button._join.assert_not_awaited()
    view.stop()


@pytest.mark.asyncio
async def test_confirm_is_one_shot_and_bound_to_owner():
    i = interaction()
    button = SimpleNamespace(_join=AsyncMock())
    v = NicknameWarning(i, button, 't1', 'MoonlightShadow')
    await v.confirm(interaction(200))
    button._join.assert_not_awaited()
    await v.confirm(i)
    await v.confirm(i)
    button._join.assert_awaited_once_with(i, confirmed_id='t1', confirmed_name='MoonlightShadow')


@pytest.mark.asyncio
async def test_cancel_does_not_join():
    i = interaction()
    button = SimpleNamespace(_join=AsyncMock())
    v = NicknameWarning(i, button, 't1', 'MoonlightShadow')
    await v.cancel(i)
    button._join.assert_not_awaited()
    i.response.edit_message.assert_awaited_once()


@pytest.mark.parametrize("size", [8, 16, 32])
def test_native_header_sizes(size):
    from services.native_classic_style import header
    title, body = header(SimpleNamespace(size=SimpleNamespace(value=str(size))), 'финал')
    assert 'финал' in title
    assert f'{size} игроков' in body
    assert f'{size // 4} команд' in body


def test_help_filters_unregistered_commands(monkeypatch):
    from services import native_help
    monkeypatch.setattr(native_help, 'live_commands', lambda: {'/games blackjack'})
    rendered = native_help.category_embed('games')
    assert '/games blackjack' in rendered.description
    assert '/games coin_flip' not in rendered.description
    assert native_help.category_embed('pets') is None


@pytest.mark.asyncio
async def test_wallet_matches_approved_gift_label_and_keeps_history_last(monkeypatch):
    from views import bank_wallet_view
    from services import item_gifts
    from services.bank_card import Balances
    monkeypatch.setattr(bank_wallet_view, "read_balances", AsyncMock(return_value=Balances(100, 200, None)))
    monkeypatch.setattr(item_gifts, "enabled", lambda: False)
    user = SimpleNamespace(display_name="Test")
    view = await bank_wallet_view.build_wallet_view(1, 100, user)
    def buttons(items):
        for item in items:
            if item.get("type") == 2:
                yield item
            yield from buttons(item.get("components", []))
    found = list(buttons(view.to_components()))
    assert [b["label"] for b in found] == ["Банк", "Перевод", "Подарить", "Обновить", "История"]
    assert found[2]["disabled"] is True
    assert "Передача предметов временно отключена" in str(view.to_components())


def test_help_bank_is_single_command_with_action():
    """/economy bank принимает action-параметр, а не подкоманды —
    help не должен рекламировать несуществующие пути."""
    from services import native_help
    entries = native_help.SECTIONS['economy'][1]
    paths = [p for p, _ in entries]
    assert '/economy bank' in paths
    assert not any(p.startswith('/economy bank ') for p in paths)
    assert dict(entries)['/economy bank']


def test_ticket_hub_is_legacy_only_not_publishable():
    """Legacy ticket_hub stays registered for recovery, but cannot be republished."""
    from services import d8_panels

    assert "ticket_hub" in d8_panels.ALL_SLOTS
    assert "ticket_hub" not in d8_panels.PUBLISHABLE_SLOTS
    assert "ticket_panel" in d8_panels.PUBLISHABLE_SLOTS
    assert "ticket_hub" in d8_panels.PANEL_BUILDERS
