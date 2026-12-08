"""Regression: /quiztest must resolve the REAL registered cog name.

Production bug (SHA 045e762f): ``get_cog("QuizTime")`` never matched —
discord.py registers cogs by ``__cog_name__`` (== class name
``QuizTimeCog``), so ``_quiztest_host()`` always returned None and
/quiztest start replied "feature flag" even with V2 enabled.

These tests use a REAL ``commands.Bot`` cog registry — no mocked
``get_cog``.
"""
from types import SimpleNamespace

import discord
import pytest
from discord.ext import commands

from cogs.quiz_test import QuizTestCog


class _StubV2Host:
    """Minimal stand-in for QuizTimeV2Host."""


class QuizTimeCog(commands.Cog):
    """Stub occupying the REAL registered cog name — same
    ``__cog_name__`` discord.py derives from the class name."""

    def __init__(self, bot: commands.Bot) -> None:
        self._host = _StubV2Host()
        self._raise = False
        self._return_none = False

    def _v2(self):
        if self._raise:
            raise RuntimeError("host init boom")
        if self._return_none:
            return None
        return self._host

    async def _resolve_pack_ids(self, guild_id: int, raw: str):
        return [11, 22]


def _bot() -> commands.Bot:
    return commands.Bot(command_prefix="!", intents=discord.Intents.none())


async def _mk_cog(bot: commands.Bot, *, with_qt: bool = True):
    qt_cog = None
    if with_qt:
        qt_cog = QuizTimeCog(bot)
        await bot.add_cog(qt_cog)
    qc = QuizTestCog(bot)
    await bot.add_cog(qc)
    return qc, qt_cog


@pytest.mark.asyncio
async def test_quiztest_host_resolves_registered_cog_name():
    """REAL registry: get_cog must find QuizTimeCog — the bug was
    looking up 'QuizTime' (slash-command name), which is never a
    registered cog name."""
    bot = _bot()
    qc, qt_cog = await _mk_cog(bot)
    try:
        host, err = qc._quiztest_host()
        assert err is None
        assert host is qt_cog._host
    finally:
        await bot.remove_cog("QuizTestCog")
        await bot.remove_cog("QuizTimeCog")


@pytest.mark.asyncio
async def test_missing_cog_diagnosed():
    bot = _bot()
    qc, _ = await _mk_cog(bot, with_qt=False)
    try:
        host, err = qc._quiztest_host()
        assert host is None
        assert err == "quiz_cog_missing"
    finally:
        await bot.remove_cog("QuizTestCog")


@pytest.mark.asyncio
async def test_feature_disabled_distinguished(monkeypatch):
    """_v2() -> None + flag off => 'feature_disabled' (не generic)."""
    import config
    monkeypatch.setattr(config, "quiz_time_v2_enabled",
                        lambda: False)
    bot = _bot()
    qc, qt_cog = await _mk_cog(bot)
    qt_cog._return_none = True
    try:
        host, err = qc._quiztest_host()
        assert host is None
        assert err == "feature_disabled"
    finally:
        await bot.remove_cog("QuizTestCog")
        await bot.remove_cog("QuizTimeCog")


@pytest.mark.asyncio
async def test_host_init_failure_distinguished():
    bot = _bot()
    qc, qt_cog = await _mk_cog(bot)
    qt_cog._raise = True
    try:
        host, err = qc._quiztest_host()
        assert host is None
        assert err == "host_init_failed"
    finally:
        await bot.remove_cog("QuizTestCog")
        await bot.remove_cog("QuizTimeCog")


@pytest.mark.asyncio
async def test_resolve_pack_ids_uses_registered_cog_name():
    bot = _bot()
    qc, _ = await _mk_cog(bot)
    try:
        interaction = SimpleNamespace(guild_id=777)
        assert await qc._resolve_pack_ids(interaction, "approved") \
            == [11, 22]
    finally:
        await bot.remove_cog("QuizTestCog")
        await bot.remove_cog("QuizTimeCog")


@pytest.mark.asyncio
async def test_resolve_pack_ids_missing_cog_returns_none():
    bot = _bot()
    qc, _ = await _mk_cog(bot, with_qt=False)
    try:
        interaction = SimpleNamespace(guild_id=777)
        assert await qc._resolve_pack_ids(interaction, "approved") \
            is None
    finally:
        await bot.remove_cog("QuizTestCog")
