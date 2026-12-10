"""Quiz Time startup recovery lifecycle tests."""

import asyncio
from types import SimpleNamespace

import pytest

from cogs import quiz_time


@pytest.mark.asyncio
async def test_quiz_recovery_waits_for_gateway_before_db_and_discord_cleanup(
    monkeypatch,
):
    events = []

    async def wait_until_ready():
        events.append("ready")

    async def list_unfinished_sessions():
        events.append("list_unfinished")
        return []

    async def sessions_needing_finalize():
        events.append("needs_finalize")
        return []

    monkeypatch.setattr(
        quiz_time.quiz_time_store,
        "list_unfinished_sessions",
        list_unfinished_sessions,
    )
    monkeypatch.setattr(
        quiz_time.quiz_time_store,
        "sessions_needing_finalize",
        sessions_needing_finalize,
    )

    cog = SimpleNamespace(bot=SimpleNamespace(
        wait_until_ready=wait_until_ready,
    ))

    await quiz_time.QuizTimeCog._recover_on_start(cog)

    assert events == ["ready", "list_unfinished", "needs_finalize"]


@pytest.mark.asyncio
async def test_quiz_watchdog_waits_for_gateway_before_first_sweep(monkeypatch):
    events = []

    async def wait_until_ready():
        events.append("ready")

    async def stop_before_sweep(seconds):
        events.append(("sleep", seconds))
        raise asyncio.CancelledError

    monkeypatch.setattr(quiz_time.asyncio, "sleep", stop_before_sweep)
    cog = SimpleNamespace(
        bot=SimpleNamespace(wait_until_ready=wait_until_ready),
    )

    with pytest.raises(asyncio.CancelledError):
        await quiz_time.QuizTimeCog._watchdog_loop(cog)

    assert events == ["ready", ("sleep", 60)]
