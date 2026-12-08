"""Offline runtime regression: journal rate-limit and ambiguous delivery."""
import asyncio
import json
from unittest.mock import patch

import discord
from services import owner_soft_install as install


class FakeConnection:
    def __init__(self):
        self.rows = {}

    async def fetchrow(self, sql, *args):
        return self.rows.get(args[:3])

    async def execute(self, sql, *args):
        if sql.startswith("INSERT"):
            assert args[:3] not in self.rows
            self.rows[args[:3]] = {"state": "intent", "result": None}
        elif "SET result=NULL" in sql:
            self.rows[args[:3]]["result"] = None
        elif sql.startswith("UPDATE"):
            self.rows[args[:3]] = {
                "state": "done" if "SET state='done'" in sql else "intent",
                "result": json.loads(args[3]),
            }


async def run_smoke():
    conn = FakeConnection()
    journal = install.Journal(conn, 1)
    calls, waits = [], []

    async def verify(result):
        assert result == {"id": 42}

    async def create():
        calls.append("create")
        if len(calls) == 1:
            raise discord.RateLimited(685.5)
        return {"id": 42}

    async def sleep(delay):
        waits.append(delay)
        if delay > 600:
            row = next(iter(conn.rows.values()))
            assert row["result"]["_not_sent_until"] > install.time.time()

    with patch.object(install, "pre_dispatch_limit", return_value=True), patch.object(
        install.asyncio, "sleep", side_effect=sleep
    ):
        assert await journal.once("role:dawn", create, verify, retry_pre_dispatch=True) == {"id": 42}
        assert await journal.once("role:dawn", create, verify, retry_pre_dispatch=True) == {"id": 42}
        assert len(calls) == 2
        assert len(waits) == 2 and waits[-1] >= 686

    async def ambiguous():
        raise discord.RateLimited(1)

    with patch.object(install.asyncio, "sleep", side_effect=sleep):
        try:
            await journal.once("role:ambiguous", ambiguous, verify, retry_pre_dispatch=True)
        except discord.RateLimited:
            pass
        else:
            raise AssertionError("Unproven exception was retried")
        try:
            await journal.once("role:ambiguous", ambiguous, verify, retry_pre_dispatch=True)
        except install.InstallBlocked:
            pass
        else:
            raise AssertionError("Uncertain intent was retried")

    async def interrupted(delay):
        if delay > 600:
            raise asyncio.CancelledError()

    async def limited():
        raise discord.RateLimited(685.5)

    with patch.object(install, "pre_dispatch_limit", return_value=True), patch.object(
        install.asyncio, "sleep", side_effect=interrupted
    ):
        try:
            await journal.once("role:restart", limited, verify, retry_pre_dispatch=True)
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("Expected interruption")
    async def success():
        return {"id": 42}
    with patch.object(install.asyncio, "sleep", return_value=None):
        assert await install.Journal(conn, 1).once(
            "role:restart", success, verify, retry_pre_dispatch=True
        ) == {"id": 42}




def check_layout_verification():
    from types import SimpleNamespace
    from unittest.mock import patch
    expected = "🪐⠀・начало."
    text_type = discord.ChannelType.text
    assert install.layout_name_matches(expected, expected, text_type)
    assert install.layout_name_matches("🪐・начало", expected, text_type)
    assert install.layout_name_matches("🪐-・начало.", expected, text_type)
    assert not install.layout_name_matches("🪐・доступ", expected, text_type)
    assert not install.layout_name_matches("🪐・начало..", expected, text_type)
    assert not install.layout_name_matches("🪐・начало", expected, discord.ChannelType.voice)
    assert install.layout_name_matches("🗝⠀・доступ.", "🗝️⠀・доступ.", text_type)
    channel = SimpleNamespace(id=123, name="🪐・начало", type=text_type, category_id=456)
    receipt = {"id": 123, "acl": [[11, 12, 13]], "parent": 456}
    with patch.object(install, "channel_acl", return_value=[(11, 12, 13)]):
        install.verify_layout_name(channel, expected, receipt, parent=456)
        try:
            install.verify_layout_name(channel, expected, receipt, parent=999)
        except install.InstallBlocked:
            pass
        else:
            raise AssertionError("Parent change was accepted")
    with patch.object(install, "channel_acl", return_value=[(11, 12, 14)]):
        try:
            install.verify_layout_name(channel, expected, receipt, parent=456)
        except install.InstallBlocked:
            pass
        else:
            raise AssertionError("ACL change was accepted")


if __name__ == "__main__":
    check_layout_verification()
    asyncio.run(run_smoke())
    print("Soft create rate-limit journal smoke OK")
