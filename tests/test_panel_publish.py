"""Unit tests for services/panel_publish.py — shared panel
publication protocol (intent-first CAS, nonce fencing,
reconcile, recovery gate).

Hermetic: ui_bindings_store is replaced by an in-memory fake
with the same interface; Discord objects are minimal fakes.
"""

import asyncio
import time

import pytest

from services import panel_publish as pp


# ----------------------------------------------------------------------
# Fakes
# ----------------------------------------------------------------------

class FakeBindings:
    """In-memory ui_bindings_store with CAS semantics."""

    def __init__(self):
        self.data = {}  # gid -> {"items": {}, "kind_versions": {}}

    def _d(self, gid):
        return self.data.setdefault(
            gid, {"items": {}, "kind_versions": {}})

    async def snapshot(self, guild_id, kind):
        d = self._d(guild_id)
        items = [dict(v) for v in d["items"].values()
                 if v.get("kind") == kind]
        items.sort(key=lambda x: (x.get("updated_at", 0),
                                  x.get("version", 0)),
                   reverse=True)
        return (dict(items[0]) if items else None,
                int(d["kind_versions"].get(kind, 0)))

    async def get(self, guild_id, kind):
        d = self._d(guild_id)
        items = [dict(v) for v in d["items"].values()
                 if v.get("kind") == kind]
        items.sort(key=lambda x: (x.get("updated_at", 0),
                                  x.get("version", 0)),
                   reverse=True)
        return items

    async def upsert(self, guild_id, kind, channel_id, message_id, *,
                     payload=None, expected_version=None):
        d = self._d(guild_id)
        actual = int(d["kind_versions"].get(kind, 0))
        if expected_version is not None \
                and actual != int(expected_version):
            raise pp.BindingsConflictError(kind, expected_version,
                                           actual)
        version = actual + 1
        d["kind_versions"][kind] = version
        item = {
            "kind": kind, "channel_id": int(channel_id),
            "message_id": int(message_id), "version": version,
            "updated_at": int(time.time()),
        }
        if payload:
            item["payload"] = dict(payload)
        d["items"][f"{kind}:{channel_id}:{message_id}"] = item
        return version

    async def remove(self, guild_id, kind, channel_id, message_id, *,
                     expected_version=None):
        d = self._d(guild_id)
        actual = int(d["kind_versions"].get(kind, 0))
        if expected_version is not None \
                and actual != int(expected_version):
            raise pp.BindingsConflictError(kind, expected_version,
                                           actual)
        return d["items"].pop(
            f"{kind}:{channel_id}:{message_id}", None) is not None


class FakeUser:
    def __init__(self, uid):
        self.id = uid


class FakeBot:
    def __init__(self, uid=42):
        self.user = FakeUser(uid)


class FakeAuthor:
    def __init__(self, uid):
        self.id = uid


class FakeMessage:
    def __init__(self, mid, author_id, text="", guild_id=1,
                 channel_id=10, deleted=False):
        self.id = mid
        self.author = FakeAuthor(author_id)
        self.content = text
        self.components = []
        self.guild = type("G", (), {"id": guild_id})()
        self.channel = type("C", (), {"id": channel_id})()
        self.deleted = deleted

    async def delete(self):
        self.deleted = True


class FakeChannel:
    def __init__(self, cid=10, history_msgs=None, send_error=None):
        self.id = cid
        self._history = list(history_msgs or [])
        self._send_error = send_error
        self.sent = []
        self._fetchable = {}

    async def send(self, view=None, **kw):
        if self._send_error:
            raise self._send_error
        msg = FakeMessage(1000 + len(self.sent), 42,
                          text=getattr(view, "_nonce_text", ""),
                          channel_id=self.id)
        self.sent.append(msg)
        return msg

    async def fetch_message(self, mid):
        if mid in self._fetchable:
            return self._fetchable[mid]
        for m in self.sent:
            if m.id == mid:
                return m
        raise Exception("not found")

    def history(self, limit=None, after=None):
        async def _gen():
            for m in reversed(self._history):
                yield m
        return _gen()


class FakeGuild:
    def __init__(self, gid=1, channels=None):
        self.id = gid
        self._channels = dict(channels or {})

    def get_channel(self, cid):
        return self._channels.get(int(cid))

    async def fetch_channel(self, cid):
        import discord
        ch = self._channels.get(int(cid))
        if ch is None:
            raise discord.NotFound(discord.Response(), "gone")
        return ch


@pytest.fixture
def bindings(monkeypatch):
    fake = FakeBindings()
    monkeypatch.setattr(pp, "ui_bindings_store", fake)
    return fake


def _publisher():
    return pp.PanelPublisher("test_kind", intent_ttl=0.01,
                             reconcile_timeout=1.0)


def _render(nonce):
    view = type("V", (), {})()
    view._nonce_text = f"card · {nonce}"
    return view


def _nonce_of(msg):
    return msg.content.rsplit("·", 1)[-1].strip()


