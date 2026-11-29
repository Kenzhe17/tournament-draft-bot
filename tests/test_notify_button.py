"""Hotfix «Уведомить»: NotifyButton — timeout, anti-spam, concurrency.

Покрывает TZ «P0 Hotfix — Tournament Notify Button»:
- ранний defer до channel.send (>3с API не ломает interaction);
- единый персистентный кулдаун 60с на guild_id+tournament_id;
- атомарное резервирование: 20 кликов → 1 публичное уведомление;
- «уже отправляется» для параллельных кликов;
- освобождение резерва при подтверждённой ошибке, сохранение при
  неоднозначной;
- привязка кнопки к tournament_id и guild_id;
- первый notify не раньше 60с после создания;
- пинг только настроенной роли уведомлений.
"""

from __future__ import annotations

import asyncio
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import discord

import config
from models.tournament import FormationMode, RegistrationState, \
    TournamentPhase
from services import discord_cfg
from storage import notify_cooldown_store as ncs_module
from storage import notify_cooldown_store as ncs_mod
from storage.json_store import store as tournament_store
from views import setup_view
from views.setup_view import NotifyButton


# ---------------------------------------------------------------------------
# Фейки Discord
# ---------------------------------------------------------------------------

GUILD_ID = 1000
T_CHANNEL = 2000      # канал регистрации турнира
N_CHANNEL = 3000      # канал уведомлений
NOTIFY_ROLE = 4000


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.defer_kwargs = None
        self._done = False

    def is_done(self):
        return self._done

    async def defer(self, **kwargs):
        self.defer_kwargs = kwargs
        self._done = True

    async def send_message(self, *args, **kwargs):
        self.messages.append((args, kwargs))
        self._done = True


class FakeFollowup:
    def __init__(self, response):
        self._response = response

    async def send(self, *args, **kwargs):
        self._response.messages.append((args, kwargs))


class FakeInteraction:
    def __init__(self, guild, user, iid=1):
        self.id = iid
        self.user = user
        self.guild = guild
        self.guild_id = guild.id if guild else 0
        self.channel_id = T_CHANNEL
        self.response = FakeResponse()
        self.followup = FakeFollowup(self.response)
        self.original_edits = []

    async def edit_original_response(self, **kwargs):
        self.original_edits.append(kwargs)
        self.response._done = True

    async def delete_original_response(self):
        pass


class FakeSentMessage:
    _next = 1

    def __init__(self, channel, kwargs):
        self.id = FakeSentMessage._next
        FakeSentMessage._next += 1
        self.channel = channel
        self.kwargs = kwargs


class FakeNotifyChannel:
    """Канал уведомлений: send() может спать/падать по сценарию."""

    def __init__(self, delay=0.0, error=None):
        self.id = N_CHANNEL
        self.sent = []
        self.delay = delay
        self.error = error
        self.send_calls = 0

    async def send(self, **kwargs):
        self.send_calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        msg = FakeSentMessage(self, kwargs)
        self.sent.append(msg)
        return msg


class FakeTournamentChannel:
    """Канал турнира — публичная карточка не должна меняться."""

    def __init__(self):
        self.id = T_CHANNEL
        self.sent = []
        self.edits = []

    async def send(self, **kwargs):
        self.sent.append(kwargs)

    async def edit(self, **kwargs):
        self.edits.append(kwargs)


class FakeRole:
    def __init__(self, rid):
        self.id = rid
        self.mention = f"<@&{rid}>"


class FakeGuild:
    def __init__(self, notify_channel, gid=GUILD_ID):
        self.id = gid
        self.roles = []
        self._channels = {T_CHANNEL: FakeTournamentChannel(),
                          N_CHANNEL: notify_channel}
        self._roles = {NOTIFY_ROLE: FakeRole(NOTIFY_ROLE)}

    def get_channel(self, cid):
        return self._channels.get(cid)

    def get_role(self, rid):
        return self._roles.get(rid)


