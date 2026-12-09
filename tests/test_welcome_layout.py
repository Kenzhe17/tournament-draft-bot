"""Approved compact welcome-card renderer contract."""

from types import SimpleNamespace

import pytest

from services.welcome_card import build_soft_welcome_view, soft_welcome_text


def _member():
    return SimpleNamespace(
        guild=SimpleNamespace(
            id=123456789,
            icon=SimpleNamespace(
                url="https://cdn.discordapp.com/icons/123456789/server.png"),
        ),
        id=987654321,
        mention="<@987654321>",
        display_avatar=SimpleNamespace(
            url="https://cdn.discordapp.com/avatars/987654321/example.png"
        ),
    )


def test_approved_welcome_copy_and_channel_links():
    member = _member()
    heading, greeting, details = soft_welcome_text(1894, member, 111, 222)

    assert heading == "welcome to r!z3, enjoy your stay!"
    assert greeting == "welcome <@987654321> !"
    assert "нас уже **1 894**!" in details
    assert "[правила](https://discord.com/channels/123456789/111)" in details
    assert "[роли](https://discord.com/channels/123456789/222)" in details
    assert "пригласи друзей!" in details
    assert "рады видеть тебя здесь ♡" in details
    assert "\\\\n" not in details


def test_approved_welcome_view_uses_member_thumbnail_and_social_chat_links():
    member = _member()
    view = build_soft_welcome_view(
        1894, member, 111, 222, social_id=444, chat_id=555)
    payload = str(view.to_components())

    assert "welcome to r!z3, enjoy your stay!" in payload
    assert "welcome <@987654321> !" in payload
    assert "нас уже **1 894**!" in payload
    assert member.display_avatar.url in payload
    assert "социальное ↗" in payload
    assert "чат ↗" in payload
    assert "https://discord.com/channels/123456789/444" in payload
    assert "https://discord.com/channels/123456789/555" in payload
    assert "attachment://welcome.png" not in payload


def test_approved_welcome_view_falls_back_to_guild_icon():
    member = _member()
    member.display_avatar = None
    view = build_soft_welcome_view(42, member, 111, None)
    payload = str(view.to_components())

    assert "welcome to r!z3, enjoy your stay!" in payload
    assert "https://cdn.discordapp.com/icons/123456789/server.png" in payload
    assert "нас уже **42**!" in payload
    assert "[правила]" in payload
    assert "[роли]" not in payload


@pytest.mark.asyncio
async def test_soft_welcome_uses_approved_card_and_live_member_count(monkeypatch):
    from services import channel_routing, welcome_card
    from services.settings_service import settings_service

    guild = SimpleNamespace(id=123456789, member_count=1894)
    member = SimpleNamespace(
        id=987654321,
        guild=guild,
        bot=False,
        mention="<@987654321>",
        display_avatar=SimpleNamespace(
            url="https://cdn.discordapp.com/avatars/987654321/example.png"
        ),
    )
    sent = {}
    channel = SimpleNamespace(
        id=111,
        send=lambda **kwargs: _send(kwargs, sent),
    )
    config = {
        "guild_id": guild.id,
        "welcome_id": 111,
        "info_id": 222,
        "roles_id": 333,
        "commands_id": 444,
    }

    async def _send(kwargs, target):
        target.update(kwargs)
        return SimpleNamespace(id=777)

    async def find_channel(client, joining_member):
        assert joining_member is member
        return channel, guild

    async def resolve_explicit(target_guild, channel_id, *, send=False):
        assert target_guild is guild
        assert channel_id in {222, 333, 444, 555}
        return SimpleNamespace(id=channel_id)

    monkeypatch.setattr(
        welcome_card, "soft_welcome_config", lambda gid: config)
    monkeypatch.setattr(welcome_card, "_find_channel", find_channel)
    monkeypatch.setattr(
        settings_service, "peek",
        lambda gid, key: key == "feature.welcome_enabled")
    monkeypatch.setattr(
        channel_routing, "resolve_explicit", resolve_explicit)
    monkeypatch.setattr(
        channel_routing, "configured_id",
        lambda gid, route, default=0: {"social": 444, "chat": 555}.get(route, 0))

    sent_ok = await welcome_card.send_welcome_message(
        SimpleNamespace(), member)

    assert sent_ok is True
    assert "content" not in sent
    assert "embed" not in sent
    assert "file" not in sent
    assert "view" in sent
    payload = str(sent["view"].to_components())
    assert "welcome to r!z3, enjoy your stay!" in payload
    assert "нас уже **1 894**!" in payload
    assert member.display_avatar.url in payload
    assert "социальное ↗" in payload and "чат ↗" in payload
    assert "https://discord.com/channels/123456789/444" in payload
    assert "https://discord.com/channels/123456789/555" in payload
    assert sent["allowed_mentions"].users == [member]