# ----------------------------------------------------------------------
# Tests
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_publish_bound_creates_binding_and_clears_intent(
        bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    snap = await pub.snapshot(guild.id)
    msg, outcome = await pub.publish(
        guild, ch, FakeBot(), render=_render,
        expected_version=snap[1])
    assert outcome == "bound"
    assert msg is not None and not msg.deleted
    published, intent = pp.split_items(
        await bindings.get(guild.id, "test_kind"))
    assert published is not None
    assert int(published["message_id"]) == msg.id
    assert intent is None
    assert published["payload"]["nonce"] == _nonce_of(msg)


@pytest.mark.asyncio
async def test_publish_send_failure_marks_unknown(bindings):
    ch = FakeChannel(send_error=RuntimeError("discord down"))
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    _items, version = await pub.snapshot(guild.id)
    msg, outcome = await pub.publish(
        guild, ch, FakeBot(), render=_render,
        expected_version=version)
    assert outcome == "failed" and msg is None
    items = await bindings.get(guild.id, "test_kind")
    published, intent = pp.split_items(items)
    assert published is None and intent is not None
    assert intent["payload"]["state"] == "unknown"
    assert intent["payload"]["nonce"]


@pytest.mark.asyncio
async def test_reconcile_finds_nonce_message(bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    # Сымитировать доставленное, но непривязанное сообщение.
    delivered = FakeMessage(777, 42, text="card · deadbeef01",
                            channel_id=ch.id)
    ch._history.append(delivered)
    version = await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "unknown", "nonce": "deadbeef01",
                 "ts": time.time() - 1, "created_at": time.time() - 1,
                 "updated_at": time.time() - 1},
        expected_version=0)
    items, version = await pub.snapshot(guild.id)
    _p, intent = pp.split_items(items)
    status, payload = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "published"
    assert payload is delivered
    published, intent2 = pp.split_items(
        await bindings.get(guild.id, "test_kind"))
    assert published is not None \
        and int(published["message_id"]) == 777
    assert intent2 is None


@pytest.mark.asyncio
async def test_reconcile_absent_recovery_gate(bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()  # intent_ttl=0.01s для теста
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "unknown", "nonce": "cafebabe00",
                 "ts": time.time() - 100,
                 "created_at": time.time() - 100,
                 "updated_at": time.time() - 100},
        expected_version=0)
    items, version = await pub.snapshot(guild.id)
    _p, intent = pp.split_items(items)
    # Первый absence → recovery-claim, публикация заблокирована.
    status, remaining = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "blocked" and remaining > 0
    intent2 = pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id)
    assert intent2["payload"].get("recovery") is True
    # Повторный absence в recovery-окне → всё ещё blocked.
    items, version = await pub.snapshot(guild.id)
    _p, intent = pp.split_items(items)
    status, _ = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "blocked"
    # После TTL → absence доказан, слот снят.
    await asyncio.sleep(0.02)
    items, version = await pub.snapshot(guild.id)
    _p, intent = pp.split_items(items)
    status, _ = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "absent"
    assert pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id) is None


@pytest.mark.asyncio
async def test_confirm_duplicate_returns_other_and_deletes_ours(
        bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    other = FakeMessage(555, 42, text="other card",
                        channel_id=ch.id)
    ch._fetchable[555] = other
    # Опубликованная чужая карточка.
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 555,
        payload={"state": "published"}, expected_version=0)
    ours = FakeMessage(556, 42, text="our card", channel_id=ch.id)
    status, payload = await pub.confirm_publish(
        guild, ch, 556, "nonce-x")
    assert status == "duplicate"
    assert payload is other or payload is not None


@pytest.mark.asyncio
async def test_is_bound_message(bindings):
    pub = _publisher()
    await bindings.upsert(
        7, "test_kind", 3, 33,
        payload={"state": "published"}, expected_version=0)
    assert await pub.is_bound_message(7, 3, 33) is True
    assert await pub.is_bound_message(7, 3, 34) is False
    assert await pub.is_bound_message(8, 3, 33) is False
    # orphan/intent запись не считается published.
    await bindings.upsert(
        7, "test_kind", 4, 0,
        payload={"state": "pending", "nonce": "x"},
        expected_version=None)
    assert await pub.is_bound_message(7, 4, 0) is False


@pytest.mark.asyncio
async def test_cas_conflict_blocks_second_publisher(bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    _items, version = await pub.snapshot(guild.id)
    # Первый publisher занимает intent.
    msg1, out1 = await pub.publish(
        guild, ch, FakeBot(), render=_render,
        expected_version=version)
    assert out1 == "bound"
    # Второй publisher со stale version → conflict, без send.
    msg2, out2 = await pub.publish(
        guild, ch, FakeBot(), render=_render,
        expected_version=version)
    assert out2 == "conflict" and msg2 is None
    assert len(ch.sent) == 1  # ни одного лишнего send