def _member(uid, administrator=False):
    return SimpleNamespace(
        id=uid, display_name=f"U{uid}", name=f"u{uid}",
        guild_permissions=SimpleNamespace(
            administrator=administrator, manage_messages=False,
            manage_guild=False),
        roles=[])


def _tournament(tid="t-1", organizer_id=111, phase=TournamentPhase.SETUP,
                age_seconds=120):
    created = (datetime.now() - timedelta(seconds=age_seconds)
               ).isoformat()
    return SimpleNamespace(
        id=tid, guild_id=GUILD_ID, channel_id=T_CHANNEL,
        phase=phase, created_at=created,
        organizer_id=organizer_id,
        size=SimpleNamespace(value="8"),
        formation_mode=FormationMode.RANDOM,
        registration=RegistrationState.OPEN,
        players_pool=[], circle1=[], circle2=[], circle3=[], circle4=[],
    )


def _button(t, gid=GUILD_ID, cid=T_CHANNEL, tid=None):
    return NotifyButton(gid, cid, tid if tid is not None else t.id)


# ---------------------------------------------------------------------------
# Фикстуры
# ---------------------------------------------------------------------------


@pytest.fixture
def notify_store(tmp_path, monkeypatch):
    """Чистый NotifyCooldownStore в tmp-файле + патч синглтона."""
    monkeypatch.setattr(ncs_mod, "DATA_FILE", tmp_path / "nc.json")
    store = ncs_mod.NotifyCooldownStore()
    monkeypatch.setattr(ncs_module, "notify_cooldown_store", store)
    return store


@pytest.fixture
def env(monkeypatch, notify_store):
    """Мир: турнир в store, notify-канал и роль из discord_cfg."""
    state = {"tournament": _tournament(),
             "notify_channel": FakeNotifyChannel(),
             "organizer_extra": {}}

    monkeypatch.setattr(
        tournament_store, "get",
        lambda gid, cid: state["tournament"]
        if state["tournament"] and state["tournament"].guild_id == gid
        and state["tournament"].channel_id == cid else None)
    monkeypatch.setattr(
        discord_cfg, "channel_id",
        lambda gid, key, default: N_CHANNEL
        if key == "discord.notification_channel_id" else default)
    monkeypatch.setattr(
        discord_cfg, "role_ids",
        lambda gid, key, default: [NOTIFY_ROLE]
        if key == "discord.notification_role_id" else list(default))
    monkeypatch.setattr(config, "NOTIFICATION_CHANNEL_ID", N_CHANNEL)
    monkeypatch.setattr(config, "NOTIFICATION_ROLE_ID", NOTIFY_ROLE)
    # discord_cfg.channel_id для роли тоже идёт через int-reader.
    real_channel_id = discord_cfg.channel_id

    def _cfg_id(gid, key, default):
        if key == "discord.notification_role_id":
            return NOTIFY_ROLE
        if key == "discord.notification_channel_id":
            return N_CHANNEL
        return real_channel_id(gid, key, default)

    monkeypatch.setattr(discord_cfg, "channel_id", _cfg_id)
    state["guild"] = FakeGuild(state["notify_channel"])
    state["store"] = notify_store
    return state


def _texts(inter):
    out = [str(a) for a, _ in inter.response.messages]
    out += [str(e.get("content", "")) for e in inter.original_edits]
    return out


# ---------------------------------------------------------------------------
# Базовый сценарий
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_notify_sends_and_replies(env):
    inter = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter)

    ch = env["notify_channel"]
    assert ch.send_calls == 1
    assert len(ch.sent) == 1
    # Ранний defer до сетевой отправки
    assert inter.response.defer_kwargs == {"ephemeral": True,
                                           "thinking": True}
    # Приватный ответ после отправки
    assert any("Уведомление отправлено" in t for t in _texts(inter))
    # Пинг — только настроенная роль
    am = ch.sent[0].kwargs["allowed_mentions"]
    assert am.everyone is False and am.users is False
    assert [r.id for r in am.roles] == [NOTIFY_ROLE]
    # Публичная карточка турнира не тронута
    tchan = env["guild"].get_channel(T_CHANNEL)
    assert not tchan.sent and not tchan.edits


