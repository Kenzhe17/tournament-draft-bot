"""Unit-тесты Voice Control: durable lifecycle ограничений,
модерационный координатор, overwrites, режим ведущего, таймеры,
закрытие канала, синхронизация, сессии панелей.

Без реального Discord/PostgreSQL — store подменяется in-memory
реализацией с той же семантикой, Discord-объекты — duck-typed
фейки + настоящие discord.PermissionOverwrite.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import config
from services import voice_control as vc

GUILD_ID = 1000
OWNER_ID = 1
ACTOR_ID = 2
BOT_ID = 999

ACTIVE_STATES = ("active", "pending_apply")
TERMINAL_STATES = ("released", "expired", "conflict", "failed")


# ----------------------------------------------------------------------
# In-memory store с семантикой storage/voice_control_store (P0)
# ----------------------------------------------------------------------
class FakeStore:
    def __init__(self):
        self.settings_map = {}
        self._modes = {}
        self._speakers = {}
        self._exceptions = {}
        self.restrictions_rows = []
        self.overwrites = []
        self.ops = {}
        self.event_rows = []
        self._panels = {}
        self._next_id = 1
        self._claimed = set()

    # settings ---------------------------------------------------------
    async def settings(self, guild_id):
        return dict(self.settings_map.get(guild_id, {
            "allowed_role_ids": [], "protected_user_ids": [],
            "protected_role_ids": [], "protected_channel_ids": [],
            "log_channel_id": None,
        }))

    async def put_settings(self, guild_id, **values):
        cur = await self.settings(guild_id)
        for k in ("allowed_role_ids", "protected_user_ids",
                  "protected_role_ids", "protected_channel_ids"):
            if k in values:
                cur[k] = sorted({int(v) for v in values[k]})
        if "log_channel_id" in values:
            cur["log_channel_id"] = values["log_channel_id"]
        self.settings_map[guild_id] = cur
        return cur

    # public panel -----------------------------------------------------
    async def panel(self, guild_id):
        p = self._panels.get(guild_id)
        return dict(p) if p else None

    async def put_panel(self, guild_id, channel_id, message_id):
        self._panels[guild_id] = {
            "guild_id": guild_id, "channel_id": channel_id,
            "message_id": message_id, "updated_at": datetime.now(UTC)}

    # modes ------------------------------------------------------------
    async def mode(self, guild_id, channel_id):
        cur = self._modes.get((guild_id, channel_id))
        return {**dict(cur), "guild_id": guild_id,
                "channel_id": channel_id} if cur else None

    async def modes(self, guild_id):
        return [{**dict(v), "guild_id": g, "channel_id": c}
                for (g, c), v in self._modes.items() if g == guild_id]

    async def put_mode(self, guild_id, channel_id, **fields):
        allowed = ("speaker_mode", "auto_mute", "closed",
                   "name_override", "user_limit",
                   "name_before", "user_limit_before")
        cur = self._modes.setdefault(
            (guild_id, channel_id),
            {"speaker_mode": False, "auto_mute": False, "closed": False,
             "name_override": None, "user_limit": None,
             "name_before": None, "user_limit_before": None})
        for k, v in fields.items():
            if k in allowed:
                cur[k] = v
        return dict(cur)

    async def delete_mode_if_idle(self, guild_id, channel_id):
        cur = self._modes.get((guild_id, channel_id))
        if cur and not any(cur.get(k) for k in
                           ("speaker_mode", "auto_mute", "closed",
                            "name_override", "user_limit")):
            del self._modes[(guild_id, channel_id)]
        key = (guild_id, channel_id)
        if key in self._speakers and not self._speakers[key]:
            del self._speakers[key]

    # speakers / exceptions ---------------------------------------------
    async def speakers(self, guild_id, channel_id):
        return sorted(self._speakers.get((guild_id, channel_id), set()))

    async def add_speaker(self, guild_id, channel_id, user_id, actor_id):
        self._speakers.setdefault((guild_id, channel_id), set()).add(user_id)

    async def remove_speaker(self, guild_id, channel_id, user_id):
        self._speakers.get((guild_id, channel_id), set()).discard(user_id)

    async def clear_speakers(self, guild_id, channel_id):
        self._speakers.pop((guild_id, channel_id), None)

    async def exceptions(self, guild_id, channel_id):
        return [dict(e) for e in
                self._exceptions.get((guild_id, channel_id), [])]

    async def add_exception(self, guild_id, channel_id, target_type,
                            target_id, actor_id):
        rows = self._exceptions.setdefault((guild_id, channel_id), [])
        if not any(e["target_type"] == target_type
                   and e["target_id"] == target_id for e in rows):
            rows.append({"target_type": target_type,
                         "target_id": target_id, "added_by": actor_id})

    async def remove_exception(self, guild_id, channel_id, target_type,
                               target_id):
        rows = self._exceptions.get((guild_id, channel_id), [])
        self._exceptions[(guild_id, channel_id)] = [
            e for e in rows
            if not (e["target_type"] == target_type
                    and e["target_id"] == target_id)]

    # restrictions ------------------------------------------------------
    async def add_restriction(self, guild_id, channel_id, user_id, kind,
                              origin, *, reason="", expires_at=None,
                              request_key=None, created_by=0,
                              state="pending_apply", delivery_state=None):
        if request_key:
            for r in self.restrictions_rows:
                if r["request_key"] == request_key:
                    return dict(r) if r["state"] == "active" else None
        if delivery_state is None:
            # Backfill-семантика миграции: active — подтверждён,
            # pending/conflict — неизвестно, терминальные — не было.
            delivery_state = ("confirmed_applied" if state == "active"
                              else "outcome_unknown"
                              if state in ("pending_apply",
                                           "pending_release", "conflict")
                              else "not_dispatched")
        row = {
            "id": self._next_id, "guild_id": guild_id,
            "channel_id": channel_id, "user_id": user_id, "kind": kind,
            "origin": origin, "reason": reason, "expires_at": expires_at,
            "state": state, "delivery_state": delivery_state,
            "request_key": request_key,
            "created_by": created_by,
            "created_at": datetime.now(UTC),
            "released_at": None, "released_by": None,
            "claim_token": None, "claim_until": None,
        }
        self._next_id += 1
        self.restrictions_rows.append(row)
        return dict(row)

    async def restrictions(self, guild_id, *, channel_id=None, user_id=None,
                           user_ids=None, kind=None, states=None,
                           active_only=True, limit=500):
        uid_set = set(user_ids) if user_ids is not None else None
        state_set = set(states) if states is not None else None
        out = []
        for r in self.restrictions_rows:
            if r["guild_id"] != guild_id:
                continue
            if channel_id is not None and r["channel_id"] != channel_id:
                continue
            if user_id is not None and r["user_id"] != user_id:
                continue
            if uid_set is not None and r["user_id"] not in uid_set:
                continue
            if kind is not None and r["kind"] != kind:
                continue
            if state_set is not None:
                if r["state"] not in state_set:
                    continue
            elif active_only and r["state"] not in ACTIVE_STATES:
                continue
            out.append(dict(r))
        out.sort(key=lambda r: -r["id"])
        return out[:limit]

    async def set_state(self, guild_id, restriction_id, state, *,
                        actor_id=0, from_states=None,
                        expected_claim_token=None, delivery_state=None):
        for r in self.restrictions_rows:
            if r["guild_id"] != guild_id or r["id"] != restriction_id:
                continue
            if from_states and r["state"] not in from_states:
                return None
            if expected_claim_token is not None \
                    and r.get("claim_token") != expected_claim_token:
                return None
            r["state"] = state
            if delivery_state is not None:
                r["delivery_state"] = delivery_state
            if state in TERMINAL_STATES:
                r["released_at"] = datetime.now(UTC)
                r["released_by"] = actor_id
            r["claim_token"] = None
            r["claim_until"] = None
            return dict(r)
        return None

    async def mark_delivery(self, guild_id, restriction_id, delivery_state,
                            *, expected_claim_token=None):
        for r in self.restrictions_rows:
            if r["guild_id"] == guild_id and r["id"] == restriction_id:
                if expected_claim_token is not None \
                        and r.get("claim_token") != expected_claim_token:
                    return False
                r["delivery_state"] = delivery_state
                return True
        return False

    async def restriction_by_id(self, guild_id, restriction_id):
        for r in self.restrictions_rows:
            if r["guild_id"] == guild_id and r["id"] == restriction_id:
                return dict(r)
        return None

    async def claim_pending(self, state, worker, *, limit=50,
                            lease_seconds=120, after_id=0):
        # Семантика PG: уникальный token на КАЖДОЕ получение lease;
        # запись доступна, если claim_until истёк или пуст —
        # переходы состояний сбрасывают claim.
        now = datetime.now(UTC)
        token = f"{worker}:{uuid.uuid4().hex[:16]}"
        out = []
        for r in sorted(self.restrictions_rows, key=lambda x: x["id"]):
            if r["state"] != state or r["id"] <= after_id:
                continue
            cu = r.get("claim_until")
            if cu is not None:
                if cu.tzinfo is None:
                    cu = cu.replace(tzinfo=UTC)
                if cu > now:
                    continue
            r["claim_token"] = token
            r["claim_until"] = now + timedelta(seconds=lease_seconds)
            out.append(dict(r))
            if len(out) >= limit:
                break
        return out

    async def renew_claim(self, restriction_id, token, *,
                          lease_seconds=120):
        for r in self.restrictions_rows:
            if r["id"] == restriction_id \
                    and r.get("claim_token") == token:
                r["claim_until"] = datetime.now(UTC) + timedelta(
                    seconds=lease_seconds)
                return True
        return False

    async def release_claim(self, restriction_id, token=None):
        for r in self.restrictions_rows:
            if r["id"] == restriction_id:
                if token is not None and r.get("claim_token") != token:
                    return
                r["claim_token"] = None
                r["claim_until"] = None
                self._claimed.discard(restriction_id)
                return

    async def pending_states(self):
        counts = {}
        for r in self.restrictions_rows:
            if r["state"] in ("pending_apply", "pending_release",
                              "active", "conflict"):
                counts[r["state"]] = counts.get(r["state"], 0) + 1
        return counts

    async def release_restriction(self, guild_id, restriction_id, *,
                                  actor_id=0, final_state="released",
                                  expected_claim_token=None):
        for r in self.restrictions_rows:
            if (r["guild_id"] == guild_id and r["id"] == restriction_id
                    and r["state"] in ACTIVE_STATES + ("pending_release",)):
                if expected_claim_token is not None \
                        and r.get("claim_token") != expected_claim_token:
                    return None
                r["state"] = final_state
                r["released_at"] = datetime.now(UTC)
                r["released_by"] = actor_id
                r["claim_token"] = None
                r["claim_until"] = None
                return dict(r)
        return None

    async def due_restrictions(self, limit=200):
        # Только выборка кандидатов — переход выполняет сервис
        # под coordinator-замком через CAS (см. sweep_timers).
        now = datetime.now(UTC)
        out = []
        for r in sorted(self.restrictions_rows, key=lambda x: x["id"]):
            if (r["state"] in ("active", "pending_apply")
                    and r["expires_at"] and r["expires_at"] <= now):
                out.append(dict(r))
                if len(out) >= limit:
                    break
        return out

    async def has_other_active(self, guild_id, user_id, kind, *,
                               exclude_id=0):
        return any(
            r["guild_id"] == guild_id and r["user_id"] == user_id
            and r["kind"] == kind and r["state"] in ACTIVE_STATES
            and r["id"] != exclude_id
            for r in self.restrictions_rows)

    # overwrites ---------------------------------------------------------
    async def save_overwrites(self, guild_id, channel_id, entries, actor_id):
        ids = []
        for e in entries:
            self._next_id += 1
            ids.append(self._next_id)
            self.overwrites.append({
                "id": self._next_id, "guild_id": guild_id,
                "channel_id": channel_id, "target_type": e["target_type"],
                "target_id": e["target_id"],
                "before": e.get("before"), "applied": e.get("applied"),
                "state": e.get("state", "applied"),
                "created_by": actor_id,
                "created_at": datetime.now(UTC),
                "restored_at": None})
        return ids

    async def active_overwrites(self, guild_id, channel_id):
        return [dict(o) for o in self.overwrites
                if o["guild_id"] == guild_id and o["channel_id"] == channel_id
                and o["state"] in ("saved", "applied", "conflict")]

    async def all_active_overwrites(self, limit=1000):
        return [dict(o) for o in self.overwrites
                if o["state"] in ("saved", "applied", "conflict")][:limit]

    async def resolve_overwrite(self, guild_id, overwrite_id, *, state,
                                actor_id=0):
        for o in self.overwrites:
            if o["guild_id"] == guild_id and o["id"] == overwrite_id \
                    and o["state"] != "restored":
                o["state"] = state
                if state == "restored":
                    o["restored_at"] = datetime.now(UTC)
                return dict(o)
        return None

    # ops / events --------------------------------------------------------
    async def op_create(self, op_id, guild_id, channel_id, kind, actor_id,
                        detail=None):
        self.ops[op_id] = {"op_id": op_id, "guild_id": guild_id,
                           "channel_id": channel_id, "kind": kind,
                           "status": "pending",
                           "detail": dict(detail or {}),
                           "actor_id": actor_id,
                           "created_at": datetime.now(UTC),
                           "finished_at": None}

    async def op_finish(self, op_id, status, detail=None):
        if op_id in self.ops:
            self.ops[op_id]["status"] = status
            self.ops[op_id]["finished_at"] = datetime.now(UTC)
            self.ops[op_id]["detail"].update(detail or {})

    async def last_reversible_op(self, guild_id, channel_id):
        kinds = {"bulk_mute", "bulk_unmute", "speaker_start", "speaker_stop",
                 "mute_member", "unmute_member", "close_voice", "open_voice"}
        cands = [o for o in self.ops.values()
                 if o["guild_id"] == guild_id and o["channel_id"] == channel_id
                 and o["status"] == "done" and o["kind"] in kinds]
        return max(cands, key=lambda o: o["created_at"]) if cands else None

    async def event(self, guild_id, actor_id, action, *, channel_id=None,
                    detail=None):
        self.event_rows.append({"guild_id": guild_id, "actor_id": actor_id,
                            "action": action, "channel_id": channel_id,
                            "detail": dict(detail or {}),
                            "created_at": datetime.now(UTC)})

    async def events(self, guild_id, *, limit=15):
        rows = [e for e in self.event_rows if e["guild_id"] == guild_id]
        return list(reversed(rows))[:limit]

    async def scan_active(self, *, after_id=0, limit=500):
        out = [dict(r) for r in sorted(self.restrictions_rows, key=lambda x: x["id"])
               if r["state"] in ACTIVE_STATES and r["id"] > after_id]
        return out[:limit]

    async def all_active_restrictions(self, limit=5000):
        return [dict(r) for r in self.restrictions_rows
                if r["state"] in ACTIVE_STATES][:limit]


class FakeModStore:
    """In-memory замена moderation_store.voice_state."""

    def __init__(self):
        self.state = {}   # (guild_id, user_id, field) -> {'status','at'}

    async def voice_state(self, guild_id, target_id, field):
        return dict(self.state.get((guild_id, target_id, field),
                                   {"status": "none", "at": None}))

    def set(self, guild_id, user_id, field, status, at=None):
        self.state[(guild_id, user_id, field)] = {
            "status": status, "at": at or datetime.now(UTC)}


# ----------------------------------------------------------------------
# Фейки Discord-объектов
# ----------------------------------------------------------------------
class FakeGuild:
    def __init__(self, gid=GUILD_ID):
        self.id = gid
        self.owner_id = OWNER_ID
        self.channels = []
        self.members = {}
        self._voice = {}
        self.default_role = NS(id=gid, name="@everyone")

    def get_member(self, uid):
        return self.members.get(uid)

    def get_channel(self, cid):
        return next((c for c in self.channels if c.id == cid), None)

    def get_role(self, rid):
        if rid == self.id:
            return self.default_role
        return NS(id=rid, name=f"role{rid}")

    async def fetch_member(self, uid):
        m = self.members.get(uid)
        if m is None:
            raise discord.NotFound(MagicMockResponse(), "not found")
        return m

    @property
    def me(self):
        return self.members.get(BOT_ID)


def make_role(rid, position=1):
    return NS(id=rid, position=position, name=f"role{rid}")


def make_member(uid, guild, channel=None, *, muted=False, deaf=False,
                self_muted=False, self_deafed=False, bot=False,
                roles=(), top_role=1, edit_side_effect=None, admin=False):
    m = NS(
        id=uid, bot=bot, guild=guild, top_role=top_role,
        roles=list(roles), display_name=f"User{uid}", name=f"user{uid}",
        mention=f"<@{uid}>", voice=None,
        guild_permissions=NS(administrator=admin, mute_members=True,
                             deafen_members=True, move_members=True,
                             manage_roles=True, manage_channels=True),
    )

    async def edit(**kwargs):
        kwargs.pop("reason", None)
        if edit_side_effect is not None:
            await edit_side_effect(**kwargs)
        if m.voice is not None:
            if "mute" in kwargs:
                m.voice.mute = kwargs["mute"]
            if "deaf" in kwargs:
                m.voice.deaf = kwargs["deaf"]
        return m

    async def move_to(target=None, reason=""):
        old = m.voice.channel if m.voice else None
        if old is not None and hasattr(old, "members") \
                and m in getattr(old, "members", []):
            old.members.remove(m)
        if target is None:
            m.voice = None
            guild._voice[uid] = None
        else:
            if m.voice is None:
                m.voice = NS(channel=None, mute=False, deaf=False,
                             self_mute=False, self_deaf=False)
            m.voice.channel = target
            if hasattr(target, "members") and m not in target.members:
                target.members.append(m)
        return m

    m.edit = AsyncMock(side_effect=edit)
    m.move_to = AsyncMock(side_effect=move_to)
    if channel is not None:
        m.voice = NS(channel=channel, mute=muted, deaf=deaf,
                     self_mute=self_muted, self_deaf=self_deafed)
        if hasattr(channel, "members") and m not in channel.members:
            channel.members.append(m)
    guild.members[uid] = m
    guild._voice[uid] = m.voice
    return m


class _OWMap(dict):
    """channel.overwrites с ключами по target.id — NS-объекты
    тестов нехешируемы, а discord.py ключует по Snowflake."""

    @staticmethod
    def _k(t):
        return getattr(t, "id", t)

    def __setitem__(self, k, v):
        super().__setitem__(self._k(k), (k, v))

    def __getitem__(self, k):
        return super().__getitem__(self._k(k))[1]

    def get(self, k, d=None):
        e = super().get(self._k(k))
        return e[1] if e else d

    def pop(self, k, d=None):
        e = super().pop(self._k(k), None)
        return e[1] if e is not None else d

    def items(self):
        return [(k, v) for k, v in super().values()]

    def __contains__(self, k):
        return self._k(k) in self


class FakeChannel:
    """Voice-канал с НАСТОЯЩИМИ PermissionOverwrite в .overwrites —
    как у discord.py (channel.overwrites: target -> PermissionOverwrite)."""

    type = discord.ChannelType.voice

    def __init__(self, cid, guild, name="General", members=None,
                 user_limit=0, position=0):
        self.id = cid
        self.name = name
        self.guild = guild
        self.members = list(members or [])
        self.user_limit = user_limit
        self.position = position
        self.mention = f"<#{cid}>"
        self.overwrites = _OWMap()
        self.edit_calls = []
        self.set_permissions = AsyncMock(side_effect=self._set_permissions)
        self.edit = AsyncMock(side_effect=self._edit)
        self._connect_perms = {}   # member/role id -> bool (effective)

    async def _set_permissions(self, target, overwrite=None, reason=""):
        if overwrite is None:
            self.overwrites.pop(target, None)
        else:
            self.overwrites[target] = overwrite

    async def _edit(self, **kwargs):
        self.edit_calls.append(kwargs)
        if "name" in kwargs:
            self.name = kwargs["name"]
        if "user_limit" in kwargs:
            self.user_limit = kwargs["user_limit"]

    def overwrites_for(self, target):
        ow = self.overwrites.get(target)
        if ow is None:
            return NS(connect=True, view_channel=True)
        allow, deny = ow.pair()
        return NS(connect=bool(allow.connect or not deny.connect),
                  view_channel=bool(allow.view_channel or not deny.view_channel))

    def permissions_for(self, member):
        return NS(connect=self._connect_perms.get(member.id, True))


def ow(connect=None, allow_bits=0, deny_bits=0):
    """PermissionOverwrite с заданным connect и произвольными битами."""
    a = discord.Permissions(allow_bits)
    d = discord.Permissions(deny_bits)
    if connect is True:
        a |= discord.Permissions(connect=True)
    elif connect is False:
        d |= discord.Permissions(connect=True)
    return discord.PermissionOverwrite.from_pair(a, d)


def make_channel(cid, guild, name="General", members=None, user_limit=0,
                 position=0):
    ch = FakeChannel(cid, guild, name, members, user_limit, position)
    guild.channels.append(ch)
    return ch


def make_bot_member(guild):
    return make_member(BOT_ID, guild, top_role=99,
                       roles=[make_role(50, position=50)])


class MagicMockResponse:
    def __init__(self, status=404):
        self.status = status
        self.reason = "mock"


@pytest.fixture
def env(monkeypatch):
    store = FakeStore()
    mod = FakeModStore()
    monkeypatch.setattr(vc, "db", store)
    monkeypatch.setattr(vc, "mod_db", mod)
    monkeypatch.setattr(config, "VOICE_CONTROL_ENABLED", True)
    guild = FakeGuild()
    bot_member = make_bot_member(guild)
    vc.set_bot(NS(get_guild=lambda gid: guild if gid == GUILD_ID else None))
    return NS(store=store, mod=mod, guild=guild, bot_member=bot_member)


def voice_of(member):
    return member.voice


# ----------------------------------------------------------------------
# Базовые тесты (портированы)
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_active_channels_sorted_and_stage_excluded(env):
    g = env.guild
    ch_small = make_channel(10, g, "Small")
    ch_big = make_channel(11, g, "Big")
    make_member(10, g, ch_small)
    for i in range(12):
        make_member(100 + i, g, ch_big)
    make_member(200, g, ch_big, bot=True)
    stage = NS(id=12, name="Stage", guild=g, members=[NS(id=1, bot=False)],
               type=discord.ChannelType.stage_voice)
    g.channels.append(stage)
    empty = make_channel(13, g, "Empty")

    conf = await vc.db.settings(GUILD_ID)
    out = await vc.active_channels(g, conf)
    names = [i["channel"].name for i in out]
    assert names[0] == "Big" and names[1] == "Small"
    assert all(i["channel"].name != "Stage" for i in out)
    assert all(i["channel"].name != "Empty" for i in out)
    big = next(i for i in out if i["channel"].name == "Big")
    assert big["count"] == 12

    await vc.db.put_mode(GUILD_ID, empty.id, auto_mute=True)
    out = await vc.active_channels(g, await vc.db.settings(GUILD_ID))
    assert any(i["channel"].id == empty.id and i["mode_active"]
               for i in out)


@pytest.mark.asyncio
async def test_bulk_mute_excludes_actor_owner_protected_bots(env):
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    owner = make_member(OWNER_ID, g, ch)
    bot = make_member(50, g, ch, bot=True)
    protected = make_member(60, g, ch)
    normal1 = make_member(70, g, ch)
    normal2 = make_member(71, g, ch)
    foreign_muted = make_member(72, g, ch, muted=True)
    await vc.db.put_settings(GUILD_ID, protected_user_ids=[60])

    result = await vc.bulk_mute(ch, actor)
    assert result["done"] == 2
    assert normal1.voice.mute and normal2.voice.mute
    assert not actor.voice.mute and not owner.voice.mute
    assert not bot.voice.mute and not protected.voice.mute
    assert foreign_muted.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, channel_id=ch.id)
    assert {r["user_id"] for r in rows} == {70, 71}
    assert all(r["state"] == "active" for r in rows)


@pytest.mark.asyncio
async def test_apply_restriction_never_claims_foreign_mute(env):
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, muted=True)

    result = await vc.apply_restriction(
        target, ch, "server_mute", vc.ORIGIN_MANUAL, actor_id=ACTOR_ID)
    assert result["skipped"] == "foreign_mute"
    assert target.voice.mute
    assert await vc.db.restrictions(GUILD_ID) == []


@pytest.mark.asyncio
async def test_bulk_unmute_only_releases_own_restrictions(env):
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    ours = make_member(70, g, ch, muted=True)
    foreign = make_member(71, g, ch, muted=True)
    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, ours.id, "server_mute", vc.ORIGIN_BULK_MUTE,
        created_by=ACTOR_ID, state="active")
    assert rec is not None

    result = await vc.bulk_unmute(ch, actor)
    assert result["done"] == 1
    assert not ours.voice.mute
    assert foreign.voice.mute


@pytest.mark.asyncio
async def test_speaker_mode_mutes_and_releases_only_own(env):
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    speaker = make_member(80, g, ch)
    listener = make_member(81, g, ch)
    bulk_muted = make_member(82, g, ch)

    await vc.apply_restriction(bulk_muted, ch, "server_mute",
                               vc.ORIGIN_BULK_MUTE, actor_id=ACTOR_ID)

    result = await vc.start_speaker_mode(ch, actor, speakers=[speaker])
    assert listener.voice.mute and not speaker.voice.mute
    assert result["muted"] >= 1

    newcomer = make_member(83, g, ch)
    await vc.reconcile_member(newcomer, entered=True)
    assert newcomer.voice.mute

    result = await vc.stop_speaker_mode(ch, actor)
    assert not listener.voice.mute
    assert bulk_muted.voice.mute
    assert result["kept"] >= 1


@pytest.mark.asyncio
async def test_timer_restriction_expires(env):
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)
    past = datetime.now(UTC) - timedelta(seconds=5)
    result = await vc.apply_restriction(
        target, ch, "server_mute", vc.ORIGIN_TIMER, actor_id=ACTOR_ID,
        expires_at=past)
    assert result["restriction"]["state"] == "active"
    assert target.voice.mute

    bot = NS(get_guild=lambda gid: g)
    stats = await vc.sweep_timers(bot)
    assert stats["expired"] >= 1
    assert not target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=False)
    assert rows[0]["state"] == "expired"


@pytest.mark.asyncio
async def test_close_open_preserves_other_bits(env):
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch, top_role=50)
    everyone = g.default_role
    view_bit = discord.Permissions(view_channel=True).value
    send_bit = discord.Permissions(send_messages=True).value
    ch.overwrites[everyone] = discord.PermissionOverwrite.from_pair(
        discord.Permissions(view_bit | send_bit), discord.Permissions(0))

    await vc.close_voice(ch, actor)
    ow_obj = ch.overwrites[everyone]
    allow, deny = ow_obj.pair()
    assert deny.connect
    assert allow.view_channel and allow.send_messages
    member_exc = make_member(90, g, ch)
    exc_ow = ow(connect=True)
    ch.overwrites[member_exc] = exc_ow
    snap_before = ch.overwrites[member_exc]

    result = await vc.open_voice(ch, actor)
    assert result["conflicts"] == 0
    ow2 = ch.overwrites.get(everyone)
    if ow2 is not None:
        a2, d2 = ow2.pair()
        assert not d2.connect and not a2.connect
        assert a2.view_channel and a2.send_messages
    assert ch.overwrites.get(member_exc) is snap_before
    mode = await vc.db.mode(GUILD_ID, ch.id)
    assert not mode or not mode.get("closed")


@pytest.mark.asyncio
async def test_close_idempotent_and_open_conflict(env):
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch, top_role=50)
    everyone = g.default_role

    r1 = await vc.close_voice(ch, actor)
    assert not r1["already"]
    calls = ch.set_permissions.call_count
    r2 = await vc.close_voice(ch, actor)
    assert r2["already"]
    assert ch.set_permissions.call_count == calls

    ch.overwrites[everyone] = ow(connect=True)
    result = await vc.open_voice(ch, actor)
    assert result["conflicts"] >= 1
    mode = await vc.db.mode(GUILD_ID, ch.id)
    assert mode and mode.get("closed")


@pytest.mark.asyncio
async def test_crash_between_api_and_commit_recovers(env):
    """Крэш после Discord API, до PG commit: overwrite 'saved',
    connect уже deny → open_voice корректно восстанавливает."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch, top_role=50)
    everyone = g.default_role

    applied = vc._ow_snapshot(ow(connect=False))
    await vc.db.save_overwrites(
        GUILD_ID, ch.id,
        [{"target_type": "role", "target_id": everyone.id,
          "before": None, "applied": applied, "state": "saved"}],
        actor.id)
    ch.overwrites[everyone] = ow(connect=False)

    result = await vc.open_voice(ch, actor)
    assert result["restored"] >= 1
    ow_obj = ch.overwrites.get(everyone)
    if ow_obj is not None:
        assert not ow_obj.pair()[1].connect


