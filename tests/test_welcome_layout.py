"""Approved compact welcome-card renderer contract."""

from types import SimpleNamespace

import pytest

from services.welcome_card import (
    build_soft_welcome_view,
    soft_welcome_text,
)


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
    heading, greeting, links = soft_welcome_text(
        1894, member, 111, 222, 333)

    assert heading == "welcome to r!z3, enjoy your stay!"
    assert greeting == "<@987654321> ♡\\nТы наш **1894**-й участник."
    assert links == (
        "[#начало](https://discord.com/channels/123456789/111) ・ "
        "[#роли](https://discord.com/channels/123456789/222) ・ "
        "[#команды-бота](https://discord.com/channels/123456789/333)"
    )


def test_approved_welcome_view_uses_member_thumbnail_not_banner():
    member = _member()
    view = build_soft_welcome_view(1894, member, 111, 222, 333)
    payload = str(view.to_components())

    assert "welcome to r!z3, enjoy your stay!" in payload
    assert "<@987654321>" in payload
    assert "Ты наш **1894**-й участник." in payload
    assert "attachment://welcome.png" not in payload
    assert member.display_avatar.url in payload
    assert "[#начало]" in payload
    assert "[#роли]" in payload
    assert "[#команды-бота]" in payload


def test_approved_welcome_view_falls_back_to_guild_icon():
    member = _member()
    member.display_avatar = None
    view = build_soft_welcome_view(42, member, 111, None, None)
    payload = str(view.to_components())

    assert "welcome to r!z3, enjoy your stay!" in payload
    assert "https://cdn.discordapp.com/icons/123456789/server.png" in payload
    assert "[#начало]" in payload
    assert "[#роли]" not in payload
    assert "[#команды-бота]" not in payload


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
        assert channel_id in {222, 333, 444}
        return SimpleNamespace(id=channel_id)

    monkeypatch.setattr(
        welcome_card, "soft_welcome_config", lambda gid: config)
    monkeypatch.setattr(welcome_card, "_find_channel", find_channel)
    monkeypatch.setattr(
        settings_service, "peek",
        lambda gid, key: key == "feature.welcome_enabled")
    monkeypatch.setattr(
        channel_routing, "resolve_explicit", resolve_explicit)

    sent_ok = await welcome_card.send_welcome_message(
        SimpleNamespace(), member)

    assert sent_ok is True
    assert "content" not in sent
    assert "embed" not in sent
    assert "file" not in sent
    assert "view" in sent
    payload = str(sent["view"].to_components())
    assert "welcome to r!z3, enjoy your stay!" in payload
    assert "Ты наш **1894**-й участник." in payload
    assert member.display_avatar.url in payload
    assert "[#начало]" in payload and "[#роли]" in payload
    assert "[#команды-бота]" in payload
    assert sent["allowed_mentions"].users == [member]
