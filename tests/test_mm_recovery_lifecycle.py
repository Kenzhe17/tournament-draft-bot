"""Matchmaking startup recovery lifecycle tests."""

from types import SimpleNamespace

import pytest

from cogs import mm


@pytest.mark.asyncio
async def test_queue_recovery_waits_for_gateway_ready(monkeypatch):
    events = []

    async def wait_until_ready():
        events.append("ready")

    async def fake_sleep(seconds):
        events.append(("sleep", seconds))

    monkeypatch.setattr(mm.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(mm.mm_search_store, "all", lambda: [])

    cog = SimpleNamespace(bot=SimpleNamespace(
        wait_until_ready=wait_until_ready,
    ))

    await mm.MMCog._recover_queues(cog)

    assert events == ["ready", ("sleep", 10)]
