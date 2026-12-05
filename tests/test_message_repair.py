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


# ------------------------------------------------------------------
# SESSION 20A R1: durable attempt marker identity
# ------------------------------------------------------------------

def test_marker_line_and_exact_match():
    token = "a1b2c3d4e5f6"
    line = mrep.repair_marker_line(token)
    assert line.startswith("-# ") and token in line
    assert mrep.marker_in_texts(f"card body\n{line}", token)
    # token внутри более длинной hex-строки — не marker.
    assert not mrep.marker_in_texts(f"xx{token}yy", token)
    assert not mrep.marker_in_texts("no marker", token)
    assert not mrep.marker_in_texts("anything", "")


@pytest.mark.asyncio
async def test_marker_plus_hash_match_is_found():
    token = "deadbeefcafe"
    body = "карточка турнира"
    marker_line = mrep.repair_marker_line(token)
    msg_text = f"{body}\n{marker_line}"
    # expected_hash считается по тому же дампу, что и сообщение.
    sig = mrep.dump_hash(msg_text)
    msgs = [FakeMsg(101, "noise"), FakeMsg(102, msg_text)]
    ch = FakeChannel(msgs)
    status, found = await mrep.find_replacement_message(
        ch, after_id=50, expected_hash=sig,
        bot_user=FakeBot(), guild_id=1, expected_marker=token)
    assert status == "found" and found.id == 102


@pytest.mark.asyncio
async def test_hash_match_without_marker_is_not_adopted():
    """Одинаковый контент без attempt-маркера — НЕ наш repair:
    auto-adoption запрещён."""
    token = "deadbeefcafe"
    body = "карточка турнира"
    sig = mrep.dump_hash(body)
    msgs = [FakeMsg(101, body)]  # hash совпадает, marker нет
    ch = FakeChannel(msgs)
    status, _ = await mrep.find_replacement_message(
        ch, after_id=50, expected_hash=sig,
        bot_user=FakeBot(), guild_id=1, expected_marker=token)
    assert status == "absent"


@pytest.mark.asyncio
async def test_marker_without_hash_match_is_ambiguous():
    """Наш marker есть, но контент разошёлся — integrity-
    конфликт: ambiguous, не auto-adoption."""
    token = "deadbeefcafe"
    sig = mrep.dump_hash("expected body")
    msgs = [FakeMsg(101, f"edited body\n{mrep.repair_marker_line(token)}")]
    ch = FakeChannel(msgs)
    status, _ = await mrep.find_replacement_message(
        ch, after_id=50, expected_hash=sig,
        bot_user=FakeBot(), guild_id=1, expected_marker=token)
    assert status == "ambiguous"


@pytest.mark.asyncio
async def test_legacy_hash_only_still_matches_without_marker():
    """Legacy intent без marker → hash-only matching (консервативно,
    как раньше)."""
    body = "карточка турнира"
    sig = mrep.dump_hash(body)
    msgs = [FakeMsg(101, body)]
    ch = FakeChannel(msgs)
    status, found = await mrep.find_replacement_message(
        ch, after_id=50, expected_hash=sig,
        bot_user=FakeBot(), guild_id=1)
    assert status == "found" and found.id == 101


@pytest.mark.asyncio
async def test_parse_failure_makes_scan_ambiguous():
    """Нечитаемое сообщение в скане → ambiguous (fail closed),
    даже при наличии полного match."""
    token = "deadbeefcafe"
    body = "карточка"
    sig = mrep.dump_hash(f"{body}\n{mrep.repair_marker_line(token)}")

    class BadMsg(FakeMsg):
        @property
        def content(self):
            raise RuntimeError("decode failed")

        @content.setter
        def content(self, v):
            pass

    good = FakeMsg(101, f"{body}\n{mrep.repair_marker_line(token)}")
    bad = BadMsg(102, "x")
    msgs = [good, bad]
    ch = FakeChannel(msgs)
    status, _ = await mrep.find_replacement_message(
        ch, after_id=50, expected_hash=sig,
        bot_user=FakeBot(), guild_id=1, expected_marker=token)
    assert status == "ambiguous"


# ------------------------------------------------------------------
# SESSION 20C P2 — known_message_id receipt identity
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_verify_known_receipt_happy_path():
    """Bot author + guild + channel + marker + hash → True."""
    token = "cafe1234"
    body = "карточка"
    text = f"{body}\n{mrep.repair_marker_line(token)}"
    msg = FakeMsg(555, text)
    ok = await mrep.verify_known_receipt(
        msg, bot_user=FakeBot(), guild_id=1, channel_id=10,
        marker=token, payload_sig=_sig(text))
    assert ok is True


@pytest.mark.asyncio
async def test_verify_known_receipt_rejects_foreign_author():
    token = "cafe1234"
    text = f"x\n{mrep.repair_marker_line(token)}"
    msg = FakeMsg(555, text, author_id=999)  # не бот
    ok = await mrep.verify_known_receipt(
        msg, bot_user=FakeBot(), guild_id=1, channel_id=10,
        marker=token, payload_sig=_sig(text))
    assert ok is False


@pytest.mark.asyncio
async def test_verify_known_receipt_rejects_wrong_guild_channel():
    token = "cafe1234"
    text = f"x\n{mrep.repair_marker_line(token)}"
    sig = _sig(text)
    for kw in ({"guild_id": 2}, {"channel_id": 99}):
        msg = FakeMsg(555, text)
        args = dict(bot_user=FakeBot(), guild_id=1,
                    channel_id=10, marker=token, payload_sig=sig)
        args.update(kw)
        ok = await mrep.verify_known_receipt(msg, **args)
        assert ok is False


@pytest.mark.asyncio
async def test_verify_known_receipt_marker_mismatch():
    """Чужой attempt marker под известным msg_id → False."""
    text = f"x\n{mrep.repair_marker_line('other999')}"
    msg = FakeMsg(555, text)
    ok = await mrep.verify_known_receipt(
        msg, bot_user=FakeBot(), guild_id=1, channel_id=10,
        marker="cafe1234", payload_sig=_sig(text))
    assert ok is False


@pytest.mark.asyncio
async def test_verify_known_receipt_hash_mismatch():
    text = "изменённый контент"
    msg = FakeMsg(555, text)
    ok = await mrep.verify_known_receipt(
        msg, bot_user=FakeBot(), guild_id=1, channel_id=10,
        marker=None, payload_sig=_sig("другой контент"))
    assert ok is False


@pytest.mark.asyncio
async def test_verify_known_receipt_legacy_hash_only():
    """Legacy intent без token: hash-only проверка — совпал →
    True; нет ни marker ни sig → False (fail closed)."""
    text = "legacy card body"
    msg = FakeMsg(555, text)
    ok = await mrep.verify_known_receipt(
        msg, bot_user=FakeBot(), guild_id=1, channel_id=10,
        marker=None, payload_sig=_sig(text))
    assert ok is True
    ok2 = await mrep.verify_known_receipt(
        msg, bot_user=FakeBot(), guild_id=1, channel_id=10,
        marker=None, payload_sig=None)
    assert ok2 is False
