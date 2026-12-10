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
        self.followups = []
        self.deferred = False

    async def send_message(self, *a, **kw):
        if a:
            kw = {**kw, "content": a[0]}
        self.sent.append(kw)

    async def edit_message(self, **kw):
        self.edited.append(kw)

    async def defer(self, **kw):
        self.deferred = True

    def is_done(self):
        return self.deferred

    class _FU:
        def __init__(self, outer):
            self._outer = outer

        async def send(self, *a, **kw):
            if a:
                kw = {**kw, "content": a[0]}
            self._outer.followups.append(kw)

    @property
    def followup(self):
        return self._FU(self)


def _interaction(uid: int, custom_id: str = "", *,
                 ephemeral_msg: bool = True):
    resp = _FakeResponse()

    async def _edit_orig(**kw):
        resp.edited.append(kw)

    inter = SimpleNamespace(
        guild=SimpleNamespace(id=G),
        user=SimpleNamespace(id=uid),
        type=discord.InteractionType.component,
        message=_FakeMessage(ephemeral_msg),
        channel_id=None,
        response=resp,
        data={"custom_id": custom_id},
        client=SimpleNamespace(),
    )
    inter.edit_original_response = _edit_orig
    inter.followup = resp.followup
    return inter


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
    post_sync = AsyncMock()
    monkeypatch.setattr(team_store, "leave_team", leave)
    monkeypatch.setattr(tpv, "_post_leave_sync", post_sync)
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
    nonce = _only_nonce(tpv)

    # Подтверждение «Выйти» — как нажал бы пользователь.
    confirm = _interaction(5)
    confirm.guild = SimpleNamespace(id=G)
    confirm.data = {"custom_id": f"tm:exit:yes:{nonce}"}
    await tpv._confirm_exit(confirm)
    assert leave.await_count == 1
    # Повторное нажатие — pending израсходован.
    again = _interaction(5)
    again.guild = SimpleNamespace(id=G)
    again.data = {"custom_id": f"tm:exit:yes:{nonce}"}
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
    confirm.data = {"custom_id":
                    f"tm:exit:yes:{_only_nonce(tpv)}"}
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
    post_sync = AsyncMock()
    monkeypatch.setattr(tpv, "_disband_team", disband)
    monkeypatch.setattr(tpv, "_post_disband_sync", post_sync)
    monkeypatch.setattr(svc, "active_tournament_reason",
                        AsyncMock(return_value=None))

    confirm = _interaction(1)
    confirm.guild = SimpleNamespace(id=G)
    confirm.data = {"custom_id":
                    f"tm:exit:yes:{_only_nonce(tpv)}"}
    await tpv._confirm_exit(confirm)
    assert disband.await_count == 1
    assert disband.await_args.args[2] == 1  # actor = капитан


def _only_nonce(tpv) -> str:
    """Единственный живой pending nonce в тесте."""
    assert len(tpv._PENDING_EXITS) == 1, tpv._PENDING_EXITS
    return next(iter(tpv._PENDING_EXITS))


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


def _iter_json(node):
    """Все dict-узлы сериализованного layout."""
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _iter_json(v)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_json(item)


@pytest.mark.asyncio
async def test_public_card_native_separators_no_text_dividers():
    """Публичная карточка: текстовые линии «────» заменены
    нативными Separator (type 14), контент разбит на отдельные
    TextDisplay. То же для карточки без кнопок (посторонним)."""
    from views.team_recruit_view import (
        render_recruit_card, render_team_info_view)

    team = _team(join_mode=JOIN_OPEN, recruiting=True, members=[2],
                 description="desc")
    for render in (render_recruit_card, render_team_info_view):
        view = await render(None, team, {"avg_sr": 7.4})
        nodes = list(_iter_json(view.to_components()))

        texts = [n.get("content", "") for n in nodes
                 if n.get("type") == 10]
        joined = "\n".join(texts)
        assert "─" not in joined

        seps = [n for n in nodes if n.get("type") == 14]
        # линия под заголовком + 2 между блоками тела
        assert len(seps) == 3
        assert all(s.get("divider") is True for s in seps)

        # шапка (состав/SR/набор) и ростер — разные TextDisplay
        assert any("**Состав:**" in t for t in texts)
        assert any("Свободное место" in t for t in texts)
        assert not any("**Состав:**" in t and "Свободное место" in t
                       for t in texts)


# ----------------------------------------------------------------------
# P0 — Confirmation Integrity: nonce-изоляция pending-операций
# ----------------------------------------------------------------------


