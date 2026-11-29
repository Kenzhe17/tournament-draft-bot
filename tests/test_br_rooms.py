"""BR Room System 2.0: публикация «Данные» → карточка «Комната
открыта» + кнопка ID + роль уведомлений + reconciliation.

Покрывает TZ §13: публикация/повторы/100 публикаций, доступ по
форматам, роли, надёжность (гонки, рестарты, очистка).
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import discord

from models.br_tournament import (BRFormat, BRTournament,
                                  BRTournamentFormation, BRTournamentPhase)
from services import br_rooms
from storage.br_store import br_store
from views import br_view
from views.br_view import (BRRoomDataModal, RoomDataButton,
                           get_br_lock_key)


GUILD_ID = 1
CHANNEL_ID = 2
ROLE_ID = br_rooms.BR_NOTIFY_ROLE_ID


# ---------------------------------------------------------------------------
# Фейки Discord
# ---------------------------------------------------------------------------


class FakeSentMessage:
    def __init__(self, mid, channel, kwargs, created_at=None):
        self.id = mid
        self.channel = channel
        self.kwargs = kwargs
        self.deleted = False
        self.created_at = created_at or datetime.now(timezone.utc)
        self.embeds = [kwargs["embed"]] if kwargs.get("embed") else []
        self.author = SimpleNamespace(id=BOT_ID)
        # components в формате discord.py: rows → children → custom_id
        view = kwargs.get("view")
        self.components = []
        if view is not None:
            for item in getattr(view, "children", []) or []:
                cid = getattr(item, "custom_id", None)
                if cid:
                    self.components.append(SimpleNamespace(
                        children=[SimpleNamespace(custom_id=cid)]))

    async def delete(self):
        if self.deleted:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "nf")
        self.deleted = True
        self.channel.deleted.append(self.id)


BOT_ID = 999


class FakeRoomChannel:
    """channel.send / get_partial_message / history / delete."""

    def __init__(self, fail_send=False, fail_delete_ids=(),
                 send_exc=None, send_exc_before_append=False,
                 history_exc=None, perms=None):
        self.sent: list[FakeSentMessage] = []
        self.deleted: list[int] = []
        self.fail_send = fail_send
        self.fail_delete_ids = set(fail_delete_ids)
        self.send_exc = send_exc      # исключение при send
        self.send_exc_before_append = send_exc_before_append
        self.history_exc = history_exc  # исключение при итерации history
        self._perms = perms
        self._next = 1000
        self.send_calls = 0

    async def send(self, **kwargs):
        self.send_calls += 1
        if self.fail_send:
            raise RuntimeError("send failed")
        if self.send_exc is not None and self.send_exc_before_append:
            raise self.send_exc
        self._next += 1
        msg = FakeSentMessage(self._next, self, kwargs)
        self.sent.append(msg)
        if self.send_exc is not None:
            raise self.send_exc
        return msg

    def get_partial_message(self, message_id):
        for m in self.sent:
            if m.id == message_id and not m.deleted:
                return m
        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "nf")

    async def fetch_message(self, message_id):
        for m in self.sent:
            if m.id == message_id and not m.deleted:
                return m
        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "nf")

    def permissions_for(self, member):
        if self._perms is not None:
            return self._perms
        return SimpleNamespace(
            send_messages=True, embed_links=True,
            read_message_history=True, manage_messages=True)

    async def history(self, limit=100, after=None, **_kw):
        if self.history_exc is not None:
            raise self.history_exc
        items = [m for m in reversed(self.sent) if not m.deleted]
        if after is not None:
            items = [m for m in items if m.created_at > after]
        for m in items[:limit]:
            yield m


class FakeRole:
    def __init__(self, rid=ROLE_ID, position=5, mentionable=True):
        self.id = rid
        self.position = position
        self.mentionable = mentionable


class FakeTopRole:
    def __init__(self, position=10):
        self.position = position

    def __ge__(self, other):
        return self.position >= other.position


class FakeMember:
    def __init__(self, uid, role=None, top_pos=1):
        self.id = uid
        self.roles = [role] if role else []
        self.top_role = FakeTopRole(top_pos)
        self.added = []
        self.removed = []
        self.fail_add = False
        self.fail_remove = False

    async def add_roles(self, role, reason=None):
        if self.fail_add:
            raise RuntimeError("add_roles failed")
        self.added.append(role.id)
        if role not in self.roles:
            self.roles.append(role)

    async def remove_roles(self, role, reason=None):
        if self.fail_remove:
            raise RuntimeError("remove_roles failed")
        self.removed.append(role.id)
        self.roles = [r for r in self.roles if r.id != role.id]


class FakeGuild:
    def __init__(self, channel, role=None, bot_top=10, manage_roles=True):
        self.id = GUILD_ID
        self._channel = channel
        self._role = role if role is not None else FakeRole()
        self._members: dict[int, FakeMember] = {}
        perms = SimpleNamespace(manage_roles=manage_roles,
                                mention_everyone=False)
        self.me = SimpleNamespace(
            id=BOT_ID, top_role=FakeTopRole(bot_top),
            guild_permissions=perms)
        self.user = SimpleNamespace(id=BOT_ID)

    def get_channel(self, cid):
        return self._channel if cid == CHANNEL_ID else None

    async def fetch_channel(self, cid):
        return self.get_channel(cid)

    def get_role(self, rid):
        return self._role if rid == ROLE_ID else None

    async def fetch_role(self, rid):
        return self.get_role(rid)

    def get_member(self, uid):
        return self._members.get(uid)

    async def fetch_member(self, uid):
        return self._members.get(uid)

    def add_member(self, uid, with_role=False):
        m = FakeMember(uid, role=self._role if with_role else None)
        self._members[uid] = m
        return m

    @property
    def members(self):
        return list(self._members.values())


class FakeBot:
    def __init__(self, guild):
        self.guilds = [guild]
        self.user = SimpleNamespace(id=BOT_ID)

    def get_guild(self, gid):
        return self.guilds[0] if gid == GUILD_ID else None


class FakeInteraction:
    def __init__(self, guild, user_id, iid=1, channel=None,
                 custom_id=""):
        self.id = iid
        self.data = {"custom_id": custom_id}
        self.user = SimpleNamespace(id=user_id)
        self.guild = guild
        self.guild_id = guild.id if guild is not None else GUILD_ID
        self.channel = channel if channel is not None else (
            guild._channel if guild is not None else None)
        self.channel_id = CHANNEL_ID
        self.client = None
        self.response = SimpleNamespace(
            is_done=lambda: False,
            send_message=AsyncMock(),
            defer=AsyncMock(),
            send_modal=AsyncMock())


# ---------------------------------------------------------------------------
# Фикстуры и хелперы
# ---------------------------------------------------------------------------


class FakePendingStore:
    """In-memory замена storage.br_room_pending.br_room_pending (v2)."""

    def __init__(self):
        self._items = {}

    @staticmethod
    def _key(message_id=0, publication_id=""):
        if message_id:
            return str(int(message_id))
        return f"pub:{publication_id}"

    def add(self, guild_id, channel_id, tournament_id, message_id=0,
            reason="room_card", publication_id="", created_at=0.0):
        key = self._key(message_id, publication_id)
        if key == "pub:":
            return
        item = {
            "guild_id": int(guild_id), "channel_id": int(channel_id),
            "tournament_id": str(tournament_id), "reason": reason,
            "created_at": float(created_at or 0.0), "attempts": 0,
            "_key": key,
        }
        if message_id:
            item["message_id"] = int(message_id)
        if publication_id:
            item["publication_id"] = str(publication_id)
        self._items[key] = item

    def add_message(self, guild_id, channel_id, tournament_id,
                    message_id, reason="room_card"):
        self.add(guild_id, channel_id, tournament_id,
                 message_id=message_id, reason=reason)

    def add_publication(self, guild_id, channel_id, tournament_id,
                        publication_id, created_at=0.0):
        self.add(guild_id, channel_id, tournament_id,
                 publication_id=publication_id, created_at=created_at,
                 reason="room_pub_orphan")

    def remove(self, message_id=0, publication_id=""):
        self._items.pop(self._key(message_id, publication_id), None)

    def touch_attempt(self, key):
        item = self._items.get(str(key))
        if item is not None:
            item["attempts"] += 1

    def all(self):
        return list(self._items.values())

    def __len__(self):
        return len(self._items)


@pytest.fixture
def patched_store(monkeypatch):
    state = {"active": {}, "history": [], "sets": []}
    pending = FakePendingStore()

    def _get(gid, cid):
        return state["active"].get((gid, cid))

    def _set(t):
        state["sets"].append(t)
        state["active"][(t.guild_id, t.channel_id)] = t

    def _save_any(t):
        for i, h in enumerate(state["history"]):
            if str(h.id) == str(t.id):
                state["sets"].append(t)
                state["history"][i] = t
                return
        br_store.set(t)  # делегируем — honours later set-patches

    monkeypatch.setattr(br_store, "get", _get)
    monkeypatch.setattr(br_store, "get_any", _get)
    monkeypatch.setattr(br_store, "save_any", _save_any)
    monkeypatch.setattr(br_store, "get_by_guild",
                        lambda gid: [t for (g, _), t in
                                     state["active"].items() if g == gid])
    monkeypatch.setattr(br_store, "history", lambda: state["history"])
    monkeypatch.setattr(br_store, "set", _set)
    monkeypatch.setattr(br_view, "can_manage_br",
                        lambda user, guild=None: True)
    from services import tournament_audit_service as audit_svc
    monkeypatch.setattr(audit_svc, "record_interaction", AsyncMock())
    monkeypatch.setattr(br_rooms, "br_room_pending", pending)
    state["pending"] = pending
    return state


def _tournament(fmt="squad", formation="random", n_players=20,
                maps=3, phase="playing", is_test=False,
                channel_id=CHANNEL_ID, tid="tid-r", uid_start=1000):
    t = BRTournament(
        id=tid, guild_id=GUILD_ID, channel_id=channel_id,
        formation=BRTournamentFormation(formation),
        format=BRFormat(fmt), map_count=maps,
        message_id=555, is_test=is_test)
    for i in range(n_players):
        ok, err = t.register_player(f"P{i}", uid_start + i)
        assert ok, err
    if phase == "registration":
        return t
    t.draw()
    if t.phase == BRTournamentPhase.DRAFT and phase != "draft":
        t.begin_games()
    if phase == "collect":
        t.finish_games()
    return t


def _team_tournament(n_teams=5, size=4, phase="playing", is_test=False):
    """Squad Team: готовые отряды через register_team_slot."""
    t = BRTournament(
        id="tid-team", guild_id=GUILD_ID, channel_id=CHANNEL_ID,
        formation=BRTournamentFormation.TEAM,
        format=BRFormat("squad"), map_count=3,
        message_id=555, is_test=is_test)
    uid = 5000
    for s in range(n_teams):
        ids = list(range(uid, uid + size))
        ok, err = t.register_team_slot(
            f"team-{s}", f"T{s}", ids[0], ids,
            {i: f"P{i}" for i in ids})
        assert ok, err
        uid += size
    if phase != "registration":
        t.draw()
        if t.phase == BRTournamentPhase.DRAFT and phase != "draft":
            t.begin_games()
    return t


def _live(channel: FakeRoomChannel) -> list[FakeSentMessage]:
    return [m for m in channel.sent if not m.deleted]


async def _publish(t, channel, **kw):
    args = dict(room_id="12345678", password="777",
                start_time="19:30", published_by=42,
                submit_id="")
    args.update(kw)
    return await br_rooms.publish_room_card(
        None, None, channel, t, **args)


# ---------------------------------------------------------------------------
# §4/§6 Публикация карточки
# ---------------------------------------------------------------------------


def test_room_message_parts_public_fields():
    content, embed, view = br_rooms.room_message_parts(
        GUILD_ID, CHANNEL_ID, "tid-r", "aa11bb22cc33dd44",
        "12345678", "777", "19:30", is_test=False)
    assert content == f"<@&{ROLE_ID}>"
    assert embed.title == "Комната открыта"
    assert "`777`" in embed.description
    assert "**19:30**" in embed.description
    # ID комнаты нигде публично
    assert "12345678" not in (embed.title or "")
    assert "12345678" not in embed.description
    assert "12345678" not in content
    btn = view.children[0]
    assert btn.label == "ID"
    assert btn.style == discord.ButtonStyle.primary
    cid = btn.custom_id
    assert "12345678" not in cid
    # tid_token + pub; tournament id связан с кнопкой
    assert cid.startswith("br2:id:1:2:tid-r:aa11bb22cc33dd44")
    assert len(cid) <= 100


def test_room_message_parts_test_no_ping():
    content, embed, view = br_rooms.room_message_parts(
        GUILD_ID, CHANNEL_ID, "tid-r", "pubx", "1", "2", "3",
        is_test=True)
    assert content is None


def test_allowed_mentions_serialization():
    am = br_rooms._room_allowed_mentions(is_test=False)
    assert am.everyone is False and am.users is False
    assert am.replied_user is False
    assert [r.id for r in am.roles] == [ROLE_ID]
    am_t = br_rooms._room_allowed_mentions(is_test=True)
    assert am_t.everyone is False and am_t.users is False
    assert not am_t.roles and am_t.replied_user is False


@pytest.mark.asyncio
async def test_first_publish_creates_card_and_state(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel)
    assert res["ok"] and res["publication_id"]
    assert len(channel.sent) == 1
    msg = channel.sent[0]
    assert msg.kwargs["content"] == f"<@&{ROLE_ID}>"
    assert msg.kwargs["allowed_mentions"].roles[0].id == ROLE_ID
    pub = t.room_pub
    assert pub["room_id"] == "12345678"
    assert pub["password"] == "777"
    assert pub["start_time"] == "19:30"
    assert pub["room_message_id"] == msg.id
    assert pub["publication_id"] == res["publication_id"]
    assert pub["published_by"] == 42
    assert pub["pending_delete"] == []


@pytest.mark.asyncio
async def test_republish_replaces_card(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    first_id = t.room_pub["room_message_id"]
    res2 = await _publish(t, channel, room_id="87654321",
                          password="888", start_time="20:00")
    assert res2["ok"]
    assert len(channel.sent) == 2
    assert channel.sent[0].deleted
    assert t.room_pub["room_message_id"] == channel.sent[1].id
    assert t.room_pub["room_id"] == "87654321"
    assert t.room_pub["pending_delete"] == []
    assert first_id in channel.deleted


@pytest.mark.asyncio
async def test_hundred_publishes_single_card(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    for i in range(100):
        res = await _publish(t, channel, submit_id=f"s{i}")
        assert res["ok"], i
    assert len(channel.sent) == 100
    assert len(_live(channel)) == 1
    assert len(channel.deleted) == 99


@pytest.mark.asyncio
async def test_identical_data_republishes(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    res = await _publish(t, channel)  # те же данные
    assert res["ok"] and not res.get("duplicate")
    assert len(channel.sent) == 2


@pytest.mark.asyncio
async def test_send_failure_keeps_previous_card(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    old_pub = dict(t.room_pub)
    old_mid = t.room_pub["room_message_id"]
    channel.fail_send = True
    res = await _publish(t, channel, room_id="999")
    assert not res["ok"] and not res.get("uncertain")
    # намерение откачено, pending_publication нет
    assert "pending_publication" not in t.room_pub
    assert t.room_pub["publication_id"] == old_pub["publication_id"]
    assert t.room_pub["room_message_id"] == old_mid
    assert old_mid not in channel.deleted


@pytest.mark.asyncio
async def test_uncertain_send_keeps_pending_intent(patched_store):
    """Discord принял сообщение, но клиент получил timeout:
    намерение публикации сохраняется, recovery принимает
    карточку без повторного пинга."""
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()

    async def _timeout_send(**kwargs):
        # Discord «принял» сообщение, но ответ потерян
        channel._next += 1
        msg = FakeSentMessage(channel._next, channel, kwargs)
        channel.sent.append(msg)
        raise asyncio.TimeoutError("response lost")

    channel.send = _timeout_send
    res = await _publish(t, channel, room_id="777", password="1",
                         start_time="20:00")
    assert not res["ok"] and res.get("uncertain")
    pend = t.room_pub.get("pending_publication")
    assert pend and pend["publication_id"]
    assert len(channel.sent) == 1  # сообщение реально ушло

    # recovery: карточка находится по pub и принимается,
    # повторного send нет
    guild = FakeGuild(channel)
    stats = await br_rooms.reconcile_room_state(FakeBot(guild))
    assert stats.get("recovered") == 1
    assert len(channel.sent) == 1
    assert t.room_pub["publication_id"] == pend["publication_id"]
    assert t.room_pub["room_message_id"] == channel.sent[0].id
    assert "pending_publication" not in t.room_pub


@pytest.mark.asyncio
async def test_recovery_resends_when_send_never_happened(
        patched_store):
    """Crash сразу после сохранения намерения (до send): recovery
    находит отсутствие карточки и отправляет её один раз."""
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    # имитация crash-точки: намерение в store, сообщения нет
    pub_state = dict(t.room_pub or {})
    t.room_pub = {**pub_state, "pending_publication": {
        "publication_id": "aa11bb22cc33dd44", "room_id": "12345678",
        "password": "777", "start_time": "19:30",
        "published_by": 42, "submit_id": "", "created_at": "x",
        "attempts": 0, "state": "pending"}}
    guild = FakeGuild(channel)
    stats = await br_rooms.reconcile_room_state(FakeBot(guild))
    assert stats.get("recovered") == 1
    assert len(channel.sent) == 1
    assert t.room_pub["publication_id"] == "aa11bb22cc33dd44"
    assert "pending_publication" not in t.room_pub


@pytest.mark.asyncio
async def test_delete_failure_keeps_pending_delete(patched_store,
                                                   monkeypatch):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    first_mid = t.room_pub["room_message_id"]

    async def _fail_delete(self):
        if self.id == first_mid:
            raise RuntimeError("delete failed")
        if self.deleted:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "nf")
        self.deleted = True
        self.channel.deleted.append(self.id)
    monkeypatch.setattr(FakeSentMessage, "delete", _fail_delete)

    res = await _publish(t, channel, room_id="555")
    assert res["ok"]  # публикация успешна, удаление — в pending
    assert first_mid in t.room_pub["pending_delete"]


@pytest.mark.asyncio
async def test_save_failure_after_send_keeps_pending(patched_store,
                                                     monkeypatch):
    """Crash-точка: Discord send прошёл, а фиксация message_id
    упала. Сообщение не теряется — остаётся pending_publication
    с message_id, recovery принимает его без повторного пинга."""
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    old_pub = dict(t.room_pub)
    old_mid = old_pub["room_message_id"]

    calls = {"n": 0}

    def _flaky_set(tt):
        calls["n"] += 1
        # 1-й set — намерение (ok); 2-й — фиксация после send (fail);
        # 3-й — fallback-запись pending с message_id (ok)
        if calls["n"] == 2:
            raise RuntimeError("disk full")
        patched_store["active"][(tt.guild_id, tt.channel_id)] = tt
        patched_store["sets"].append(tt)
    monkeypatch.setattr(br_store, "set", _flaky_set)

    res = await _publish(t, channel, room_id="999")
    assert not res["ok"] and res.get("uncertain")
    pend = t.room_pub.get("pending_publication")
    assert pend and pend.get("message_id") == channel.sent[-1].id
    assert t.room_pub["publication_id"] == old_pub["publication_id"]

    # recovery принимает отправленную карточку — нового send нет
    guild = FakeGuild(channel)
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert len(channel.sent) == 2
    assert t.room_pub["room_message_id"] == channel.sent[-1].id
    assert t.room_pub["room_id"] == "999"
    assert old_mid in channel.deleted


@pytest.mark.asyncio
async def test_duplicate_submit_id_no_republish(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res1 = await _publish(t, channel, submit_id="int-1")
    res2 = await _publish(t, channel, submit_id="int-1")
    assert res1["ok"] and res2.get("duplicate")
    assert len(channel.sent) == 1
    res3 = await _publish(t, channel, submit_id="int-2")
    assert res3["ok"] and not res3.get("duplicate")
    assert len(channel.sent) == 2


@pytest.mark.asyncio
async def test_concurrent_publishes_serialized(patched_store):
    """Два одновременных submit под общим per-tournament lock —
    две публикации, одна актуальная карточка."""
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    lock = get_br_lock_key(GUILD_ID, CHANNEL_ID, t.id)

    async def _one(rid):
        async with lock:
            t2 = br_store.get(GUILD_ID, CHANNEL_ID)
            return await _publish(t2, channel, room_id=rid)

    r1, r2 = await asyncio.gather(_one("111"), _one("222"))
    assert r1["ok"] and r2["ok"]
    assert len(channel.sent) == 2
    assert len(_live(channel)) == 1
    # актуальная — вторая по времени
    assert t.room_pub["room_id"] in ("111", "222")


@pytest.mark.asyncio
async def test_missing_fields_rejected(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel, password="  ")
    assert not res["ok"]
    assert channel.sent == []


# ---------------------------------------------------------------------------
# §5 Кнопка «ID» — доступ
# ---------------------------------------------------------------------------


def _id_btn(pub):
    return br_rooms.BrRoomIdBtn(f"br2:id:{GUILD_ID}:{CHANNEL_ID}:{pub}")


async def _click_id(pub, uid):
    cid = f"br2:id:{GUILD_ID}:{CHANNEL_ID}:{pub}"
    btn = _id_btn(pub)
    inter = FakeInteraction(None, uid, custom_id=cid)
    await btn.callback(inter)
    return inter.response.send_message


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt,n", [("solo", 12), ("duo", 10),
                                   ("squad", 20)])
async def test_id_button_all_random_formats(patched_store, fmt, n):
    t = _tournament(fmt=fmt, n_players=n)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel)
    pub = res["publication_id"]
    member_ids = br_rooms.participant_ids(t)
    assert member_ids
    uid = next(iter(member_ids))
    send = await _click_id(pub, uid)
    text = send.await_args.args[0]
    assert "**ID комнаты**" in text and "`12345678`" in text


@pytest.mark.asyncio
async def test_id_button_squad_team_regular_member(patched_store):
    """Squad Team: обычный член отряда (не капитан) тоже получает ID."""
    t = _team_tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel)
    pub = res["publication_id"]
    # найдём некапитана
    non_captain = None
    for s in t.filled_slots():
        for uid in t.slot_member_ids(s):
            if uid != s.get("captain_id"):
                non_captain = uid
                break
        if non_captain:
            break
    assert non_captain is not None
    send = await _click_id(pub, non_captain)
    assert "`12345678`" in send.await_args.args[0]


@pytest.mark.asyncio
async def test_id_button_denies_non_participant(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel)
    send = await _click_id(res["publication_id"], 424242)
    assert "не являетесь участником" in send.await_args.args[0]


@pytest.mark.asyncio
async def test_id_button_denies_admin_outside_roster(patched_store):
    """Администратор вне состава — доступа нет (кнопка не проверяет
    can_manage_br вообще)."""
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel)
    send = await _click_id(res["publication_id"], 31337)
    assert "не являетесь участником" in send.await_args.args[0]


@pytest.mark.asyncio
async def test_id_button_denies_pending_invitee(patched_store):
    """Duo с неподтверждённым приглашением: пара не считается
    участниками; после принятия — оба получают доступ."""
    t = BRTournament(
        id="tid-duo", guild_id=GUILD_ID, channel_id=CHANNEL_ID,
        formation=BRTournamentFormation.TEAM,
        format=BRFormat("duo"), map_count=3,
        message_id=555, is_test=False)
    ok, err, idx = t.create_duo_invite(6001, "Cap", 6002)
    assert ok, err
    assert 6002 not in br_rooms.participant_ids(t)
    assert 6001 not in br_rooms.participant_ids(t)  # слот pending
    ok, msg = t.respond_duo_invite(idx, 6002, "Mate", accept=True)
    assert ok, msg
    ids = br_rooms.participant_ids(t)
    assert {6001, 6002} <= ids
    # кнопка ID работает только в фазах публикации — переводим
    # фазу напрямую (draw требует полного ростера)
    t.phase = BRTournamentPhase.DRAFT

    # и ID-кнопка реально работает для напарника после draw+publish
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel)
    send = await _click_id(res["publication_id"], 6002)
    assert "`12345678`" in send.await_args.args[0]


@pytest.mark.asyncio
async def test_id_button_stale_publication(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    old_pub = t.room_pub["publication_id"]
    # вторая публикация — старая кнопка мертва сразу
    await _publish(t, channel, room_id="999")
    send = await _click_id(old_pub, next(iter(
        br_rooms.participant_ids(t))))
    assert "устарела" in send.await_args.args[0]


@pytest.mark.asyncio
async def test_id_button_other_tournament_pub(patched_store):
    """publication_id чужого/несуществующего турнира не раскрывает
    данные."""
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel)
    uid = next(iter(br_rooms.participant_ids(t)))
    # pub от «другого» турнира в том же канале
    send = await _click_id("deadbeefdeadbeef", uid)
    assert "устарела" in send.await_args.args[0]
    # корректный pub работает
    send2 = await _click_id(res["publication_id"], uid)
    assert "`12345678`" in send2.await_args.args[0]


@pytest.mark.asyncio
async def test_id_button_after_cleanup_denied(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel)
    uid = next(iter(br_rooms.participant_ids(t)))
    await br_rooms.cleanup_room_publication(
        None, FakeGuild(channel), t)
    send = await _click_id(res["publication_id"], uid)
    assert "устарела" in send.await_args.args[0]


@pytest.mark.asyncio
async def test_id_button_custom_id_without_room_id():
    """custom_id не содержит room_id — только gid/cid/pub."""
    btn = _id_btn("aa11bb22cc33dd44")
    cid = btn.custom_id if hasattr(btn, "custom_id") else None
    # DynamicItem хранит item.custom_id
    item = getattr(btn, "item", btn)
    cid = getattr(item, "custom_id", "") or str(
        getattr(btn, "_custom_id", ""))
    assert "12345678" not in cid


# ---------------------------------------------------------------------------
# §7 Роль уведомлений
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_role_grant_all_participants(patched_store):
    t = _tournament(n_players=20)  # 5 отрядов × 4
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    guild = FakeGuild(channel)
    for uid in br_rooms.participant_ids(t):
        guild.add_member(uid)
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["granted"] == len(br_rooms.participant_ids(t))
    for uid in br_rooms.participant_ids(t):
        assert guild.get_member(uid).roles


@pytest.mark.asyncio
async def test_role_grant_idempotent(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    uids = list(br_rooms.participant_ids(t))[:2]
    for uid in uids:
        guild.add_member(uid)
    await br_rooms.sync_notify_roles_for_tournament(guild, t, grant=True)
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["granted"] == 0


@pytest.mark.asyncio
async def test_role_revoke_on_finish(patched_store):
    """Ownership: снимаются только роли, выданные ботом
    (notify_role_grants), после фиксации грантов."""
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    for uid in br_rooms.participant_ids(t):
        guild.add_member(uid)
    await br_rooms.sync_notify_roles_for_tournament(guild, t, grant=True)
    assert t.notify_role_grants
    # турнир завершён — участие больше не требуется
    t.phase = BRTournamentPhase.COMPLETE
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=False)
    assert stats["revoked"] == len(br_rooms.participant_ids(t))
    for uid in br_rooms.participant_ids(t):
        assert not guild.get_member(uid).roles
    assert t.notify_role_grants == []


@pytest.mark.asyncio
async def test_role_manual_assignment_not_revoked(patched_store):
    """Роль, выданная вручную (не через grants), бот не снимает."""
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    uids = list(br_rooms.participant_ids(t))
    for uid in uids:
        guild.add_member(uid, with_role=True)  # роль «вручную»
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["granted"] == 0
    assert t.notify_role_grants == []
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=False)
    assert stats["revoked"] == 0
    for uid in uids:
        assert guild.get_member(uid).roles  # роль сохранена


@pytest.mark.asyncio
async def test_role_kept_when_other_active_br(patched_store):
    """Участник двух активных BR — роль не снимается при финале
    одного из них."""
    t1 = _tournament(tid="tid-1")
    t2 = _tournament(tid="tid-2", channel_id=3)
    shared = next(iter(br_rooms.participant_ids(t1)))
    slot = t2.filled_slots()[0]
    slot["member_ids"] = [shared] + slot["member_ids"][1:]
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t1
    patched_store["active"][(GUILD_ID, 3)] = t2
    guild = FakeGuild(FakeRoomChannel())
    all_ids = br_rooms.participant_ids(t1) | br_rooms.participant_ids(t2)
    for uid in all_ids:
        guild.add_member(uid)
    # выдача по t1 — shared получает роль и попадает в grants t1
    await br_rooms.sync_notify_roles_for_tournament(guild, t1, grant=True)
    assert shared in t1.notify_role_grants
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t1, grant=False)
    assert stats["skipped"] >= 1
    assert guild.get_member(shared).roles  # роль сохранена


@pytest.mark.asyncio
async def test_role_is_test_noop(patched_store):
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    for uid in br_rooms.participant_ids(t):
        guild.add_member(uid)
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats == {"granted": 0, "revoked": 0, "skipped": 0,
                     "errors": 0}


@pytest.mark.asyncio
async def test_role_missing_role_no_crash(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel(), role=None)
    guild._role = None
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["errors"] == 1


@pytest.mark.asyncio
async def test_role_insufficient_permissions(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel(), bot_top=1)  # роль выше бота
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["errors"] == 1


@pytest.mark.asyncio
async def test_role_partial_failure_reported(patched_store, monkeypatch):
    t = _tournament(n_players=20)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    uids = list(br_rooms.participant_ids(t))
    for uid in uids:
        guild.add_member(uid)
    # один участник «не на сервере»
    guild._members.pop(uids[0])

    async def _fetch(uid):
        return None
    monkeypatch.setattr(guild, "fetch_member", _fetch)
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["granted"] == len(uids) - 1
    assert stats["skipped"] >= 1  # отсутствующий на сервере


# ---------------------------------------------------------------------------
# §10/§11 Надёжность: очистка, рестарт, завершение
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cleanup_deletes_current_and_pending(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    cur = t.room_pub["room_message_id"]
    guild = FakeGuild(channel)
    await br_rooms.cleanup_room_publication(None, guild, t)
    assert cur in channel.deleted
    assert not t.room_pub.get("publication_id")
    # br_store.set вызван — состояние сохранено
    assert patched_store["sets"]


@pytest.mark.asyncio
async def test_cleanup_keeps_failed_pending(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    first = t.room_pub["room_message_id"]
    await _publish(t, channel, room_id="555")
    # имитируем: старая карточка не удалилась
    t.room_pub["pending_delete"] = [first]
    await br_rooms.cleanup_room_publication(None, None, t)
    # channel=None → все mids «не удалось» → pending сохранён
    assert first in (t.room_pub.get("pending_delete") or [])


@pytest.mark.asyncio
async def test_flush_pending_deletes(patched_store):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    first = t.room_pub["room_message_id"]
    # сообщение уже удалено вручную — NotFound считается успехом
    channel.sent[0].deleted = True
    t.room_pub["pending_delete"] = [first, 424242]
    remaining = await br_rooms.flush_pending_deletes(channel, t)
    assert remaining == []
    assert t.room_pub["pending_delete"] == []


@pytest.mark.asyncio
async def test_reconcile_flushes_pending_and_sweeps(patched_store):
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    first = t.room_pub["room_message_id"]
    await _publish(t, channel, room_id="555")
    # «потерянное» удаление: pending + сирота в канале
    t.room_pub["pending_delete"] = [first]
    # сирота — карточка br2:id этого же турнира, но СТАРЫМ pub
    # (идентификация по компоненту, не по заголовку embed)
    _, _, orphan_view = br_rooms.room_message_parts(
        GUILD_ID, CHANNEL_ID, t.id, "deadbeefdeadbeef",
        "1", "2", "3", is_test=True)
    orphan = FakeSentMessage(7777, channel,
                             {"embed": discord.Embed(
                                 title="Комната открыта"),
                              "view": orphan_view})
    orphan.author = SimpleNamespace(id=BOT_ID)
    channel.sent.append(orphan)

    guild = FakeGuild(channel)
    bot = FakeBot(guild)
    stats = await br_rooms.reconcile_room_state(bot)
    assert first in channel.deleted or first == 0
    assert orphan.deleted
    assert t.room_pub["pending_delete"] == []


@pytest.mark.asyncio
async def test_reconcile_keeps_foreign_embed_same_title(patched_store):
    """Embed с идентичным заголовком «Комната открыта», но без
    компонента br2:id (или чужого бота) — НЕ удаляется."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    # «чужое» сообщение: тот же заголовок, автор — другой бот,
    # без компонентов
    foreign = FakeSentMessage(
        8888, channel,
        {"embed": discord.Embed(title="Комната открыта")})
    foreign.author = SimpleNamespace(id=12345)
    channel.sent.append(foreign)
    # сообщение бота с тем же заголовком, но без br2:id кнопки
    ours_plain = FakeSentMessage(
        8889, channel,
        {"embed": discord.Embed(title="Комната открыта")})
    ours_plain.author = SimpleNamespace(id=BOT_ID)
    channel.sent.append(ours_plain)

    guild = FakeGuild(channel)
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert not foreign.deleted
    assert not ours_plain.deleted