@pytest.mark.asyncio
async def test_move_stale_channel_rejected(env):
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    actor = make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)
    dest = make_channel(12, g, "Dest")
    dest._connect_perms[target.id] = True

    await target.move_to(ch_b)
    with pytest.raises(vc.StaleTargetError):
        await vc.move_member(target, dest, actor, expected_channel_id=ch_a.id)
    assert target.voice.channel is ch_b

    await vc.move_member(target, dest, actor)
    assert target.voice.channel is dest


@pytest.mark.asyncio
async def test_disconnect_stale_channel_rejected(env):
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    actor = make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)
    await target.move_to(ch_b)
    with pytest.raises(vc.StaleTargetError):
        await vc.disconnect_member(target, actor, expected_channel_id=ch_a.id)
    assert target.voice.channel is ch_b


@pytest.mark.asyncio
async def test_guild_isolation(env):
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)
    await vc.apply_restriction(target, ch, "server_mute",
                               vc.ORIGIN_MANUAL, actor_id=ACTOR_ID)
    assert await vc.db.restrictions(9999) == []


# ----------------------------------------------------------------------
# P0.4 — Unified Moderation Ownership
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mod_mute_after_vc_release_is_preserved(env):
    """1. VC mute → release → новый модерационный mute → reconcile.
    Модерационный мут сохраняется."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    rec = await vc.apply_restriction(target, ch, "server_mute",
                                     vc.ORIGIN_MANUAL, actor=actor)
    rid = rec["restriction"]["id"]
    await vc.release_restriction(rec["restriction"], actor=actor)
    assert not target.voice.mute

    target.voice.mute = True
    env.mod.set(GUILD_ID, target.id, "mute", "active")

    await vc.reconcile_member(target)
    assert target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=False)
    ours = next(r for r in rows if r["id"] == rid)
    assert ours["state"] in TERMINAL_STATES


@pytest.mark.asyncio
async def test_mod_mute_during_vc_restriction_keeps_flag(env):
    """2. VC mute → модерационный mute → release Voice Control.
    Флаг остаётся — он принадлежит модерации."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    rec = await vc.apply_restriction(target, ch, "server_mute",
                                     vc.ORIGIN_MANUAL, actor=actor)
    assert target.voice.mute

    env.mod.set(GUILD_ID, target.id, "mute", "active")

    await vc.release_restriction(rec["restriction"], actor=actor)
    assert target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=False)
    ours = next(r for r in rows if r["id"] == rec["restriction"]["id"])
    assert ours["state"] in ("released", "expired")
    actions = [e["action"] for e in
               await env.store.events(GUILD_ID, limit=100)]
    assert "voice.moderation_kept" in actions


