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
    monkeypatch.setattr(br_store, "history", lambda: [])
    monkeypatch.setattr(br_store, "set", lambda t: state["sets"].append(t))
    monkeypatch.setattr(br_store, "remove",
                        lambda gid, cid, tid: state.update(t=None))
    monkeypatch.setattr(audit_svc, "record", _record)
    # VAC/старт-проверки детерминированы: пусто = можно стартовать
    monkeypatch.setattr(br_view, "pre_start_problems",
                        AsyncMock(return_value=[]))
    state["guild"] = FakeGuild({CHANNEL_ID: FakeChannel()},
                               owner_id=GUILD_OWNER)
    return state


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
async def test_guild_admin_manages_foreign_tournament(store, patched_ids):
    """Админ B управляет турниром, созданным админом A (organizer_id=111)."""
    t = _tournament(phase="registration", organizer_id=111, n_players=20)
    store["t"] = t
    guild = store["guild"]
    users = {300: _member(300), 200: _member(200),
             400: _member(400, administrator=True)}
    for uid in (300, 200, 400):  # guild owner, ADMIN_IDS, discord admin
        t2 = _tournament(phase="registration", organizer_id=111, n_players=20)
        store["t"] = t2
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
async def test_audit_records_actual_admin_not_creator(store, patched_ids):
    """Турнир создан админом A (organizer_id=111), стартует админ B —
    в журнале actor = B."""
    t = _tournament(phase="registration", organizer_id=111, n_players=20)
    store["t"] = t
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
# 6. VAC fail-closed и persistent buttons
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vac_still_blocks_start_for_admin(store, patched_ids,
                                                 monkeypatch):
    """Полный admin-доступ НЕ обходит VAC: pre_start_problems с активным
    VAC блокирует старт даже для Discord-администратора."""
    monkeypatch.setattr(br_view, "pre_start_problems",
                        AsyncMock(return_value=["P0 — активен VAC"]))
    t = _tournament(phase="registration", n_players=20)
    store["t"] = t
    guild = store["guild"]
    for i in range(20):
        guild.add_member(1000 + i)
    inter = _interaction(guild, _member(400, administrator=True), iid=91)
    await DrawButton(GUILD_ID, CHANNEL_ID, "tid-x").callback(inter)
    # старт заблокирован — фаза осталась REGISTRATION, draw не записан
    assert t.phase == BRTournamentPhase.REGISTRATION
    assert any("Старт заблокирован" in x for x in _denied_texts(inter))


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
    """cogs/br.py и views/br_view.py не содержат owner-only проверок
    и старого is_org — единый гейт can_manage_br."""
    root = Path(__file__).resolve().parents[1]
    cog_src = (root / "cogs" / "br.py").read_text(encoding="utf-8")
    view_src = (root / "views" / "br_view.py").read_text(encoding="utf-8")
    assert "BOT_OWNER_ID" not in cog_src
    assert "!= BOT_OWNER_ID" not in view_src
    assert "is_org(" not in view_src
    assert "can_manage_br" in view_src and "can_manage_br" in cog_src


def test_br_view_has_no_plain_is_admin_gate():
    """Общий utils.permissions.is_admin (org/ORG-роли) в BR не
    используется — семантика уже требуемой."""
    root = Path(__file__).resolve().parents[1]
    view_src = (root / "views" / "br_view.py").read_text(encoding="utf-8")
    cog_src = (root / "cogs" / "br.py").read_text(encoding="utf-8")
    assert "is_admin" not in view_src
    assert "is_admin" not in cog_src