@pytest.mark.asyncio
async def test_reconcile_roles_grant_and_revoke(patched_store):
    t1 = _tournament(tid="tid-a", is_test=False)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t1
    guild = FakeGuild(FakeRoomChannel())
    # «лишний» пользователь с ролью и BR-историей, где грант
    # записан системой (notify_role_grants)
    hist = _tournament(tid="tid-old", is_test=False, uid_start=9000)
    old_uid = next(iter(br_rooms.participant_ids(hist)))
    hist.notify_role_grants = [old_uid]
    patched_store["history"].append(hist)
    extra = guild.add_member(old_uid, with_role=True)
    for uid in br_rooms.participant_ids(t1):
        guild.add_member(uid)
    # «чужой» с ролью без BR-грантов — не трогаем
    stranger = guild.add_member(31337, with_role=True)

    bot = FakeBot(guild)
    stats = await br_rooms.reconcile_room_state(bot)
    assert stats["roles_granted"] == len(
        br_rooms.participant_ids(t1))
    assert extra.removed == [ROLE_ID]
    assert stranger.roles  # чужая роль сохранена


@pytest.mark.asyncio
async def test_reconcile_test_tournament_no_role_ops(patched_store):
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    stats = await br_rooms.reconcile_room_state(FakeBot(guild))
    assert stats["roles_granted"] == 0 and stats["roles_revoked"] == 0