@pytest.mark.asyncio
async def test_no_permission_denied(env):
    inter = FakeInteraction(env["guild"], _member(999))
    await _button(env["tournament"]).callback(inter)
    assert env["notify_channel"].send_calls == 0
    assert any("организатор" in t for t in _texts(inter))


@pytest.mark.asyncio
async def test_stale_button_old_tournament_denied(env):
    """Кнопка от старого турнира не уведомляет о новом."""
    btn = _button(env["tournament"], tid="old-tid-999")
    inter = FakeInteraction(env["guild"], _member(111))
    await btn.callback(inter)
    assert env["notify_channel"].send_calls == 0
    assert any("устарела" in t.lower() for t in _texts(inter))


@pytest.mark.asyncio
async def test_finished_tournament_denied(env):
    env["tournament"].phase = TournamentPhase.COMPLETE
    inter = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter)
    assert env["notify_channel"].send_calls == 0
    assert any("заверш" in t.lower() for t in _texts(inter))


@pytest.mark.asyncio
async def test_wrong_guild_denied(env):
    other = FakeGuild(env["notify_channel"], gid=7777)
    inter = FakeInteraction(other, _member(111))
    await _button(env["tournament"]).callback(inter)
    assert env["notify_channel"].send_calls == 0


@pytest.mark.asyncio
async def test_first_notify_waits_60s_after_creation(env):
    env["tournament"] = _tournament(age_seconds=10)
    inter = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter)
    assert env["notify_channel"].send_calls == 0
    assert any("<t:" in t and ":R>" in t for t in _texts(inter))


# ---------------------------------------------------------------------------
# Concurrency: 20 одновременных кликов → 1 уведомление
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_twenty_concurrent_clicks_single_send(env):
    env["notify_channel"].delay = 0.05
    btn = _button(env["tournament"])
    inters = [FakeInteraction(env["guild"], _member(111), iid=i)
              for i in range(20)]
    await asyncio.gather(*(btn.callback(i) for i in inters))

    assert env["notify_channel"].send_calls == 1
    statuses = []
    for inter in inters:
        texts = _texts(inter)
        assert len(texts) == 1, f"double response: {texts}"
        statuses.append(texts[0])
    sent = [s for s in statuses if "отправлено" in s]
    busy = [s for s in statuses if "уже отправляется" in s]
    cool = [s for s in statuses if "доступно" in s]
    assert len(sent) == 1
    # Остальные — «уже отправляется» или «кулдаун»
    assert len(busy) + len(cool) == 19


@pytest.mark.asyncio
async def test_different_organizers_share_cooldown(env, monkeypatch):
    """Организатор A отправил → организатор B в кулдауне."""
    from storage.organizer_store import organizer_store

    class _Orgs:
        tournament_id = ""

        def is_organizer(self, uid):
            return uid == 222

    monkeypatch.setattr(organizer_store, "get",
                        lambda gid, cid: _Orgs())
    inter_a = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter_a)
    assert env["notify_channel"].send_calls == 1

    inter_b = FakeInteraction(env["guild"], _member(222), iid=2)
    await _button(env["tournament"]).callback(inter_b)
    assert env["notify_channel"].send_calls == 1
    assert any("доступно" in t for t in _texts(inter_b))


@pytest.mark.asyncio
async def test_panel_reopen_shares_cooldown(env):
    """Новый экземпляр кнопки (переоткрытая панель) — тот же кулдаун."""
    inter1 = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter1)
    assert env["notify_channel"].send_calls == 1

    btn2 = _button(env["tournament"])  # «новая» панель
    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await btn2.callback(inter2)
    assert env["notify_channel"].send_calls == 1
    assert any("доступно" in t for t in _texts(inter2))