@pytest.fixture
def team_map(monkeypatch):
    """refresh_from_db по team_id — для сценариев с двумя командами."""
    box = {"teams": {}}

    async def _refresh(tid):
        return box["teams"].get(tid)

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    return box


@pytest.fixture
def confirm_env(monkeypatch, team_map):
    """Общий мок-стек для _confirm_exit."""
    from services import squad_service as svc
    from storage import squad_store
    calls = {"leave": [], "disband": [], "order": []}

    async def _leave(tid, uid):
        calls["order"].append(("leave", tid, uid))
        calls["leave"].append((tid, uid))

    async def _disband(tid, actor):
        calls["order"].append(("disband", tid, actor))
        calls["disband"].append((tid, actor))
        return "Name"

    monkeypatch.setattr(team_store, "leave_team", _leave)
    monkeypatch.setattr(team_store, "disband", _disband)
    monkeypatch.setattr(squad_store, "audit", AsyncMock())
    monkeypatch.setattr(squad_store, "cancel_applications_for_user",
                        AsyncMock())
    monkeypatch.setattr(squad_store, "cancel_invites_for_user",
                        AsyncMock())
    monkeypatch.setattr(squad_store, "deactivate_lfg_for_user",
                        AsyncMock())
    from views import team_panel_view as _tpv
    monkeypatch.setattr(_tpv, "_post_leave_sync", AsyncMock())
    monkeypatch.setattr(_tpv, "_post_disband_sync", AsyncMock())
    monkeypatch.setattr(svc, "schedule_hub_refresh", lambda g: None)
    monkeypatch.setattr(svc, "sync_recruit_card", AsyncMock())
    monkeypatch.setattr(svc, "active_tournament_reason",
                        AsyncMock(return_value=None))
    return calls


def _confirm_inter(uid: int, nonce: str):
    i = _interaction(uid)
    i.guild = SimpleNamespace(id=G)
    i.data = {"custom_id": f"tm:exit:yes:{nonce}"}
    return i


@pytest.mark.asyncio
async def test_two_pending_confirmations_isolated(
        team_map, confirm_env):
    """Два одновременно открытых подтверждения (команды A и B)
    строго изолированы: nonce каждой кнопки работает только со
    своей операцией."""
    from views import team_panel_view as tpv

    team_a = _team(name="TeamA", members=[5])
    team_b = _team(name="TeamB", captain=5, members=[5, 9])
    team_map["teams"] = {team_a.team_id: team_a,
                         team_b.team_id: team_b}

    await tpv.build_exit_confirm(_interaction(5), team_a)
    await tpv.build_exit_confirm(_interaction(5), team_b)
    assert len(tpv._PENDING_EXITS) == 2
    nonce_a = next(n for n, p in tpv._PENDING_EXITS.items()
                   if p["team_id"] == team_a.team_id)
    nonce_b = next(n for n, p in tpv._PENDING_EXITS.items()
                   if p["team_id"] == team_b.team_id)
    assert nonce_a != nonce_b

    # Подтверждаем команду A — затронута только она.
    await tpv._confirm_exit(_confirm_inter(5, nonce_a))
    assert confirm_env["leave"] == [(team_a.team_id, 5)]
    assert confirm_env["disband"] == []
    # Pending B жив — его кнопка всё ещё работает.
    assert nonce_b in tpv._PENDING_EXITS
    await tpv._confirm_exit(_confirm_inter(5, nonce_b))
    assert confirm_env["disband"] == [(team_b.team_id, 5)]


@pytest.mark.asyncio
async def test_stale_confirm_after_team_switch(
        team_map, confirm_env):
    """Подтверждение команды A после выхода пользователя из неё:
    leave/disband не выполняются."""
    from views import team_panel_view as tpv

    team_a = _team(name="TeamA", members=[5])
    team_map["teams"] = {team_a.team_id: team_a}
    await tpv.build_exit_confirm(_interaction(5), team_a)
    nonce = _only_nonce(tpv)

    # Пользователь больше не член команды A (состав в PG изменился).
    team_map["teams"][team_a.team_id] = _team(name="TeamA",
                                              members=[])
    inter = _confirm_inter(5, nonce)
    await tpv._confirm_exit(inter)
    assert confirm_env["leave"] == []
    assert confirm_env["disband"] == []
    assert inter.response.edited  # показано «не состоите»