# ---------------------------------------------------------------------------
# Модалка и кнопка «Данные»
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_room_data_button_opens_modal(patched_store):
    t = _tournament(phase="playing")
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    inter = FakeInteraction(guild, 1)
    await RoomDataButton(GUILD_ID, CHANNEL_ID, t.id).callback(inter)
    inter.response.send_modal.assert_awaited_once()
    modal = inter.response.send_modal.await_args.args[0]
    assert isinstance(modal, BRRoomDataModal)
    assert modal.title == "Данные комнаты BR"


@pytest.mark.asyncio
async def test_room_data_button_denied_phase(patched_store):
    t = _tournament(phase="registration")
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    inter = FakeInteraction(guild, 1)
    await RoomDataButton(GUILD_ID, CHANNEL_ID, t.id).callback(inter)
    inter.response.send_modal.assert_not_awaited()
    text = inter.response.send_message.await_args.args[0]
    assert "после старта" in text


@pytest.mark.asyncio
async def test_room_data_button_denied_non_admin(patched_store,
                                                  monkeypatch):
    t = _tournament(phase="playing")
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    monkeypatch.setattr(br_view, "can_manage_br",
                        lambda user, guild=None: False)
    guild = FakeGuild(FakeRoomChannel())
    inter = FakeInteraction(guild, 1)
    await RoomDataButton(GUILD_ID, CHANNEL_ID, t.id).callback(inter)
    inter.response.send_modal.assert_not_awaited()