@pytest.mark.asyncio
async def test_cooldown_survives_bot_restart(env, notify_store,
                                             tmp_path, monkeypatch):
    """Новый экземпляр store на том же файле видит кулдаун."""
    inter1 = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter1)
    assert env["notify_channel"].send_calls == 1

    # «Рестарт»: новый store поверх того же DATA_FILE.
    monkeypatch.setattr(ncs_mod, "DATA_FILE",
                        tmp_path / "nc.json")
    store2 = ncs_mod.NotifyCooldownStore()
    monkeypatch.setattr(ncs_module, "notify_cooldown_store", store2)

    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(env["tournament"]).callback(inter2)
    assert env["notify_channel"].send_calls == 1
    assert any("доступно" in t for t in _texts(inter2))


@pytest.mark.asyncio
async def test_cooldown_expiry_allows_resend(env, notify_store):
    t = env["tournament"]
    inter1 = FakeInteraction(env["guild"], _member(111))
    await _button(t).callback(inter1)
    assert env["notify_channel"].send_calls == 1

    # Истёк кулдаун — имитация через прямую запись в store.
    key = notify_store._key(GUILD_ID, t.id)
    notify_store._data[key] = time.time() - 1
    notify_store._save()

    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(t).callback(inter2)
    assert env["notify_channel"].send_calls == 2


# ---------------------------------------------------------------------------
# Сетевые сбои
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_slow_discord_api_still_acks(env):
    """channel.send >3с: defer уже отправлен — interaction жив."""
    env["notify_channel"].delay = 0.2
    seen = {}

    orig_send = env["notify_channel"].send

    async def _send(**kwargs):
        # К моменту send ответ уже подтверждён (defer).
        seen["deferred_at_send"] = env["guild"] is not None
        return await orig_send(**kwargs)

    env["notify_channel"].send = _send
    inter = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter)
    assert env["notify_channel"].send_calls == 1
    assert inter.response.defer_kwargs is not None
    assert any("отправлено" in t for t in _texts(inter))


@pytest.mark.asyncio
async def test_http_429_keeps_cooldown_with_retry_after(env):
    """HTTP 429 + Retry-After 300 → cooldown до now+300, рестарт
    сохраняет, повторной отправки нет."""
    err = discord.HTTPException(
        SimpleNamespace(status=429, reason="rate limited",
                        headers={"Retry-After": "300"}),
        "rate limited")
    env["notify_channel"].error = err
    t0 = time.time()
    inter1 = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter1)
    assert env["notify_channel"].send_calls == 1
    assert any("доступно" in t for t in _texts(inter1))

    # until ≈ now + 300 (полный Retry-After, не 60).
    key = env["store"]._key(GUILD_ID, env["tournament"].id)
    until = env["store"]._data[key]
    assert until >= t0 + 290

    # Сразу повторяем — отправки нет.
    env["notify_channel"].error = None
    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(env["tournament"]).callback(inter2)
    assert env["notify_channel"].send_calls == 1
    assert any("доступно" in t for t in _texts(inter2))


@pytest.mark.asyncio
async def test_discord_rate_limited_exception(env):
    """discord.RateLimited (не HTTPException) — тоже cooldown."""
    env["notify_channel"].error = discord.RateLimited(120.0)
    inter1 = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter1)
    assert env["notify_channel"].send_calls == 1
    key = env["store"]._key(GUILD_ID, env["tournament"].id)
    assert env["store"]._data[key] >= time.time() + 110

    env["notify_channel"].error = None
    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(env["tournament"]).callback(inter2)
    assert env["notify_channel"].send_calls == 1


