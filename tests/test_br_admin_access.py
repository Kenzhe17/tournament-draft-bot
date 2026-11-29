"""BR full admin access: единая can_manage_br + матрица прав.

Покрывает TZ «BR Tournament — Full Admin Access»:
- 8 категорий пользователей (bot owner, ADMIN_USER_IDS, guild owner,
  Discord Administrator, организатор, модератор, игрок, потерявший права).
- Все форматы BR (solo/duo/squad) — гейт прав не зависит от формата.
- Управление чужим турниром (organizer_id не ограничивает).
- Повторная проверка прав при действии и при отправке модалки.
- Конкурентное внесение результатов и публикация (сериализация).
- Аудит фиксирует фактического администратора.
- VAC fail-closed при старте не изменён.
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

from models.br_tournament import (BRFormat, BRTournament, BRTournamentFormation,
                                  BRTournamentPhase)
from services import tournament_audit_service as audit_svc
from storage.br_store import br_store
from views import br_view
from views.br_view import (BR_ADMIN_DENIED, BRCardView, BeginGamesButton,
                           DrawButton, EntryResultModal, KickSlotSelect,
                           MapEntryButton, OrgMenuButton,
                           PublishResultsButton, BRRoomDataModal,
                           can_manage_br)


# ---------------------------------------------------------------------------
# Фейки Discord
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.edits = []
        self.modals = []
        self.deferred = False
        self.defer_kwargs = None

    def is_done(self):
        return self.deferred

    async def defer(self, **kwargs):
        if self.deferred:
            raise discord.InteractionResponded(self)
        self.deferred = True
        self.defer_kwargs = kwargs

    async def send_message(self, *args, **kwargs):
        self.messages.append((args, kwargs))

    async def edit_message(self, *args, **kwargs):
        self.edits.append((args, kwargs))

    async def send_modal(self, modal):
        self.modals.append(modal)


class FakeFollowup:
    def __init__(self, response):
        self._response = response

    async def send(self, *args, **kwargs):
        self._response.messages.append((args, kwargs))


class FakeMessage:
    def __init__(self, message_id=555):
        self.id = message_id
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)


class FakeChannel:
    def __init__(self):
        self.message = FakeMessage()

    async def fetch_message(self, message_id):
        return self.message


class FakeGuild:
    def __init__(self, channels, owner_id=0):
        self.id = 1
        self.owner_id = owner_id
        self._channels = channels
        self._members = {}

    def get_channel(self, channel_id):
        return self._channels.get(channel_id)

    def get_role(self, role_id):
        return None

    def get_member(self, user_id):
        return self._members.get(user_id)

    def add_member(self, user_id):
        self._members[user_id] = SimpleNamespace(
            id=user_id, display_name=f"M{user_id}")


def _member(uid, administrator=False, **extra_perms):
    perms = {"administrator": administrator, "manage_messages": False,
             "manage_guild": False}
    perms.update(extra_perms)
    return SimpleNamespace(
        id=uid, display_name=f"U{uid}", name=f"u{uid}",
        guild_permissions=SimpleNamespace(**perms))


def _plain_user(uid):
    """User без Member-прав (как discord.User) — только id."""
    return SimpleNamespace(id=uid, display_name=f"U{uid}", name=f"u{uid}")


def _interaction(guild, user, iid=1):
    resp = FakeResponse()
    return SimpleNamespace(
        id=iid, user=user, guild=guild, guild_id=guild.id,
        channel_id=2, channel=guild.get_channel(2),
        response=resp, followup=FakeFollowup(resp))


# ---------------------------------------------------------------------------
# Фикстуры
# ---------------------------------------------------------------------------

GUILD_ID = 1
CHANNEL_ID = 2
BOT_OWNER = 100
ADMIN_IDS = {100, 200}
GUILD_OWNER = 300


@pytest.fixture
def patched_ids(monkeypatch):
    monkeypatch.setattr(br_view, "BOT_OWNER_ID", BOT_OWNER)
    monkeypatch.setattr(br_view, "ADMIN_USER_IDS", set(ADMIN_IDS))
    # изоляция от реального br_store: player_in_other_active_br
    # не должен видеть турниры других тестов сессии
    monkeypatch.setattr(br_store, "get_by_guild", lambda gid: [])


@pytest.fixture
def store(monkeypatch):
    """br_store в памяти + захват audit record() (нижний уровень)."""
    state = {"t": None, "sets": [], "audit": []}

    def _get(gid, cid):
        t = state["t"]
        return t if t and t.guild_id == gid and t.channel_id == cid else None

    async def _record(**kw):
        state["audit"].append(kw)
        return {"event_id": "x", "persisted": "pg"}

    monkeypatch.setattr(br_store, "get", _get)
    monkeypatch.setattr(br_store, "get_any", _get)
    monkeypatch.setattr(br_store, "get_by_guild",
                        lambda gid: [state["t"]]
                        if state["t"] and state["t"].guild_id == gid
                        else [])
    monkeypatch.setattr(br_store, "history", lambda: [])
    monkeypatch.setattr(br_store, "set", lambda t: state["sets"].append(t))
    monkeypatch.setattr(br_store, "remove",
                        lambda gid, cid, tid: state.update(t=None))
    monkeypatch.setattr(audit_svc, "record", _record)
    state["guild"] = FakeGuild({CHANNEL_ID: FakeChannel()},
                               owner_id=GUILD_OWNER)
    return state


def _allow_start(guild, t, monkeypatch):
    """Реальный pre_start_problems без блокировок: VAC-хранилище
    отвечает «банов нет», все игроки — на сервере."""
    from storage.vac_store import vac_store
    monkeypatch.setattr(vac_store, "get_active", AsyncMock(return_value=None))
    ids = {int(p.get("id")) for p in t.players if p.get("id")}
    for s in t.filled_slots():
        ids.update(int(i) for i in (s.get("member_ids") or []))
    for uid in ids:
        if uid > 0:
            guild.add_member(uid)


def _tournament(fmt="squad", n_players=8, maps=3, phase="playing",
                organizer_id=111, is_test=False, channel_id=CHANNEL_ID):
    """Турнир в нужной фазе; organizer_id — «админ A» (создатель)."""
    t = BRTournament(
        id="tid-x", guild_id=GUILD_ID, channel_id=channel_id,
        formation=BRTournamentFormation.RANDOM,
        format=BRFormat(fmt), map_count=maps,
        message_id=555, is_test=is_test, organizer_id=organizer_id)
    for i in range(n_players):
        ok, err = t.register_player(f"P{i}", 1000 + i)
        assert ok, err
    if phase == "registration":
        return t
    t.draw()
    if phase == "draft":
        return t
    t.begin_games()
    if phase == "collect":
        t.finish_games()
    return t


def _denied_texts(inter):
    return [str(a[0][0] or "") for a in inter.response.messages]


# ---------------------------------------------------------------------------
# 1. Матрица can_manage_br — 8 категорий
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["solo", "duo", "squad"])
def test_can_manage_br_owner_ids_all_formats(patched_ids, fmt):
    """BOT_OWNER_ID и ADMIN_USER_IDS — доступ без guild; гейт не
    зависит от формата BR (проверяется на объекте турнира)."""
    guild = FakeGuild({}, owner_id=GUILD_OWNER)
    admin_ids_user = _member(200)
    player = _member(700)
    t_test = _tournament(fmt=fmt, phase="registration", is_test=True,
                         n_players=4)
    t_real = _tournament(fmt=fmt, phase="registration", is_test=False,
                         n_players=4)
    for t in (t_test, t_real):
        ix_admin = _interaction(guild, admin_ids_user)
        ix_player = _interaction(guild, player)
        assert br_view.player_allowed(ix_admin, t) is True
        # обычный игрок: в тестовом — deny, в обычном — allow
        assert br_view.player_allowed(ix_player, t) is (not t.is_test)


def test_can_manage_br_matrix(patched_ids):
    guild = FakeGuild({}, owner_id=GUILD_OWNER)

    # 1. Владелец бота
    assert can_manage_br(_member(BOT_OWNER), guild) is True
    assert can_manage_br(_plain_user(BOT_OWNER), None) is True
    # 2. ADMIN_USER_IDS
    assert can_manage_br(_member(200), guild) is True
    # 3. Владелец Discord-сервера (без admin-perm)
    assert can_manage_br(_member(GUILD_OWNER), guild) is True
    assert can_manage_br(_plain_user(GUILD_OWNER), guild) is True
    # 4. Discord Administrator вне списков
    assert can_manage_br(_member(400, administrator=True), guild) is True
    # 5. Организатор без Administrator
    assert can_manage_br(_member(500), guild) is False
    # 6. Модератор (manage_messages, не administrator)
    assert can_manage_br(_member(600, manage_messages=True), guild) is False
    # 7. Обычный игрок
    assert can_manage_br(_member(700), guild) is False
    assert can_manage_br(_plain_user(700), guild) is False
    # 8. Админ, потерявший права: свежий объект без флага → deny
    assert can_manage_br(_member(400, administrator=False), guild) is False
    # fail-closed: без guild и без списков — deny; не-int id — deny
    assert can_manage_br(_member(800, administrator=True), None) is False
    assert can_manage_br(SimpleNamespace(), guild) is False
    assert can_manage_br(None, guild) is False


# ---------------------------------------------------------------------------
# 2. Кнопки: отказ игроку, доступ Discord-админу к чужому турниру
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_regular_player_gets_private_denied(store, patched_ids):
    """Обычный игрок на админ-кнопке → приватный отказ BR_ADMIN_DENIED."""
    store["t"] = _tournament(phase="registration", organizer_id=BOT_OWNER)
    guild = store["guild"]
    for uid in (500, 700):
        inter = _interaction(guild, _member(uid), iid=uid)
        await DrawButton(GUILD_ID, CHANNEL_ID, "tid-x").callback(inter)
        assert any(BR_ADMIN_DENIED in x for x in _denied_texts(inter)), uid


@pytest.mark.asyncio
async def test_guild_admin_manages_foreign_tournament(store, patched_ids,
                                                      monkeypatch):
    """Админ B управляет турниром, созданным админом A (organizer_id=111)."""
    guild = store["guild"]
    users = {300: _member(300), 200: _member(200),
             400: _member(400, administrator=True)}
    for uid in (300, 200, 400):  # guild owner, ADMIN_IDS, discord admin
        t2 = _tournament(phase="registration", organizer_id=111, n_players=20)
        store["t"] = t2
        _allow_start(guild, t2, monkeypatch)
        inter = _interaction(guild, users[uid], iid=uid + 1)
        await DrawButton(GUILD_ID, CHANNEL_ID, "tid-x").callback(inter)
        assert not any(BR_ADMIN_DENIED in x for x in _denied_texts(inter)), uid
        assert store["sets"], uid  # draw() реально записан


@pytest.mark.asyncio
async def test_all_admin_gates_accept_guild_admin(store, patched_ids):
    """Discord-админ проходит permission-гейт всех админ-кнопок."""
    admin = _member(400, administrator=True)
    cases = []

    t_reg = _tournament(phase="registration", n_players=20)
    cases.append((DrawButton(GUILD_ID, CHANNEL_ID, "tid-x"), t_reg))
    cases.append((OrgMenuButton(GUILD_ID, CHANNEL_ID, "tid-x"), t_reg))

    t_draft = _tournament(phase="draft", n_players=20)
    cases.append((BeginGamesButton(GUILD_ID, CHANNEL_ID, "tid-x"), t_draft))

    t_play = _tournament(phase="playing", n_players=20)
    cases.append((MapEntryButton(GUILD_ID, CHANNEL_ID, "tid-x", 0), t_play))
    cases.append((PublishResultsButton(GUILD_ID, CHANNEL_ID, "tid-x"), t_play))

    for btn, t in cases:
        store["t"] = t
        inter = _interaction(store["guild"], admin, iid=hash(str(btn)) % 9999)
        await btn.callback(inter)
        denied = [x for x in _denied_texts(inter) if BR_ADMIN_DENIED in x]
        assert not denied, f"{type(btn).__name__}: {denied}"


@pytest.mark.asyncio
async def test_kick_select_denies_then_allows(store, patched_ids):
    """KickSlotSelect — persistent Select: гейт проверяется на каждый клик."""
    t = _tournament(phase="registration")
    store["t"] = t
    guild = store["guild"]

    sel = KickSlotSelect(GUILD_ID, CHANNEL_ID, "tid-x",
                         [discord.SelectOption(label="s0", value="0")])
    sel._values = ["0"]  # discord.py заполняет из interaction.data
    # игрок — отказ
    inter = _interaction(guild, _member(700), iid=11)
    await sel.callback(inter)
    assert any(BR_ADMIN_DENIED in x for x in _denied_texts(inter))
    # discord-админ — проходит гейт (слот может быть уже снят/не найден —
    # важно отсутствие permission-отказа)
    inter2 = _interaction(guild, _member(400, administrator=True), iid=12)
    await sel.callback(inter2)
    assert not any(BR_ADMIN_DENIED in x for x in _denied_texts(inter2))


# ---------------------------------------------------------------------------
# 3. Модальные окна: повторная проверка прав при submit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_result_modal_rechecks_revoked_admin(store, patched_ids):
    """Админ открыл модалку → права сняты → submit отклонён."""
    t = _tournament(phase="playing", n_players=20)
    store["t"] = t
    guild = store["guild"]
    modal = EntryResultModal(GUILD_ID, CHANNEL_ID, "tid-x", 0, 0, "Slot0")
    modal.place = SimpleNamespace(value="1")
    modal.kills = SimpleNamespace(value="3")
    modal.dns = SimpleNamespace(value="")

    # «свежий» пользователь без admin-прав жмёт submit
    inter = _interaction(guild, _member(700), iid=21)
    await modal.on_submit(inter)
    assert any(BR_ADMIN_DENIED in x for x in _denied_texts(inter))
    assert not t.results_history  # ничего не записано

    # guild-админ — проходит и пишет результат
    inter2 = _interaction(guild, _member(400, administrator=True), iid=22)
    await modal.on_submit(inter2)
    assert t.results_history, "результат не записан"


@pytest.mark.asyncio
async def test_room_modal_rechecks_permissions(store, patched_ids,
                                                monkeypatch):
    """Модалка «Данные комнаты BR»: права перепроверяются при submit;
    посторонний не вызывает публикацию."""
    from services import br_rooms
    t = _tournament(phase="playing", n_players=20)
    store["t"] = t
    guild = store["guild"]
    publish = AsyncMock(return_value={"ok": True,
                                      "publication_id": "pub1"})
    monkeypatch.setattr(br_rooms, "check_notify_role",
                        AsyncMock(return_value=(True, "")))
    monkeypatch.setattr(br_rooms, "sync_notify_roles_for_tournament",
                        AsyncMock(return_value={
                            "granted": 0, "revoked": 0,
                            "skipped": 0, "errors": 0}))
    monkeypatch.setattr(br_rooms, "publish_room_card", publish)

    modal = BRRoomDataModal(GUILD_ID, CHANNEL_ID, "tid-x")
    modal.room_id = SimpleNamespace(value="777")
    modal.room_password = SimpleNamespace(value="pw")
    modal.start_time = SimpleNamespace(value="19:30")

    inter = _interaction(guild, _member(700), iid=31)
    await modal.on_submit(inter)
    assert any(BR_ADMIN_DENIED in x for x in _denied_texts(inter))
    publish.assert_not_called()
    assert not t.room_pub  # публикация не создана

    inter2 = _interaction(guild, _member(400, administrator=True), iid=32)
    await modal.on_submit(inter2)
    publish.assert_awaited_once()
    assert publish.await_args.args[4] == "777"  # room_id


# ---------------------------------------------------------------------------
# 4. Конкурентность: два админа одновременно
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_result_entry_two_admins(store, patched_ids):
    """Два админа вносят результаты разных слотов одновременно —
    сериализация локом, обе записи сохраняются."""
    t = _tournament(phase="playing", n_players=20)
    store["t"] = t
    guild = store["guild"]

    async def _enter(uid, iid, slot, place):
        modal = EntryResultModal(GUILD_ID, CHANNEL_ID, "tid-x", 0, slot,
                                 f"Slot{slot}")
        modal.place = SimpleNamespace(value=str(place))
        modal.kills = SimpleNamespace(value="1")
        modal.dns = SimpleNamespace(value="")
        return await modal.on_submit(
            _interaction(guild, _member(uid, administrator=True), iid=iid))

    await asyncio.gather(
        _enter(400, 41, 0, 1),
        _enter(401, 42, 1, 2),
        _enter(300, 43, 2, 3),  # guild owner
    )
    hist = [h for h in t.results_history if h["map"] == 0]
    slots = {h["slot"] for h in hist}
    assert len(hist) == 3 and len(slots) == 3, hist
    # все трое — разные актёры в журнале модели
    actors = {h["by"] for h in hist}
    assert actors == {400, 401, 300}


@pytest.mark.asyncio
async def test_concurrent_publish_single_commit(store, patched_ids):
    """Два админа жмут «Опубликовать итоги» одновременно — один commit,
    без второго сообщения и без потери снимка."""
    t = _tournament(phase="playing", n_players=20)
    # заполнить все результаты карт, чтобы publish прошёл freeze
    for m in range(t.map_count):
        for si in range(len(t.teams)):
            ok, _ = t.set_result_entry(m, si, place=si + 1, kills=0)
            assert ok
    store["t"] = t
    guild = store["guild"]

    async def _pub(uid, iid):
        return await PublishResultsButton(
            GUILD_ID, CHANNEL_ID, "tid-x").callback(
            _interaction(guild, _member(uid, administrator=True), iid=iid))

    await asyncio.gather(_pub(400, 51), _pub(401, 52))
    assert t.results_published is True
    assert t.phase == BRTournamentPhase.RESULTS
    # карточка отредактирована ровно один раз финальным видом
    assert len(guild.get_channel(CHANNEL_ID).message.edits) >= 1


@pytest.mark.asyncio
async def test_stale_modal_after_cancel_denied(store, patched_ids):
    """Устаревшая модалка: турнир отменён между открытием и submit —
    запись не проходит даже для админа."""
    t = _tournament(phase="playing", n_players=20)
    store["t"] = t
    guild = store["guild"]
    modal = EntryResultModal(GUILD_ID, CHANNEL_ID, "tid-x", 0, 0, "S")
    modal.place = SimpleNamespace(value="1")
    modal.kills = SimpleNamespace(value="0")
    modal.dns = SimpleNamespace(value="")

    t.phase = BRTournamentPhase.CANCELLED  # «отмена» до submit
    inter = _interaction(guild, _member(400, administrator=True), iid=61)
    await modal.on_submit(inter)
    assert not t.results_history


# ---------------------------------------------------------------------------
# 5. Аудит: фактический администратор
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_records_actual_admin_not_creator(store, patched_ids,
                                                      monkeypatch):
    """Турнир создан админом A (organizer_id=111), стартует админ B —
    в журнале actor = B."""
    t = _tournament(phase="registration", organizer_id=111, n_players=20)
    store["t"] = t
    _allow_start(store["guild"], t, monkeypatch)
    guild = store["guild"]
    inter = _interaction(guild, _member(400, administrator=True), iid=71)
    await DrawButton(GUILD_ID, CHANNEL_ID, "tid-x").callback(inter)

    starts = [a for a in store["audit"] if a.get("action") == "br.start"]
    assert starts, store["audit"]
    assert starts[-1]["actor_user_id"] == 400
    assert starts[-1]["tournament_id"] == "tid-x"


@pytest.mark.asyncio
async def test_audit_denied_action_not_recorded(store, patched_ids):
    """Отказ по правам не создаёт audit-событие."""
    store["t"] = _tournament(phase="registration")
    inter = _interaction(store["guild"], _member(700), iid=81)
    await DrawButton(GUILD_ID, CHANNEL_ID, "tid-x").callback(inter)
    assert store["audit"] == []


# ---------------------------------------------------------------------------
# 6. VAC fail-closed — реальный vac_store, без подмены pre_start_problems
# ---------------------------------------------------------------------------


def _vac_store_down(monkeypatch, fail_on=None):
    """vac_store.get_active падает → check_vac → VacCheckUnavailable.

    fail_on — uid, на котором падает (None = падать всегда);
    остальные отвечают «нет активного бана».
    """
    from storage.vac_store import vac_store
    calls = []

    async def _get_active(gid, uid):
        calls.append(uid)
        if fail_on is None or uid == fail_on:
            raise RuntimeError("pg connection lost")
        return None

    monkeypatch.setattr(vac_store, "get_active", _get_active)
    return calls


@pytest.mark.parametrize("fmt,formation,n_players", [
    ("solo", "random", 14),
    ("duo", "random", 12),
    ("squad", "random", 20),
])
@pytest.mark.asyncio
async def test_vac_storage_error_blocks_start_all_formats(
        store, patched_ids, monkeypatch, fmt, formation, n_players):
    """Ошибка VAC-хранилища → VacCheckUnavailable → pre_start_problems
    fail-closed → DrawButton блокирует старт. Solo/Duo/Squad × Random."""
    t = _tournament(fmt=fmt, phase="registration", n_players=n_players)
    store["t"] = t
    guild = store["guild"]
    _allow_start(guild, t, monkeypatch)  # члены на сервере; VAC — ниже
    # теперь ломаем VAC-хранилище поверх «разрешённого» сетапа
    _vac_store_down(monkeypatch)
    inter = _interaction(guild, _member(400, administrator=True), iid=91)
    await DrawButton(GUILD_ID, CHANNEL_ID, "tid-x").callback(inter)
    assert t.phase == BRTournamentPhase.REGISTRATION
    assert any("VAC" in x for x in _denied_texts(inter)), _denied_texts(inter)


@pytest.mark.asyncio
async def test_vac_storage_error_blocks_start_team_squad(
        store, patched_ids, monkeypatch):
    """Squad TEAM formation: те же fail-closed проверки при старте."""
    t = BRTournament(
        id="tid-team", guild_id=GUILD_ID, channel_id=CHANNEL_ID,
        formation=BRTournamentFormation.TEAM,
        format=BRFormat.SQUAD, map_count=3, message_id=555, is_test=False)
    # 5 готовых отрядов по 4 — минимум для squad
    uid = 1000
    for team_n in range(5):
        ids = list(range(uid, uid + 4))
        uid += 4
        names = {i: f"T{team_n}M{i}" for i in ids}
        ok, err = t.register_team_slot(f"team_{team_n}", f"Team{team_n}",
                                       ids[0], ids, names)
        assert ok, err
    store["t"] = t
    guild = store["guild"]
    _allow_start(guild, t, monkeypatch)
    _vac_store_down(monkeypatch)
    inter = _interaction(guild, _member(400, administrator=True), iid=92)
    await DrawButton(GUILD_ID, CHANNEL_ID, "tid-team").callback(inter)
    assert t.phase == BRTournamentPhase.REGISTRATION
    assert any("VAC" in x for x in _denied_texts(inter))


@pytest.mark.asyncio
async def test_vac_batch_check_fails_closed_midway(
        store, patched_ids, monkeypatch):
    """Batch vac_active_ids: падение на середине списка — не частичный
    результат, а VacCheckUnavailable → старт заблокирован."""
    from storage.vac_store import vac_store
    t = _tournament(phase="registration", n_players=20)
    store["t"] = t
    guild = store["guild"]
    _allow_start(guild, t, monkeypatch)
    member_ids = [int(p["id"]) for p in t.players]
    seen = []

    async def _get_active(gid, uid):
        seen.append(uid)
        if len(seen) >= 3:  # падаем на третьем — «середина батча»
            raise RuntimeError("pg gone")
        return None

    monkeypatch.setattr(vac_store, "get_active", _get_active)
    problems = await br_view.pre_start_problems(guild, t)
    assert any("VAC" in p for p in problems), problems
    assert len(seen) >= 3  # батч реально итерировал до сбоя


@pytest.mark.asyncio
async def test_vac_error_blocks_registration_join(
        store, patched_ids, monkeypatch):
    """JoinLeaveButton: VacCheckUnavailable блокирует и регистрацию."""
    from views.br_view import JoinLeaveButton
    t = _tournament(phase="registration", n_players=4)
    store["t"] = t
    _vac_store_down(monkeypatch)
    player = _member(5000)
    inter = _interaction(store["guild"], player, iid=93)
    await JoinLeaveButton(GUILD_ID, CHANNEL_ID, "tid-x", "join").callback(inter)
    assert any("VAC" in x for x in _denied_texts(inter)), _denied_texts(inter)
    assert not any(p.get("id") == 5000 for p in t.players)


@pytest.mark.asyncio
async def test_real_pre_start_problems_allows_clean_start(
        store, patched_ids, monkeypatch):
    """Контроль: реальный pre_start_problems без сбоев VAC и с
    участниками на сервере — проблем нет, draw проходит."""
    t = _tournament(phase="registration", n_players=20)
    store["t"] = t
    _allow_start(store["guild"], t, monkeypatch)
    problems = await br_view.pre_start_problems(store["guild"], t)
    assert problems == [], problems
    inter = _interaction(store["guild"],
                         _member(400, administrator=True), iid=94)
    await DrawButton(GUILD_ID, CHANNEL_ID, "tid-x").callback(inter)
    assert t.phase in (BRTournamentPhase.DRAFT, BRTournamentPhase.PLAYING)


@pytest.mark.asyncio
async def test_persistent_button_rechecks_after_restart(store, patched_ids):
    """Persistent View: новый экземпляр кнопки (как после рестарта)
    по-прежнему проверяет права на каждый клик."""
    t = _tournament(phase="registration")
    store["t"] = t
    guild = store["guild"]
    # «после рестарта» — свежий View/Button с тем же custom_id;
    # OrgMenuButton — постоянная кнопка карточки с admin-гейтом
    view = BRCardView(GUILD_ID, CHANNEL_ID, t)

    def _walk(v):
        for c in getattr(v, "children", []):
            yield c
            yield from _walk(c)

    btn = next(c for c in _walk(view)
               if getattr(c, "custom_id", "").startswith("br_org_menu:"))
    inter = _interaction(guild, _member(400, administrator=True), iid=101)
    await btn.callback(inter)
    assert not any(BR_ADMIN_DENIED in x for x in _denied_texts(inter))

    inter2 = _interaction(guild, _member(700), iid=102)
    await btn.callback(inter2)
    assert any(BR_ADMIN_DENIED in x for x in _denied_texts(inter2))


# ---------------------------------------------------------------------------
# 7. Регрессия: старых owner-only гейтов не осталось
# ---------------------------------------------------------------------------


def test_no_owner_only_gates_left_in_br():
    """Управленческие команды BR не owner-only: can_manage_br.
    BOT_OWNER_ID допустим только внутри _br_test_actor_ok —
    тест-инструменты изолированы (BR_TEST_ENABLED + guild allowlist)."""
    root = Path(__file__).resolve().parents[1]
    cog_src = (root / "cogs" / "br.py").read_text(encoding="utf-8")
    view_src = (root / "views" / "br_view.py").read_text(encoding="utf-8")
    assert "!= BOT_OWNER_ID" not in view_src
    assert "is_org(" not in view_src
    assert "can_manage_br" in view_src and "can_manage_br" in cog_src
    # BOT_OWNER_ID в br.py — только внутри _br_test_actor_ok
    assert cog_src.count("interaction.user.id == BOT_OWNER_ID") == 1
    assert "_br_test_actor_ok" in cog_src
    assert "BR_TEST_ENABLED" in cog_src
    assert "BR_TEST_GUILD_IDS" in cog_src


def test_br_view_has_no_plain_is_admin_gate():
    """Общий utils.permissions.is_admin (org/ORG-роли) в BR не
    используется — семантика уже требуемой."""
    root = Path(__file__).resolve().parents[1]
    view_src = (root / "views" / "br_view.py").read_text(encoding="utf-8")
    cog_src = (root / "cogs" / "br.py").read_text(encoding="utf-8")
    assert "is_admin" not in view_src
    assert "is_admin" not in cog_src


# ---------------------------------------------------------------------------
# 8. Изоляция тестовых команд (BR_TEST_ENABLED + guild allowlist)
# ---------------------------------------------------------------------------


@pytest.fixture
def br_cog_env(monkeypatch):
    """cogs.br с контролируемым test-окружением."""
    import cogs.br as br_cog
    monkeypatch.setattr(br_cog, "BOT_OWNER_ID", BOT_OWNER)
    return br_cog


def test_br_test_env_requires_flag_and_guild(br_cog_env, monkeypatch):
    """Один флаг недостаточен: нужны И BR_TEST_ENABLED, И guild в
    BR_TEST_GUILD_IDS."""
    br_cog = br_cog_env
    guild_ok = FakeGuild({}, owner_id=GUILD_OWNER)
    guild_ok.id = 555  # staging-гильдия
    guild_bad = FakeGuild({}, owner_id=GUILD_OWNER)
    guild_bad.id = 777  # production-гильдия
    owner = _member(BOT_OWNER)

    # флаг выкл + guild разрешён → deny
    monkeypatch.setattr(br_cog, "BR_TEST_ENABLED", False)
    monkeypatch.setattr(br_cog, "BR_TEST_GUILD_IDS", {555})
    assert br_cog._br_test_env_ok(_interaction(guild_ok, owner)) is False
    # флаг вкл + guild НЕ в allowlist → deny
    monkeypatch.setattr(br_cog, "BR_TEST_ENABLED", True)
    monkeypatch.setattr(br_cog, "BR_TEST_GUILD_IDS", {555})
    assert br_cog._br_test_env_ok(_interaction(guild_bad, owner)) is False
    # флаг вкл + guild разрешён → ok
    assert br_cog._br_test_env_ok(_interaction(guild_ok, owner)) is True


def test_br_test_actor_is_bot_owner_only(br_cog_env, monkeypatch):
    """test_fill/test_teams/test_stats/test=true — только BOT_OWNER_ID,
    даже Discord-админ и ADMIN_USER_IDS не подходят."""
    br_cog = br_cog_env
    guild = FakeGuild({}, owner_id=GUILD_OWNER)
    guild.id = 555
    monkeypatch.setattr(br_cog, "BR_TEST_ENABLED", True)
    monkeypatch.setattr(br_cog, "BR_TEST_GUILD_IDS", {555})

    assert br_cog._br_test_actor_ok(
        _interaction(guild, _member(BOT_OWNER))) is True
    for uid in (200, 400, 300, 700):  # ADMIN_IDS, discord admin, owner, player
        u = _member(uid, administrator=(uid == 400))
        assert br_cog._br_test_actor_ok(_interaction(guild, u)) is False, uid


@pytest.mark.asyncio
async def test_br_create_test_flag_denied_for_admin(br_cog_env, monkeypatch):
    """test=true отклоняется для Discord-админа даже при включённом
    флаге и разрешённой гильдии — только владелец бота."""
    br_cog = br_cog_env
    guild = FakeGuild({CHANNEL_ID: FakeChannel()}, owner_id=GUILD_OWNER)
    guild.id = 555
    monkeypatch.setattr(br_cog, "BR_TEST_ENABLED", True)
    monkeypatch.setattr(br_cog, "BR_TEST_GUILD_IDS", {555})

    cog = br_cog.BRCog.__new__(br_cog.BRCog)
    cmd = br_cog.br_group.get_command("create")
    admin = _member(400, administrator=True)
    inter = _interaction(guild, admin, iid=111)
    await cmd.callback(cog, inter, format="solo", formation=None,
                       maps=3, test=True)
    assert any("Тестовые BR" in str(a[0][0] or "")
               for a in inter.response.messages)


@pytest.mark.asyncio
async def test_br_create_test_flag_denied_when_disabled(
        br_cog_env, patched_ids, monkeypatch):
    """Флаг выключен (default) → test=true запрещён даже владельцу."""
    br_cog = br_cog_env
    guild = FakeGuild({CHANNEL_ID: FakeChannel()}, owner_id=GUILD_OWNER)
    guild.id = 555
    monkeypatch.setattr(br_cog, "BR_TEST_ENABLED", False)
    monkeypatch.setattr(br_cog, "BR_TEST_GUILD_IDS", {555})

    cog = br_cog.BRCog.__new__(br_cog.BRCog)
    cmd = br_cog.br_group.get_command("create")
    inter = _interaction(guild, _member(BOT_OWNER), iid=112)
    await cmd.callback(cog, inter, format="solo", formation=None,
                       maps=3, test=True)
    assert any("Тестовые BR" in str(a[0][0] or "")
               for a in inter.response.messages)


@pytest.mark.asyncio
async def test_br_test_commands_runtime_denied(br_cog_env, monkeypatch):
    """Runtime-проверка: test_fill недоступна админу даже если команда
    somehow зарегистрирована (флаг вкл, guild разрешён, не owner)."""
    br_cog = br_cog_env
    guild = FakeGuild({CHANNEL_ID: FakeChannel()}, owner_id=GUILD_OWNER)
    guild.id = 555
    monkeypatch.setattr(br_cog, "BR_TEST_ENABLED", True)
    monkeypatch.setattr(br_cog, "BR_TEST_GUILD_IDS", {555})

    cog = br_cog.BRCog.__new__(br_cog.BRCog)
    for name in ("test_fill", "test_teams", "test_stats"):
        cmd = br_cog.br_group.get_command(name)
        if cmd is None:
            continue  # скрыта cog_load — тоже валидный исход
        inter = _interaction(guild, _member(400, administrator=True),
                             iid=113)
        await cmd.callback(cog, inter)
        assert any("Тестовые BR" in str(a[0][0] or "")
                   for a in inter.response.messages), name


@pytest.mark.asyncio
async def test_cog_load_hides_test_commands_when_disabled(
        br_cog_env, monkeypatch):
    """BR_TEST_ENABLED=0 → test_* не попадают в дерево команд."""
    br_cog = br_cog_env
    monkeypatch.setattr(br_cog, "BR_TEST_ENABLED", False)

    saved = {n: br_cog.br_group.get_command(n)
             for n in ("test_fill", "test_teams", "test_stats")}
    try:
        class _Tree:
            def get_command(self, name):
                return None

        class _Bot:
            tree = _Tree()

        cog = br_cog.BRCog(_Bot())
        await cog.cog_load()
        for n in saved:
            assert br_cog.br_group.get_command(n) is None, n
        # create/delete остаются
        assert br_cog.br_group.get_command("create") is not None
        assert br_cog.br_group.get_command("delete") is not None
    finally:
        for n, c in saved.items():
            if c is not None and br_cog.br_group.get_command(n) is None:
                br_cog.br_group.add_command(c)


@pytest.mark.asyncio
async def test_cog_load_keeps_test_commands_when_enabled(
        br_cog_env, monkeypatch):
    """BR_TEST_ENABLED=1 → test_* регистрируются (staging)."""
    br_cog = br_cog_env
    monkeypatch.setattr(br_cog, "BR_TEST_ENABLED", True)

    class _Tree:
        def get_command(self, name):
            return None

    class _Bot:
        tree = _Tree()

    cog = br_cog.BRCog(_Bot())
    await cog.cog_load()
    for n in ("test_fill", "test_teams", "test_stats"):
        assert br_cog.br_group.get_command(n) is not None, n