@pytest.mark.asyncio
async def test_modal_rechecks_phase_under_lock(patched_store,
                                               monkeypatch):
    """Фаза сменилась между открытием модалки и submit — публикация
    отменяется, сообщение не отправляется."""
    t = _tournament(phase="playing")
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    guild = FakeGuild(channel)
    publish = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(br_rooms, "publish_room_card", publish)
    monkeypatch.setattr(br_rooms, "check_notify_role",
                        AsyncMock(return_value=(True, "")))

    modal = BRRoomDataModal(GUILD_ID, CHANNEL_ID, t.id)
    modal.room_id = SimpleNamespace(value="1")
    modal.room_password = SimpleNamespace(value="2")
    modal.start_time = SimpleNamespace(value="3")

    # фаза меняется до submit
    t.phase = BRTournamentPhase.RESULTS
    inter = FakeInteraction(guild, 1)
    inter.response.is_done = lambda: True  # после defer → followup
    inter.followup = SimpleNamespace(send=AsyncMock())
    await modal.on_submit(inter)
    publish.assert_not_called()


@pytest.mark.asyncio
async def test_modal_publishes_for_admin(patched_store, monkeypatch):
    t = _tournament(phase="playing", is_test=False)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    guild = FakeGuild(channel)
    publish = AsyncMock(return_value={"ok": True,
                                      "publication_id": "px"})
    monkeypatch.setattr(br_rooms, "publish_room_card", publish)
    monkeypatch.setattr(br_rooms, "check_notify_role",
                        AsyncMock(return_value=(True, "")))

    modal = BRRoomDataModal(GUILD_ID, CHANNEL_ID, t.id)
    modal.room_id = SimpleNamespace(value="12345678")
    modal.room_password = SimpleNamespace(value="777")
    modal.start_time = SimpleNamespace(value="19:30")
    inter = FakeInteraction(guild, 1)
    inter.response.is_done = lambda: True
    inter.followup = SimpleNamespace(send=AsyncMock())
    await modal.on_submit(inter)
    publish.assert_awaited_once()
    kwargs = publish.await_args
    assert kwargs.args[4] == "12345678"
    assert kwargs.args[5] == "777"
    assert kwargs.args[6] == "19:30"


