"""Access panel publisher retry-state regression tests."""

from types import SimpleNamespace

import pytest

from cogs import access


@pytest.mark.asyncio
async def test_failed_panel_publish_is_not_marked_ready_and_retries(monkeypatch):
    guild = SimpleNamespace(id=12345)
    bot = SimpleNamespace()
    cog = access.AccessCog(bot)
    outcomes = iter([False, True])
    calls = []

    async def fake_ensure_panel(current_guild):
        calls.append(current_guild.id)
        return next(outcomes)

    monkeypatch.setattr(access, "ensure_panel", fake_ensure_panel)

    assert await cog._ensure_panel_ready(guild) is False
    assert guild.id not in cog._panel_ready

    # A subsequent scheduler tick retries the failed publish.
    assert await cog._ensure_panel_ready(guild) is True
    assert guild.id in cog._panel_ready
    assert calls == [guild.id, guild.id]

    # Successful readiness is memoized within this process.
    assert await cog._ensure_panel_ready(guild) is True
    assert calls == [guild.id, guild.id]
