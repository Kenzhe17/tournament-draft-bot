"""Tests: авто-освобождение ORG-ролей через 10 минут без турнира.

check_org_idle — один периодический тик: накопление НАБЛЮДАЕМОГО
времени (idle_observed в org_slot.json, секунды тиков) — простой
бота не идёт в зачёт; метки per "role_id:user_id" независимы;
освобождение = remove_roles + чистка state + обновление карточки.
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
UID2 = 434343
T0 = 1_700_000_000.0
TICK = 60.0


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


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Изолированное состояние: org_slot.json во tmp, ORG_ROLE_MAP
    и роли панели подменены, store.get управляется тестом."""
    slot_file = tmp_path / "org_slot.json"
    lock_file = tmp_path / "org_idle_release.lock"
    monkeypatch.setattr(orv, "ORG_SLOT_FILE", slot_file)
    monkeypatch.setattr(orv, "_ORG_ROLES", [(ROLE_ID, "ORG-1"),
                                          (ROLE_ID2, "ORG-2")])
    monkeypatch.setattr(config, "ORG_ROLE_MAP", {CH_ID: ROLE_ID})
    tournaments: dict[tuple[int, int], object] = {}
    monkeypatch.setattr(
        json_store, "get",
        lambda gid, cid: tournaments.get((gid, cid)))
    # Lock-файл тоже в tmp — DATA_DIR реальный, подменяем путь.
    monkeypatch.setattr(oir, "_lock_path", lambda: lock_file)
    # Аудит не должен ходить в PG/файлы pending при тестах;
    # вызовы записываем для проверки dedup_key.
    from services import tournament_audit_service as audit_svc

    audit_calls: list[dict] = []

    async def _noop_record(**kw):
        audit_calls.append(kw)
        return None

    monkeypatch.setattr(audit_svc, "record", _noop_record)
    return {
        "slot_file": slot_file,
        "lock_file": lock_file,
        "tournaments": tournaments,
        "role_id": ROLE_ID,
        "ch_id": CH_ID,
        "audit_calls": audit_calls,
    }


def _make_state(guild_id=GUILD_ID, channel_id=0, message_id=0,
                holders=None, idle=None, observed=None,
                last_tick=0.0):
    state = orv.OrgSlotState()
    state.guild_id = guild_id
    state.channel_id = channel_id
    state.message_id = message_id
    state.role_holders = holders or {}
    state.idle_since = idle or {}
    state.idle_observed = observed or {}
    state.idle_last_tick = last_tick
    orv.save_state(state)
    return state


def _make_world(role_ids=None, role_channel=None, with_member=True):
    """world для одной роли: member с ролью + канал с панелью."""
    role_ids = role_ids or [ROLE_ID]
    rids = list(role_ids)
    members = [FakeMember(UID, rids)] if with_member else []
    msg = FakeMessage()
    ch = FakeChannel(CH_ID, msg)
    guild = FakeGuild(GUILD_ID, [ch], members)
    member = members[0] if members else None
    return guild, member, ch, msg


async def _ticks(bot, t0, n, step=TICK):
    """n тиков check_org_idle с шагом step секунд."""
    out = []
    for i in range(n):
        out.append(await oir.check_org_idle(bot, now=t0 + i * step))
    return out


# ------------------------------------------------------------- тесты


