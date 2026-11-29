"""BR Room System 2.0: публикация «Данные» → карточка «Комната
открыта» + кнопка ID + роль уведомлений + reconciliation.

Покрывает TZ §13: публикация/повторы/100 публикаций, доступ по
форматам, роли, надёжность (гонки, рестарты, очистка).
"""

from __future__ import annotations

import asyncio
import sys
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
    def __init__(self, mid, channel, kwargs):
        self.id = mid
        self.channel = channel
        self.kwargs = kwargs
        self.deleted = False
        self.embeds = [kwargs["embed"]] if kwargs.get("embed") else []
        self.author = SimpleNamespace(id=BOT_ID)

    async def delete(self):
        if self.deleted:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "nf")
        self.deleted = True
        self.channel.deleted.append(self.id)


BOT_ID = 999


class FakeRoomChannel:
    """channel.send / get_partial_message / history / delete."""

    def __init__(self, fail_send=False, fail_delete_ids=()):
        self.sent: list[FakeSentMessage] = []
        self.deleted: list[int] = []
        self.fail_send = fail_send
        self.fail_delete_ids = set(fail_delete_ids)
        self._next = 1000

    async def send(self, **kwargs):
        if self.fail_send:
            raise RuntimeError("send failed")
        self._next += 1
        msg = FakeSentMessage(self._next, self, kwargs)
        self.sent.append(msg)
        return msg

    def get_partial_message(self, message_id):
        for m in self.sent:
            if m.id == message_id and not m.deleted:
                return m
        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "nf")

    async def history(self, limit=100):
        for m in reversed(self.sent[-limit:]):
            if not m.deleted:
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

    async def add_roles(self, role, reason=None):
        self.added.append(role.id)
        if role not in self.roles:
            self.roles.append(role)

    async def remove_roles(self, role, reason=None):
        self.removed.append(role.id)
        self.roles = [r for r in self.roles if r.id != role.id]


class FakeGuild:
    def __init__(self, channel, role=None, bot_top=10, manage_roles=True):
        self.id = GUILD_ID
        self._channel = channel
        self._role = role if role is not None else FakeRole()
        self._members: dict[int, FakeMember] = {}
        perms = SimpleNamespace(manage_roles=manage_roles)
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


@pytest.fixture
def patched_store(monkeypatch):
    state = {"active": {}, "history": [], "sets": []}

    def _get(gid, cid):
        return state["active"].get((gid, cid))

    def _set(t):
        state["sets"].append(t)
        state["active"][(t.guild_id, t.channel_id)] = t

    monkeypatch.setattr(br_store, "get", _get)
    monkeypatch.setattr(br_store, "get_any", _get)
    monkeypatch.setattr(br_store, "get_by_guild",
                        lambda gid: [t for (g, _), t in
                                     state["active"].items() if g == gid])
    monkeypatch.setattr(br_store, "history", lambda: state["history"])
    monkeypatch.setattr(br_store, "set", _set)
    monkeypatch.setattr(br_view, "can_manage_br",
                        lambda user, guild=None: True)
    from services import tournament_audit_service as audit_svc
    monkeypatch.setattr(audit_svc, "record_interaction", AsyncMock())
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
        GUILD_ID, CHANNEL_ID, "aa11bb22cc33dd44",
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
    assert cid.startswith("br2:id:1:2:aa11bb22cc33dd44")


def test_room_message_parts_test_no_ping():
    content, embed, view = br_rooms.room_message_parts(
        GUILD_ID, CHANNEL_ID, "pubx", "1", "2", "3", is_test=True)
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
    assert not res["ok"]
    assert t.room_pub == old_pub
    assert not channel.sent[-1].deleted if channel.sent else True
    assert old_mid not in channel.deleted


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
async def test_save_failure_restores_previous(patched_store, monkeypatch):
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    channel = FakeRoomChannel()
    await _publish(t, channel)
    old_pub = dict(t.room_pub)
    old_mid = old_pub["room_message_id"]

    fail = {"v": True}

    def _flaky_set(tt):
        if fail["v"]:
            fail["v"] = False
            raise RuntimeError("disk full")
        patched_store["active"][(tt.guild_id, tt.channel_id)] = tt
        patched_store["sets"].append(tt)
    monkeypatch.setattr(br_store, "set", _flaky_set)

    res = await _publish(t, channel, room_id="999")
    assert not res["ok"]
    assert t.room_pub == old_pub
    # новая карточка удалена, старая жива
    assert len(channel.sent) == 2
    assert channel.sent[1].deleted
    assert old_mid not in channel.deleted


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
    t = _tournament()
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t
    guild = FakeGuild(FakeRoomChannel())
    for uid in br_rooms.participant_ids(t):
        guild.add_member(uid, with_role=True)
    stats = await br_rooms.sync_notify_roles_for_tournament(
        guild, t, grant=False)
    assert stats["revoked"] == len(br_rooms.participant_ids(t))
    for uid in br_rooms.participant_ids(t):
        assert not guild.get_member(uid).roles


@pytest.mark.asyncio
async def test_role_kept_when_other_active_br(patched_store):
    """Участник двух активных BR — роль не снимается при финале
    одного из них."""
    t1 = _tournament(tid="tid-1")
    t2 = _tournament(tid="tid-2", channel_id=3)
    # общий участник: добавим его в t2 слоты вручную
    shared = next(iter(br_rooms.participant_ids(t1)))
    slot = t2.filled_slots()[0]
    slot["member_ids"] = [shared] + slot["member_ids"][1:]
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t1
    patched_store["active"][(GUILD_ID, 3)] = t2
    guild = FakeGuild(FakeRoomChannel())
    all_ids = br_rooms.participant_ids(t1) | br_rooms.participant_ids(t2)
    for uid in all_ids:
        guild.add_member(uid, with_role=True)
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
    orphan = FakeSentMessage(7777, channel,
                             {"embed": discord.Embed(
                                 title="Комната открыта")})
    orphan.author = SimpleNamespace(id=BOT_ID)
    channel.sent.append(orphan)

    guild = FakeGuild(channel)
    bot = FakeBot(guild)
    stats = await br_rooms.reconcile_room_state(bot)
    assert first in channel.deleted or first == 0
    assert orphan.deleted
    assert t.room_pub["pending_delete"] == []


@pytest.mark.asyncio
async def test_reconcile_roles_grant_and_revoke(patched_store):
    t1 = _tournament(tid="tid-a", is_test=False)
    patched_store["active"][(GUILD_ID, CHANNEL_ID)] = t1
    guild = FakeGuild(FakeRoomChannel())
    # один «лишний» пользователь с ролью и BR-историей
    hist = _tournament(tid="tid-old", is_test=False, uid_start=9000)
    old_uid = next(iter(br_rooms.participant_ids(hist)))
    patched_store["history"].append(hist)
    extra = guild.add_member(old_uid, with_role=True)
    for uid in br_rooms.participant_ids(t1):
        guild.add_member(uid)
    # «чужой» с ролью без BR-истории — не трогаем
    stranger = guild.add_member(31337, with_role=True)

    bot = FakeBot(guild)
    stats = await br_rooms.reconcile_room_state(bot)
    assert stats["roles_granted"] == len(
        br_rooms.participant_ids(t1))
    assert extra.removed == [ROLE_ID]
    assert stranger.roles  # чужая роль сохранена
    assert stats["conflicts"] >= 1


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
