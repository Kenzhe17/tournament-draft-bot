"""Approved compact welcome-card renderer contract."""

from types import SimpleNamespace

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