async def test_no_tournament_releases_after_10min_observed(env):
    """Нет активного турнира — после ~10 минут НАБЛЮДАЕМОГО времени
    роль снята, state очищен, карточка обновлена."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]}, channel_id=CH_ID,
                message_id=42)
    bot = FakeBot(guild)

    stats = await _ticks(bot, T0, 11)
    # Первые 10 тиков — накопление, 11-й (T0+600) — освобождение.
    assert all(s["released"] == [] for s in stats[:10])
    assert stats[10]["released"] == [
        {"role_id": ROLE_ID, "user_id": UID}]
    assert member.removed == [ROLE_ID]
    assert not member.roles
    state = orv.load_state()
    assert state.get_holders(ROLE_ID) == []
    assert state.idle_since == {} and state.idle_observed == {}
    assert msg.edits  # карточка орг-меню обновлена


async def test_downtime_does_not_count_toward_timeout(env):
    """Бот выключен >10 минут посреди отсчёта — простой НЕ идёт
    в зачёт: после рестарта нужен полный свежий период наблюдения."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)

    # 5 минут наблюдаемого отсутствия турнира.
    stats = await _ticks(bot, T0, 6)
    assert all(s["released"] == [] for s in stats)

    # «Даунтайм» 15 минут: gap=900 > _MAX_TICK_GAP → кредит 0.
    s = await oir.check_org_idle(bot, now=T0 + 300 + 900)
    assert s["released"] == []
    assert member.roles

    # Ещё 9 минут наблюдений — всё ещё не истекло (наблюдали
    # только 5 + 9 = 14? нет: 5 было + 0 за даунтайм + новые тики).
    # После рестарта наблюдение продолжает копиться с 300с.
    base = T0 + 300 + 900
    for i in range(1, 6):   # +60..+300 → observed 300+300=600? см. ниже
        s = await oir.check_org_idle(bot, now=base + i * TICK)
    # observed: 300 (до даунтайма) + 5×60 = 600 → на 5-м тике
    # должно освободиться.
    assert s["released"] == [{"role_id": ROLE_ID, "user_id": UID}]


async def test_quick_restart_preserves_countdown(env):
    """Обычный рестарт (gap < 3 мин): накопленное время сохраняется,
    освобождение по расписанию без «обнуления»."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)

    await _ticks(bot, T0, 6)          # observed ≈ 300
    # Рестарт: gap = 90с (< _MAX_TICK_GAP) → кредит 90, отсчёт жив.
    s = await oir.check_org_idle(bot, now=T0 + 300 + 90)
    assert s["released"] == []
    # Досчитываем до 600 наблюдаемых секунд.
    base = T0 + 300 + 90
    released_at = None
    for i in range(1, 8):
        s = await oir.check_org_idle(bot, now=base + i * TICK)
        if s["released"]:
            released_at = i
            break
    assert released_at is not None
    assert member.removed == [ROLE_ID]


async def test_tournament_appears_resets_timer(env):
    """Турнир появился до истечения — отсчёт сброшен,
    организатор остаётся занятым."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)

    await _ticks(bot, T0, 5)                    # ~4 мин наблюдения
    env["tournaments"][(GUILD_ID, CH_ID)] = FakeTournament()
    await _ticks(bot, T0 + 5 * TICK, 3)         # турнир есть → сброс
    state = orv.load_state()
    assert state.idle_since == {} and state.idle_observed == {}

    # Турнир удалён — отсчёт начинается заново.
    del env["tournaments"][(GUILD_ID, CH_ID)]
    base = T0 + 8 * TICK
    stats = await _ticks(bot, base, 11)
    # Первая безтурнирная метка получает кредит того же тика
    # (gap=60 от последнего турнирного тика) → освобождение на
    # 10-м тике (index 9).
    assert all(s["released"] == [] for s in stats[:9])
    assert stats[9]["released"] == [
        {"role_id": ROLE_ID, "user_id": UID}]
    assert member.removed == [ROLE_ID]


async def test_active_tournament_never_releases(env):
    """Активный турнир живёт дольше 10 минут — организатор не
    освобождается, метки не копятся."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)
    env["tournaments"][(GUILD_ID, CH_ID)] = FakeTournament()

    stats = await _ticks(bot, T0, 20)
    assert all(s["released"] == [] for s in stats)
    state = orv.load_state()
    assert state.idle_since == {} and state.idle_observed == {}
    assert [r.id for r in member.roles] == [ROLE_ID]
    assert UID in state.get_holders(ROLE_ID)


async def test_store_error_does_not_release(env, monkeypatch):
    """Ошибка получения состояния — организатор не освобождается,
    время не начисляется."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)

    def boom(gid, cid):
        raise RuntimeError("db down")

    monkeypatch.setattr(json_store, "get", boom)
    s = await oir.check_org_idle(bot, now=T0)
    assert s["released"] == [] and s["skipped"] == 1
    state = orv.load_state()
    assert state.idle_since == {} and state.idle_observed == {}
    assert UID in state.get_holders(ROLE_ID)

    # После восстановления — нормальный отсчёт с чистого листа.
    monkeypatch.setattr(
        json_store, "get",
        lambda gid, cid: env["tournaments"].get((gid, cid)))
    s2 = await oir.check_org_idle(bot, now=T0 + TICK)
    assert s2["markers"] == 1


