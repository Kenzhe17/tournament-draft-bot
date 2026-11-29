"""Тесты Squad Hub Compact UI 3.0.

Покрывают диспетчер единой кнопки «Вступить» по режимам команды,
«Выйти» для участника/капитана/постороннего, повторную проверку
роли при подтверждении (гонка смены капитанства), защиту от
двойного нажатия и persistent-dispatch публичных кнопок.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from models.team import (
    JOIN_APPLICATIONS, JOIN_CLOSED, JOIN_OPEN, JOIN_PASSWORD, Team,
)
from storage.team_store import team_store

G = 777111


def _team(name="T30", captain=1, gid=G, **kw) -> Team:
    return Team(team_id="t_" + name, team_name=name,
                captain_id=captain, guild_id=gid, **kw)


class _FakeFlags:
    def __init__(self, ephemeral: bool):
        self.ephemeral = ephemeral


class _FakeMessage:
    def __init__(self, ephemeral: bool = True):
        self.flags = _FakeFlags(ephemeral)
        self.id = None
        self.channel = None


class _FakeResponse:
    def __init__(self):
        self.sent = []
        self.edited = []

    async def send_message(self, *a, **kw):
        if a:
            kw = {**kw, "content": a[0]}
        self.sent.append(kw)

    async def edit_message(self, **kw):
        self.edited.append(kw)

    async def defer(self, **kw):
        pass

    def is_done(self):
        return False


def _interaction(uid: int, custom_id: str = "", *,
                 ephemeral_msg: bool = True):
    return SimpleNamespace(
        guild=SimpleNamespace(id=G),
        user=SimpleNamespace(id=uid),
        type=discord.InteractionType.component,
        message=_FakeMessage(ephemeral_msg),
        channel_id=None,
        response=_FakeResponse(),
        data={"custom_id": custom_id},
        client=SimpleNamespace(),
    )


def _join_id(team: Team) -> str:
    return f"squad:rec:join:{team.team_id}"


def _leave_id(team: Team) -> str:
    return f"squad:rec:leave:{team.team_id}"


# ----------------------------------------------------------------------
# «Вступить» — единая кнопка, диспетчер по режиму
# ----------------------------------------------------------------------


@pytest.fixture
def join_spy(monkeypatch):
    """Подменяет командные действия Squad Hub и возвращает записанные
    вызовы."""
    from views import squad_panels as sp
    calls = {"join": [], "apply": [], "pw": []}

    async def _join(i, tid, *, via=""):
        calls["join"].append((tid, via))

    async def _apply(i, tid):
        calls["apply"].append(tid)

    async def _pw(i, tid):
        calls["pw"].append(tid)

    monkeypatch.setattr(sp, "join_team_action", _join)
    monkeypatch.setattr(sp, "open_apply_modal", _apply)
    monkeypatch.setattr(sp, "open_password_modal", _pw)
    return calls


@pytest.fixture
def team_lookup(monkeypatch):
    """Подменяет refresh_from_db — handler получает нашу команду."""
    box = {"team": None}

    async def _refresh(tid):
        return box["team"]

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    return box


@pytest.mark.asyncio
async def test_join_open_mode(team_lookup, join_spy):
    from views import team_recruit_view as trv
    team = _team(join_mode=JOIN_OPEN, recruiting=True)
    team_lookup["team"] = team
    inter = _interaction(9, _join_id(team))
    await trv.handle_recruit_join(inter)
    assert join_spy["join"] == [(team.team_id, "open")]
    assert inter.response.sent == []


@pytest.mark.asyncio
async def test_join_applications_mode(team_lookup, join_spy):
    from views import team_recruit_view as trv
    team = _team(join_mode=JOIN_APPLICATIONS, recruiting=True)
    team_lookup["team"] = team
    inter = _interaction(9, _join_id(team))
    await trv.handle_recruit_join(inter)
    assert join_spy["apply"] == [team.team_id]
    assert join_spy["join"] == []


@pytest.mark.asyncio
async def test_join_password_mode(team_lookup, join_spy):
    from views import team_recruit_view as trv
    team = _team(join_mode=JOIN_PASSWORD, recruiting=False)
    team.set_password("secret")
    team_lookup["team"] = team
    inter = _interaction(9, _join_id(team))
    await trv.handle_recruit_join(inter)
    assert join_spy["pw"] == [team.team_id]


@pytest.mark.asyncio
async def test_join_closed_mode_private_notice(team_lookup, join_spy):
    from views import team_recruit_view as trv
    team = _team(join_mode=JOIN_CLOSED, recruiting=True)
    team_lookup["team"] = team
    inter = _interaction(9, _join_id(team))
    await trv.handle_recruit_join(inter)
    assert join_spy == {"join": [], "apply": [], "pw": []}
    assert inter.response.sent[0].get("ephemeral") is True
    assert "закрыт" in str(inter.response.sent[0].get("content", ""))


@pytest.mark.asyncio
async def test_join_full_team_private_notice(team_lookup, join_spy):
    from views import team_recruit_view as trv
    team = _team(join_mode=JOIN_OPEN, recruiting=True,
                 members=[2, 3, 4])  # + капитан = 4/4
    team_lookup["team"] = team
    inter = _interaction(9, _join_id(team))
    await trv.handle_recruit_join(inter)
    assert join_spy["join"] == []
    assert "заполнен" in str(inter.response.sent[0].get("content", ""))


@pytest.mark.asyncio
async def test_join_disbanded_team_stale_button(team_lookup, join_spy):
    """Кнопки старой карточки после расформирования → сообщение
    «команда не существует», операции не выполняются."""
    from views import team_recruit_view as trv
    team_lookup["team"] = None
    inter = _interaction(9, "squad:rec:join:t_Gone")
    await trv.handle_recruit_join(inter)
    assert join_spy == {"join": [], "apply": [], "pw": []}
    assert "не существует" in str(inter.response.sent[0].get("content", ""))


# ----------------------------------------------------------------------
# «Выйти» — участник / капитан / посторонний
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_leave_outsider_denied(team_lookup):
    from views import team_recruit_view as trv
    team = _team()
    team_lookup["team"] = team
    inter = _interaction(99, _leave_id(team))
    await trv.handle_recruit_leave(inter)
    assert "не состоите" in str(inter.response.sent[0].get("content", ""))
    assert "view" not in inter.response.sent[0]


@pytest.mark.asyncio
async def test_leave_member_confirm_then_atomic_leave(
        team_lookup, monkeypatch):
    """Участник: подтверждение → leave_team один раз; повторное
    нажатие отклоняется (pending уже израсходован)."""
    from views import team_panel_view as tpv
    from views import team_recruit_view as trv
    from storage import squad_store
    from services import squad_service as svc

    team = _team(members=[5])
    team_lookup["team"] = team

    leave = AsyncMock()
    monkeypatch.setattr(team_store, "leave_team", leave)
    monkeypatch.setattr(squad_store, "audit", AsyncMock())
    monkeypatch.setattr(svc, "schedule_hub_refresh", lambda g: None)
    monkeypatch.setattr(svc, "sync_recruit_card", AsyncMock())
    monkeypatch.setattr(svc, "active_tournament_reason",
                        AsyncMock(return_value=None))

    inter = _interaction(5, _leave_id(team))
    await trv.handle_recruit_leave(inter)
    sent = inter.response.sent[0]
    assert sent.get("ephemeral") is True
    confirm_view = sent.get("view")
    assert confirm_view is not None

    # Подтверждение «Выйти» — как нажал бы пользователь.
    confirm = _interaction(5)
    confirm.guild = SimpleNamespace(id=G)
    await tpv._confirm_exit(confirm)
    assert leave.await_count == 1
    # Повторное нажатие — pending израсходован.
    again = _interaction(5)
    again.guild = SimpleNamespace(id=G)
    await tpv._confirm_exit(again)
    assert leave.await_count == 1
    assert "устарело" in str(
        again.response.sent[0].get("content", ""))


@pytest.mark.asyncio
async def test_leave_confirm_role_change_cancels(
        team_lookup, monkeypatch):
    """Между открытием подтверждения и нажатием участник стал
    капитаном → устаревшая операция отменена, leave/disband не
    вызываются."""
    from views import team_panel_view as tpv
    from views import team_recruit_view as trv
    from services import squad_service as svc

    team = _team(members=[5])          # uid=5 — участник
    team_lookup["team"] = team
    inter = _interaction(5, _leave_id(team))
    await trv.handle_recruit_leave(inter)
    assert inter.response.sent[0].get("view") is not None

    # Капитанство перешло к uid=5 до нажатия «Выйти».
    promoted = _team(members=[5], captain=5)
    team_lookup["team"] = promoted
    monkeypatch.setattr(svc, "active_tournament_reason",
                        AsyncMock(return_value=None))
    disband = AsyncMock(return_value=("X", None))
    monkeypatch.setattr(tpv, "_disband_team", disband)

    confirm = _interaction(5)
    confirm.guild = SimpleNamespace(id=G)
    await tpv._confirm_exit(confirm)
    assert disband.await_count == 0
    # Устаревшее подтверждение показало пользователю отмену.
    assert confirm.response.edited
    flat = ""

    def _walk(item):
        nonlocal flat
        c = getattr(item, "content", None)
        if isinstance(c, str):
            flat += c
        for ch in getattr(item, "children", []) or []:
            _walk(ch)
    for e in confirm.response.edited:
        v = e.get("view")
        if v is not None:
            for ch in getattr(v, "children", []) or []:
                _walk(ch)
    assert "изменились" in flat


@pytest.mark.asyncio
async def test_leave_captain_confirm_disbands(
        team_lookup, monkeypatch):
    """Капитан: подтверждение → существующая процедура
    расформирования, не leave_team."""
    from views import team_panel_view as tpv
    from views import team_recruit_view as trv
    from services import squad_service as svc

    team = _team()                     # uid=1 — капитан
    team_lookup["team"] = team
    inter = _interaction(1, _leave_id(team))
    await trv.handle_recruit_leave(inter)
    view = inter.response.sent[0].get("view")
    assert view is not None
    # В карточке — текст про расформирование.
    flat = ""
    def _walk(item):
        nonlocal flat
        c = getattr(item, "content", None)
        if isinstance(c, str):
            flat += c + "\n"
        for ch in getattr(item, "children", []) or []:
            _walk(ch)
    for ch in getattr(view, "children", []) or []:
        _walk(ch)
    assert "расформирована" in flat

    disband = AsyncMock(return_value=("T30", None))
    sync = AsyncMock()
    monkeypatch.setattr(tpv, "_disband_team", disband)
    monkeypatch.setattr(tpv, "_sync_public_card_after_disband", sync)
    monkeypatch.setattr(svc, "active_tournament_reason",
                        AsyncMock(return_value=None))

    confirm = _interaction(1)
    confirm.guild = SimpleNamespace(id=G)
    await tpv._confirm_exit(confirm)
    assert disband.await_count == 1
    assert disband.await_args.args[2] == 1  # actor = капитан


# ----------------------------------------------------------------------
# Persistent dispatch публичных кнопок
# ----------------------------------------------------------------------


def test_recruitment_card_view_persistent_items():
    """RecruitmentCardView регистрируется один раз и покрывает все
    три шаблона squad:rec:* — dispatch работает после рестарта."""
    from views.team_recruit_view import (
        RecruitmentCardView)
    view = RecruitmentCardView()
    cids = [getattr(ch, "custom_id", "") or getattr(ch, "_custom_id", "")
            for ch in view.children]
    assert any("squad:rec:join:" in c for c in cids)
    assert any("squad:rec:view:" in c for c in cids)
    assert any("squad:rec:leave:" in c for c in cids)


@pytest.mark.asyncio
async def test_public_card_exactly_three_buttons():
    """На публичной карточке ровно три кнопки: Вступить /
    Управление / Выйти — без кнопок обновления, заявок и т.п."""
    from views.team_recruit_view import render_recruit_card

    team = _team(join_mode=JOIN_APPLICATIONS, recruiting=True,
                 members=[2])
    view = await render_recruit_card(None, team, {"avg_sr": 7.4})

    buttons = []

    def _walk(item):
        if isinstance(item, discord.ui.Button):
            buttons.append(item)
        for ch in getattr(item, "children", []) or []:
            _walk(ch)
    for ch in getattr(view, "children", []) or []:
        _walk(ch)
    assert len(buttons) == 3
    labels = {b.label for b in buttons}
    assert labels == {"Вступить", "Управление", "Выйти"}
