"""Tests for the approved compact Tournament entry card."""

from types import SimpleNamespace

import discord
import pytest

from views.tournament_entry_view import TournamentEntryView


def _all_items(item):
    yield item
    for child in getattr(item, "children", ()) or ():
        yield from _all_items(child)


def test_tournament_entry_card_matches_approved_copy_and_actions():
    view = TournamentEntryView(guild_id=123, owner_id=456)
    payload = str(view.to_components())

    assert "турниры · карточка" in payload
    assert "действующим турнирам" in payload
    assert "Действующие турниры и регистрация" in payload
    assert "Команды, драфт и игровые комнаты" in payload
    assert "Результаты матчей и рейтинг ELO / SR" in payload

    labels = [
        item.label for item in _all_items(view)
        if isinstance(item, discord.ui.Button)
    ]
    assert labels == ["Открыть турниры", "Команды", "Лидерборд"]


@pytest.mark.asyncio
async def test_tournament_entry_card_is_private_to_invoker():
    view = TournamentEntryView(guild_id=123, owner_id=456)
    sent = []

    class Response:
        async def send_message(self, content=None, **kwargs):
            sent.append((content, kwargs))

    allowed = SimpleNamespace(
        user=SimpleNamespace(id=456),
        guild_id=123,
        response=Response(),
    )
    denied = SimpleNamespace(
        user=SimpleNamespace(id=999),
        guild_id=123,
        response=Response(),
    )

    assert await view.interaction_check(allowed) is True
    assert await view.interaction_check(denied) is False
    assert len(sent) == 1
    assert sent[0][1]["ephemeral"] is True