async def test_two_roles_independent_timers(env, monkeypatch):
    """Два держателя на ДВУХ ролях/каналах: турнир в канале первой
    роли защищает её держателя, вторая освобождается по своему
    таймеру — отсчёты независимы."""
    monkeypatch.setattr(config, "ORG_ROLE_MAP",
                        {CH_ID: ROLE_ID, CH_ID2: ROLE_ID2})
    m1 = FakeMember(UID, [ROLE_ID])
    m2 = FakeMember(UID2, [ROLE_ID2])
    ch1 = FakeChannel(CH_ID, FakeMessage())
    ch2 = FakeChannel(CH_ID2, FakeMessage())
    guild = FakeGuild(GUILD_ID, [ch1, ch2], [m1, m2])
    _make_state(holders={ROLE_ID: [UID], ROLE_ID2: [UID2]})
    bot = FakeBot(guild)
    # Турнир только в канале роли 1.
    env["tournaments"][(GUILD_ID, CH_ID)] = FakeTournament()

    stats = await _ticks(bot, T0, 11)
    # Роль 1 защищена турниром, роль 2 освобождена.
    assert stats[-1]["released"] == [
        {"role_id": ROLE_ID2, "user_id": UID2}]
    assert m2.removed == [ROLE_ID2]
    assert [r.id for r in m1.roles] == [ROLE_ID]
    state = orv.load_state()
    assert UID in state.get_holders(ROLE_ID)
    assert UID2 not in state.get_holders(ROLE_ID2)


async def test_two_holders_same_role_share_channel_fate(env):
    """Два держателя одной роли (рассинхрон state/Discord):
    у каждого свой маркер, но канал и турнир общие — освобождаются
    вместе после таймаута, независимо по user_id."""
    m1 = FakeMember(UID, [ROLE_ID])
    m2 = FakeMember(UID2, [ROLE_ID])
    ch = FakeChannel(CH_ID, FakeMessage())
    guild = FakeGuild(GUILD_ID, [ch], [m1, m2])
    _make_state(holders={ROLE_ID: [UID, UID2]})
    bot = FakeBot(guild)

    stats = await _ticks(bot, T0, 11)
    released = {tuple(sorted(r.items())) for r in stats[-1]["released"]}
    assert released == {
        tuple(sorted({"role_id": ROLE_ID, "user_id": UID}.items())),
        tuple(sorted({"role_id": ROLE_ID, "user_id": UID2}.items())),
    }
    assert m1.removed == [ROLE_ID] and m2.removed == [ROLE_ID]


async def test_tournament_race_keeps_organizer(env, monkeypatch):
    """Турнир стартовал между проверкой и снятием — повторная
    проверка внутри _release_holder отменяет освобождение."""
    guild, member, ch, msg = _make_world()
    _make_state(
        holders={ROLE_ID: [UID]},
        observed={f"{ROLE_ID}:{UID}": oir.IDLE_TIMEOUT_SECONDS},
        last_tick=T0 - TICK)
    bot = FakeBot(guild)

    calls = {"n": 0}

    def racing_get(gid, cid):
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return FakeTournament()

    monkeypatch.setattr(json_store, "get", racing_get)
    s = await oir.check_org_idle(bot, now=T0)
    assert s["released"] == []
    assert member.roles
    state = orv.load_state()
    # Накопленное время сохранилось — следующий тик повторит.
    assert state.idle_observed.get(f"{ROLE_ID}:{UID}") == (
        oir.IDLE_TIMEOUT_SECONDS + TICK)


async def test_free_organizer_check_is_safe(env):
    """Повторная проверка уже свободного организатора — без ошибок,
    без маркеров, без снятия."""
    guild, member, ch, msg = _make_world(with_member=False)
    _make_state(holders={})
    bot = FakeBot(guild)

    s1 = await oir.check_org_idle(bot, now=T0)
    s2 = await oir.check_org_idle(bot, now=T0 + 700)
    assert s1["released"] == [] and s2["released"] == []
    state = orv.load_state()
    assert state.idle_since == {} and state.idle_observed == {}