@pytest.mark.asyncio
async def test_mod_unmute_after_vc_mute_not_restored(env):
    """Модерация сняла мут после VC-ограничения → reconcile НЕ
    восстанавливает флаг, помечает конфликт."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    rec = await vc.apply_restriction(target, ch, "server_mute",
                                     vc.ORIGIN_MANUAL, actor=actor)
    assert target.voice.mute

    env.mod.set(GUILD_ID, target.id, "mute", "inactive")
    target.voice.mute = False

    await vc.reconcile_member(target)
    assert not target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=False)
    ours = next(r for r in rows if r["id"] == rec["restriction"]["id"])
    assert ours["state"] == "conflict"


@pytest.mark.asyncio
async def test_vc_mute_then_mod_mute_then_vc_release_keeps(env):
    """Массовое размьют не снимает модерационный мут."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)
    other = make_member(71, g, ch)

    await vc.bulk_mute(ch, actor)
    assert target.voice.mute and other.voice.mute

    env.mod.set(GUILD_ID, target.id, "mute", "active")
    result = await vc.bulk_unmute(ch, actor)
    assert result["done"] >= 1
    assert target.voice.mute
    assert not other.voice.mute


# ----------------------------------------------------------------------
# P0.5 — Durable Restriction Lifecycle
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_release_403_retries_via_pending_release(env):
    """3. Ошибка 403 при release → pending_release, retry успешен."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    calls = {"failed": False}

    async def flaky(**kwargs):
        if kwargs.get("mute") is False and not calls["failed"]:
            calls["failed"] = True
            raise discord.Forbidden(MagicMockResponse(status=403), "no")
        if target.voice is not None and "mute" in kwargs:
            target.voice.mute = kwargs["mute"]

    target.edit = AsyncMock(side_effect=flaky)
    rec = await vc.apply_restriction(target, ch, "server_mute",
                                     vc.ORIGIN_MANUAL, actor=actor)
    assert target.voice.mute

    await vc.release_restriction(rec["restriction"], actor=actor)
    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = next(r for r in row if r["id"] == rec["restriction"]["id"])
    assert ours["state"] == "pending_release"
    assert target.voice.mute

    bot = NS(get_guild=lambda gid: g)
    stats = await vc.sweep_timers(bot)
    assert stats["pending_release"] >= 1
    assert not target.voice.mute
    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = next(r for r in row if r["id"] == rec["restriction"]["id"])
    assert ours["state"] == "released"


@pytest.mark.asyncio
async def test_release_after_leaving_and_reconnect(env):
    """4. Выход из войса до release → reconnect в другой канал:
    очистка не зависит от channel_id."""
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    actor = make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)

    rec = await vc.apply_restriction(target, ch_a, "server_mute",
                                     vc.ORIGIN_MANUAL, actor=actor)
    await target.move_to(None)
    await target.move_to(ch_b)
    await vc.release_restriction(rec["restriction"], actor=actor)
    assert not target.voice.mute


@pytest.mark.asyncio
async def test_restart_after_apply_before_commit(env):
    """5. Перезапуск после Discord apply, но до PG commit.
    RC3: флаг установлен + delivery не подтверждён → conflict
    (владение недоказано, повторный mute не присваивает чужой флаг)."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, muted=True)

    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_apply",
        delivery_state="dispatch_started")
    bot = NS(get_guild=lambda gid: g)
    stats = await vc.sweep_timers(bot)
    assert stats["pending_apply"] >= 1
    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = next(r for r in row if r["id"] == rec["id"])
    assert ours["state"] == "conflict"
    assert ours["delivery_state"] == "dispatch_started"
    assert target.voice.mute  # флаг не тронут


@pytest.mark.asyncio
async def test_restart_apply_before_commit_flag_unset(env):
    """5b. Crash после dispatch, но флаг НЕ установлен → повторное
    применение безопасно доказывает владение → active."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, muted=False)

    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_apply",
        delivery_state="outcome_unknown")
    bot = NS(get_guild=lambda gid: g)
    await vc.sweep_timers(bot)
    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = next(r for r in row if r["id"] == rec["id"])
    assert ours["state"] == "active"
    assert ours["delivery_state"] == "confirmed_applied"
    assert target.voice.mute


@pytest.mark.asyncio
async def test_restart_at_pending_release(env):
    """6. Перезапуск при pending_release (delivery подтверждён)
    → sweeper завершает очистку."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, muted=True)

    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_release",
        delivery_state="confirmed_applied")
    bot = NS(get_guild=lambda gid: g)
    await vc.sweep_timers(bot)
    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = next(r for r in row if r["id"] == rec["id"])
    assert ours["state"] == "released"
    assert not target.voice.mute


@pytest.mark.asyncio
async def test_pending_release_unknown_delivery_no_blind_unmute(env):
    """P0.2: pending_release с outcome_unknown и установленным флагом —
    НЕ выполняем слепой unmute: фиксируем conflict, мут сохраняется."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, muted=True)

    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_release",
        delivery_state="outcome_unknown")
    bot = NS(get_guild=lambda gid: g)
    await vc.sweep_timers(bot)
    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = next(r for r in row if r["id"] == rec["id"])
    assert ours["state"] == "conflict"
    assert target.voice.mute  # чужой/неопределённый флаг не тронут


@pytest.mark.asyncio
async def test_pending_release_not_dispatched_no_unmute(env):
    """P0.2: not_dispatched — API гарантированно не вызывался,
    запись завершается без Discord unmute."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, muted=True)  # «чужой» флаг

    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_release",
        delivery_state="not_dispatched")
    bot = NS(get_guild=lambda gid: g)
    await vc.sweep_timers(bot)
    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = next(r for r in row if r["id"] == rec["id"])
    assert ours["state"] == "released"
    assert target.voice.mute  # флаг не принадлежал нам — сохранён


@pytest.mark.asyncio
async def test_deafen_lifecycle_same_as_mute(env):
    """Deafen проходит тот же durable lifecycle."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    rec = await vc.apply_restriction(target, ch, "server_deafen",
                                     vc.ORIGIN_MANUAL, actor=actor)
    assert target.voice.deaf
    await vc.release_restriction(rec["restriction"], actor=actor)
    assert not target.voice.deaf


# ----------------------------------------------------------------------
# P0.6 — Restriction Stacking
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_timer_plus_speaker_mode_stacking(env):
    """7. Временный мут + speaker mode: истечение таймера не
    размучивает при активном режиме ведущего."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)
    speaker = make_member(80, g, ch)

    past = datetime.now(UTC) - timedelta(seconds=1)
    await vc.apply_restriction(
        target, ch, "server_mute", vc.ORIGIN_TIMER, actor_id=ACTOR_ID,
        expires_at=past)
    assert target.voice.mute
    await vc.start_speaker_mode(ch, actor, speakers=[speaker])
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=True)
    assert len([r for r in rows if r["kind"] == "server_mute"]) >= 2

    bot = NS(get_guild=lambda gid: g)
    stats = await vc.sweep_timers(bot)
    assert stats["expired"] >= 1
    assert target.voice.mute

    await vc.stop_speaker_mode(ch, actor)
    await vc.sweep_timers(bot)
    assert not target.voice.mute


@pytest.mark.asyncio
async def test_transition_to_plain_channel_releases(env):
    """8a. P0.3: массовый мут в A → переход в ОБЫЧНЫЙ войс B —
    старый channel-scoped mute НЕ переносится: ограничение A
    завершается, флаг снимается."""
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    actor = make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)

    await vc.apply_restriction(target, ch_a, "server_mute",
                               vc.ORIGIN_MANUAL, actor=actor)
    assert target.voice.mute
    await target.move_to(ch_b)
    await vc.reconcile_member(target)
    assert not target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=False)
    ours = next(r for r in rows if r["channel_id"] == ch_a.id)
    assert ours["state"] in TERMINAL_STATES


