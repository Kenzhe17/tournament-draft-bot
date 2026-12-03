"""Тесты welcome-карточки Session 18: контракт текста, member_count,
отсутствие кнопок, fallback без thumbnail, безопасные каналы."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

import services.welcome_card as wc


def _member(member_count=128):
    return SimpleNamespace(
        id=42, mention="<@42>", display_name="Tester",
        display_avatar=SimpleNamespace(url="https://cdn.example/a.png"),
        guild=SimpleNamespace(member_count=member_count),
    )


def _all_text(view) -> str:
    """Собрать весь текст из TextDisplay (включая вложенные в Section)."""
    parts = []

    def walk(item):
        if isinstance(item, discord.ui.TextDisplay):
            parts.append(item.content)
        for child in getattr(item, "children", []) or []:
            walk(child)

    for child in view.container.children:
        walk(child)
    return "\n".join(parts)


def test_welcome_view_title_and_body():
    view = wc.build_welcome_view(
        _member(128),
        channels=[("info", "<#111>"), ("chat", "<#222>")],
        member_count=128,
    )
    assert isinstance(view, discord.ui.LayoutView)
    text = _all_text(view)
    assert "welcome to r!z3, enjoy your stay!" in text
    assert "<@42> добро пожаловать" in text
    assert "<#111>" in text and "<#222>" in text
    assert "128" in text
    # Ровно одна реализация welcome — без кнопок.
    rows = [c for c in view.container.children
            if isinstance(c, discord.ui.ActionRow)]
    assert rows == []


def test_member_count_no_artificial_increment():
    view = wc.build_welcome_view(_member(77), member_count=77)
    text = _all_text(view)
    assert "77" in text


def test_thumbnail_optional():
    member = _member(10)
    member.display_avatar = None
    view = wc.build_welcome_view(member, member_count=10)
    text = _all_text(view)
    assert "добро пожаловать" in text


def _guild(channels=None):
    channels = channels or {}
    return SimpleNamespace(
        id=1,
        get_channel=lambda cid: channels.get(cid),
        fetch_channel=AsyncMock(side_effect=lambda cid: channels.get(cid)),
    )


class _FakeChannel:
    def __init__(self, cid):
        self.id = cid


@pytest.mark.asyncio
async def test_resolve_channels_skips_invalid(monkeypatch):
    monkeypatch.setattr(wc, "INFO_CHANNEL_ID", 100)
    monkeypatch.setattr(wc, "ROLES_CHANNEL_ID", 0)
    monkeypatch.setattr(wc, "CHAT_CHANNEL_ID", 0)
    guild = _guild({100: _FakeChannel(100)})
    chans = await wc.resolve_welcome_channels(guild)
    assert chans == [("info", "<#100>")]


@pytest.mark.asyncio
async def test_resolve_channels_all_missing(monkeypatch):
    monkeypatch.setattr(wc, "INFO_CHANNEL_ID", 0)
    monkeypatch.setattr(wc, "ROLES_CHANNEL_ID", 0)
    monkeypatch.setattr(wc, "CHAT_CHANNEL_ID", 0)
    guild = _guild()
    assert await wc.resolve_welcome_channels(guild) == []


@pytest.mark.asyncio
async def test_resolve_channels_none_guild():
    chans = await wc.resolve_welcome_channels(None)
    assert chans == []