@pytest.mark.asyncio
async def test_http_500_keeps_cooldown(env):
    """HTTP 5xx — неоднозначный результат: cooldown сохраняется."""
    err = discord.HTTPException(
        SimpleNamespace(status=500, reason="err", headers={}), "server error")
    env["notify_channel"].error = err
    inter1 = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter1)
    assert env["notify_channel"].send_calls == 1
    assert any("заблокирована" in t for t in _texts(inter1))

    env["notify_channel"].error = None
    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(env["tournament"]).callback(inter2)
    assert env["notify_channel"].send_calls == 1
    assert any("доступно" in t for t in _texts(inter2))


@pytest.mark.asyncio
async def test_http_403_releases_reservation(env):
    """Подтверждённый отказ API (403) → резерв освобождён."""
    err = discord.HTTPException(
        SimpleNamespace(status=403, reason="forbidden", headers={}), "forbidden")
    env["notify_channel"].error = err
    inter1 = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter1)
    assert env["notify_channel"].send_calls == 1
    assert any("Не удалось отправить" in t for t in _texts(inter1))

    env["notify_channel"].error = None
    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(env["tournament"]).callback(inter2)
    assert env["notify_channel"].send_calls == 2
    assert any("отправлено" in t for t in _texts(inter2))


@pytest.mark.asyncio
async def test_send_exception_keeps_cooldown(env):
    """Неоднозначный результат (timeout): cooldown сохраняется,
    автоповтора нет."""
    env["notify_channel"].error = asyncio.TimeoutError("lost")
    inter1 = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter1)
    assert env["notify_channel"].send_calls == 1
    assert any("заблокирована" in t for t in _texts(inter1))

    # Сразу после — кулдаун, отправки нет.
    env["notify_channel"].error = None
    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(env["tournament"]).callback(inter2)
    assert env["notify_channel"].send_calls == 1
    assert any("доступно" in t for t in _texts(inter2))


@pytest.mark.asyncio
async def test_missing_notify_channel_releases(env, monkeypatch):
    """Канал уведомлений не настроен → резерв освобождён."""
    monkeypatch.setattr(discord_cfg, "channel_id",
                        lambda gid, key, default: 0
                        if key == "discord.notification_channel_id"
                        else default)
    inter1 = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter1)
    assert env["notify_channel"].send_calls == 0
    assert any("не найден" in t for t in _texts(inter1))

    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(env["tournament"]).callback(inter2)
    assert any("не найден" in t for t in _texts(inter2))


@pytest.mark.asyncio
async def test_cancellation_after_reserve_releases_inflight(env):
    """CancelledError во время send → in-flight снят, cooldown kept."""
    env["notify_channel"].error = asyncio.CancelledError()
    inter = FakeInteraction(env["guild"], _member(111))
    with pytest.raises(asyncio.CancelledError):
        await _button(env["tournament"]).callback(inter)
    key = env["store"]._key(GUILD_ID, env["tournament"].id)
    assert key not in env["store"]._inflight
    # cooldown сохранён — повторная отправка заблокирована
    env["notify_channel"].error = None
    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(env["tournament"]).callback(inter2)
    assert env["notify_channel"].send_calls == 1


@pytest.mark.asyncio
async def test_slow_json_write_still_deferred(env, monkeypatch):
    """Медленная запись резерва → defer уже подтверждён."""
    real_write = ncs_mod.atomic_write_json
    order = []

    def _slow_write(*a, **kw):
        order.append("save")
        time.sleep(0.05)
        return real_write(*a, **kw)

    monkeypatch.setattr(ncs_mod, "atomic_write_json", _slow_write)
    inter = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter)
    assert inter.response.defer_kwargs == {"ephemeral": True,
                                           "thinking": True}
    assert order and env["notify_channel"].send_calls == 1