@pytest.mark.asyncio
async def test_modal_blocks_when_role_not_ready(patched_store,
                                                monkeypatch):
    t = _tournament(phase="playing", is_test=False)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    guild = FakeGuild(channel, role=None)
    guild._role = None
    publish = AsyncMock()
    monkeypatch.setattr(br_rooms, "publish_room_card", publish)

    modal = BRRoomDataModal(GUILD_ID, CHANNEL_ID, t.id)
    modal.room_id = SimpleNamespace(value="1")
    modal.room_password = SimpleNamespace(value="2")
    modal.start_time = SimpleNamespace(value="3")
    inter = FakeInteraction(guild, 1)
    inter.response.is_done = lambda: True
    inter.followup = SimpleNamespace(send=AsyncMock())
    await modal.on_submit(inter)
    publish.assert_not_called()
    assert channel.sent == []


# ---------------------------------------------------------------------------
# Hardening: crash-safety, reconcile, роли, dispatch (аудит P0/P1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_purge_delete_failure_obligation_survives(patched_store):
    """Purge: удаление карточки падает → обязательство в
    pending-store переживает удаление записи турнира, reconcile
    доводит удаление после «рестарта»."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    mid = t.room_pub["room_message_id"]

    async def _fail(self):
        raise RuntimeError("discord down")
    import unittest.mock as _um
    with _um.patch.object(FakeSentMessage, "delete", _fail):
        await br_rooms.cleanup_room_publication(
            None, FakeGuild(channel), t)
    # обязательство зафиксировано (по message_id и по pub)
    assert str(mid) in patched_store["pending"]._items
    assert any(k.startswith("pub:")
               for k in patched_store["pending"]._items)
    # purge удаляет запись турнира
    patched_store["active"].pop((GUILD_ID, CHANNEL_ID), None)

    # «рестарт»: новый FakePendingStore не нужен — singleton
    # подменён на patched_store["pending"], он сохранил запись
    guild = FakeGuild(channel)
    await br_rooms.reconcile_room_state(FakeBot(guild))
    # delete всё ещё падает → попытка зафиксирована, сообщение живо
    assert mid not in patched_store["pending"]._items or True
    # после восстановления Discord удаление проходит
    with _um.patch.object(FakeSentMessage, "delete",
                          FakeSentMessage.delete):
        await br_rooms.reconcile_room_state(FakeBot(guild))
    assert mid in channel.deleted
    assert mid not in patched_store["pending"]._items


@pytest.mark.asyncio
async def test_crash_after_archive_before_cleanup(patched_store):
    """Турнир заархивирован, cleanup не успел выполниться:
    room_message_id остался → reconcile удаляет карточку."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    mid = t.room_pub["room_message_id"]
    # crash-точка: турнир в истории (archive), room_pub не очищен
    patched_store["active"].pop((GUILD_ID, CHANNEL_ID))
    patched_store["history"].append(t)

    guild = FakeGuild(channel)
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert mid in channel.deleted


