"""Focused migration invariants; no Discord network or production database."""
import asyncio
import json

import pytest

from services.owner_soft_install import Journal, InstallBlocked, preserve_emoji, apply_emoji_map


class FakeConnection:
    def __init__(self):
        self.rows = {}

    async def fetchrow(self, sql, *args):
        return self.rows.get(args[:3])

    async def execute(self, sql, *args):
        if sql.startswith("INSERT"):
            assert args[:3] not in self.rows
            self.rows[args[:3]] = {"state": "intent", "result": None}
        elif sql.startswith("UPDATE"):
            self.rows[args[:3]] = {"state": "done", "result": json.loads(args[3])}


def test_completed_step_is_verified_not_repeated():
    async def run():
        j = Journal(FakeConnection(), 1)
        calls = []
        async def action():
            calls.append("action")
            return {"id": 42}
        async def verify(value):
            assert value == {"id": 42}
            calls.append("verify")
        assert await j.once("create", action, verify) == {"id": 42}
        assert await j.once("create", action, verify) == {"id": 42}
        assert calls == ["action", "verify", "verify"]
    asyncio.run(run())


def test_uncertain_delivery_is_never_retried():
    async def run():
        j = Journal(FakeConnection(), 1)
        calls = []
        async def action():
            calls.append(1)
            raise TimeoutError
        async def verify(value):
            raise AssertionError
        with pytest.raises(TimeoutError):
            await j.once("send", action, verify)
        with pytest.raises(InstallBlocked, match="Неопределённый"):
            await j.once("send", action, verify)
        assert calls == [1]
    asyncio.run(run())


def test_preserve_actual_emoji_and_reject_unknown():
    assert preserve_emoji("👑 | Say", "say", True) == "👑 ・say."
    assert preserve_emoji("⚙️・настроить", "управление") == "⚙️⠀・управление."
    with pytest.raises(InstallBlocked):
        preserve_emoji("say", "say", True)


def test_emoji_map_does_not_add_unapproved_keys(monkeypatch):
    import config
    monkeypatch.setattr(config, "ASSET_EMOJIS", {"coin": ""})
    monkeypatch.setattr(config, "BADGE_EMOJIS", {"badge_iskra": ""})
    apply_emoji_map({"coin": "123", "badge_iskra": "456", "foreign": "789"})
    assert config.ASSET_EMOJIS == {"coin": "123"}
    assert config.BADGE_EMOJIS == {"badge_iskra": "456"}