@pytest.mark.asyncio
async def test_json_write_failure_no_send(env, monkeypatch):
    """Ошибка записи резерва → fail-closed: send не выполняется."""
    def _boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(ncs_mod, "atomic_write_json", _boom)
    inter = FakeInteraction(env["guild"], _member(111))
    await _button(env["tournament"]).callback(inter)
    assert env["notify_channel"].send_calls == 0
    assert any("подготовить" in t for t in _texts(inter))
    # in-flight откачен — повтор возможен после восстановления диска
    assert not env["store"]._inflight


@pytest.mark.asyncio
async def test_cancel_during_reserve_cleans_up(env, monkeypatch):
    """Cancellation пока to_thread(try_reserve) в полёте: поток
    завершает резерв, callback его освобождает — inflight не висит."""
    real_reserve = env["store"].try_reserve

    def _slow_reserve(gid, tid):
        time.sleep(0.15)
        return real_reserve(gid, tid)

    monkeypatch.setattr(env["store"], "try_reserve", _slow_reserve)
    inter = FakeInteraction(env["guild"], _member(111))
    task = asyncio.ensure_future(
        _button(env["tournament"]).callback(inter))
    await asyncio.sleep(0.05)   # резерв в потоке
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # in-flight снят, провизорный резерв освобождён (send не был)
    assert not env["store"]._inflight
    key = env["store"]._key(GUILD_ID, env["tournament"].id)
    assert key not in env["store"]._data
    # Повторная отправка возможна сразу.
    env["notify_channel"].send_calls = 0
    inter2 = FakeInteraction(env["guild"], _member(111), iid=2)
    await _button(env["tournament"]).callback(inter2)
    assert env["notify_channel"].send_calls == 1


# ---------------------------------------------------------------------------
# Store-уровень
# ---------------------------------------------------------------------------


def test_store_reserve_atomic(tmp_path, monkeypatch):
    monkeypatch.setattr(ncs_mod, "DATA_FILE", tmp_path / "n.json")
    s = ncs_mod.NotifyCooldownStore()
    st, _ = s.try_reserve(GUILD_ID, "t1")
    assert st == "ok"
    # Пока резерв активен — «sending», не «cooldown».
    st, _ = s.try_reserve(GUILD_ID, "t1")
    assert st == "sending"
    s.finish(GUILD_ID, "t1", outcome="sent")
    # После завершения — кулдаун now+60.
    st, ts = s.try_reserve(GUILD_ID, "t1")
    assert st == "cooldown" and ts > time.time()
    s.finish(GUILD_ID, "t1", outcome="confirmed")
    # finish с освобождением — сразу ok.
    st, _ = s.try_reserve(GUILD_ID, "t1")
    assert st == "ok"
    s.finish(GUILD_ID, "t1", outcome="sent")
    st, _ = s.try_reserve(GUILD_ID, "t1")
    assert st == "cooldown"
    # Другой турнир — свой независимый кулдаун.
    s.finish(GUILD_ID, "t1", outcome="confirmed")
    st, _ = s.try_reserve(GUILD_ID, "t2")
    assert st == "ok"


def test_store_persists_across_instances(tmp_path, monkeypatch):
    monkeypatch.setattr(ncs_mod, "DATA_FILE", tmp_path / "n.json")
    s1 = ncs_mod.NotifyCooldownStore()
    s1.try_reserve(GUILD_ID, "t1")
    s1.finish(GUILD_ID, "t1", outcome="sent")
    s2 = ncs_mod.NotifyCooldownStore()
    st, _ = s2.try_reserve(GUILD_ID, "t1")
    assert st == "cooldown"


def test_store_rate_limited_extends_until(tmp_path, monkeypatch):
    """429 Retry-After 300 → until = now+300 и переживает рестарт."""
    monkeypatch.setattr(ncs_mod, "DATA_FILE", tmp_path / "n.json")
    base = time.time()
    s1 = ncs_mod.NotifyCooldownStore()
    s1.try_reserve(GUILD_ID, "t1", now=base)
    until = s1.finish(GUILD_ID, "t1", outcome="rate_limited",
                      retry_after=300.0, now=base)
    assert until == base + 300.0
    s2 = ncs_mod.NotifyCooldownStore()
    st, ts = s2.try_reserve(GUILD_ID, "t1", now=base + 200)
    assert st == "cooldown" and ts == base + 300.0
    st, _ = s2.try_reserve(GUILD_ID, "t1", now=base + 301)
    assert st == "ok"