async def test_complete_tournament_does_not_count(env):
    """phase=COMPLETE — не активный турнир: после 10 минут
    наблюдения организатор освобождается."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]})
    bot = FakeBot(guild)
    env["tournaments"][(GUILD_ID, CH_ID)] = FakeTournament(
        phase="complete")

    stats = await _ticks(bot, T0, 11)
    assert stats[-1]["released"] == [
        {"role_id": ROLE_ID, "user_id": UID}]
    assert member.removed == [ROLE_ID]


async def test_file_lock_blocks_second_process(env, tmp_path):
    """Lock-файл: второй «процесс» (вызов check при занятом lock)
    пропускает тик — двойного снятия нет."""
    import os

    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]},
                observed={f"{ROLE_ID}:{UID}":
                          oir.IDLE_TIMEOUT_SECONDS})
    bot = FakeBot(guild)

    # Имитируем занятый lock живым процессом.
    fd = os.open(str(env["lock_file"]),
                 os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, b"99999")
    os.close(fd)
    try:
        s = await oir.check_org_idle(bot, now=T0)
        assert s["locked"] is True and s["released"] == []
        assert member.roles  # роль не тронута
    finally:
        env["lock_file"].unlink()


async def test_stale_lock_broken_by_atomic_rename(env):
    """Stale lock (mtime > 300с) снимается атомарным rename —
    тик проходит; свежий lock по-прежнему блокирует."""
    import os
    import time as _time

    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]},
                observed={f"{ROLE_ID}:{UID}":
                          oir.IDLE_TIMEOUT_SECONDS})
    bot = FakeBot(guild)

    # Stale lock: создаём и старим mtime.
    fd = os.open(str(env["lock_file"]),
                 os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, b"old")
    os.close(fd)
    old = _time.time() - oir._LOCK_STALE_SECONDS - 10
    os.utime(env["lock_file"], (old, old))

    s = await oir.check_org_idle(bot, now=T0)
    assert s["locked"] is False
    assert s["released"] == [{"role_id": ROLE_ID, "user_id": UID}]
    # Lock освобождён после тика.
    assert not env["lock_file"].exists()
    # Переименованный stale-файл остался под .stale.* именем.
    stale_files = list(env["lock_file"].parent.glob(
        f"{env['lock_file'].name}.stale.*"))
    assert stale_files  # evidence of atomic rename path


async def test_crash_between_discord_and_save_self_heals(env,
                                                         monkeypatch):
    """Падение между remove_roles и save_state: Discord-роль уже
    снята, org_slot.json — старый. Следующий тик подтверждает
    отсутствие роли без повторного remove_roles, аудит уходит
    с ТЕМ ЖЕ dedup_key — дубля в PG не будет."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]},
                observed={f"{ROLE_ID}:{UID}":
                          oir.IDLE_TIMEOUT_SECONDS},
                idle={f"{ROLE_ID}:{UID}": T0 - 700})
    bot = FakeBot(guild)

    # Первый тик: remove_roles + audit проходят, save_state падает
    # — имитация crash до записи org_slot.json.
    real_save = orv.save_state
    calls = {"n": 0}

    def flaky_save(state):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("crash before save")
        return real_save(state)

    monkeypatch.setattr(orv, "save_state", flaky_save)
    with pytest.raises(RuntimeError):
        await oir.check_org_idle(bot, now=T0)
    # Lock освобождён даже при исключении.
    assert not env["lock_file"].exists()
    # Discord-роль снята, state на диске — ещё со старым holder.
    assert member.removed == [ROLE_ID]
    state_disk = orv.OrgSlotState.from_dict(
        __import__("json").loads(env["slot_file"].read_text()))
    assert UID in state_disk.get_holders(ROLE_ID)

    # «Рестарт»: save_state снова работает. Повторный тик видит
    # держателя из старого файла, но Discord-роль уже снята —
    # подтверждённое отсутствие, remove_roles НЕ вызывается повторно.
    monkeypatch.setattr(orv, "save_state", real_save)
    s = await oir.check_org_idle(bot, now=T0 + TICK)
    assert s["released"] == [{"role_id": ROLE_ID, "user_id": UID}]
    assert member.removed == [ROLE_ID]  # без повторного вызова
    state = orv.load_state()
    assert UID not in state.get_holders(ROLE_ID)
    # Аудит записан дважды (crash-тик + повтор), но dedup_key
    # идентичен — PG-дедупликация отсечёт дубль.
    keys = [c.get("dedup_key") for c in env["audit_calls"]]
    assert len(keys) == 2 and keys[0] == keys[1]
    assert keys[0].startswith(f"orgidle:{GUILD_ID}:{ROLE_ID}:{UID}:")