@pytest.mark.asyncio
async def test_reopen_invalidates_previous_confirm(
        team_map, confirm_env):
    """Повторное открытие подтверждения инвалидирует предыдущее:
    старая кнопка → «устарело», новая работает."""
    from views import team_panel_view as tpv

    team = _team(name="TeamA", members=[5])
    team_map["teams"] = {team.team_id: team}
    await tpv.build_exit_confirm(_interaction(5), team)
    nonce1 = _only_nonce(tpv)
    await tpv.build_exit_confirm(_interaction(5), team)
    nonce2 = _only_nonce(tpv)
    assert nonce1 != nonce2
    assert nonce1 not in tpv._PENDING_EXITS

    stale = _confirm_inter(5, nonce1)
    await tpv._confirm_exit(stale)
    assert confirm_env["leave"] == []
    assert "устарело" in str(stale.response.sent[0].get("content", ""))

    await tpv._confirm_exit(_confirm_inter(5, nonce2))
    assert confirm_env["leave"] == [(team.team_id, 5)]


@pytest.mark.asyncio
async def test_cancel_old_confirm_keeps_new(team_map, confirm_env):
    """«Отмена» старого (инвалидированного) подтверждения не трогает
    новое pending."""
    from views import team_panel_view as tpv

    team = _team(name="TeamA", members=[5])
    team_map["teams"] = {team.team_id: team}
    await tpv.build_exit_confirm(_interaction(5), team)
    nonce1 = _only_nonce(tpv)
    await tpv.build_exit_confirm(_interaction(5), team)
    nonce2 = _only_nonce(tpv)

    # «Отмена» на старой кнопке — pop(nonce1), запись уже удалена
    # инвалидацией; nonce2 обязан остаться.
    tpv._PENDING_EXITS.pop(nonce1, None)
    assert nonce2 in tpv._PENDING_EXITS

    await tpv._confirm_exit(_confirm_inter(5, nonce2))
    assert confirm_env["leave"] == [(team.team_id, 5)]


@pytest.mark.asyncio
async def test_pending_ttl_expiry(team_map, confirm_env):
    """Истёкшее подтверждение (TTL) отклоняется."""
    import time as _time
    from views import team_panel_view as tpv

    team = _team(name="TeamA", members=[5])
    team_map["teams"] = {team.team_id: team}
    await tpv.build_exit_confirm(_interaction(5), team)
    nonce = _only_nonce(tpv)
    tpv._PENDING_EXITS[nonce]["ts"] = _time.time() - 400

    inter = _confirm_inter(5, nonce)
    await tpv._confirm_exit(inter)
    assert confirm_env["leave"] == []
    assert nonce not in tpv._PENDING_EXITS


@pytest.mark.asyncio
async def test_confirm_wrong_user_nonce_denied(
        team_map, confirm_env):
    """Nonce чужого подтверждения не выполняет операцию и не
    сжигает чужую pending-запись."""
    from views import team_panel_view as tpv

    team = _team(name="TeamA", members=[5])
    team_map["teams"] = {team.team_id: team}
    await tpv.build_exit_confirm(_interaction(5), team)
    nonce = _only_nonce(tpv)

    inter = _confirm_inter(999, nonce)  # другой пользователь
    await tpv._confirm_exit(inter)
    assert confirm_env["leave"] == []
    assert nonce in tpv._PENDING_EXITS  # запись владельца жива


# ----------------------------------------------------------------------
# P0 — Disband Transaction Integrity
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disband_rejected_keeps_everything(monkeypatch):
    """Отклонённая PG-транзакция: ни обязательства, ни аудит
    не выполняются — Discord-карточки не трогаются вообще."""
    from views import team_panel_view as tpv
    from storage.team_store import TeamStoreError
    from storage import squad_store

    team = _team()
    order = []

    async def _disband_fail(tid, actor):
        order.append("disband")
        raise TeamStoreError("not_captain", "denied")

    async def _cancel_app(*a, **kw):
        order.append("cancel_app")

    async def _cancel_inv(*a, **kw):
        order.append("cancel_inv")

    async def _lfg(*a, **kw):
        order.append("lfg")

    async def _audit(*a, **kw):
        order.append("audit")

    monkeypatch.setattr(team_store, "disband", _disband_fail)
    monkeypatch.setattr(squad_store, "cancel_applications_for_user",
                        _cancel_app)
    monkeypatch.setattr(squad_store, "cancel_invites_for_user",
                        _cancel_inv)
    monkeypatch.setattr(squad_store, "deactivate_lfg_for_user", _lfg)
    monkeypatch.setattr(squad_store, "audit", _audit)

    guild = SimpleNamespace(id=G, get_channel=lambda c: None)
    name, err = await tpv._disband_team(guild, team, actor_id=1)
    assert name is None and err
    assert order == ["disband"]  # только попытка транзакции


