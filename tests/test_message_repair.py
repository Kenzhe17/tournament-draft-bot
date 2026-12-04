"""Regression tests for services/message_repair.py —
find_replacement_message bounded-scan ordering (SESSION 20).

Ключевое правило: скан, упёршийся в scan_limit, — НЕ полон.
«found» возвращается только после доказательства полноты
скана: даже единственный match не принимается, если за окном
могут быть ещё сообщения.
"""

import hashlib

import pytest

from services import message_repair as mrep


class _Author:
    def __init__(self, uid):
        self.id = uid


class _Guild:
    def __init__(self, gid):
        self.id = gid


class _ChannelRef:
    def __init__(self, cid):
        self.id = cid


class FakeMsg:
    def __init__(self, mid, text, author_id=42, guild_id=1,
                 channel_id=10):
        self.id = mid
        self.content = text
        self.components = []
        self.embeds = []
        self.author = _Author(author_id)
        self.guild = _Guild(guild_id)
        self.channel = _ChannelRef(channel_id)


class FakeBot:
    def __init__(self, uid=42):
        self.id = uid
        self.user = type("U", (), {"id": uid})()


class FakeChannel:
    def __init__(self, msgs):
        self._msgs = list(msgs)

    def history(self, limit=None, after=None):
        async def _gen():
            for m in self._msgs:
                yield m
        return _gen()


def _sig(text):
    return mrep.dump_hash(text)


@pytest.mark.asyncio
async def test_single_match_complete_scan_is_found():
    target = "replacement payload"
    ch = FakeChannel([
        FakeMsg(101, "noise"),
        FakeMsg(102, target),
    ])
    status, msg = await mrep.find_replacement_message(
        ch, after_id=0, expected_hash=_sig(target),
        bot_user=FakeBot(), scan_limit=100)
    assert status == "found" and msg is not None and msg.id == 102


@pytest.mark.asyncio
async def test_match_at_scan_limit_boundary_is_ambiguous():
    """Match найден, но скан упёрся в лимит → ambiguous,
    а не found: за окном могут быть ещё кандидаты."""
    target = "replacement payload"
    msgs = [FakeMsg(200 + i, f"m{i}") for i in range(5)]
    msgs.append(FakeMsg(300, target))
    ch = FakeChannel(msgs)
    status, msg = await mrep.find_replacement_message(
        ch, after_id=0, expected_hash=_sig(target),
        bot_user=FakeBot(), scan_limit=6)
    # history отдал 6 сообщений (5 noise + match) — это ровно
    # лимит: полнота не доказана → ambiguous.
    assert status == "ambiguous" and msg is None


@pytest.mark.asyncio
async def test_match_beyond_scan_limit_is_ambiguous():
    target = "replacement payload"
    msgs = [FakeMsg(400 + i, f"m{i}") for i in range(3)]
    msgs.append(FakeMsg(500, target))
    msgs.append(FakeMsg(501, "tail"))
    ch = FakeChannel(msgs)
    status, msg = await mrep.find_replacement_message(
        ch, after_id=0, expected_hash=_sig(target),
        bot_user=FakeBot(), scan_limit=4)
    assert status == "ambiguous" and msg is None


@pytest.mark.asyncio
async def test_two_matches_is_ambiguous():
    target = "replacement payload"
    ch = FakeChannel([
        FakeMsg(601, target),
        FakeMsg(602, target),
    ])
    status, msg = await mrep.find_replacement_message(
        ch, after_id=0, expected_hash=_sig(target),
        bot_user=FakeBot(), scan_limit=100)
    assert status == "ambiguous" and msg is None


@pytest.mark.asyncio
async def test_complete_scan_without_match_is_absent():
    ch = FakeChannel([FakeMsg(701, "noise"), FakeMsg(702, "x")])
    status, msg = await mrep.find_replacement_message(
        ch, after_id=0, expected_hash=_sig("never"),
        bot_user=FakeBot(), scan_limit=100)
    assert status == "absent" and msg is None


@pytest.mark.asyncio
async def test_foreign_author_never_matches():
    target = "replacement payload"
    ch = FakeChannel([FakeMsg(801, target, author_id=999)])
    status, msg = await mrep.find_replacement_message(
        ch, after_id=0, expected_hash=_sig(target),
        bot_user=FakeBot(), scan_limit=100)
    assert status == "absent"
