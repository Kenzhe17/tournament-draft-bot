"""Contract tests for the private organizer entry card."""

from types import SimpleNamespace

import discord
import pytest

from views.organizer_entry_view import OrganizerEntryView


def _walk(item):
    yield item
    for child in getattr(item, "children", ()) or ():
        yield from _walk(child)


def test_organizer_entry_card_matches_compact_layout_and_action_order():
    view = OrganizerEntryView(guild_id=111, channel_id=222, owner_id=333)
    payload = str(view.to_components())
    assert "Панель организатора" in payload
    assert "Текущие матчи" in payload
    assert "Управление турниром" in payload
    assert "Результаты и история" in payload
    assert "attachment://gojo_organizer_mock.jpg" in payload

    labels = [
        item.label for item in _walk(view)
        if isinstance(item, discord.ui.Button)
    ]
    assert labels == ["Матчи", "Управление", "История"]


@pytest.mark.asyncio
async def test_organizer_entry_rechecks_invoker_channel_and_permissions(monkeypatch):
    import views.organizer_entry_view as module

    monkeypatch.setattr(
        module, "can_manage_channel_tournament",
        lambda user, guild, channel_id: (
            user.id == 333 and guild.id == 111 and channel_id == 222
        ),
    )
    view = OrganizerEntryView(guild_id=111, channel_id=222, owner_id=333)
    replies = []

    class Response:
        async def send_message(self, content=None, **kwargs):
            replies.append((content, kwargs))

    allowed = SimpleNamespace(
        user=SimpleNamespace(id=333),
        guild=SimpleNamespace(id=111),
        guild_id=111,
        channel_id=222,
        response=Response(),
    )
    wrong_user = SimpleNamespace(
        user=SimpleNamespace(id=999),
        guild=SimpleNamespace(id=111),
        guild_id=111,
        channel_id=222,
        response=Response(),
    )
    wrong_channel = SimpleNamespace(
        user=SimpleNamespace(id=333),
        guild=SimpleNamespace(id=111),
        guild_id=111,
        channel_id=999,
        response=Response(),
    )

    assert await view.interaction_check(allowed) is True
    assert await view.interaction_check(wrong_user) is False
    assert await view.interaction_check(wrong_channel) is False
    assert len(replies) == 2
    assert all(item[1]["ephemeral"] for item in replies)
