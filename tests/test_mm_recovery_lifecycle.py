"""Matchmaking startup recovery lifecycle tests."""

import asyncio
from types import SimpleNamespace

import pytest

from cogs import mm
from services import match_channel_pool


@pytest.mark.asyncio
async def test_queue_recovery_waits_for_gateway_ready(monkeypatch):
    events = []

    async def wait_until_ready():
        events.append("ready")

    async def fake_sleep(seconds):
        events.append(("sleep", seconds))

    monkeypatch.setattr(mm.asyncio, "sleep", fake_sleep)
    async def apply_resting_permissions(_bot):
        events.append("permissions")

    monkeypatch.setattr(
        match_channel_pool, "apply_resting_permissions",
        apply_resting_permissions,
    )
    monkeypatch.setattr(mm.mm_search_store, "all", lambda: [])

    cog = SimpleNamespace(bot=SimpleNamespace(
        wait_until_ready=wait_until_ready,
    ))

    await mm.MMCog._recover_queues(cog)

    assert events == ["ready", ("sleep", 10), "permissions"]


@pytest.mark.asyncio
async def test_match_sweeper_waits_for_gateway_ready(monkeypatch):
    events = []

    async def wait_until_ready():
        events.append("ready")

    async def recover_initial_queue_state():
        events.append("recovered")

    async def stop_after_first_sleep(seconds):
        events.append(("sleep", seconds))
        raise asyncio.CancelledError

    monkeypatch.setattr(mm.asyncio, "sleep", stop_after_first_sleep)
    cog = SimpleNamespace(
        bot=SimpleNamespace(wait_until_ready=wait_until_ready),
        _queue_recovery_task=recover_initial_queue_state(),
    )

    await mm.MMCog._match_sweeper(cog)

    assert events == ["ready", "recovered", ("sleep", 10)]