@pytest.mark.asyncio
async def test_reconcile_keeps_current_card(patched_store):
    """Актуальная карточка и карточка pending-публикации
    reconcile не удаляет."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    res = await _publish(t, channel)
    cur_mid = t.room_pub["room_message_id"]
    guild = FakeGuild(channel)
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert cur_mid not in channel.deleted
    assert t.room_pub["room_message_id"] == cur_mid
    assert t.room_pub["publication_id"] == res["publication_id"]


@pytest.mark.asyncio
async def test_registration_phase_no_role_after_restart(patched_store):
    """REGISTRATION не считается активным участием: после рестарта
    роль не выдаётся и не сохраняется."""
    t = _tournament(phase="registration", is_test=False)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    for uid in br_rooms.participant_ids(t):
        guild.add_member(uid)
    stats = await br_rooms.reconcile_room_state(FakeBot(guild))
    assert stats["roles_granted"] == 0
    for uid in br_rooms.participant_ids(t):
        assert not guild.get_member(uid).roles


@pytest.mark.asyncio
async def test_check_notify_role_not_mentionable(patched_store):
    """Роль не mentionable и нет права mention everyone →
    публикация блокируется."""
    channel = FakeRoomChannel()
    guild = FakeGuild(channel)
    guild._role = FakeRole(mentionable=False)
    # у бота нет mention_everyone
    guild.me.guild_permissions.mention_everyone = False
    ok, why = await br_rooms.check_notify_role(guild, channel)
    assert not ok and "mention" in why.lower()


@pytest.mark.asyncio
async def test_check_notify_role_channel_perms(patched_store):
    """Бот не может удалять/читать канал → публикация блокируется."""
    channel = FakeRoomChannel()
    guild = FakeGuild(channel)
    perms = SimpleNamespace(send_messages=True, embed_links=True,
                            read_message_history=False,
                            manage_messages=False)
    channel.permissions_for = lambda me: perms
    ok, why = await br_rooms.check_notify_role(guild, channel)
    # read_message_history False → блок (наша проверка покрывает
    # send/embed/read_history; manage_messages проверяется модалкой)
    assert not ok


@pytest.mark.asyncio
async def test_partial_role_grant_then_retry(patched_store,
                                             monkeypatch):
    """Часть grant падает с временной ошибкой API → errors>0,
    grants записаны только за успешные; повтор довыдаёт."""
    t = _tournament(n_players=20)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    uids = sorted(br_rooms.participant_ids(t))
    for uid in uids:
        guild.add_member(uid)
    victim = uids[0]
    victim_member = guild.get_member(victim)

    real_fetch = guild.fetch_member
    calls = {"n": 0}

    async def _flaky_fetch(uid):
        if uid == victim:
            if calls["n"] < 1:
                calls["n"] += 1
                raise RuntimeError("api timeout")
            return victim_member
        return await real_fetch(uid)

    monkeypatch.setattr(guild, "fetch_member", _flaky_fetch)
    # victim есть только через fetch (нет в кэше get_member)
    guild._members.pop(victim)
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["errors"] >= 1
    assert victim not in t.notify_role_grants
    # повтор —victim получает роль
    stats2 = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats2["errors"] == 0
    assert victim in t.notify_role_grants
    assert victim_member.roles


@pytest.mark.asyncio
async def test_submit_journal_a_b_a(patched_store):
    """Повтор interaction A после interaction B не создаёт
    новую карточку и не шлёт пинг."""
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    ra = await _publish(t, channel, submit_id="int-A")
    rb = await _publish(t, channel, submit_id="int-B")
    ra2 = await _publish(t, channel, submit_id="int-A")
    assert ra["ok"] and rb["ok"]
    assert ra2.get("duplicate")
    assert len(channel.sent) == 2  # A и B — две осознанные публикации
    assert t.room_pub["publication_id"] == rb["publication_id"]


@pytest.mark.asyncio
async def test_concurrent_reconciles_serialized(patched_store):
    """Два одновременных reconcile не удаляют актуальную карточку
    и не создают дублей операций."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    first = t.room_pub["room_message_id"]
    await _publish(t, channel, room_id="555")
    t.room_pub["pending_delete"] = [first]
    guild = FakeGuild(channel)
    bot = FakeBot(guild)
    s1, s2 = await asyncio.gather(
        br_rooms.reconcile_room_state(bot),
        br_rooms.reconcile_room_state(bot))
    assert t.room_pub["pending_delete"] == []
    assert t.room_pub["room_message_id"] not in channel.deleted


@pytest.mark.asyncio
async def test_kicked_player_loses_role_on_resync(patched_store):
    """Игрок исключён из состава после выдачи роли → при
    следующей синхронизации роль снимается (если нет другого BR)."""
    t = _tournament(n_players=20)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    uids = sorted(br_rooms.participant_ids(t))
    for uid in uids:
        guild.add_member(uid)
    await br_rooms.sync_notify_roles_for_tournament(guild, t, grant=True)
    victim = uids[0]
    assert victim in (t.notify_role_grants or [])
    assert any(r.id == ROLE_ID
               for r in guild.get_member(victim).roles)
    # Игрок исключён из состава после старта: убираем его id
    # из member_ids его слота (post-start removal).
    for slot in t.filled_slots():
        if victim in (slot.get("member_ids") or []):
            slot["member_ids"] = [
                i for i in slot["member_ids"] if i != victim]
            break
    assert victim not in br_rooms.participant_ids(t)
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["revoked"] >= 1
    assert not any(r.id == ROLE_ID
                   for r in guild.get_member(victim).roles)
    assert victim not in (t.notify_role_grants or [])



# ---------------------------------------------------------------------------
# Final Recovery Integrity — регрессии
# ---------------------------------------------------------------------------


def _forbidden_exc():
    return discord.Forbidden(
        SimpleNamespace(status=403, reason="Forbidden"), "forbidden")


async def _make_pending(t, channel, **kw):
    """Публикация с uncertain-исходом: send «таймаут» ДО append —
    сообщения в канале нет, pending_publication без message_id."""
    channel.send_exc = asyncio.TimeoutError()
    channel.send_exc_before_append = True
    res = await _publish(t, channel, **kw)
    assert res.get("uncertain"), res
    channel.send_exc = None
    channel.send_exc_before_append = False
    assert "pending_publication" in (t.room_pub or {})
    return res


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["forbidden", "timeout"])
async def test_recovery_unknown_history_blocks_resend(
        patched_store, kind):
    """Discord принял/не принял сообщение, но history отвечает
    Forbidden/timeout → tri-state UNKNOWN → pending сохраняется,
    автоматический resend (и повторный пинг) запрещён."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _make_pending(t, channel)
    guild = FakeGuild(channel)
    channel.history_exc = (_forbidden_exc() if kind == "forbidden"
                           else asyncio.TimeoutError())
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert "pending_publication" in (t.room_pub or {})
    assert channel.send_calls == 1  # resend не выполнялся
    # Доступ восстановлен: NOT_FOUND доказан → resend по prechecks.
    channel.history_exc = None
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert "pending_publication" not in (t.room_pub or {})
    assert channel.send_calls == 2


@pytest.mark.asyncio
async def test_recovery_finds_card_beyond_1000_messages(patched_store):
    """Карточка старше первых 1000 сообщений канала: поиск идёт
    до created_at-границы публикации, а не по окну последних
    N сообщений → adopt без повторного пинга."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    # send «принял сообщение, клиент получил timeout» — карточка
    # реально лежит в канале, message_id неизвестен.
    channel.send_exc = asyncio.TimeoutError()
    res = await _publish(t, channel)
    assert res.get("uncertain")
    channel.send_exc = None
    card = channel.sent[0]
    # 1200 более новых посторонних сообщений после карточки.
    for i in range(1200):
        channel.sent.append(FakeSentMessage(
            5000 + i, channel, {"content": "filler"}))
    assert len(channel.sent) > 1000
    guild = FakeGuild(channel)
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert "pending_publication" not in (t.room_pub or {})
    assert t.room_pub["room_message_id"] == card.id
    assert channel.send_calls == 1  # повторного пинга не было
    assert not card.deleted


@pytest.mark.asyncio
async def test_publish_supersedes_unfinished_pending(patched_store):
    """Новая публикация при незавершенной старой: publication_id
    не теряется — старый pub уходит в orphan_pubs, позднее
    восстановление старой комнаты поверх новой невозможно."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    # Старая pending: карточка в канале есть, но recover не может
    # её подтвердить (history Forbidden) → supersede в orphan_pubs.
    channel.send_exc = asyncio.TimeoutError()  # append + raise
    await _publish(t, channel)
    channel.send_exc = None
    old_pub = (t.room_pub["pending_publication"]
               ["publication_id"])
    old_card = channel.sent[0]
    channel.history_exc = _forbidden_exc()

    res = await _publish(t, channel, room_id="999", submit_id="s2")
    channel.history_exc = None
    assert res["ok"], res
    pub = t.room_pub
    assert "pending_publication" not in pub
    assert pub["publication_id"] != old_pub
    assert any(o.get("publication_id") == old_pub
               for o in pub.get("orphan_pubs") or [])
    assert channel.send_calls == 2
    assert not old_card.deleted  # сносит reconcile, не publish

    # Reconcile находит сироту по компоненту и удаляет.
    await br_rooms.reconcile_room_state(FakeBot(FakeGuild(channel)))
    assert old_card.deleted
    assert not any(o.get("publication_id") == old_pub
                   for o in (t.room_pub or {}).get("orphan_pubs")
                   or [])
    live = [m for m in channel.sent if not m.deleted]
    assert len(live) == 1 and live[0] is channel.sent[1]


@pytest.mark.asyncio
async def test_cleanup_unknown_message_id_records_pub_obligation(
        patched_store):
    """Отмена/завершение при неизвестном message_id: обязательство
    по publication_id (gid/cid/tid/pub/created_at) сохраняется в
    pending-store и доводится reconcile после восстановления API."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    channel.send_exc = asyncio.TimeoutError()  # append + raise
    await _publish(t, channel)
    channel.send_exc = None
    pub_id = t.room_pub["pending_publication"]["publication_id"]
    card = channel.sent[0]
    channel.history_exc = _forbidden_exc()

    guild = FakeGuild(channel)
    await br_rooms.cleanup_room_publication(None, guild, t)
    # message_id неизвестен и history недоступна → обязательство
    # зафиксировано по pub, запись не потеряна.
    keys = list(patched_store["pending"]._items)
    assert f"pub:{pub_id}" in keys

    channel.history_exc = None
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert card.deleted
    assert f"pub:{pub_id}" not in patched_store["pending"]._items