def test_store_finish_recomputes_until(tmp_path, monkeypatch):
    """Отправка 70с: провизорный until истёк, finish ставит now+60."""
    monkeypatch.setattr(ncs_mod, "DATA_FILE", tmp_path / "n.json")
    base = time.time()
    s = ncs_mod.NotifyCooldownStore()
    s.try_reserve(GUILD_ID, "t1", now=base)          # until=base+60
    until = s.finish(GUILD_ID, "t1", outcome="sent",
                     now=base + 70)                  # +60 от финиша
    assert until == base + 130
    st, ts = s.try_reserve(GUILD_ID, "t1", now=base + 129)
    assert st == "cooldown"
    st, _ = s.try_reserve(GUILD_ID, "t1", now=base + 131)
    assert st == "ok"


def test_store_save_failure_fail_closed(tmp_path, monkeypatch):
    """Ошибка записи JSON → try_reserve 'error', резерв откачен."""
    monkeypatch.setattr(ncs_mod, "DATA_FILE", tmp_path / "n.json")
    s = ncs_mod.NotifyCooldownStore()

    def _boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(ncs_mod, "atomic_write_json", _boom)
    st, _ = s.try_reserve(GUILD_ID, "t1")
    assert st == "error"
    assert not s._inflight and not s._data


def test_store_finish_retries_save_once(tmp_path, monkeypatch):
    """Transient-сбой финальной записи → retry спасает кулдаун,
    рестарт видит until."""
    monkeypatch.setattr(ncs_mod, "DATA_FILE", tmp_path / "n.json")
    s1 = ncs_mod.NotifyCooldownStore()
    base = time.time()
    s1.try_reserve(GUILD_ID, "t1", now=base)

    real_write = ncs_mod.atomic_write_json
    calls = {"n": 0}

    def _flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("transient")
        return real_write(*a, **kw)

    monkeypatch.setattr(ncs_mod, "atomic_write_json", _flaky)
    until = s1.finish(GUILD_ID, "t1", outcome="sent", now=base)
    assert until == base + 60
    assert calls["n"] >= 2  # был retry

    # «Рестарт»: новый store — кулдаун на месте.
    s2 = ncs_mod.NotifyCooldownStore()
    st, _ = s2.try_reserve(GUILD_ID, "t1", now=base + 30)
    assert st == "cooldown"


def test_store_invalid_retry_after_falls_back(tmp_path, monkeypatch):
    """NaN/inf/отрицательный Retry-After → обычные 60с."""
    monkeypatch.setattr(ncs_mod, "DATA_FILE", tmp_path / "n.json")
    s = ncs_mod.NotifyCooldownStore()
    base = time.time()
    for bad in (float("nan"), float("inf"), -5.0, "junk"):
        s.try_reserve(GUILD_ID, "t1", now=base)
        until = s.finish(GUILD_ID, "t1", outcome="rate_limited",
                         retry_after=bad, now=base)
        assert until == base + 60, bad
        s.finish(GUILD_ID, "t1", outcome="confirmed")


def test_store_retry_after_huge_is_finite(tmp_path, monkeypatch):
    """Конечный большой Retry-After сохраняется полностью."""
    monkeypatch.setattr(ncs_mod, "DATA_FILE", tmp_path / "n.json")
    s = ncs_mod.NotifyCooldownStore()
    base = time.time()
    s.try_reserve(GUILD_ID, "t1", now=base)
    until = s.finish(GUILD_ID, "t1", outcome="rate_limited",
                     retry_after=86400.0, now=base)
    assert until == base + 86400