@pytest.mark.asyncio
async def test_transition_between_two_managed_channels(env):
    """8b. Speaker mode в A → speaker mode в B: ограничение A
    завершается, ограничение B создаётся — флаг остаётся
    покрытым на всём переходе."""
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    actor = make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)
    speaker_b = make_member(80, g, ch_b)

    await vc.apply_restriction(target, ch_a, "server_mute",
                               vc.ORIGIN_MANUAL, actor=actor)
    await vc.start_speaker_mode(ch_b, actor, speakers=[speaker_b])
    await target.move_to(ch_b)
    await vc.reconcile_member(target, entered=True)
    assert target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=True)
    ours_b = [r for r in rows if r["channel_id"] == ch_b.id
              and r["origin"] == vc.ORIGIN_SPEAKER]
    assert ours_b, "ограничение канала B не создано"
    # Старое ограничение A завершено.
    all_rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                        active_only=False)
    ours_a = next(r for r in all_rows if r["channel_id"] == ch_a.id)
    assert ours_a["state"] in TERMINAL_STATES

    # Отключение от войса: все ограничения завершаются, unmute
    # вызван (voice=None — флаг не наблюдаем, проверяем вызов edit).
    await target.move_to(None)
    target.edit.reset_mock()
    await vc.reconcile_member(target)
    unmuted = any(c.kwargs.get("mute") is False
                  for c in target.edit.await_args_list)
    assert unmuted
    all_rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                        active_only=False)
    assert all(r["state"] in TERMINAL_STATES for r in all_rows)


# ----------------------------------------------------------------------
# P0.7 — Feature flag & emergency cleanup
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_flag_off_blocks_new_ops_but_sweep_safe(env, monkeypatch):
    """18/19. Feature flag OFF: bulk/apply/auto-mute запрещены,
    автомут новых участников не создаётся, sweep не восстанавливает
    принудительно снятые флаги."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    await vc.apply_restriction(target, ch, "server_mute",
                               vc.ORIGIN_MANUAL, actor=actor)
    assert target.voice.mute

    monkeypatch.setattr(config, "VOICE_CONTROL_ENABLED", False)

    assert (await vc.bulk_mute(ch, actor)).get("error") == "disabled"
    assert (await vc.start_speaker_mode(ch, actor)).get("error") == "disabled"

    await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=True)
    newcomer = make_member(71, g, ch)
    assert await vc.apply_auto_mute(newcomer, ch) is None
    assert not newcomer.voice.mute

    target.voice.mute = False
    bot = NS(get_guild=lambda gid: g)
    await vc.sweep_timers(bot)
    assert not target.voice.mute


@pytest.mark.asyncio
async def test_emergency_cleanup_dry_run_and_execute(env):
    """P0.7: owner emergency cleanup — dry-run отчёт, затем
    выполнение завершает режимы и снимает ограничения."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    listener = make_member(80, g, ch)
    speaker = make_member(81, g, ch)

    await vc.start_speaker_mode(ch, actor, speakers=[speaker])
    assert listener.voice.mute
    await vc.close_voice(ch, actor)

    dry = await vc.emergency_cleanup(g, actor, dry_run=True)
    assert dry["dry_run"] and dry["channels_with_modes"] >= 1
    assert dry["active_restrictions"] >= 1
    assert listener.voice.mute

    await vc.emergency_cleanup(g, actor, dry_run=False)
    assert not listener.voice.mute
    mode = await vc.db.mode(GUILD_ID, ch.id)
    assert not mode or not (mode.get("speaker_mode") or mode.get("closed"))
    states = await vc.db.pending_states()
    assert states.get("pending_release", 0) == 0


# ----------------------------------------------------------------------
# P0.9 — Concurrency & reconciliation
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scan_active_paginates_over_500(env):
    """20. Более 500 записей: курсорная пагинация без starvation."""
    g = env.guild
    ch = make_channel(10, g, "Big")
    make_member(ACTOR_ID, g, ch)
    for i in range(550):
        uid = 5000 + i
        m = make_member(uid, g, ch)
        await vc.db.add_restriction(
            GUILD_ID, ch.id, uid, "server_mute", vc.ORIGIN_MANUAL,
            created_by=ACTOR_ID, state="active")
        m.voice.mute = False

    bot = NS(get_guild=lambda gid: g)
    # Каждый sweep обрабатывает партию SWEEP_BATCH=100 по курсору —
    # несколько проходов покрывают все 550 без starvation.
    for _ in range(8):
        await vc.sweep_timers(bot)
    total = sum(1 for i in range(550)
                if g.members[5000 + i].voice.mute)
    assert total == 550


@pytest.mark.asyncio
async def test_claim_pending_exclusive(env):
    """Durable claims: две «машины» не берут одну запись."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, muted=True)
    await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_apply")

    batch1 = await vc.db.claim_pending("pending_apply", "w1", limit=10)
    assert len(batch1) == 1
    batch2 = await vc.db.claim_pending("pending_apply", "w2", limit=10)
    assert batch2 == []
    await vc.db.release_claim(batch1[0]["id"])
    batch3 = await vc.db.claim_pending("pending_apply", "w2", limit=10)
    assert len(batch3) == 1


@pytest.mark.asyncio
async def test_bulk_mute_100_members(env):
    """17. Массовый мут 100 участников."""
    g = env.guild
    ch = make_channel(10, g, "Big")
    actor = make_member(ACTOR_ID, g, ch)
    members = [make_member(6000 + i, g, ch) for i in range(100)]

    result = await vc.bulk_mute(ch, actor)
    assert result["done"] == 100
    assert all(m.voice.mute for m in members)
    rows = await vc.db.restrictions(GUILD_ID, channel_id=ch.id)
    assert len(rows) == 100


# ----------------------------------------------------------------------
# P1 — protected users/roles на индивидуальных действиях
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_protected_user_and_role_blocked(env):
    """21. Защищённые участники при индивидуальных действиях."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    prot_user = make_member(70, g, ch)
    prot_role = make_member(71, g, ch, roles=[make_role(33)])
    await vc.db.put_settings(GUILD_ID, protected_user_ids=[70],
                             protected_role_ids=[33])

    with pytest.raises(vc.VoiceControlError):
        await vc.apply_restriction(prot_user, ch, "server_mute",
                                   vc.ORIGIN_MANUAL, actor=actor)
    with pytest.raises(vc.VoiceControlError):
        await vc.apply_restriction(prot_role, ch, "server_mute",
                                   vc.ORIGIN_MANUAL, actor=actor)
    with pytest.raises(vc.VoiceControlError):
        await vc.disconnect_member(prot_user, actor)
    with pytest.raises(vc.VoiceControlError):
        await vc.move_member(prot_role, make_channel(12, g, "D"), actor)


@pytest.mark.asyncio
async def test_apply_restriction_dedup_and_stack(env):
    """Одинаковый origin — дубль; разные origin — стек."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    await vc.apply_restriction(target, ch, "server_mute",
                               vc.ORIGIN_MANUAL, actor=actor)
    r2 = await vc.apply_restriction(target, ch, "server_mute",
                                    vc.ORIGIN_MANUAL, actor=actor)
    assert r2.get("skipped") == "already_restricted"
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=True)
    assert len(rows) == 1

    r3 = await vc.apply_restriction(target, ch, "server_mute",
                                    vc.ORIGIN_TIMER, actor=actor)
    assert not r3.get("skipped")
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=True)
    assert len(rows) == 2


# ----------------------------------------------------------------------
# RC2 — P0.1–P0.7 blockers: delivery states, channel scope, claims,
# feature flag, stacking, reconciliation safety
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_stale_before_dispatch_never_unmutes_foreign(env, monkeypatch):
    """3. StaleTargetError ДО API dispatch → чужой mute → recovery.
    Запись not_dispatched→failed, Discord unmute не вызывается."""
    g = env.guild
    ch_a = make_channel(10, g, "A")
    make_channel(11, g, "B")
    make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)

    # Первая проверка канала — True, проверка внутри API-вызова —
    # False (участник «ушёл» между проверкой и dispatch).
    calls = {"n": 0}
    real = vc._in_expected_channel

    def flaky(member, expected):
        calls["n"] += 1
        return calls["n"] == 1

    monkeypatch.setattr(vc, "_in_expected_channel", flaky)
    with pytest.raises(vc.StaleTargetError):
        await vc.apply_restriction(target, ch_a, "server_mute",
                                   vc.ORIGIN_MANUAL, actor_id=ACTOR_ID)
    monkeypatch.setattr(vc, "_in_expected_channel", real)

    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = row[0]
    assert ours["state"] == "failed"
    assert ours["delivery_state"] == "not_dispatched"
    assert not target.edit.await_count or all(
        c.kwargs.get("mute") is not True
        for c in target.edit.await_args_list)

    # Позднее на участнике появляется «чужой» мут — recovery его
    # не снимает: запись уже терминальна, sweep её не трогает.
    target.voice.mute = True
    bot = NS(get_guild=lambda gid: g)
    await vc.sweep_timers(bot)
    assert target.voice.mute


@pytest.mark.asyncio
async def test_pending_apply_flag_off_goes_to_cleanup(env, monkeypatch):
    """8. Pending apply при feature flag OFF: применение НЕ
    выполняется — безопасный переход в pending_release."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_apply",
        delivery_state="outcome_unknown")
    monkeypatch.setattr(config, "VOICE_CONTROL_ENABLED", False)
    bot = NS(get_guild=lambda gid: g)
    await vc.sweep_timers(bot)
    assert not target.voice.mute
    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = next(r for r in row if r["id"] == rec["id"])
    # flag off → pending_release → outcome_unknown + флаг не стоит →
    # released без unmute.
    assert ours["state"] == "released"


@pytest.mark.asyncio
async def test_sweep_and_manual_release_race(env):
    """9. Sweep и ручной release одновременно: одна терминальная
    запись, флаг снят ровно один раз логически."""
    import asyncio
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    rec = await vc.apply_restriction(target, ch, "server_mute",
                                     vc.ORIGIN_MANUAL, actor=actor)
    restriction = rec["restriction"]
    bot = NS(get_guild=lambda gid: g)
    # принудительно в pending_release, чтобы sweep его подхватил
    await vc.db.set_state(GUILD_ID, restriction["id"], "pending_release")

    await asyncio.gather(
        vc.release_restriction(restriction, actor=actor),
        vc.sweep_timers(bot),
    )
    row = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                   active_only=False)
    ours = next(r for r in row if r["id"] == restriction["id"])
    assert ours["state"] in TERMINAL_STATES
    assert not target.voice.mute


@pytest.mark.asyncio
async def test_claim_lease_expiry_blocks_stale_worker(env):
    """10. Истечение claim lease во время обработки: worker со
    старым token не завершает переход и не снимает чужой claim."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, muted=True)
    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_release",
        delivery_state="confirmed_applied")

    batch = await vc.db.claim_pending("pending_release", "w-old",
                                      limit=10)
    assert len(batch) == 1
    # Лиз «истёк», запись перехвачена новым worker'ом.
    for r in env.store.restrictions_rows:
        if r["id"] == rec["id"]:
            r["claim_token"] = "w-new"
            r["claim_until"] = datetime.now(UTC) + timedelta(seconds=60)

    # Старый worker пытается завершить — claim не его.
    await vc.finish_pending_release(batch[0], claim_token="w-old")
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["id"])
    assert fresh["state"] == "pending_release"
    assert fresh["claim_token"] == "w-new"
    # И не может снять чужой claim.
    await vc.db.release_claim(rec["id"], "w-old")
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["id"])
    assert fresh["claim_token"] == "w-new"


@pytest.mark.asyncio
async def test_auto_mute_disable_releases_only_own(env):
    """12. Активный автомут → отключение режима: свои ограничения
    завершаются, таймер/массовый мут остаются."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    auto_user = make_member(70, g, ch)
    timer_user = make_member(71, g, ch)

    await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=True)
    await vc.apply_auto_mute(auto_user, ch)
    assert auto_user.voice.mute
    await vc.apply_restriction(timer_user, ch, "server_mute",
                               vc.ORIGIN_TIMER, actor=actor,
                               expires_at=datetime.now(UTC)
                               + timedelta(minutes=5))

    result = await vc.set_auto_mute(ch, actor, False)
    assert result["released"] >= 1
    assert not auto_user.voice.mute
    assert timer_user.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=timer_user.id,
                                    active_only=True)
    assert any(r["origin"] == vc.ORIGIN_TIMER for r in rows)