async def test_panel_refresh_failure_keeps_release(env,
                                                    monkeypatch):
    """Discord-роль снята, но обновление карточки упало —
    освобождение не откатывается, ошибка только логируется."""
    guild, member, ch, msg = _make_world()
    _make_state(holders={ROLE_ID: [UID]},
                channel_id=CH_ID, message_id=42,
                observed={f"{ROLE_ID}:{UID}":
                          oir.IDLE_TIMEOUT_SECONDS})
    bot = FakeBot(guild)

    async def boom(mid):
        raise RuntimeError("message gone")

    monkeypatch.setattr(ch, "fetch_message", boom)
    s = await oir.check_org_idle(bot, now=T0)
    assert s["released"] == [{"role_id": ROLE_ID, "user_id": UID}]
    assert member.removed == [ROLE_ID]
    state = orv.load_state()
    assert UID not in state.get_holders(ROLE_ID)


async def test_dedup_key_differs_across_idle_periods(env):
    """Два разных периода автоосвобождения одной пары role+user
    дают РАЗНЫЕ dedup_key: epoch idle_since уникален на каждый
    период «занятости», ключ не вырождается в «...:0».
    Повторная обработка ОДНОГО периода сохраняет ключ — это
    покрыто test_crash_between_discord_and_save_self_heals."""
    guild, member, ch, msg = _make_world()
    key = f"{ROLE_ID}:{UID}"
    bot = FakeBot(guild)

    # Период 1: освобождение, idle_since = T0 - 700.
    _make_state(holders={ROLE_ID: [UID]},
                observed={key: oir.IDLE_TIMEOUT_SECONDS},
                idle={key: T0 - 700})
    await oir.check_org_idle(bot, now=T0)

    # Период 2: роль взята заново, новый отсчёт с другим epoch.
    member.roles.append(FakeRole(ROLE_ID))
    _make_state(holders={ROLE_ID: [UID]},
                observed={key: oir.IDLE_TIMEOUT_SECONDS},
                idle={key: T0 + 700})
    await oir.check_org_idle(bot, now=T0 + TICK)

    keys = [c.get("dedup_key") for c in env["audit_calls"]]
    assert len(keys) == 2
    assert keys[0] != keys[1]
    assert not keys[0].endswith(":0")
    assert not keys[1].endswith(":0")
    assert str(int(T0 - 700)) in keys[0]
    assert str(int(T0 + 700)) in keys[1]


async def test_dedup_key_epoch_unique_per_busy_period(env):
    """dedup_key содержит epoch idle_since, снятый ДО очистки:
    два разных периода «занятости» одного пользователя дают
    РАЗНЫЕ dedup_key — легитимный повторный аудит не теряется.
    Период 1 проходит через реальные тики накопления."""
    guild, member, ch, msg = _make_world()
    bot = FakeBot(guild)

    # Период 1: занят с T0, освобождён на ~T0+660.
    _make_state(holders={ROLE_ID: [UID]})
    await _ticks(bot, T0, 11)
    k1 = env["audit_calls"][-1].get("dedup_key")
    assert k1 is not None and not k1.endswith(":0")

    # Пользователь снова берёт роль (state + Discord-роль),
    # метки нового периода — с другим idle_since epoch.
    member.roles = [FakeRole(ROLE_ID)]
    state = orv.OrgSlotState()
    state.guild_id = GUILD_ID
    state.role_holders = {ROLE_ID: [UID]}
    state.idle_since = {f"{ROLE_ID}:{UID}": T0 + 5000}
    state.idle_observed = {f"{ROLE_ID}:{UID}":
                           oir.IDLE_TIMEOUT_SECONDS}
    state.idle_last_tick = T0 + 5000 - TICK
    orv.save_state(state)

    await _ticks(bot, T0 + 5000, 2)
    k2 = env["audit_calls"][-1].get("dedup_key")
    assert k2 is not None and not k2.endswith(":0")
    assert k1 != k2