@pytest.mark.asyncio
async def test_disband_order_commit_then_side_effects(monkeypatch):
    """Успешный commit → потом закрытие обязательств/аудит/хаб.
    Discord-карточки здесь не трогаются вообще."""
    from views import team_panel_view as tpv
    from storage import squad_store
    from services import squad_service as svc

    team = _team(members=[2, 3])
    order = []

    async def _disband_ok(tid, actor):
        order.append("pg_disband")
        return "1337"

    async def _cancel_app(gid, uid, reason):
        order.append(("cancel_app", uid))

    async def _cancel_inv(gid, uid, reason):
        order.append(("cancel_inv", uid))

    async def _lfg(gid, uid):
        order.append(("lfg", uid))

    async def _audit(*a, **kw):
        order.append("audit")

    monkeypatch.setattr(team_store, "disband", _disband_ok)
    monkeypatch.setattr(squad_store, "cancel_applications_for_user",
                        _cancel_app)
    monkeypatch.setattr(squad_store, "cancel_invites_for_user",
                        _cancel_inv)
    monkeypatch.setattr(squad_store, "deactivate_lfg_for_user", _lfg)
    monkeypatch.setattr(squad_store, "audit", _audit)
    monkeypatch.setattr(svc, "schedule_hub_refresh",
                        lambda g: order.append("hub"))

    guild = SimpleNamespace(id=G, get_channel=lambda c: None)
    name, err = await tpv._disband_team(guild, team, actor_id=1)
    assert err is None and name == "1337"
    assert order[0] == "pg_disband"
    assert order[-1] == "hub"
    assert order.count("audit") == 1
    # Для каждого бывшего члена — закрытие обязательств.
    assert ("cancel_app", 2) in order and ("cancel_app", 3) in order
    assert ("lfg", 2) in order and ("lfg", 3) in order


# ----------------------------------------------------------------------
# P0 — Interaction Lifecycle
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_slow_postgres_still_acknowledged(
        team_map, confirm_env, monkeypatch):
    """Медленный PG-запрос: interaction defer-ится до leave_team —
    Unknown Interaction исключён."""
    import asyncio as _aio
    from views import team_panel_view as tpv
    from views import team_recruit_view as trv

    team = _team(name="TeamA", members=[5])
    team_map["teams"] = {team.team_id: team}
    order = []

    async def _slow_leave(tid, uid):
        order.append("leave")
        confirm_env["leave"].append((tid, uid))
        await _aio.sleep(0.2)

    monkeypatch.setattr(team_store, "leave_team", _slow_leave)
    # refresh_from_db тоже «медленный»
    async def _slow_refresh(tid):
        order.append("refresh")
        await _aio.sleep(0.1)
        return team_map["teams"].get(tid)
    monkeypatch.setattr(team_store, "refresh_from_db", _slow_refresh)

    inter = _interaction(5, _leave_id(team))
    await trv.handle_recruit_leave(inter)
    nonce = _only_nonce(tpv)

    confirm = _confirm_inter(5, nonce)
    await tpv._confirm_exit(confirm)
    assert confirm.response.deferred is True
    assert order[0] == "refresh"
    assert confirm_env["leave"] == [(team.team_id, 5)]


@pytest.mark.asyncio
async def test_commit_plus_interaction_error_still_syncs(
        team_map, monkeypatch):
    """Успешный commit + полная недоступность ответа пользователю:
    post-commit синхронизация публичных карт всё равно запущена,
    операция не повторяется и не превращается в ошибку."""
    import asyncio as _aio
    from views import team_panel_view as tpv
    from views import team_recruit_view as trv
    from services import squad_service as svc
    from storage import squad_store

    team = _team(name="TeamA", members=[5])
    team_map["teams"] = {team.team_id: team}
    leave = AsyncMock()
    post_sync = AsyncMock()
    monkeypatch.setattr(team_store, "leave_team", leave)
    monkeypatch.setattr(tpv, "_post_leave_sync", post_sync)
    monkeypatch.setattr(squad_store, "audit", AsyncMock())
    monkeypatch.setattr(svc, "schedule_hub_refresh", lambda g: None)
    monkeypatch.setattr(svc, "sync_recruit_card", AsyncMock())
    monkeypatch.setattr(svc, "active_tournament_reason",
                        AsyncMock(return_value=None))

    inter = _interaction(5, _leave_id(team))
    await trv.handle_recruit_leave(inter)
    nonce = _only_nonce(tpv)

    confirm = _confirm_inter(5, nonce)

    async def _boom(**kw):
        raise RuntimeError("discord down")

    async def _fu_boom(*a, **kw):
        raise RuntimeError("discord down")

    confirm.edit_original_response = _boom
    confirm.followup = SimpleNamespace(send=_fu_boom)

    await tpv._confirm_exit(confirm)   # не должно бросить
    assert leave.await_count == 1
    await _aio.sleep(0.05)             # фоновая задача отработала
    assert post_sync.await_count == 1