@pytest.mark.asyncio
async def test_unknown_moderation_state_no_restore(env):
    """13. Unknown moderation state → reconcile НЕ восстанавливает
    mute (консервативно)."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    rec = await vc.apply_restriction(target, ch, "server_mute",
                                     vc.ORIGIN_MANUAL, actor=actor)
    target.voice.mute = False  # флаг снят стороной
    env.mod.set(GUILD_ID, target.id, "mute", "unknown")

    await vc.reconcile_member(target)
    assert not target.voice.mute
    row = await vc.db.restriction_by_id(GUILD_ID, rec["restriction"]["id"])
    assert row["state"] == "active"  # без конфликта — транзиентно


@pytest.mark.asyncio
async def test_disconnect_reconnect_other_channel(env):
    """7. Полный disconnect → reconnect в другой канал: mute из A
    не переносится, при входе в B без режимов флаг снят."""
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    actor = make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)

    await vc.apply_restriction(target, ch_a, "server_mute",
                               vc.ORIGIN_MANUAL, actor=actor)
    await target.move_to(None)
    await vc.reconcile_member(target)
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=True)
    assert rows == []

    await target.move_to(ch_b)
    await vc.reconcile_member(target)
    assert not target.voice.mute


@pytest.mark.asyncio
async def test_deafen_stacking_and_channel_scope(env):
    """14. Server deafen: стек timer+manual и channel-scope при
    переходе в обычный канал."""
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    actor = make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)

    await vc.apply_restriction(target, ch_a, "server_deafen",
                               vc.ORIGIN_TIMER, actor=actor,
                               expires_at=datetime.now(UTC)
                               + timedelta(minutes=5))
    await vc.apply_restriction(target, ch_a, "server_deafen",
                               vc.ORIGIN_MANUAL, actor=actor)
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=True)
    assert len([r for r in rows if r["kind"] == "server_deafen"]) == 2
    assert target.voice.deaf

    # Переход в обычный канал: deafen-ограничения A завершаются,
    # флаг снимается (has_other_active пуст).
    await target.move_to(ch_b)
    await vc.reconcile_member(target)
    assert not target.voice.deaf


@pytest.mark.asyncio
async def test_same_origin_dedup_per_channel(env):
    """P0.6: одинаковый origin в разных каналах — НЕ дубль;
    в одном канале — дубль."""
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    actor = make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)

    await vc.apply_restriction(target, ch_a, "server_mute",
                               vc.ORIGIN_MANUAL, actor=actor)
    # Переход в B и повторное ручное ограничение там — новая запись.
    await target.move_to(ch_b)
    r2 = await vc.apply_restriction(target, ch_b, "server_mute",
                                    vc.ORIGIN_MANUAL, actor=actor)
    assert not r2.get("skipped")
    rows = await vc.db.restrictions(GUILD_ID, user_id=target.id,
                                    active_only=True)
    assert len(rows) == 2
    # Дубль в том же канале B — пропускается.
    r3 = await vc.apply_restriction(target, ch_b, "server_mute",
                                    vc.ORIGIN_MANUAL, actor=actor)
    assert r3.get("skipped") == "already_restricted"


# ----------------------------------------------------------------------
# P0.3 — Panel session integrity (cog-уровень, без Discord)
# ----------------------------------------------------------------------
def _fake_interaction(guild, user, message_id=None):
    return NS(guild=guild, user=user,
              message=NS(id=message_id) if message_id else None,
              response=NS(is_done=lambda: False),
              type=None)


@pytest.mark.asyncio
async def test_panel_invalidation_on_rerun(env):
    """12. Старая кнопка после повторного /voice не работает."""
    from cogs.voice_control import PanelState, VoiceControlCog
    cog = VoiceControlCog(NS())
    g = env.guild
    user = make_member(ACTOR_ID, g)
    p1 = PanelState(GUILD_ID, ACTOR_ID)
    p1.message_id = 111
    p2 = PanelState(GUILD_ID, ACTOR_ID)
    p2.message_id = 222
    cog.panels[(GUILD_ID, ACTOR_ID)] = p2
    p1.invalidate()

    assert cog._panel_for(_fake_interaction(g, user, 111)) is None
    assert cog._panel_for(_fake_interaction(g, user, 222)) is p2


@pytest.mark.asyncio
async def test_panel_ttl_expiry(env):
    """14. Истечение TTL панели."""
    from cogs.voice_control import PANEL_TTL, PanelState
    p = PanelState(GUILD_ID, ACTOR_ID)
    p.last_touch = time.monotonic() - PANEL_TTL - 1
    assert p.expired()
    p.touch()
    assert not p.expired()


@pytest.mark.asyncio
async def test_confirm_snapshot_consumed_once(env):
    """16. Повторное нажатие подтверждения не срабатывает."""
    from cogs.voice_control import PanelState, VoiceControlCog
    cog = VoiceControlCog(NS())
    p = PanelState(GUILD_ID, ACTOR_ID)
    cog._begin_confirm(p, "move", {"channel_id": 1, "user_ids": [2]})
    snap = cog._consume_confirm(p, "move")
    assert snap == {"channel_id": 1, "user_ids": [2]}
    assert cog._consume_confirm(p, "move") is None
    cog._begin_confirm(p, "close", {"channel_id": 1})
    assert cog._consume_confirm(p, "move") is None


@pytest.mark.asyncio
async def test_modal_binding_rejects_stale_panel(env):
    """13. Устаревшая modal после смены канала/панели."""
    from cogs.voice_control import PanelState, RenameModal, VoiceControlCog
    cog = VoiceControlCog(NS())
    g = env.guild
    user = make_member(ACTOR_ID, g)
    panel = PanelState(GUILD_ID, ACTOR_ID)
    panel.channel_id = 10
    cog.panels[(GUILD_ID, ACTOR_ID)] = panel
    modal = RenameModal(panel, cog)

    inter = _fake_interaction(g, user)
    inter.response = NS(is_done=lambda: False,
                        send_message=AsyncMock())
    ch = make_channel(10, g, "General")
    cog.bot = NS(get_channel=lambda cid: ch if cid == 10 else None,
                 get_guild=lambda gid: g)
    got = await modal._channel_still_valid(inter, panel)
    assert got is ch
    panel.channel_id = 11
    got = await modal._channel_still_valid(inter, panel)
    assert got is None
    panel.invalidate()
    assert not await modal._panel_alive(inter)


@pytest.mark.asyncio
async def test_real_discord_components(env):
    """23. Реальные discord.py LayoutView/Button/Select/Modal —
    не duck-typed: проверяем лимиты и callback'и."""
    from cogs.voice_control import (
        PanelState,
        ProtectModal,
        RenameModal,
        VoiceControlCog,
    )
    from utils.design.layouts import DesignView
    cog = VoiceControlCog(NS())
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    cog.bot = NS(get_guild=lambda gid: g,
                 get_channel=lambda cid: next(
                     (c for c in g.channels if c.id == cid), None))
    panel = PanelState(GUILD_ID, ACTOR_ID)
    panel.channel_id = ch.id
    panel.guild_id = GUILD_ID

    view = await cog._render(panel)
    assert isinstance(view, DesignView)
    flat = list(view.walk_children())
    assert len(flat) <= 40
    buttons = [c for c in flat if isinstance(c, discord.ui.Button)]
    assert buttons and all(b.callback for b in buttons)

    rm = RenameModal(panel, cog)
    assert rm.title and isinstance(rm, discord.ui.Modal)
    pm = ProtectModal(panel, cog, "user")
    assert pm.title and len(pm.children) == 1


# ----------------------------------------------------------------------
# RC3: Unknown delivery ownership, expiry↔apply race, claim fencing
# ----------------------------------------------------------------------
@pytest.mark.parametrize("kind,make_kwarg,flag_attr", [
    ("server_mute", "muted", "mute"),
    ("server_deafen", "deaf", "deaf"),
])
@pytest.mark.asyncio
async def test_unknown_delivery_flag_set_conflict(env, kind, make_kwarg,
                                                  flag_attr):
    """RC3-1: outcome_unknown + флаг уже установлен → conflict.
    Повторный mute/deaf=True НЕ отправляется — владение недоказано,
    чужой флаг не присваивается. Модерация не при чём (status=none)."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, **{make_kwarg: True})

    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, kind, vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_apply",
        delivery_state="outcome_unknown")
    await vc._resolve_pending_apply(dict(rec))
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["id"])
    assert fresh["state"] == "conflict"
    assert fresh["delivery_state"] == "outcome_unknown"
    # Никаких Discord edit-вызовов: флаг не тронут, mute=True не ушёл.
    target.edit.assert_not_called()
    assert getattr(target.voice, flag_attr) is True


@pytest.mark.parametrize("kind,make_kwarg,flag_attr", [
    ("server_mute", "muted", "mute"),
    ("server_deafen", "deaf", "deaf"),
])
@pytest.mark.asyncio
async def test_unknown_delivery_flag_set_owner_release(env, kind,
                                                       make_kwarg, flag_attr):
    """RC3-1b: conflict разрешается владельцем — явный release
    администратора снимает флаг (force_unmute) и завершает запись.
    Автоматический путь (sweep) conflict НЕ снимает."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, **{make_kwarg: True})

    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, kind, vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_apply",
        delivery_state="dispatch_started")
    # Автоматический sweep — conflict, флаг сохранён.
    bot = NS(get_guild=lambda gid: g)
    await vc.sweep_timers(bot)
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["id"])
    assert fresh["state"] == "conflict"
    assert getattr(target.voice, flag_attr) is True
    # Явный release конфликта администратором — безопасное
    # разрешение: флаг снимается, запись завершается.
    await vc.release_restriction(fresh, actor=actor)
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["id"])
    assert fresh["state"] in ("released", "expired")
    assert getattr(target.voice, flag_attr) is False


@pytest.mark.parametrize("kind,make_kwarg,flag_attr", [
    ("server_mute", "muted", "mute"),
    ("server_deafen", "deaf", "deaf"),
])
@pytest.mark.asyncio
async def test_unknown_delivery_retry_403_preserves_unknown(env, kind,
                                                            make_kwarg,
                                                            flag_attr):
    """RC3-2: outcome_unknown + флаг не установлен + повторный запрос
    403 → pending_release с delivery_state=outcome_unknown.
    Информация о неизвестном исходе ПЕРВОГО запроса не уничтожается
    (НЕ failed/not_dispatched)."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)

    async def deny(**kwargs):
        if flag_attr in kwargs:
            raise discord.Forbidden(MagicMockResponse(status=403), "no")

    target.edit = AsyncMock(side_effect=deny)
    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, kind, vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_apply",
        delivery_state="outcome_unknown")
    await vc._resolve_pending_apply(dict(rec))
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["id"])
    assert fresh["state"] == "pending_release"
    assert fresh["delivery_state"] == "outcome_unknown"
    # Флаг не установлен → безопасная очистка завершит запись без unmute.
    bot = NS(get_guild=lambda gid: g)
    await vc.sweep_timers(bot)
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["id"])
    assert fresh["state"] in ("released", "expired")


@pytest.mark.asyncio
async def test_expiry_during_slow_apply_not_resurrected(env):
    """RC3-3: таймер истекает МЕЖДУ Discord dispatch и PG commit.
    CAS pending_apply→active проигрывает expiry → запись НЕ
    возвращается в active; подтверждённый флаг безопасно снимается."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch)
    past = datetime.now(UTC) - timedelta(seconds=1)

    async def expire_mid_apply(**kwargs):
        # Discord применил mute — а пока шёл HTTP, sweeper перевёл
        # запись в pending_release (expiry выиграл гонку).
        if target.voice is not None and "mute" in kwargs:
            target.voice.mute = kwargs["mute"]
        if kwargs.get("mute") is True:
            rows = await vc.db.restrictions(
                GUILD_ID, user_id=target.id, active_only=False)
            ours = next(r for r in rows if r["user_id"] == target.id)
            await vc.db.set_state(GUILD_ID, ours["id"], "pending_release",
                                  from_states=("active", "pending_apply"))

    target.edit = AsyncMock(side_effect=expire_mid_apply)
    result = await vc.apply_restriction(
        target, ch, "server_mute", vc.ORIGIN_TIMER, actor=actor,
        expires_at=past)
    row = await vc.db.restriction_by_id(GUILD_ID,
                                        result["restriction"]["id"])
    assert row["state"] in ("released", "expired")
    assert row["state"] != "active"
    assert target.voice.mute is False  # подтверждённый флаг снят