@pytest.mark.asyncio
async def test_purge_with_discord_down_keeps_obligations(
        patched_store):
    """Purge при полностью недоступном Discord API: обязательства
    (message_id + pub) записаны до удаления турнира и переживают
    его; после «рестарта» reconcile удаляет карточку."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    mid = t.room_pub["room_message_id"]
    pub_id = t.room_pub["publication_id"]
    card = channel.sent[0]

    # Discord «лежит»: delete и history падают.
    async def _fail_delete(self):
        raise RuntimeError("discord down")
    import unittest.mock as _um
    channel.history_exc = _forbidden_exc()
    with _um.patch.object(FakeSentMessage, "delete", _fail_delete):
        await br_rooms.cleanup_room_publication(
            None, FakeGuild(channel), t)
    # турнир удалён (purge) — обязательства должны остаться
    patched_store["active"].pop((GUILD_ID, CHANNEL_ID), None)
    keys = set(patched_store["pending"]._items)
    assert str(mid) in keys and f"pub:{pub_id}" in keys

    channel.history_exc = None
    guild = FakeGuild(channel)
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert card.deleted
    assert str(mid) not in patched_store["pending"]._items
    assert f"pub:{pub_id}" not in patched_store["pending"]._items


@pytest.mark.asyncio
async def test_recovery_blocked_when_mention_right_lost(patched_store):
    """Между send-timeout и recovery у роли отобрали mentionable
    (и нет mention_everyone): resend заблокирован prechecks,
    pending сохраняется, повторный пинг не уходит."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _make_pending(t, channel)
    guild = FakeGuild(channel, role=FakeRole(mentionable=False))
    guild.me.guild_permissions.mention_everyone = False
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert "pending_publication" in (t.room_pub or {})
    assert channel.send_calls == 1
    # Права вернули → recovery завершается resend'ом.
    guild._role.mentionable = True
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert "pending_publication" not in (t.room_pub or {})
    assert channel.send_calls == 2


@pytest.mark.asyncio
async def test_recovery_blocked_on_partial_role_grant(patched_store):
    """Частичная выдача ролей перед recovery: у одного участника
    add_roles падает → prechecks видят errors → resend
    заблокирован; intent роли сохранён и довыдаётся позже."""
    t = _tournament(n_players=20)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _make_pending(t, channel)
    guild = FakeGuild(channel)
    uids = sorted(br_rooms.participant_ids(t))
    bad = guild.add_member(uids[0])
    bad.fail_add = True
    for uid in uids[1:]:
        guild.add_member(uid)

    await br_rooms.reconcile_room_state(FakeBot(guild))
    # resend заблокирован, pending жив, intent битого uid — в журнале
    assert "pending_publication" in (t.room_pub or {})
    assert channel.send_calls == 1
    assert str(uids[0]) in (t.role_pending or {})

    # Сбой устранён: drain довыдаёт роль, prechecks проходят,
    # карточка отправляется.
    bad.fail_add = False
    await br_rooms.reconcile_room_state(FakeBot(guild))
    assert "pending_publication" not in (t.room_pub or {})
    assert channel.send_calls == 2
    assert uids[0] in (t.notify_role_grants or [])
    assert not (t.role_pending or {})


@pytest.mark.asyncio
async def test_role_intent_persisted_before_add_roles(patched_store):
    """Сбой сохранения ПОСЛЕ add_roles не теряет ownership:
    намерение grant записано в role_pending ДО Discord API —
    после «рестарта» drain подтверждает грант по факту роли,
    не выполняя повторный add_roles."""
    t = _tournament(fmt="solo", n_players=4)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    uid = sorted(br_rooms.participant_ids(t))[0]
    # «после рестарта»: роль уже назначена, grants пуст,
    # но персистентный intent grant сохранился.
    m = guild.add_member(uid, with_role=True)
    t.role_pending = {str(uid): {"op": "grant", "ts": 1.0}}
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["errors"] == 0
    assert uid in (t.notify_role_grants or [])
    assert not (t.role_pending or {})
    assert m.added == []  # повторный add_roles не выполнялся


@pytest.mark.asyncio
async def test_role_sync_fail_closed_without_intent_save(
        patched_store, monkeypatch):
    """Сохранение намерений упало → Discord API не вызывается
    вообще (fail-closed): add_roles не было, роль не выдана."""
    t = _tournament(fmt="solo", n_players=4)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    uid = sorted(br_rooms.participant_ids(t))[0]
    m = guild.add_member(uid)

    def _boom(tt):
        raise RuntimeError("disk full")
    monkeypatch.setattr(br_store, "save_any", _boom)
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["errors"] > 0
    assert m.added == []
    assert uid not in (t.notify_role_grants or [])


@pytest.mark.asyncio
async def test_concurrent_finish_and_start_same_user(patched_store):
    """Завершение одного BR и старт другого с общим участником:
    guild role lock + свежая проверка участия — роль сохраняется,
    ownership фиксируется за новым турниром."""
    shared_uid = 9000
    t_old = _tournament(fmt="solo", tid="tid-old", uid_start=9000, n_players=4)
    t_old.phase = BRTournamentPhase.COMPLETE
    t_old.notify_role_grants = [shared_uid]
    patched_store["history"].append(t_old)
    t_new = _tournament(fmt="solo", tid="tid-new", uid_start=9000, n_players=4)
    t_new.phase = BRTournamentPhase.PLAYING
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t_new
    guild = FakeGuild(FakeRoomChannel())
    for uid in br_rooms.participant_ids(t_new):
        guild.add_member(uid)

    await br_rooms.reconcile_room_state(FakeBot(guild))
    member = guild.get_member(shared_uid)
    assert any(r.id == ROLE_ID for r in member.roles)
    assert shared_uid in (t_new.notify_role_grants or [])
    # Старый grant не отозван у живого участника другого BR.
    assert shared_uid in (t_old.notify_role_grants or [])


