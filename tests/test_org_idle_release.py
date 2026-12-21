"""Tests: авто-освобождение ORG-ролей через 10 минут без турнира.

check_org_idle — один периодический тик: метки idle_since в
org_slot.json (переживают рестарт), активный турнир =
store.get(...) с phase != COMPLETE, освобождение = remove_roles
+ чистка state + обновление карточки OrgPanelView.
"""

from __future__ import annotations

import pytest

import config
import views.org_role_view as orv
from services import org_idle_release as oir
from storage.json_store import store as json_store

pytestmark = pytest.mark.asyncio

GUILD_ID = 777001
ROLE_ID = 555001
ROLE_ID2 = 555002
CH_ID = 888001
CH_ID2 = 888002
UID = 424242
T0 = 1_700_000_000.0


class FakeRole:
    def __init__(self, rid):
        self.id = rid


class FakeMember:
    def __init__(self, uid, role_ids):
        self.id = uid
        self.roles = [FakeRole(r) for r in role_ids]
        self.removed = []

    async def remove_roles(self, role):
        self.removed.append(role.id)
        self.roles = [r for r in self.roles if r.id != role.id]


class FakeMessage:
    def __init__(self):
        self.edits = []
        self.attachments = []
        self.author = type("A", (), {"id": 1})()

    async def edit(self, **kwargs):
        self.edits.append(kwargs)


class FakeChannel:
    def __init__(self, cid, message=None):
        self.id = cid
        self._message = message or FakeMessage()

    async def fetch_message(self, mid):
        return self._message


class FakeGuild:
    def __init__(self, gid, channels, members):
        self.id = gid
        self._channels = {c.id: c for c in channels}
        self.members = members
        self._by_id = {m.id: m for m in members}

    def get_channel(self, cid):
        return self._channels.get(cid)

    def get_role(self, rid):
        for c in self._channels.values():
            pass
        return FakeRole(rid)

    def get_member(self, uid):
        return self._by_id.get(uid)

    async def fetch_member(self, uid):
        m = self._by_id.get(uid)
        if m is None:
            import discord
            raise discord.NotFound(
                discord.http.Response({}, "nf"), "no member")
        return m


class FakeBot:
    def __init__(self, guild):
        self._guild = guild

    def get_guild(self, gid):
        return self._guild if self._guild and self._guild.id == gid else None


class FakeTournament:
    def __init__(self, phase="setup"):
        self.phase = phase


class _Phase:
    COMPLETE = "complete"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Изолированное состояние: org_slot.json во tmp, ORG_ROLE_MAP
    и роли панели подменены, store.get управляется тестом."""
    slot_file = tmp_path / "org_slot.json"
    monkeypatch.setattr(orv, "ORG_SLOT_FILE", slot_file)
    monkeypatch.setattr(orv, "_ORG_ROLES", [(ROLE_ID, "ORG-1"),
                                          (ROLE_ID2, "ORG-2")])
    monkeypatch.setattr(config, "ORG_ROLE_MAP", {CH_ID: ROLE_ID})
    tournaments: dict[tuple[int, int], object] = {}
    monkeypatch.setattr(
        json_store, "get",
        lambda gid, cid: tournaments.get((gid, cid)))
    # COMPLETE-фаза — str-Enum, FakeTournament.phase="complete"
    # сравнивается корректно.
    # Аудит не должен ходить в PG/файлы pending при тестах.
    from services import tournament_audit_service as audit_svc

    async def _noop_record(**kw):
        return None

    monkeypatch.setattr(audit_svc, "record", _noop_record)
    return {
        "slot_file": slot_file,
        "tournaments": tournaments,
        "role_id": ROLE_ID,
        "ch_id": CH_ID,
    }


def _make_state(guild_id=GUILD_ID, channel_id=0, message_id=0,
                holders=None, idle=None):
    state = orv.OrgSlotState()
    state.guild_id = guild_id
    state.channel_id = channel_id
    state.message_id = message_id
    state.role_holders = holders or {}
    state.idle_since = idle or {}
    orv.save_state(state)
    return state


def _make_world(with_member=True, channel=True):
    member = FakeMember(UID, [ROLE_ID]) if with_member else None
    members = [member] if member else []
    msg = FakeMessage()
    ch = FakeChannel(CH_ID, msg) if channel else None
    guild = FakeGuild(GUILD_ID, [ch] if ch else [], members)
    return guild, member, ch, msg


# ------------------------------------------------------------- тесты


async def test_no_tournament_releases_after_10min(env):
    """Нет активного турнира — через 10 минут роль снята,
    state очищен, карточка обновлена."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]}, channel_id=CH_ID,
                message_id=42)
    bot = FakeBot(guild)

    # Первый тик — только метка.
    s1 = await oir.check_org_idle(bot, now=T0)
    assert s1["released"] == [] and s1["markers"] == 1
    assert member.roles  # роль ещё есть

    # 9 минут — ещё занято.
    s2 = await oir.check_org_idle(bot, now=T0 + 540)
    assert s2["released"] == []
    assert member.roles

    # 10+ минут — освобождён.
    s3 = await oir.check_org_idle(bot, now=T0 + 601)
    assert s3["released"] == [
        {"role_id": ROLE_ID, "user_id": UID}]
    assert member.removed == [ROLE_ID]
    assert not member.roles
    state = orv.load_state()
    assert state.get_holders(ROLE_ID) == []
    assert state.idle_since == {}
    assert msg.edits  # карточка орг-меню обновлена