@pytest.mark.asyncio
async def test_release_during_pending_apply(env):
    """RC3-4: release во время pending_apply → pending_release →
    безопасная очистка по фактическому флагу."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(70, g, ch, muted=True)

    rec = await vc.db.add_restriction(
        GUILD_ID, ch.id, target.id, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_apply",
        delivery_state="confirmed_applied")
    await vc.release_restriction(rec, actor=actor)
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["id"])
    assert fresh["state"] in ("released", "expired")
    assert target.voice.mute is False


@pytest.mark.asyncio
async def test_claim_token_unique_per_lease(env):
    """RC3-5: повторный claim тем же worker'ом — НОВЫЙ уникальный
    token; stale token не проходит fencing."""
    rec = await vc.db.add_restriction(
        GUILD_ID, 10, 70, "server_mute", vc.ORIGIN_MANUAL,
        created_by=ACTOR_ID, state="pending_release")
    b1 = await vc.db.claim_pending("pending_release", "w1", limit=10)
    t1 = next(r["claim_token"] for r in b1 if r["id"] == rec["id"])
    assert t1 != "w1" and ":" in t1
    # Лиз истёк → повторный claim тем же worker'ом.
    for r in vc.db.restrictions_rows:
        if r["id"] == rec["id"]:
            r["claim_until"] = datetime.now(UTC) - timedelta(seconds=1)
    b2 = await vc.db.claim_pending("pending_release", "w1", limit=10)
    t2 = next(r["claim_token"] for r in b2 if r["id"] == rec["id"])
    assert t2 != t1
    # Stale mark_delivery старым token — отклонён, delivery не меняется.
    await vc.db.mark_delivery(GUILD_ID, rec["id"], "confirmed_applied",
                              expected_claim_token=t1)
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["id"])
    assert fresh["delivery_state"] != "confirmed_applied" \
        or fresh["delivery_state"] is None
    assert await vc.db.mark_delivery(GUILD_ID, rec["id"],
                                     "outcome_unknown",
                                     expected_claim_token=t2) is True


@pytest.mark.asyncio
async def test_channel_switch_during_member_lock_wait(env):
    """RC3-6: участник сменил войс, пока ждал coordinator-замок —
    reconcile читает актуальный канал ПОД замком: ограничение
    старого канала завершается, mute в новый канал не переносится."""
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    make_member(ACTOR_ID, g, ch_a)
    target = make_member(70, g, ch_a)

    rec = await vc.apply_restriction(target, ch_a, "server_mute",
                                     vc.ORIGIN_BULK_MUTE,
                                     actor_id=ACTOR_ID)
    assert target.voice.mute

    lock = vc._member_lock(GUILD_ID, target.id)
    await lock.acquire()
    task = None
    try:
        # Участник переходит в обычный войс, пока reconcile ждёт замок.
        await target.move_to(ch_b)
        task = asyncio.ensure_future(vc.reconcile_member(target))
        await asyncio.sleep(0)
    finally:
        lock.release()
    await task
    fresh = await vc.db.restriction_by_id(GUILD_ID, rec["restriction"]["id"])
    assert fresh["state"] in ("released", "expired")
    assert target.voice.mute is False
    assert target.voice.channel is ch_b


# ----------------------------------------------------------------------
# Access model + постоянная публичная панель (CV2)
# ----------------------------------------------------------------------
VC_OWNER = 4242


def _text_channel(cid, guild, *, fetch_message=None):
    """Текстовый канал для публикации публичной карточки."""
    return NS(id=cid, name=f"text-{cid}", guild=guild,
              type=discord.ChannelType.text,
              fetch_message=fetch_message or AsyncMock(
                  side_effect=discord.NotFound(MagicMockResponse(), "nf")),
              send=AsyncMock())


def _interaction(guild, user, channel, *, message_id=None,
                 channel_id=None):
    inter = NS(
        guild=guild, user=user, channel=channel,
        channel_id=(channel_id if channel_id is not None
                    else (channel.id if channel else None)),
        message=NS(id=message_id) if message_id else None,
        type=None,
        response=NS(is_done=lambda: False,
                    send_message=AsyncMock(),
                    defer=AsyncMock(),
                    edit_message=AsyncMock()),
        followup=NS(send=AsyncMock(), edit_message=AsyncMock()),
        original_response=AsyncMock(return_value=NS(id=555)),
    )
    return inter


@pytest.fixture
def vc_owner(monkeypatch):
    monkeypatch.setattr(vc, "BOT_OWNER_ID", VC_OWNER)


def _cog(env, extra_bot=None):
    from cogs.voice_control import VoiceControlCog
    bot = NS(user=NS(id=99999), get_guild=lambda gid: env.guild if gid == GUILD_ID else None,
             get_channel=lambda cid: next(
                 (c for c in env.guild.channels if c.id == cid), None),
             **(extra_bot or {}))
    return VoiceControlCog(bot)


async def _click_card(env, cog, user, *, channel_id=500, message_id=777,
                      seed=True):
    """Клик по кнопке публичной карточки с валидной привязкой PG.
    seed=False — для проверки отказа по устаревшей карточке."""
    if seed:
        await vc.db.put_panel(GUILD_ID, channel_id, message_id)
    inter = _interaction(env.guild, user, None,
                         message_id=message_id, channel_id=channel_id)
    view = cog._public_card_view()
    btn = next(c for c in view.walk_children()
               if isinstance(c, discord.ui.Button)
               and c.custom_id == "vc_open_panel")
    await btn.callback(inter)
    return inter


@pytest.mark.asyncio
async def test_voice_command_only_bot_owner(env, vc_owner):
    """1-3. /voice — исключительно BOT_OWNER_ID: ни guild owner,
    ни administrator, ни обычный игрок не могут вызвать команду."""
    from cogs import voice_control as vc_cog
    g = env.guild
    ch = _text_channel(500, g)
    g.channels.append(ch)
    ch.send = AsyncMock(return_value=NS(id=777, channel=ch))
    cog = _cog(env)

    async def call(user):
        inter = _interaction(g, user, ch)
        await vc_cog.VoiceControlCog.voice.callback(cog, inter)
        return inter

    # BOT_OWNER_ID без Discord Administrator — МОЖЕТ.
    owner = make_member(VC_OWNER, g)
    inter = await call(owner)
    assert ch.send.await_count == 1
    assert inter.response.defer.await_count == 1
    assert "опубликована" in str(inter.followup.send.await_args)
    stored = await vc.db.panel(GUILD_ID)
    assert stored and stored["message_id"] == 777

    # Discord Administrator без BOT_OWNER_ID — НЕ может.
    admin = make_member(ACTOR_ID, g, admin=True)
    inter2 = await call(admin)
    assert ch.send.await_count == 1  # дубликата нет
    text = str(inter2.response.send_message.await_args)
    assert "владельцу бота" in text

    # Guild owner без admin-флага — НЕ может.
    guild_owner = make_member(OWNER_ID, g)
    await call(guild_owner)
    assert ch.send.await_count == 1

    # Обычный игрок — отказ.
    player = make_member(77, g)
    await call(player)
    assert ch.send.await_count == 1


@pytest.mark.asyncio
async def test_public_button_access_matrix(env, vc_owner):
    """3. Кнопка публичной карточки: owner без admin и administrator
    открывают ephemeral-панель; обычный игрок — отказ."""
    g = env.guild
    cog = _cog(env)

    # Обычный игрок — отказ, панель не создана.
    player = make_member(77, g)
    inter = await _click_card(env, cog, player)
    assert (GUILD_ID, 77) not in cog.panels
    assert "Недостаточно прав" in str(
        inter.response.send_message.await_args)

    # Administrator — открывает свою панель.
    admin = make_member(ACTOR_ID, g, admin=True)
    inter = await _click_card(env, cog, admin)
    assert (GUILD_ID, ACTOR_ID) in cog.panels
    assert inter.response.send_message.await_args.kwargs.get(
        "ephemeral") is True

    # BOT_OWNER_ID без administrator — тоже открывает.
    owner = make_member(VC_OWNER, g)
    inter = await _click_card(env, cog, owner)
    assert (GUILD_ID, VC_OWNER) in cog.panels


@pytest.mark.asyncio
async def test_public_button_after_restart(env, vc_owner):
    """6. Persistent view: новый экземпляр cog (после рестарта)
    регистрирует кнопку и она открывает панель."""
    g = env.guild
    # «Рестарт»: новый экземпляр cog регистрирует persistent view —
    # его callback привязан к новому экземпляру.
    cog = _cog(env, {"add_view": MagicMock()})
    await cog.cog_load()
    try:
        registered = cog.bot.add_view.call_args.args[0]
        btn = next(c for c in registered.walk_children()
                   if isinstance(c, discord.ui.Button)
                   and c.custom_id == "vc_open_panel")
        admin = make_member(ACTOR_ID, g, admin=True)
        await vc.db.put_panel(GUILD_ID, 500, 777)
        inter = _interaction(g, admin, None,
                             message_id=777, channel_id=500)
        await btn.callback(inter)
        assert (GUILD_ID, ACTOR_ID) in cog.panels
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_repeat_voice_updates_single_panel(env, vc_owner):
    """7. Повторный /voice редактирует существующее сообщение —
    дубликатов нет."""
    from cogs import voice_control as vc_cog
    g = env.guild
    msg = NS(id=777, channel=None, author=NS(id=99999), edit=AsyncMock())

    async def fetch_message(mid):
        msg.channel = ch
        return msg

    ch = _text_channel(500, g, fetch_message=AsyncMock(
        side_effect=fetch_message))
    ch.send = AsyncMock(return_value=NS(id=777, channel=ch))
    g.channels.append(ch)
    msg.channel = ch
    cog = _cog(env)
    owner = make_member(VC_OWNER, g)

    for _ in range(2):
        inter = _interaction(g, owner, ch)
        await vc_cog.VoiceControlCog.voice.callback(cog, inter)

    assert ch.send.await_count == 1
    assert msg.edit.await_count == 1
    assert len(env.store._panels) == 1


@pytest.mark.asyncio
async def test_deleted_public_message_restored(env, vc_owner):
    """Повторный /voice восстанавливает удалённое сообщение."""
    from cogs import voice_control as vc_cog
    g = env.guild
    ch = _text_channel(500, g)
    ch.send = AsyncMock(return_value=NS(id=222, channel=ch))
    g.channels.append(ch)
    await vc.db.put_panel(GUILD_ID, ch.id, 111)  # запись о старом msg
    cog = _cog(env)
    owner = make_member(VC_OWNER, g)

    inter = _interaction(g, owner, ch)
    await vc_cog.VoiceControlCog.voice.callback(cog, inter)

    assert ch.send.await_count == 1  # 111 «удалён» → отправлено 222
    stored = await vc.db.panel(GUILD_ID)
    assert stored["message_id"] == 222


@pytest.mark.asyncio
async def test_two_admins_independent_panels(env, vc_owner):
    """4. Два администратора — независимые ephemeral-панели."""
    g = env.guild
    ch = make_channel(10, g, "A")
    make_channel(11, g, "B")
    cog = _cog(env)
    a1 = make_member(101, g, ch, admin=True)
    a2 = make_member(102, g, admin=True)

    for u in (a1, a2):
        await _click_card(env, cog, u)

    p1 = cog.panels[(GUILD_ID, 101)]
    p2 = cog.panels[(GUILD_ID, 102)]
    assert p1 is not p2 and p1.panel_id != p2.panel_id
    # a1 в войсе → его канал; a2 не в войсе → автовыбор самого
    # заполненного (тот же ch). Независимость — в разных объектах:
    # смена выбора у одной панели не трогает другую.
    assert p1.channel_id == ch.id
    assert p2.channel_id == ch.id
    p1.channel_id = 999
    assert p2.channel_id == ch.id


@pytest.mark.asyncio
async def test_revoked_admin_loses_access(env, vc_owner):
    """5. Снятие Administrator блокирует дальнейшие действия
    ранее открытой панели."""
    g = env.guild
    cog = _cog(env)
    admin = make_member(ACTOR_ID, g, admin=True)
    await _click_card(env, cog, admin)
    panel = cog.panels[(GUILD_ID, ACTOR_ID)]
    panel.message_id = 555

    # Отзыв Administrator.
    admin.guild_permissions.administrator = False
    inter2 = _interaction(g, admin, None, message_id=555)
    await cog.handle(inter2, "refresh")
    text = str(inter2.response.send_message.await_args)
    assert "Недостаточно прав" in text


@pytest.mark.asyncio
async def test_flag_off_blocks_panel_open(env, vc_owner, monkeypatch):
    """8. Feature flag OFF: кнопка публичной карточки показывает
    понятное уведомление и не открывает панель."""
    import cogs.voice_control as vc_cog
    monkeypatch.setattr(vc_cog, "VOICE_CONTROL_ENABLED", False)
    g = env.guild
    make_channel(10, g, "A")
    cog = _cog(env)
    admin = make_member(ACTOR_ID, g, admin=True)
    inter = await _click_card(env, cog, admin)
    assert (GUILD_ID, ACTOR_ID) not in cog.panels
    text = str(inter.response.send_message.await_args)
    assert "отключён" in text


@pytest.mark.asyncio
async def test_emergency_only_bot_owner(env, vc_owner):
    """5. /voice_emergency — исключительно BOT_OWNER_ID."""
    from cogs import voice_control as vc_cog
    g = env.guild
    cog = _cog(env)

    async def call(user):
        inter = _interaction(g, user, None)
        inter.response = NS(is_done=lambda: False,
                            send_message=AsyncMock(),
                            defer=AsyncMock())
        await vc_cog.VoiceControlCog.voice_emergency.callback(
            cog, inter, confirm=False)
        return inter

    admin = make_member(ACTOR_ID, g, admin=True)
    inter = await call(admin)
    assert "владельца бота" in str(inter.response.send_message.await_args)

    guild_owner = make_member(OWNER_ID, g)
    await call(guild_owner)

    owner = make_member(VC_OWNER, g)
    inter = await call(owner)
    # Владелец бота проходит проверку и доходит до defer.
    assert inter.response.defer.await_count == 1


# ----------------------------------------------------------------------
# Public Panel Integrity
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_stale_public_card_rejected(env, vc_owner):
    """Кнопка на устаревшей/чужой карточке не открывает панель:
    message_id/channel_id обязаны совпадать с записью в PG."""
    g = env.guild
    cog = _cog(env)
    admin = make_member(ACTOR_ID, g, admin=True)
    await vc.db.put_panel(GUILD_ID, 500, 777)  # актуальная карточка

    # Другой message_id — старая карточка.
    inter = await _click_card(env, cog, admin, message_id=999, seed=False)
    assert (GUILD_ID, ACTOR_ID) not in cog.panels
    assert "устарела" in str(inter.response.send_message.await_args)

    # Другой channel_id — карточка из другого канала.
    inter = await _click_card(env, cog, admin, channel_id=501, seed=False)
    assert "устарела" in str(inter.response.send_message.await_args)

    # Записи в PG нет вообще.
    await vc.db.put_panel(GUILD_ID, 500, 777)
    env.store._panels.clear()
    inter = await _click_card(env, cog, admin, seed=False)
    assert "устарела" in str(inter.response.send_message.await_args)
    assert (GUILD_ID, ACTOR_ID) not in cog.panels


@pytest.mark.asyncio
async def test_concurrent_voice_single_card(env, vc_owner):
    """Per-guild блокировка: два одновременных /voice не создают
    дубликат карточки."""
    from cogs import voice_control as vc_cog
    g = env.guild
    ch = _text_channel(500, g)
    sent = NS(id=777, channel=ch, author=NS(id=99999), edit=AsyncMock())
    ch.send = AsyncMock(return_value=NS(id=777, channel=ch))
    ch.fetch_message = AsyncMock(return_value=sent)
    g.channels.append(ch)
    cog = _cog(env)
    owner = make_member(VC_OWNER, g)

    async def call():
        inter = _interaction(g, owner, ch)
        await vc_cog.VoiceControlCog.voice.callback(cog, inter)

    await asyncio.gather(call(), call())
    assert ch.send.await_count == 1
    assert sent.edit.await_count == 1
    assert len(env.store._panels) == 1


@pytest.mark.asyncio
async def test_edit_http_error_does_not_duplicate(env, vc_owner):
    """HTTPException при edit — НЕ основание для пересоздания:
    сообщение может существовать, дубль недопустим."""
    from cogs import voice_control as vc_cog
    g = env.guild
    ch = _text_channel(500, g)
    msg = NS(id=111, channel=ch, author=NS(id=99999),
             edit=AsyncMock(side_effect=discord.HTTPException(
                 MagicMockResponse(status=500), "err")))
    ch.fetch_message = AsyncMock(return_value=msg)
    ch.send = AsyncMock()
    g.channels.append(ch)
    await vc.db.put_panel(GUILD_ID, ch.id, 111)
    cog = _cog(env)
    owner = make_member(VC_OWNER, g)

    inter = _interaction(g, owner, ch)
    await vc_cog.VoiceControlCog.voice.callback(cog, inter)

    assert ch.send.await_count == 0
    assert "Не удалось" in str(inter.followup.send.await_args)


@pytest.mark.asyncio
async def test_notfound_between_fetch_and_edit_resends(env, vc_owner):
    """Подтверждённое удаление (NotFound при edit) → пересоздание."""
    from cogs import voice_control as vc_cog
    g = env.guild
    ch = _text_channel(500, g)
    msg = NS(id=111, channel=ch, author=NS(id=99999),
             edit=AsyncMock(side_effect=discord.NotFound(
                 MagicMockResponse(), "deleted")))
    ch.fetch_message = AsyncMock(return_value=msg)
    ch.send = AsyncMock(return_value=NS(id=222, channel=ch))
    g.channels.append(ch)
    await vc.db.put_panel(GUILD_ID, ch.id, 111)
    cog = _cog(env)
    owner = make_member(VC_OWNER, g)

    inter = _interaction(g, owner, ch)
    await vc_cog.VoiceControlCog.voice.callback(cog, inter)

    assert ch.send.await_count == 1
    stored = await vc.db.panel(GUILD_ID)
    assert stored["message_id"] == 222


@pytest.mark.asyncio
async def test_put_panel_failure_removes_orphan(env, vc_owner,
                                                monkeypatch):
    """Сбой сохранения message_id: сирота удаляется, владельцу —
    понятная ошибка, PG не ссылается на мёртвую карточку."""
    from cogs import voice_control as vc_cog
    g = env.guild
    ch = _text_channel(500, g)
    orphan = NS(id=777, channel=ch, delete=AsyncMock())
    ch.send = AsyncMock(return_value=orphan)
    g.channels.append(ch)
    env.store.put_panel = AsyncMock(side_effect=RuntimeError("pg down"))
    cog = _cog(env)
    owner = make_member(VC_OWNER, g)

    inter = _interaction(g, owner, ch)
    await vc_cog.VoiceControlCog.voice.callback(cog, inter)

    assert orphan.delete.await_count == 1
    assert "Не удалось" in str(inter.followup.send.await_args)
    assert env.store._panels == {}


# ----------------------------------------------------------------------
# Voice Control Center 2.0 — компактный redesign
# ----------------------------------------------------------------------
def _view_text(view) -> str:
    return "\n".join(
        c.content for c in view.walk_children()
        if isinstance(getattr(c, "content", None), str))


def _view_buttons(view):
    return [c for c in view.walk_children()
            if isinstance(c, discord.ui.Button)]


def _view_selects(view):
    return [c for c in view.walk_children()
            if isinstance(c, discord.ui.Select)]


@pytest.mark.asyncio
async def test_public_dashboard_content(env):
    """Публичная карточка: счётчики, каналы по убыванию участников,
    замученные, флаги режимов, timestamp, кнопки Управление/Обновить.
    Пустые каналы без режимов не показываются."""
    from cogs.voice_control import PUBLIC_REFRESH_CUSTOM_ID
    g = env.guild
    ch_a = make_channel(10, g, "Alpha", position=0)
    ch_b = make_channel(11, g, "Beta", position=1)
    make_member(1, g, ch_a)
    make_member(2, g, ch_a, muted=True)
    for i in range(3):
        make_member(10 + i, g, ch_b)
    make_channel(12, g, "ReallyEmpty")
    await vc.db.put_mode(GUILD_ID, 12, auto_mute=True)  # пустой С режимом
    cog = _cog(env)

    view, sig = await cog._public_dashboard(g)
    body = _view_text(view)
    assert "Каналов:** 3" in body
    assert "Участников:** 5" in body
    assert "В муте:** 1" in body
    assert "3 участника" in body or "3 участников" in body
    assert "<#11>" in body and "<#10>" in body and "<#12>" in body
    assert body.index("<#11>") < body.index("<#10>") \
        < body.index("<#12>")  # сортировка по числу участников
    assert "<#12>" in body  # пустой, но с активным режимом
    assert "автомут" in body
    assert "Автомут при входе:** вкл" in body
    assert "Обновлено <t:" in body
    custom_ids = {b.custom_id for b in _view_buttons(view)}
    assert "vc_open_panel" in custom_ids
    assert PUBLIC_REFRESH_CUSTOM_ID in custom_ids
    # Signature стабильна: timestamp не влияет на diff.
    _, sig2 = await cog._public_dashboard(g)
    assert sig == sig2


@pytest.mark.asyncio
async def test_public_dashboard_empty_state(env):
    """Нет активных войсов — компактный empty-state."""
    g = env.guild
    make_channel(10, g, "Empty")
    cog = _cog(env)
    view, _ = await cog._public_dashboard(g)
    body = _view_text(view)
    assert "Нет активных голосовых каналов." in body
    assert "Каналов:** 0" in body


@pytest.mark.asyncio
async def test_public_card_auto_refresh_signature(env):
    """Авто-обновление: без изменения состояния edit не вызывается
    (rate-limit safe); изменение счётчиков — ровно одна правка."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(1, g, ch)
    text_ch = _text_channel(500, g)
    msg = NS(id=777, channel=text_ch, edit=AsyncMock())
    text_ch.fetch_message = AsyncMock(return_value=msg)
    g.channels.append(text_ch)
    await vc.db.put_panel(GUILD_ID, 500, 777)
    cog = _cog(env)

    await cog._refresh_public_card(GUILD_ID)
    assert msg.edit.await_count == 1
    await cog._refresh_public_card(GUILD_ID)
    assert msg.edit.await_count == 1  # no-op — signature совпала
    make_member(2, g, ch)
    await cog._refresh_public_card(GUILD_ID)
    assert msg.edit.await_count == 2


