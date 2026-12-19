"""Тесты Welcome-карточки: обычный Embed вместо CV2.

Проверяют все ветки send_welcome_message (standard / soft / custom),
fallback'и, безопасные avatar/emoji и то, что ни одна ветка не
отправляет Components V2 (LayoutView/Container/TextDisplay).
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import welcome_card as wc


# ---------------------------------------------------------------------------
# Фейки
# ---------------------------------------------------------------------------

class FakeEmoji:
    def __init__(self, emoji_id):
        self.id = emoji_id
        self.name = f"e{emoji_id}"

    def __str__(self):
        return f"<:{self.name}:{self.id}>"


class FakeChannel:
    def __init__(self, cid=555, guild=None, perms=None):
        self.id = cid
        self.guild = guild
        self._perms = perms or SimpleNamespace(
            attach_files=True, view_channel=True, send_messages=True)
        self.sent = []

    def permissions_for(self, _member):
        return self._perms

    async def send(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(id=1)


class FakeGuild:
    def __init__(self, gid=100, member_count=1981, emojis=None,
                 channels=None):
        self.id = gid
        self.member_count = member_count
        self.emojis = emojis or []
        self.me = SimpleNamespace(id=9)
        self._channels = channels or {}

    def get_channel(self, cid):
        return self._channels.get(cid)

    async def fetch_channel(self, cid):
        ch = self._channels.get(cid)
        if ch is None:
            resp = SimpleNamespace(status=404, reason="nf", headers={})
            raise discord.HTTPException(resp, "not found")
        return ch


def make_member(guild=None, avatar_url="https://cdn/x.png"):
    guild = guild or FakeGuild()
    avatar = SimpleNamespace(url=avatar_url) if avatar_url else None
    return SimpleNamespace(
        id=42, name="nota", mention="<@42>", bot=False,
        guild=guild, display_avatar=avatar)


def make_client(avatar_url="https://cdn/bot.png"):
    user = SimpleNamespace(
        display_avatar=SimpleNamespace(url=avatar_url)
        if avatar_url else None)
    return SimpleNamespace(user=user, guilds=[])


def patch_settings(monkeypatch, welcome_enabled=True, soft=None):
    from services import settings_service
    values = {"feature.welcome_enabled": welcome_enabled}
    if soft is not None:
        values["discord.soft_welcome"] = soft
    monkeypatch.setattr(
        settings_service.settings_service, "peek",
        lambda gid, key, default=None: values.get(key, default))


def no_cv2(view):
    """View не должен содержать CV2-компонентов."""
    if view is None:
        return True
    for item in getattr(view, "children", []):
        assert not isinstance(item, (
            discord.ui.LayoutView, discord.ui.Container,
            discord.ui.TextDisplay, discord.ui.Section,
            discord.ui.MediaGallery)), type(item)
    return True


# ---------------------------------------------------------------------------
# build_welcome_message — чистый Embed
# ---------------------------------------------------------------------------

def test_standard_embed_structure():
    guild = FakeGuild(member_count=1981)
    member = make_member(guild)
    embed, view = wc.build_welcome_message(
        member, member_count=1981,
        rules_channel_id=11, roles_channel_id=22, chat_channel_id=33,
        info_channel_id=44, bot_avatar_url="https://cdn/bot.png")

    assert isinstance(embed, discord.Embed)
    assert embed.color.value == 0x44444B
    # Приветствие с номером участника — в author.name, жирным.
    assert embed.author.name == "Ты стал нашим 1 981-м участником !!"
    assert embed.author.icon_url == "https://cdn/bot.png"
    assert embed.thumbnail.url == "https://cdn/x.png"
    # В description приветствие не дублируется.
    assert "участником" not in embed.description
    assert "прочитай <#11>" in embed.description
    assert "выбери <#22>" in embed.description
    no_cv2(view)
    # Три link-кнопки info/voice/chat.
    buttons = [c for row in view.children for c in row.children] \
        if view.children and isinstance(view.children[0], discord.ui.ActionRow) \
        else list(view.children)
    urls = [b.url for b in buttons]
    assert len(buttons) == 3
    assert all(b.style == discord.ButtonStyle.link for b in buttons)
    assert urls == [
        "https://discord.com/channels/100/44",
        "https://discord.com/channels/100/1575514732302172344",
        "https://discord.com/channels/100/33",
    ]


def test_standard_embed_missing_avatars_and_emoji():
    guild = FakeGuild(member_count=5, emojis=[], channels={})
    member = make_member(guild, avatar_url=None)
    embed, view = wc.build_welcome_message(
        member, member_count=5, bot_avatar_url=None)
    assert isinstance(embed, discord.Embed)
    assert embed.author.name == "Ты стал нашим 5-м участником !!"
    assert embed.author.icon_url is None
    assert embed.thumbnail.url is None
    assert "#правила" in embed.description  # fallback без channel id
    # Без настроенных каналов остаётся только дефолтная voice-кнопка.
    assert view is not None and len(view.children) == 1
    assert view.children[0].url.endswith("/100/1575514732302172344")


def test_join_emoji_removed_everywhere():
    """Эмодзи 1554202269594034227 удалён из Welcome во всех режимах —
    даже если он есть в кэше гильдии, в payload его быть не должно."""
    guild = FakeGuild(
        member_count=3, emojis=[FakeEmoji(1554202269594034227)])
    member = make_member(guild)

    embed_std, _ = wc.build_welcome_message(member, member_count=3)
    embed_soft = wc.build_soft_welcome_message(
        3, member, 11, 22, 33, bot_avatar_url="https://cdn/bot.png")
    embed_custom, _ = wc.render_template_embed(
        {"blocks": [{"type": "text", "text": "x"}]},
        member=member, member_count=3)

    for embed in (embed_std, embed_soft, embed_custom):
        payload = str(embed.to_dict())
        assert "1554202269594034227" not in payload


# ---------------------------------------------------------------------------
# render_template_embed — custom template → Embed
# ---------------------------------------------------------------------------

def test_custom_template_renders_embed():
    payload = {
        "title": "Добро пожаловать",
        "blocks": [
            {"type": "heading", "text": "Привет"},
            {"type": "text", "text": "Ты новый участник."},
            {"type": "fields", "fields": [
                {"name": "Правила", "value": "прочитай #rules"}]},
            {"type": "image", "url": "https://x/banner.png"},
            {"type": "button_link", "label": "info",
             "url": "https://discord.com/channels/1/2"},
        ],
    }
    embed, view = wc.render_template_embed(payload)
    assert isinstance(embed, discord.Embed)
    assert embed.title == "Добро пожаловать"
    assert "**Привет**" in embed.description
    assert "**Правила**" in embed.description
    assert embed.image.url == "https://x/banner.png"
    assert view is not None and len(view.children) == 1
    no_cv2(view)


def test_custom_template_invalid_raises():
    with pytest.raises(Exception):
        wc.render_template_embed({"blocks": [{"type": "hack"}]})


def test_soft_embed_author_and_thumbnail():
    """Soft-режим: единый author «Welcome @user!» + аватар бота,
    thumbnail — аватар участника."""
    guild = FakeGuild(member_count=7)
    member = make_member(guild)
    embed = wc.build_soft_welcome_message(
        7, member, 11, 22, 33, bot_avatar_url="https://cdn/bot.png")
    assert isinstance(embed, discord.Embed)
    assert embed.author.name == "Ты стал нашим 7-м участником !!"
    assert embed.author.icon_url == "https://cdn/bot.png"
    assert embed.thumbnail.url == "https://cdn/x.png"
    assert "welcome to r!z3" in embed.description
    # Приветствие не дублируется в description, но ping-mention жив.
    assert "Ты наш" not in embed.description
    assert member.mention in embed.description


def test_soft_embed_missing_avatars_safe():
    guild = FakeGuild(member_count=7)
    member = make_member(guild, avatar_url=None)
    embed = wc.build_soft_welcome_message(
        7, member, 11, 22, 33)
    assert embed.author.name == "Ты стал нашим 7-м участником !!"
    assert embed.author.icon_url is None
    assert embed.thumbnail.url is None


def test_custom_template_author_and_thumbnail():
    """Custom-шаблон: поверх payload добавляются author/thumbnail
    нового участника, контент шаблона не меняется."""
    guild = FakeGuild(member_count=7)
    member = make_member(guild)
    payload = {
        "title": "Custom welcome",
        "blocks": [{"type": "text", "text": "custom body"}],
    }
    embed, view = wc.render_template_embed(
        payload, member=member, bot_avatar_url="https://cdn/bot.png",
        member_count=7)
    assert embed.author.name == "Ты стал нашим 7-м участником !!"
    assert embed.author.icon_url == "https://cdn/bot.png"
    assert embed.thumbnail.url == "https://cdn/x.png"
    assert embed.title == "Custom welcome"
    assert "custom body" in embed.description


def test_custom_template_without_member_keeps_no_author():
    """render_template_embed без member — обратная совместимость:
    author/thumbnail не добавляются."""
    payload = {"blocks": [{"type": "text", "text": "x"}]}
    embed, _ = wc.render_template_embed(payload)
    assert embed.author.name is None
    assert embed.thumbnail.url is None


# ---------------------------------------------------------------------------
# send_welcome_message — ветки и fallback
# ---------------------------------------------------------------------------

def _setup_send(monkeypatch, channel, guild, soft=None,
               template=None, welcome_enabled=True):
    monkeypatch.setattr(wc, "WELCOME_CHANNEL_ID", channel.id)
    patch_settings(monkeypatch, welcome_enabled, soft)
    if soft is not None:
        # Soft-ветка проверяет явные каналы через resolve_explicit.
        import services.channel_routing as cr
        monkeypatch.setattr(
            cr, "resolve_explicit",
            lambda g, cid, send=False: _async_ret(object()))
    if template is not None:
        import storage.admin_config_store as cfg
        async def _tpl(gid, key):
            return template if key == "welcome.card" else None
        monkeypatch.setattr(cfg, "get_template", _tpl)


async def _async_ret(value):
    return value


@pytest.mark.asyncio
async def test_send_standard_embed(monkeypatch):
    guild = FakeGuild(member_count=1981)
    channel = FakeChannel(guild=guild)
    guild._channels[channel.id] = channel
    member = make_member(guild)
    _setup_send(monkeypatch, channel, guild)

    ok = await wc.send_welcome_message(make_client(), member)
    assert ok is True
    assert len(channel.sent) == 1
    kw = channel.sent[0]
    assert isinstance(kw["embed"], discord.Embed)
    assert kw["embed"].author.name == "Ты стал нашим 1 981-м участником !!"
    assert "прочитай" in kw["embed"].description
    am = kw["allowed_mentions"]
    assert not am.everyone and not am.roles
    assert not am.users  # standard не пингует участника
    no_cv2(kw.get("view"))


@pytest.mark.asyncio
async def test_send_soft_welcome_embed_with_banner(monkeypatch):
    guild = FakeGuild(member_count=1981)
    channel = FakeChannel(guild=guild)
    guild._channels[channel.id] = channel
    member = make_member(guild)
    soft = {
        "guild_id": guild.id,
        "welcome_id": channel.id,
        "info_id": 11, "roles_id": 22, "commands_id": 33,
    }
    _setup_send(monkeypatch, channel, guild, soft=soft)

    ok = await wc.send_welcome_message(make_client(), member)
    assert ok is True
    kw = channel.sent[0]
    assert isinstance(kw["embed"], discord.Embed)
    assert kw["embed"].image.url == "attachment://welcome.png"
    assert kw["file"] is not None
    assert "welcome to r!z3" in kw["embed"].description
    # Единая шапка: author с номером участника + thumbnail участника.
    assert kw["embed"].author.name == "Ты стал нашим 1 981-м участником !!"
    assert kw["embed"].author.icon_url == "https://cdn/bot.png"
    assert kw["embed"].thumbnail.url == "https://cdn/x.png"
    # Soft pingует только нового участника.
    am = kw["allowed_mentions"]
    assert am.users == [member]
    assert not am.everyone and not am.roles
    no_cv2(kw.get("view"))


@pytest.mark.asyncio
async def test_send_soft_welcome_invalid_falls_back(monkeypatch):
    """Невалидный soft (канал welcome_id не совпадает) → standard."""
    guild = FakeGuild(member_count=1981)
    channel = FakeChannel(guild=guild)
    guild._channels[channel.id] = channel
    member = make_member(guild)
    soft = {
        "guild_id": guild.id,
        "welcome_id": channel.id + 1,  # другой канал — невалидно
        "info_id": 11, "roles_id": 22, "commands_id": 33,
    }
    _setup_send(monkeypatch, channel, guild, soft=soft)

    ok = await wc.send_welcome_message(make_client(), member)
    assert ok is True
    kw = channel.sent[0]
    assert isinstance(kw["embed"], discord.Embed)
    # Это стандартный welcome, не soft-баннер.
    assert kw.get("file") is None
    assert kw["embed"].author.name == "Ты стал нашим 1 981-м участником !!"


@pytest.mark.asyncio
async def test_send_custom_template_embed(monkeypatch):
    guild = FakeGuild(member_count=1981)
    channel = FakeChannel(guild=guild)
    guild._channels[channel.id] = channel
    member = make_member(guild)
    tpl = {"payload": {
        "title": "Custom welcome",
        "blocks": [{"type": "text", "text": "custom body"}],
    }}
    _setup_send(monkeypatch, channel, guild, template=tpl)

    ok = await wc.send_welcome_message(make_client(), member)
    assert ok is True
    kw = channel.sent[0]
    assert isinstance(kw["embed"], discord.Embed)
    assert kw["embed"].title == "Custom welcome"
    assert "custom body" in kw["embed"].description
    assert kw["embed"].author.name == "Ты стал нашим 1 981-м участником !!"
    assert kw["embed"].author.icon_url == "https://cdn/bot.png"
    assert kw["embed"].thumbnail.url == "https://cdn/x.png"
    no_cv2(kw.get("view"))


@pytest.mark.asyncio
async def test_send_custom_template_error_falls_back(monkeypatch):
    guild = FakeGuild(member_count=1981)
    channel = FakeChannel(guild=guild)
    guild._channels[channel.id] = channel
    member = make_member(guild)
    tpl = {"payload": {"blocks": [{"type": "unknown_type"}]}}
    _setup_send(monkeypatch, channel, guild, template=tpl)

    ok = await wc.send_welcome_message(make_client(), member)
    assert ok is True
    kw = channel.sent[0]
    assert isinstance(kw["embed"], discord.Embed)
    assert kw["embed"].author.name == "Ты стал нашим 1 981-м участником !!"


@pytest.mark.asyncio
async def test_no_cross_guild_channel(monkeypatch):
    """Канал не найден в гильдии участника → нет отправки,
    даже если такой ID есть на другом сервере бота."""
    guild = FakeGuild(member_count=10)
    other_guild = FakeGuild(gid=999)
    foreign_channel = FakeChannel(gid_placeholder := 555, guild=other_guild)
    other_guild._channels[foreign_channel.id] = foreign_channel

    channel = FakeChannel(gid_placeholder, guild=guild)
    member = make_member(guild)
    client = make_client()
    client.guilds = [guild, other_guild]
    monkeypatch.setattr(wc, "WELCOME_CHANNEL_ID", 555)
    patch_settings(monkeypatch, True)

    ok = await wc.send_welcome_message(client, member)
    assert ok is False
    assert foreign_channel.sent == []
    assert channel.sent == []


@pytest.mark.asyncio
async def test_member_without_avatar_and_disabled(monkeypatch):
    guild = FakeGuild(member_count=10)
    channel = FakeChannel(guild=guild)
    guild._channels[channel.id] = channel
    member = make_member(guild, avatar_url=None)
    member.bot = True
    _setup_send(monkeypatch, channel, guild)

    assert await wc.send_welcome_message(make_client(), member) is False
    assert channel.sent == []

    patch_settings(monkeypatch, False)
    member.bot = False
    assert await wc.send_welcome_message(make_client(), member) is False
    assert channel.sent == []


# ---------------------------------------------------------------------------
# send_simple_welcome_message — компактный текст Welcome @user
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_simple_welcome_sends_content_only(monkeypatch):
    guild = FakeGuild(member_count=10)
    channel = FakeChannel(guild=guild)
    guild._channels[channel.id] = channel
    member = make_member(guild)
    _setup_send(monkeypatch, channel, guild)

    ok = await wc.send_simple_welcome_message(make_client(), member)
    assert ok is True
    assert len(channel.sent) == 1
    kw = channel.sent[0]
    assert kw["content"] == "Welcome <@42>"
    assert "embed" not in kw and "view" not in kw


@pytest.mark.asyncio
async def test_simple_welcome_disabled_and_bot(monkeypatch):
    guild = FakeGuild(member_count=10)
    channel = FakeChannel(guild=guild)
    guild._channels[channel.id] = channel
    member = make_member(guild)
    _setup_send(monkeypatch, channel, guild)

    member.bot = True
    assert await wc.send_simple_welcome_message(make_client(), member) is False
    member.bot = False

    patch_settings(monkeypatch, False)
    assert await wc.send_simple_welcome_message(make_client(), member) is False
    assert channel.sent == []


@pytest.mark.asyncio
async def test_simple_welcome_no_channel_and_send_error(monkeypatch):
    guild = FakeGuild(member_count=10)
    member = make_member(guild)
    _setup_send(monkeypatch, FakeChannel(), guild)  # канал не в guild

    assert await wc.send_simple_welcome_message(make_client(), member) is False

    channel = FakeChannel(guild=guild)
    guild._channels[channel.id] = channel

    class _BoomChannel(FakeChannel):
        async def send(self, **kwargs):
            raise RuntimeError("discord down")

    boom = _BoomChannel(guild=guild)
    guild._channels[boom.id] = boom
    monkeypatch.setattr(wc, "WELCOME_CHANNEL_ID", boom.id)
    assert await wc.send_simple_welcome_message(make_client(), member) is False