async def test_tournament_appears_resets_timer(env):
    """Турнир появился до истечения 10 минут — отсчёт сброшен,
    организатор остаётся занятым."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)

    await oir.check_org_idle(bot, now=T0)          # метка
    env["tournaments"][(GUILD_ID, CH_ID)] = FakeTournament()
    await oir.check_org_idle(bot, now=T0 + 540)    # турнир есть → сброс
    state = orv.load_state()
    assert state.idle_since == {}

    # Турнир удалён — отсчёт начинается заново, не с T0.
    del env["tournaments"][(GUILD_ID, CH_ID)]
    await oir.check_org_idle(bot, now=T0 + 600)    # новая метка
    s = await oir.check_org_idle(bot, now=T0 + 600 + 599)
    assert s["released"] == []
    assert member.roles


async def test_active_tournament_never_releases(env):
    """Акирный турнир живёт дольше 10 минут — организатор не
    освобождается, метки не копятся."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)
    env["tournaments"][(GUILD_ID, CH_ID)] = FakeTournament()

    for i in range(20):
        s = await oir.check_org_idle(bot, now=T0 + i * 60)
        assert s["released"] == []
    state = orv.load_state()
    assert state.idle_since == {}
    assert [r.id for r in member.roles] == [ROLE_ID]
    assert UID in state.get_holders(ROLE_ID)


async def test_store_error_does_not_release(env, monkeypatch):
    """Ошибка получения состояния (store.get падает) — организатор
    не освобождается, метка не ставится."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)

    def boom(gid, cid):
        raise RuntimeError("db down")

    monkeypatch.setattr(json_store, "get", boom)
    s = await oir.check_org_idle(bot, now=T0)
    assert s["released"] == [] and s["skipped"] == 1
    state = orv.load_state()
    assert state.idle_since == {}
    assert UID in state.get_holders(ROLE_ID)

    # После восстановления — нормальный отсчёт с чистого листа.
    monkeypatch.setattr(
        json_store, "get",
        lambda gid, cid: env["tournaments"].get((gid, cid)))
    s2 = await oir.check_org_idle(bot, now=T0 + 1)
    assert s2["markers"] == 1


async def test_idle_marker_survives_restart(env):
    """Рестарт посреди 10-минутного периода: метка из org_slot.json
    сохраняется, освобождение происходит по расписанию."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)

    await oir.check_org_idle(bot, now=T0)   # метка записана в файл

    # «Рестарт»: новый процесс читает тот же файл — load_state
    # вызывается внутри каждой check_org_idle, состояние то же.
    s = await oir.check_org_idle(bot, now=T0 + 300)
    assert s["released"] == []
    s = await oir.check_org_idle(bot, now=T0 + 601)
    assert s["released"] == [{"role_id": ROLE_ID, "user_id": UID}]


async def test_tournament_race_keeps_organizer(env, monkeypatch):
    """Турнир стартовал между проверкой и снятием — повторная
    проверка внутри _release_holder отменяет освобождение."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]},
                idle={f"{ROLE_ID}:{UID}": T0})
    bot = FakeBot(guild)

    # store.get: первый вызой (тик) — нет турнира; повторный
    # (re-verify в _release_holder) — турнир уже есть.
    calls = {"n": 0}
    real_get = lambda gid, cid: env["tournaments"].get((gid, cid))

    def racing_get(gid, cid):
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return FakeTournament()

    monkeypatch.setattr(json_store, "get", racing_get)
    s = await oir.check_org_idle(bot, now=T0 + 700)
    assert s["released"] == []
    assert member.roles  # роль на месте
    state = orv.load_state()
    # Маркер остался — следующий тик проверит снова.
    assert state.idle_since.get(f"{ROLE_ID}:{UID}") == T0


async def test_free_organizer_check_is_safe(env):
    """Повторная проверка уже свободного организатора — без ошибок,
    без маркеров, без снятия."""
    guild, member, ch, msg = _make_world(with_member=False)
    _make_state(holders={})  # роль свободна
    bot = FakeBot(guild)

    s1 = await oir.check_org_idle(bot, now=T0)
    s2 = await oir.check_org_idle(bot, now=T0 + 700)
    assert s1["released"] == [] and s2["released"] == []
    assert orv.load_state().idle_since == {}


async def test_complete_tournament_does_not_count(env):
    """phase=COMPLETE — не активный турнир: через 10 минут
    организатор освобождается."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)
    env["tournaments"][(GUILD_ID, CH_ID)] = FakeTournament(
        phase="complete")

    await oir.check_org_idle(bot, now=T0)
    s = await oir.check_org_idle(bot, now=T0 + 601)
    assert s["released"] == [{"role_id": ROLE_ID, "user_id": UID}]
