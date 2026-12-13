"""Durable UI replacement: fake Discord, real migration journal protocol."""
import asyncio
from types import SimpleNamespace as NS

import discord
import pytest

from services import owner_ui_recreate as ui, owner_soft_install as core
import json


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
            self.rows[args[:3]] = {"state": "done" if "SET state='done'" in sql else "intent",
                                  "result": None if "SET result=NULL" in sql else json.loads(args[3])}


def test_replacement_identity_rejects_foreign_bot_or_wrong_slot():
    guild = NS(id=1)
    bot = NS(user=NS(id=2))
    msg = NS(id=3, author=NS(id=2), components=[
        NS(custom_id="rz3:hub:v2:1:bots:profile"),
        NS(custom_id="rz3:hub:v2:1:bots:stats")])
    ui.verify_identity(bot, guild, "profile_hub", msg, 3)
    with pytest.raises(core.InstallBlocked):
        ui.verify_identity(bot, guild, "shop_hub", msg, 3)
    msg.author.id = 9
    with pytest.raises(core.InstallBlocked):
        ui.verify_identity(bot, guild, "profile_hub", msg, 3)


@pytest.mark.parametrize("ambiguous", [False, True])
def test_replacement_journal_and_exact_cleanup(monkeypatch, ambiguous):
    async def run():
        async def no_sleep(delay):
            pass
        monkeypatch.setattr(asyncio, "sleep", no_sleep)
        guild, bot = NS(id=1), NS(user=NS(id=2))
        slot, cid = "profile_hub", 10
        state = {"binding": NS(active=True, channel_id=cid, message_id=20, generation=1)}
        messages = {}
        calls = []
        class Channel:
            id = cid
            async def fetch_message(self, mid):
                if mid not in messages:
                    raise discord.NotFound(NS(status=404, reason="Not Found"), "missing")
                return messages[mid]
            async def send(self, **kwargs):
                calls.append("send")
                message = make_message(21)
                messages[21] = message
                if ambiguous:
                    raise TimeoutError("unknown send")
                return message
        channel = Channel()
        def make_message(mid):
            async def delete():
                calls.append(("delete", mid))
                del messages[mid]
            return NS(id=mid, author=NS(id=2), components=[
                NS(custom_id=x) for x in ui.required_ids(guild.id, slot)], delete=delete)
        messages[20] = make_message(20)
        async def read_bound(*a):
            b = state["binding"]
            return b, channel, messages[b.message_id]
        async def get(*a):
            return state["binding"]
        async def bind(gid, s, c, mid, *, expected_generation):
            assert expected_generation == state["binding"].generation
            calls.append("bind")
            state["binding"] = NS(active=True, channel_id=c, message_id=mid,
                                  generation=expected_generation+1)
        async def render(*a):
            return object(), []
        async def verify(g, s, msg, c):
            assert msg.id == 21 and c == cid
        monkeypatch.setattr(core, "read_bound_ui", read_bound)
        monkeypatch.setattr(core, "verify_ui_message", verify)
        monkeypatch.setattr(ui.ui_bindings_store, "get", get)
        monkeypatch.setattr(ui.ui_bindings_store, "bind", bind)
        monkeypatch.setattr(ui, "render", render)
        conn = FakeConnection()
        journal = core.Journal(conn, guild.id)
        if ambiguous:
            with pytest.raises(TimeoutError):
                await ui.stage_slot(bot, guild, journal, slot, channel, None)
            with pytest.raises(core.InstallBlocked, match="Неопределённый"):
                await ui.stage_slot(bot, guild, core.Journal(conn, guild.id), slot, channel, None)
            assert calls == ["send"]
            assert state["binding"].message_id == 20 and 20 in messages
        else:
            receipt, finish = await ui.stage_slot(bot, guild, journal, slot, channel, None)
            assert receipt == {"id": 21, "channel_id": cid}
            assert state["binding"].message_id == 21 and 20 in messages
            await finish()
            assert set(messages) == {21}
            receipt, finish = await ui.stage_slot(bot, guild, core.Journal(conn, guild.id), slot, channel, None)
            await finish()
            assert calls == ["send", "bind", ("delete", 20)]
    asyncio.run(run())


def test_rep_replacement_rejects_other_rating_controls():
    guild = NS(id=1)
    bot = NS(user=NS(id=2))
    msg = NS(id=3, author=NS(id=2), components=[
        NS(custom_id="rz3:rt:rep:-1"), NS(custom_id="rz3:rt:rep:1")])
    ui.verify_identity(bot, guild, "ratings_rep", msg, 3)
    msg.components[1].custom_id = "rz3:rt:voice:1"
    with pytest.raises(core.InstallBlocked):
        ui.verify_identity(bot, guild, "ratings_rep", msg, 3)