@pytest.mark.asyncio
async def test_public_refresh_button_access(env, vc_owner):
    """Кнопка «Обновить»: administrator/owner — edit существующей
    карточки; посторонний — отказ без edit."""
    from cogs.voice_control import PUBLIC_REFRESH_CUSTOM_ID
    g = env.guild
    make_channel(10, g, "General")
    text_ch = _text_channel(500, g)
    g.channels.append(text_ch)
    await vc.db.put_panel(GUILD_ID, 500, 777)
    cog = _cog(env)
    view = cog._public_card_view()
    btn = next(c for c in view.walk_children()
               if isinstance(c, discord.ui.Button)
               and c.custom_id == PUBLIC_REFRESH_CUSTOM_ID)

    admin = make_member(ACTOR_ID, g, admin=True)
    inter = _interaction(g, admin, text_ch,
                         message_id=777, channel_id=500)
    await btn.callback(inter)
    assert inter.response.edit_message.await_count == 1

    player = make_member(77, g)
    inter2 = _interaction(g, player, text_ch,
                          message_id=777, channel_id=500)
    await btn.callback(inter2)
    assert inter2.response.edit_message.await_count == 0
    assert "Недостаточно прав" in str(
        inter2.response.send_message.await_args)


@pytest.mark.asyncio
async def test_main_page_compact_layout(env):
    """Главная страница: селект канала + счётчики + Мут всем/
    Размут всем + автомут-переключатель + Участники/Дополнительно.
    Длительность мута и режимы — в «Дополнительно»."""
    from cogs.voice_control import PanelState
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(1, g, ch)
    make_member(2, g, ch, muted=True)
    cog = _cog(env)
    panel = PanelState(GUILD_ID, ACTOR_ID)
    panel.channel_id = ch.id

    view = await cog._render(panel)
    labels = [b.label for b in _view_buttons(view)]
    assert "Мут всем" in labels and "Размут всем" in labels
    assert any("Автомут при входе" in l for l in labels)
    assert "Участники" in labels and "Дополнительно" in labels
    assert len(_view_selects(view)) == 1  # только селект канала
    body = _view_text(view)
    assert "2 участника" in body and "1 в муте" in body

    panel.page = "extras"
    view2 = await cog._render(panel)
    labels2 = [b.label for b in _view_buttons(view2)]
    assert "Режим ведущего" in labels2
    assert "Перемещение" in labels2 and "Обзор войсов" in labels2
    assert "Закрыть войс" in labels2
    assert "Переименовать" in labels2 and "Лимит участников" in labels2
    assert "Защищённые участники/роли" in labels2
    assert "История действий" in labels2
    assert "Отменить последнее" in labels2
    assert len(_view_selects(view2)) == 1  # длительность мута


@pytest.mark.asyncio
async def test_unmute_all_disables_auto_mute(env, vc_owner):
    """«Размут всем» завершает автомут-режим выбранного канала."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(1, g, ch)
    await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=True)
    cog = _cog(env)
    admin = make_member(ACTOR_ID, g, admin=True)
    await _click_card(env, cog, admin)
    panel = cog.panels[(GUILD_ID, ACTOR_ID)]
    panel.channel_id = ch.id
    panel.message_id = 555

    inter = _interaction(g, admin, None, message_id=555)
    await cog.handle(inter, "unmute_all")
    mode = await vc.db.mode(GUILD_ID, ch.id)
    assert not mode.get("auto_mute")


# ----------------------------------------------------------------------
# Voice Control 2.0 fixes — entry-only automute, unmute_all, exits
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_auto_mute_only_on_channel_entry(env):
    """Автомут — только при входе/переходе в канал. Сверка без
    entered (self_mute/камера/стрим/рестарт) новых ограничений
    не создаёт и дублей не даёт."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=True)
    member = make_member(90, g, ch)  # уже в канале

    await vc.reconcile_member(member)                 # entered=False
    assert not member.voice.mute
    assert await vc.db.restrictions(GUILD_ID, user_id=90) == []

    await vc.reconcile_member(member, entered=True)   # вход/переход
    assert member.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=True)
    assert any(r["origin"] == vc.ORIGIN_AUTO_MUTE for r in rows)

    await vc.reconcile_member(member)                 # повторная сверка
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=False)
    assert len([r for r in rows
                if r["origin"] == vc.ORIGIN_AUTO_MUTE]) == 1


@pytest.mark.asyncio
async def test_auto_mute_restart_restores_without_new(env):
    """Рестарт (entered=False): существующие auto-ограничения
    восстанавливаются, новые на присутствующих не накладываются."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=True)
    present = make_member(90, g, ch)
    muted = make_member(91, g, ch)
    await vc.apply_auto_mute(muted, ch)
    assert muted.voice.mute
    muted.voice.mute = False  # «потерянный» флаг после рестарта

    await vc.reconcile_member(present)   # как startup_reconcile
    await vc.reconcile_member(muted)
    assert not present.voice.mute        # новый авто-мут НЕ создан
    assert muted.voice.mute              # существующий восстановлен


@pytest.mark.asyncio
async def test_auto_mute_disable_during_apply_releases(env):
    """Выключение автомута во время apply: post-apply перепроверка
    освобождает только что созданное ограничение — «сирот» нет."""
    g = env.guild
    ch = make_channel(10, g, "General")
    make_member(ACTOR_ID, g, ch)
    await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=True)
    target = make_member(90, g, ch)

    old_se = target.edit.side_effect

    async def se(**kw):
        # Режим выключают ровно в момент Discord-вызова мута.
        await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=False)
        return await old_se(**kw)

    target.edit.side_effect = se
    await vc.apply_auto_mute(target, ch)

    assert not target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=False)
    assert rows and all(r["state"] in TERMINAL_STATES for r in rows)


@pytest.mark.asyncio
async def test_unmute_all_combined_reporting(env):
    """«Размут всем»: автомут выключен, считаются уникальные
    участники; модерационное наказание сохранено и НЕ засчитано
    как размут; таймер — тоже VC-ограничение и снимается."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    auto_u = make_member(90, g, ch)
    bulk_u = make_member(91, g, ch)
    timer_u = make_member(92, g, ch)
    mod_u = make_member(93, g, ch)
    await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=True)
    await vc.apply_auto_mute(auto_u, ch)
    await vc.apply_restriction(bulk_u, ch, "server_mute",
                               vc.ORIGIN_BULK_MUTE, actor=actor)
    await vc.apply_restriction(timer_u, ch, "server_mute",
                               vc.ORIGIN_TIMER, actor=actor,
                               expires_at=datetime.now(UTC)
                               + timedelta(minutes=5))
    await vc.apply_restriction(mod_u, ch, "server_mute",
                               vc.ORIGIN_BULK_MUTE, actor=actor)
    env.mod.set(GUILD_ID, mod_u.id, "mute", "active")

    result = await vc.unmute_all(ch, actor)
    mode = await vc.db.mode(GUILD_ID, ch.id)
    assert not mode.get("auto_mute")
    assert result["done"] == 3       # auto + bulk + timer
    assert result["skipped"] == 1    # mod_u — сохранённое наказание
    assert result["pending"] == 0
    assert result["errors"] == 0
    assert not auto_u.voice.mute
    assert not bulk_u.voice.mute
    assert not timer_u.voice.mute
    assert mod_u.voice.mute          # модерационный мут сохранён