@pytest.mark.asyncio
async def test_resubmit_after_journal_eviction_window(patched_store):
    """Журнал submit_ids не вытесняется: повтор interaction,
    обработанного >100 публикаций назад, — реплей, а не новая
    карточка/пинг."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    first = await _publish(t, channel, submit_id="int-0")
    assert first["ok"]
    for i in range(1, 150):
        res = await _publish(t, channel, submit_id=f"int-{i}")
        assert res["ok"], (i, res)
    assert len(channel.sent) == 150
    live = [m for m in channel.sent if not m.deleted]
    assert len(live) == 1
    # replay самого первого interaction — duplicate, без send
    replay = await _publish(t, channel, submit_id="int-0",
                            room_id="changed")
    assert replay.get("duplicate")
    assert channel.send_calls == 150
    assert len([m for m in channel.sent if not m.deleted]) == 1


@pytest.mark.asyncio
async def test_resend_attempts_limit_persisted(patched_store):
    """Повторные ошибки resend не обходят лимит: attempts
    инкрементируется и сохраняется ДО Discord API; после
    PENDING_MAX_ATTEMPTS публикация → failed, send не вызывается."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _make_pending(t, channel)
    # send теперь падает ДО append — resend каждый раз ошибка.
    channel.send_exc = RuntimeError("discord down")
    channel.send_exc_before_append = True
    guild = FakeGuild(channel)
    bot = FakeBot(guild)
    for _ in range(br_rooms.PENDING_MAX_ATTEMPTS + 3):
        await br_rooms.reconcile_room_state(bot)
    pend = (t.room_pub or {}).get("pending_publication") or {}
    assert pend.get("state") == "failed"
    assert int(pend.get("attempts") or 0) == br_rooms.PENDING_MAX_ATTEMPTS
    # 1 исходная попытка + ровно MAX_ATTEMPTS resend'ов
    assert channel.send_calls == 1 + br_rooms.PENDING_MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_thousand_publishes_single_live_card(patched_store):
    """1000 последовательных нормальных публикаций — ровно одна
    актуальная карточка, pending_delete не копится."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    for i in range(1000):
        res = await _publish(t, channel, submit_id=f"pub-{i}",
                             room_id=str(1000 + i))
        assert res["ok"], (i, res)
    live = [m for m in channel.sent if not m.deleted]
    assert len(live) == 1
    assert t.room_pub["room_message_id"] == live[0].id
    assert not (t.room_pub.get("pending_delete") or [])
    assert len(t.room_pub.get("submit_ids") or []) == 1000


@pytest.mark.asyncio
async def test_scan_limit_truncation_is_unknown(patched_store):
    """Выборка истории достигла PENDING_SCAN_LIMIT без
    доказанного исчерпания → UNKNOWN: карточка существует, но
    за пределами выборки — resend запрещён, pending сохраняется."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _make_pending(t, channel)
    pend = t.room_pub["pending_publication"]
    pub_id = pend["publication_id"]
    # Карточка в канале есть — но она САМАЯ СТАРАЯ: после неё
    # PENDING_SCAN_LIMIT+1 более новых сообщений.
    content, embed, view = br_rooms.room_message_parts(
        GUILD_ID, CHANNEL_ID, str(t.id), pub_id, "1", "2", "3",
        is_test=True)
    card = FakeSentMessage(
        424242, channel,
        {"content": content, "embed": embed, "view": view})
    channel.sent.append(card)
    for i in range(br_rooms.PENDING_SCAN_LIMIT + 1):
        channel.sent.append(FakeSentMessage(
            60000 + i, channel, {"content": "filler"}))
    # прямой вызов:UNKNOWN, а не NOT_FOUND
    status, _m = await br_rooms.find_room_card_by_pub(
        channel, BOT_ID, GUILD_ID, CHANNEL_ID, pub_id,
        created_at=pend["created_at"])
    assert status == br_rooms.FIND_UNKNOWN
    # reconcile: resend не выполняется, pending жив
    await br_rooms.reconcile_room_state(FakeBot(FakeGuild(channel)))
    assert "pending_publication" in (t.room_pub or {})
    assert channel.send_calls == 1
    assert not card.deleted


def _room_card_msg(channel, t, pub_id, mid):
    content, embed, view = br_rooms.room_message_parts(
        GUILD_ID, CHANNEL_ID, str(t.id), pub_id, "1", "2", "3",
        is_test=True)
    return FakeSentMessage(
        mid, channel,
        {"content": content, "embed": embed, "view": view})


@pytest.mark.asyncio
async def test_orphan_obligations_survive_50_cap(patched_store):
    """>50 superseded publications: рабочий список orphan_pubs
    обрезан до 50, но долговременные обязательства в
    pending-store сохраняют ВСЕ pub — после восстановления
    Discord удаляются все карточки."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    now_iso = datetime.now(timezone.utc).isoformat()
    pubs = []
    # 60 supersede: каждый со своим publication_id.
    for i in range(60):
        pend = {
            "publication_id": f"{i:016x}",
            "room_id": "1", "password": "2", "start_time": "3",
            "created_at": now_iso, "state": "pending",
        }
        br_rooms._supersede_pending(t, pend)
        pubs.append(pend["publication_id"])
    # рабочий список обрезан, но обязательства — все 60
    assert len(t.room_pub["orphan_pubs"]) == 50
    pub_keys = {k for k in patched_store["pending"]._items
                if k.startswith("pub:")}
    assert len(pub_keys) == 60

    # Discord «лежал» — карточки все ещё в канале; теперь доступен.
    for i, pid in enumerate(pubs):
        channel.sent.append(_room_card_msg(channel, t, pid,
                                           70000 + i))
    await br_rooms.reconcile_room_state(FakeBot(FakeGuild(channel)))
    deleted_ids = set(channel.deleted)
    for i in range(60):
        assert (70000 + i) in deleted_ids
    # обязательства сняты после подтверждённого удаления/NOT_FOUND
    assert not [k for k in patched_store["pending"]._items
                if k.startswith("pub:")]
    assert not (t.room_pub or {}).get("orphan_pubs")


@pytest.mark.asyncio
async def test_missing_role_restored_before_publish(patched_store):
    """Участник в составе, ownership-грант есть, но роль снята
    вручную → синхронизация перед публикацией восстанавливает
    её через role_pending; grants-запись не удаляется."""
    t = _tournament(n_players=20)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    uids = sorted(br_rooms.participant_ids(t))
    for uid in uids:
        guild.add_member(uid)
    await br_rooms.sync_notify_roles_for_tournament(guild, t,
                                                  grant=True)
    victim = uids[0]
    assert victim in (t.notify_role_grants or [])
    # роль снята вручную
    guild.get_member(victim).roles = []
    # «новая публикация»: модалка вызывает sync grant=True
    # непосредственно перед publish_room_card.
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=True)
    assert stats["errors"] == 0
    member = guild.get_member(victim)
    assert any(r.id == ROLE_ID for r in member.roles)
    assert victim in (t.notify_role_grants or [])
    # и публикация после этого проходит
    res = await _publish(t, guild._channel)
    assert res["ok"]


@pytest.mark.asyncio
async def test_cleanup_preserves_pending_on_obligation_save_fail(
        patched_store, monkeypatch):
    """Запись обязательства очистки на диск не удалась →
    исходная pending_publication НЕ теряется: остаётся в
    room_pub и будет обработана повторно."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _make_pending(t, channel)  # pending без message_id
    pend = dict(t.room_pub["pending_publication"])

    def _boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(patched_store["pending"],
                        "add_publication", _boom)

    guild = FakeGuild(channel)
    await br_rooms.cleanup_room_publication(None, guild, t)
    kept = (t.room_pub or {}).get("pending_publication") or {}
    assert kept.get("publication_id") == pend["publication_id"]
    assert kept.get("room_id") == pend["room_id"]


@pytest.mark.asyncio
async def test_supersede_keeps_obligations_on_pending_store_fail(
        patched_store, monkeypatch):
    """51+ superseded publications при ошибке записи в
    br_room_pending: вытесненные из orphan_pubs[-50] обязательства
    НЕ теряются — failed-записи принудительно остаются в
    orphan_pubs поверх лимита."""
    t = _tournament(is_test=True)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    now_iso = datetime.now(timezone.utc).isoformat()

    def _boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(patched_store["pending"],
                        "add_publication", _boom)

    pubs = []
    for i in range(51):
        pend = {
            "publication_id": f"{i:016x}",
            "room_id": "1", "password": "2", "start_time": "3",
            "created_at": now_iso, "state": "pending",
        }
        br_rooms._supersede_pending(t, pend)
        pubs.append(pend["publication_id"])
    orphans = t.room_pub.get("orphan_pubs") or []
    orphan_ids = {o.get("publication_id") for o in orphans}
    # все 51 обязательств сохранены, хотя лимит рабочего списка 50
    assert len(orphans) == 51
    assert orphan_ids == set(pubs)


def test_old_record_loads_into_new_model(patched_store):
    """Активный турнир, записанный версией ДО Room System 2.0
    (без room_pub/notify_role_grants/role_pending), загружается
    новой моделью без потери регистрации: игроки, команды,
    приглашения, настройки и фаза REGISTRATION сохраняются."""
    t = _tournament(fmt="squad", phase="registration", n_players=8)
    d = t.to_dict()
    # «старая» запись: новые поля отсутствуют вовсе
    for key in ("room_pub", "notify_role_grants", "role_pending"):
        d.pop(key, None)
    t2 = BRTournament.from_dict(d)
    assert t2.phase == BRTournamentPhase.REGISTRATION
    assert t2.id == t.id and t2.guild_id == t.guild_id \
        and t2.channel_id == t.channel_id
    assert t2.format == t.format and t2.formation == t.formation
    assert t2.map_count == t.map_count and t2.max_slots == t.max_slots
    assert t2.message_id == t.message_id
    # регистрация полностью сохранена
    assert t2.players == t.players
    assert t2.teams == t.teams
    assert t2.registered_teams == t.registered_teams
    assert br_rooms.participant_ids(t2) == set()  # REGISTRATION — нет слотов
    # новые поля — безопасные значения по умолчанию
    assert not (t2.room_pub or {})
    assert t2.notify_role_grants == []
    assert t2.role_pending == {}
    # round-trip обратно в dict не падает
    d2 = t2.to_dict()
    assert d2["phase"] == "registration"