@pytest.mark.asyncio
async def test_commit_plus_audit_error_still_succeeds(
        team_map, monkeypatch):
    """Сбой аудита после commit не превращает успешный выход
    в ошибку операции."""
    from views import team_panel_view as tpv
    from views import team_recruit_view as trv
    from services import squad_service as svc
    from storage import squad_store

    team = _team(name="TeamA", members=[5])
    team_map["teams"] = {team.team_id: team}
    leave = AsyncMock()
    post_sync = AsyncMock()
    monkeypatch.setattr(team_store, "leave_team", leave)
    monkeypatch.setattr(tpv, "_post_leave_sync", post_sync)
    monkeypatch.setattr(squad_store, "audit",
                        AsyncMock(side_effect=RuntimeError("audit pg down")))
    monkeypatch.setattr(svc, "schedule_hub_refresh", lambda g: None)
    monkeypatch.setattr(svc, "sync_recruit_card", AsyncMock())
    monkeypatch.setattr(svc, "active_tournament_reason",
                        AsyncMock(return_value=None))

    inter = _interaction(5, _leave_id(team))
    await trv.handle_recruit_leave(inter)
    nonce = _only_nonce(tpv)
    confirm = _confirm_inter(5, nonce)
    await tpv._confirm_exit(confirm)
    assert leave.await_count == 1
    # Пользователю показан успех, а не ошибка аудита.
    flat = ""

    def _walk(item):
        nonlocal flat
        c = getattr(item, "content", None)
        if isinstance(c, str):
            flat += c
        for ch in getattr(item, "children", []) or []:
            _walk(ch)
    for e in confirm.response.edited + confirm.response.followups:
        v = e.get("view")
        if v is not None:
            for ch in getattr(v, "children", []) or []:
                _walk(ch)
    assert "покинули" in flat


@pytest.mark.asyncio
async def test_disband_sync_survives_discord_outage(monkeypatch):
    """Post-commit архивация при недоступном Discord: ошибки
    глотаются, удаление команды не повторяется."""
    from views import team_panel_view as tpv
    from services import squad_service as svc

    team = _team()
    team.recruitment_channel_id = 555
    team.recruitment_message_id = 666
    monkeypatch.setattr(svc, "schedule_hub_refresh", lambda g: None)

    class _Chan:
        async def fetch_message(self, mid):
            raise RuntimeError("discord 500")

    guild = SimpleNamespace(id=G, get_channel=lambda c: _Chan())
    # _archive_card делает 2 попытки с sleep(2) — глушим sleep.
    real_sleep = tpv.asyncio.sleep

    async def _fast_sleep(_):
        return None
    monkeypatch.setattr(tpv.asyncio, "sleep", _fast_sleep)

    pend = {"coords": (10, 20), "user_id": 1}
    await tpv._post_disband_sync(guild, team, "1337", pend)  # не бросает
    monkeypatch.setattr(tpv.asyncio, "sleep", real_sleep)



def test_squad_hub_public_card_matches_approved_three_actions():
    from views.squad_hub_view import SquadHubView, hub_buttons

    expected = ["Моя команда", "Найти команду", "Создать команду"]
    assert [button.label for button in hub_buttons()] == expected
    view = SquadHubView()
    assert [button.label for button in view.children] == expected
    assert [button.custom_id for button in view.children] == [
        "squad:mine", "squad:find", "squad:create",
    ]


def test_squad_hub_private_menu_keeps_extended_actions():
    from views.squad_hub_view import hub_menu_buttons, hub_menu_view

    expected = [
        "Моя команда", "Найти команду", "Создать команду",
        "Ищу команду", "Приглашения",
    ]
    assert [button.label for button in hub_menu_buttons()] == expected
    view = hub_menu_view()
    labels = [
        child.label for child in view.walk_children()
        if isinstance(child, discord.ui.Button)
    ]
    assert labels == expected