@pytest.mark.asyncio
async def test_unmute_all_speaker_mode_no_partial(env):
    """Активный режим ведущего: unmute_all отказывает ДО любых
    изменений — автомут и ограничения не тронуты."""
    g = env.guild
    ch = make_channel(10, g, "General")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(90, g, ch)
    await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=True,
                         speaker_mode=True)
    await vc.apply_restriction(target, ch, "server_mute",
                               vc.ORIGIN_SPEAKER, actor=actor)

    result = await vc.unmute_all(ch, actor)
    assert result.get("error") == "speaker_mode_active"
    mode = await vc.db.mode(GUILD_ID, ch.id)
    assert mode.get("auto_mute") and mode.get("speaker_mode")
    assert target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=True)
    assert rows  # ограничение не снято


@pytest.mark.asyncio
async def test_bulk_mute_exit_join_normal_channel(env):
    """Мут всем → выход → вход в обычный войс: ограничение
    канало-скоуплено и не переносится."""
    g = env.guild
    ch = make_channel(10, g, "Managed")
    normal = make_channel(11, g, "Normal")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(90, g, ch)
    make_member(91, g, ch)

    await vc.bulk_mute(ch, actor)
    assert target.voice.mute

    await target.move_to(None)
    await vc.reconcile_member(target, entered=True)
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=False)
    assert all(r["state"] in TERMINAL_STATES for r in rows)

    await target.move_to(normal)
    await vc.reconcile_member(target, entered=True)
    assert target.voice is not None and not target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=True)
    assert rows == []


@pytest.mark.asyncio
async def test_auto_mute_exit_join_normal_channel(env):
    """Автомут → выход → вход в обычный войс: авто-мут не
    перетекает в неуправляемый канал."""
    g = env.guild
    ch = make_channel(10, g, "Managed")
    normal = make_channel(11, g, "Normal")
    make_member(ACTOR_ID, g, ch)
    await vc.db.put_mode(GUILD_ID, ch.id, auto_mute=True)
    target = make_member(90, g, ch)
    await vc.apply_auto_mute(target, ch)
    assert target.voice.mute

    await target.move_to(None)
    await vc.reconcile_member(target, entered=True)
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=False)
    assert all(r["state"] in TERMINAL_STATES for r in rows)

    await target.move_to(normal)
    await vc.reconcile_member(target, entered=True)
    assert target.voice is not None and not target.voice.mute
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=True)
    assert rows == []


@pytest.mark.asyncio
async def test_move_between_two_auto_mute_channels(env):
    """Переход между двумя войсами с автомутом: mute сохраняется
    покрытием нового канала, старое ограничение завершается."""
    g = env.guild
    ch_a = make_channel(10, g, "AutoA")
    ch_b = make_channel(11, g, "AutoB")
    make_member(ACTOR_ID, g, ch_a)
    await vc.db.put_mode(GUILD_ID, ch_a.id, auto_mute=True)
    await vc.db.put_mode(GUILD_ID, ch_b.id, auto_mute=True)
    target = make_member(90, g, ch_a)
    await vc.apply_auto_mute(target, ch_a)
    assert target.voice.mute

    await target.move_to(ch_b)
    await vc.reconcile_member(target, entered=True)
    assert target.voice.mute  # покрыт ограничением ch_b
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=True)
    ours_b = [r for r in rows if r["channel_id"] == ch_b.id
              and r["origin"] == vc.ORIGIN_AUTO_MUTE]
    assert ours_b
    ours_a = [r for r in rows if r["channel_id"] == ch_a.id]
    assert ours_a == []  # ограничение A завершено


@pytest.mark.asyncio
async def test_exit_with_discord_api_down(env):
    """Выход при недоступности Discord API: reconcile не падает,
    ограничение уходит в pending_release для durable cleanup."""
    g = env.guild
    ch = make_channel(10, g, "Managed")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(90, g, ch)
    await vc.apply_restriction(target, ch, "server_mute",
                               vc.ORIGIN_BULK_MUTE, actor=actor)
    assert target.voice.mute

    async def down(**kw):
        raise discord.HTTPException(MagicMockResponse(), "api down")

    target.edit.side_effect = down
    await target.move_to(None)
    await vc.reconcile_member(target, entered=True)  # не должно упасть
    rows = await vc.db.restrictions(GUILD_ID, user_id=90,
                                    active_only=False)
    assert rows
    # Запись не «потеряна»: durable lifecycle сохранён —
    # pending_release до подтверждённой очистки.
    assert any(r["state"] in ("pending_release", "active", "released",
                              "expired", "conflict") for r in rows)


@pytest.mark.asyncio
async def test_public_refresh_coalesces_events(env):
    """Серия voice-событий не плодит задачи: один worker-loop
    на guild, повторное событие лишь помечает pending."""
    cog = _cog(env)
    cog._queue_public_refresh(GUILD_ID)
    cog._queue_public_refresh(GUILD_ID)
    cog._queue_public_refresh(GUILD_ID)
    task = cog._public_tasks[GUILD_ID]
    assert task is not None and not task.done()
    assert GUILD_ID in cog._public_pending
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# ----------------------------------------------------------------------
# Performance safety hotfix: VoiceState, channel-lock, unmute reporting
# ----------------------------------------------------------------------

def _real_voicestate(channel, **flags):
    """Настоящий discord.VoiceState (без channel_id — API discord.py
    предоставляет только .channel)."""
    data = {"self_mute": flags.get("self_mute", False),
            "self_deaf": flags.get("self_deaf", False),
            "self_stream": flags.get("self_stream", False),
            "self_video": flags.get("self_video", False),
            "mute": flags.get("mute", False),
            "deaf": flags.get("deaf", False),
            "afk": False}
    return discord.VoiceState(data=data, channel=channel)


@pytest.mark.asyncio
async def test_voice_state_handler_real_voicestate_objects(env):
    """on_voice_state_update на настоящих discord.VoiceState:
    entered=True только при входе/выходе/переходе между каналами.
    self_mute, камера и стрим в том же канале входом не считаются.
    Регрессия: VoiceState не имеет атрибута channel_id."""
    cog = _cog(env)
    g = env.guild
    ch_a = make_channel(10, g, "A")
    ch_b = make_channel(11, g, "B")
    member = make_member(42, g, ch_a)
    key = (GUILD_ID, 42)

    async def fire(before, after):
        await cog.on_voice_state_update(member, before, after)
        entered = key in cog._voice_entered
        tasks = (list(cog._voice_tasks.values())
                 + list(cog._refresh_tasks.values()))
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        cog._voice_tasks.clear()
        cog._refresh_tasks.clear()
        cog._voice_entered.discard(key)
        cog._voice_pending.discard(key)
        return entered

    # Вход из «нет канала» в канал.
    assert await fire(_real_voicestate(None),
                      _real_voicestate(ch_a)) is True
    # Выход из канала.
    assert await fire(_real_voicestate(ch_a),
                      _real_voicestate(None)) is True
    # Переход между каналами.
    assert await fire(_real_voicestate(ch_a),
                      _real_voicestate(ch_b)) is True
    # self_mute в том же канале — НЕ вход.
    assert await fire(_real_voicestate(ch_a),
                      _real_voicestate(ch_a, self_mute=True)) is False
    # Камера — НЕ вход.
    assert await fire(_real_voicestate(ch_a),
                      _real_voicestate(ch_a, self_video=True)) is False
    # Стрим — НЕ вход.
    assert await fire(_real_voicestate(ch_a),
                      _real_voicestate(ch_a, self_stream=True)) is False


@pytest.mark.asyncio
async def test_concurrent_mute_and_unmute_serialize(env):
    """«Мут всем» и «Размут всем» от двух администраторов
    сериализуются общим per-channel lock: обе операции
    завершаются, состояние ограничений консистентно."""
    g = env.guild
    ch = make_channel(10, g, "Managed")
    admin1 = make_member(901, g, admin=True)
    admin2 = make_member(902, g, admin=True)
    members = [make_member(100 + i, g, ch) for i in range(6)]

    res = await asyncio.gather(
        vc.bulk_mute(ch, admin1),
        vc.unmute_all(ch, admin2),
        return_exceptions=True,
    )
    assert not any(isinstance(r, BaseException) for r in res), res
    for r in res:
        assert isinstance(r, dict) and "error" not in r
    # Ни один участник не остался в противоречивом состоянии:
    # либо покрыт активным Voice Control server_mute, либо флаг
    # соответствует отсутствию покрытия.
    rows = await vc.db.restrictions(GUILD_ID, channel_id=ch.id,
                                    active_only=True)
    covered = {r["user_id"] for r in rows if r["kind"] == "server_mute"}
    for m in members:
        assert m.voice.mute == (m.id in covered)


@pytest.mark.asyncio
async def test_bulk_mute_continues_after_unexpected_member_error(env):
    """Неожиданное исключение на одном участнике не прерывает
    обработку остальных и не освобождает channel lock раньше
    завершения дочерних задач."""
    g = env.guild
    ch = make_channel(10, g, "Managed")
    actor = make_member(ACTOR_ID, g, ch)
    ok1 = make_member(100, g, ch)
    bad = make_member(101, g, ch)
    ok2 = make_member(102, g, ch)

    async def boom(**kw):
        raise RuntimeError("unexpected")

    bad.edit.side_effect = boom
    result = await vc.bulk_mute(ch, actor)
    assert result["errors"] == 1
    assert result["done"] == 2
    assert ok1.voice.mute and ok2.voice.mute
    assert not bad.voice.mute


@pytest.mark.asyncio
async def test_unmute_classification_with_over_1000_history(env):
    """Целевая выборка по user_id: >1000 исторических ограничений
    других участников не вытесняют записи целевых пользователей
    (раньше использовалась глобальная выборка limit=1000)."""
    g = env.guild
    ch = make_channel(10, g, "Managed")
    actor = make_member(ACTOR_ID, g, ch)
    target = make_member(90, g, ch)
    await vc.apply_restriction(target, ch, "server_mute",
                               vc.ORIGIN_BULK_MUTE, actor=actor)
    # 1200 «чужих» исторических записей с бОльшими id — при
    # глобальной выборке ORDER BY id DESC LIMIT 1000 целевая
    # запись пользователя оказалась бы за границей выборки.
    for i in range(1200):
        env.store.restrictions_rows.append({
            "id": 100000 + i, "guild_id": GUILD_ID,
            "channel_id": 999, "user_id": 5000 + i,
            "kind": "server_mute", "origin": "bulk_mute",
            "state": "released", "expires_at": None,
        })
    result = await vc.unmute_all(ch, actor)
    assert result.get("error") is None
    assert 90 in result["cleared_users"]
    assert not target.voice.mute



@pytest.mark.asyncio
async def test_voice_control_startup_reconcile_retries_after_failure(monkeypatch):
    from cogs import voice_control as voice_cog

    guild = NS(id=12345)
    bot = NS(guilds=[guild])
    cog = voice_cog.VoiceControlCog(bot)
    refreshes = []
    cog._queue_public_refresh = refreshes.append
    attempts = 0

    async def flaky_reconcile(_bot):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary startup failure")

    monkeypatch.setattr(vc, "startup_reconcile", flaky_reconcile)

    await cog.on_ready()
    assert cog._startup_done is False
    assert refreshes == []

    await cog.on_ready()
    assert cog._startup_done is True
    assert attempts == 2
    assert refreshes == [guild.id]

    # Reconnect after successful reconciliation must remain idempotent.
    await cog.on_ready()
    assert attempts == 2
    assert refreshes == [guild.id]


@pytest.mark.asyncio
async def test_voice_control_sweep_waits_for_gateway_ready(monkeypatch):
    from cogs import voice_control as voice_cog

    events = []

    async def wait_until_ready():
        events.append("ready")

    async def stop_before_sweep(seconds):
        events.append(("sleep", seconds))
        raise asyncio.CancelledError

    monkeypatch.setattr(voice_cog.asyncio, "sleep", stop_before_sweep)
    cog = voice_cog.VoiceControlCog(NS(wait_until_ready=wait_until_ready))

    with pytest.raises(asyncio.CancelledError):
        await cog._sweep_loop()

    assert events == ["ready", ("sleep", 20)]
