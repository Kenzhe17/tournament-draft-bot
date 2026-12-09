"""Lifecycle tests for persistent ticket-view restoration."""

from types import SimpleNamespace

import pytest

from cogs import social_tickets


@pytest.mark.asyncio
async def test_ticket_service_restores_after_gateway_ready_when_cache_was_empty(
    monkeypatch,
):
    """setup_hook/cog_load can run before READY, when bot.guilds is empty."""
    calls = []

    async def fake_ensure_service(bot, guild):
        calls.append((bot, guild))
        return "enabled"

    monkeypatch.setattr(social_tickets, "ensure_service", fake_ensure_service)

    guild = SimpleNamespace(id=123)
    bot = SimpleNamespace(guilds=[])
    cog = social_tickets.SocialTicketsCog(bot)

    await cog.cog_load()
    assert calls == []

    # Simulate the first READY: discord.py has now populated the guild cache.
    bot.guilds = [guild]
    await cog.on_ready()

    assert calls == [(bot, guild)]

    # READY also fires after reconnects. ensure_service owns idempotency.
    await cog.on_ready()
    assert calls == [(bot, guild), (bot, guild)]
