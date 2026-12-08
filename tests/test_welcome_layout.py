"""Approved compact welcome-card renderer contract."""

from types import SimpleNamespace

import pytest

from services.social_panel_style import build_welcome


def _member():
    return SimpleNamespace(
        guild=SimpleNamespace(id=123456789),
        id=987654321,
        mention="<@987654321>",
        display_avatar=SimpleNamespace(
            url="https://cdn.discordapp.com/avatars/987654321/example.png"
        ),
    )


def test_approved_welcome_copy_count_thumbnail_and_navigation():
    member = _member()
    payload = build_welcome(
        member,
        count=1894,
        rules_id=111,
        roles_id=222,
        social_id=333,
        chat_id=444,
    )

    assert payload["content"] == "welcome <@987654321>!"
    embed = payload["embed"]
    assert embed.title == "нас уже 1 894!"
    assert "прочитай" in embed.description
    assert "правила" in embed.description
    assert "выбери" in embed.description
    assert "роли" in embed.description
    assert "пригласи друзей!" in embed.description
    assert embed.thumbnail.url == member.display_avatar.url
    assert embed.footer.text == "рады видеть тебя здесь"

    links = {
        child.label: child.url
        for child in payload["view"].children
    }
    assert links == {
        "социальное": "https://discord.com/channels/123456789/333",
        "чат": "https://discord.com/channels/123456789/444",
    }
    assert payload["allowed_mentions"].users == [member]


def test_approved_welcome_omits_unconfigured_channel_links():
    member = _member()
    payload = build_welcome(
        member,
        count=None,
        rules_id=None,
        roles_id=None,
        social_id=None,
        chat_id=None,
    )

    assert payload["embed"].title == "добро пожаловать!"
    assert "пригласи друзей!" in payload["embed"].description
    assert not payload["view"].children
    assert payload["embed"].thumbnail.url == member.display_avatar.url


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
    route_ids = {
        "rules": 222,
        "roles": 333,
        "social": 555,
        "chat": 666,
    }

    async def _send(kwargs, target):
        target.update(kwargs)
        return SimpleNamespace(id=777)

    async def find_channel(client, joining_member):
        assert joining_member is member
        return channel, guild

    def configured_id(guild_id, route, **kwargs):
        assert guild_id == guild.id
        return route_ids.get(route, kwargs.get("default", 0))

    async def resolve_explicit(target_guild, channel_id, *, send=False):
        assert target_guild is guild
        assert channel_id in {*route_ids.values()}
        return SimpleNamespace(id=channel_id)

    monkeypatch.setattr(
        welcome_card, "soft_welcome_config", lambda gid: config)
    monkeypatch.setattr(welcome_card, "_find_channel", find_channel)
    monkeypatch.setattr(
        settings_service, "peek",
        lambda gid, key: key == "feature.welcome_enabled")
    monkeypatch.setattr(
        channel_routing, "configured_id", configured_id)
    monkeypatch.setattr(
        channel_routing, "resolve_explicit", resolve_explicit)

    sent_ok = await welcome_card.send_welcome_message(
        SimpleNamespace(), member)

    assert sent_ok is True
    assert sent["content"] == "welcome <@987654321>!"
    assert sent["embed"].title == "нас уже 1 894!"
    assert "file" not in sent
    assert "view" in sent
    assert [x.label for x in sent["view"].children] == [
        "социальное", "чат"]
