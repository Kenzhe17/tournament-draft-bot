"""Регрессионные тесты Squad Hub 2.1 Compact UI.

Покрывают: приватность публичной карточки (ephemeral-панель
никогда не редактирует публичное сообщение), legacy password-
команды с recruiting=False, безопасную привязку карточки
(просмотр не переносит/не удаляет объявление; ошибка сохранения
не трогает прежнюю карточку), компактность (без дубля заголовка)
и persistent-кнопки после рестарта.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from models.team import (
    JOIN_APPLICATIONS, JOIN_CLOSED, JOIN_OPEN, JOIN_PASSWORD, Team,
)
from services import squad_service as svc

G = 777111


def _team(name="TestTeam", captain=1, gid=G, **kw) -> Team:
    return Team(team_id="t_" + name, team_name=name,
                captain_id=captain, guild_id=gid, **kw)


def _texts(view) -> str:
    """Собрать весь текст LayoutView (TextDisplay внутри Container)."""
    out = []

    def walk(item):
        content = getattr(item, "content", None)
        if isinstance(content, str):
            out.append(content)
        for ch in getattr(item, "children", []) or []:
            walk(ch)

    for ch in getattr(view, "children", []) or []:
        walk(ch)
    return "\n".join(out)


def _buttons(view) -> list:
    out = []

    def walk(item):
        if isinstance(item, discord.ui.Button):
            out.append(item)
        for ch in getattr(item, "children", []) or []:
            walk(ch)

    for ch in getattr(view, "children", []) or []:
        walk(ch)
    return out


# ----------------------------------------------------------------------
# P0 — legacy password teams
# ----------------------------------------------------------------------


def test_needs_password_ignores_recruiting_flag():
    """password + recruiting=False + свободное место → вход по
    паролю доступен (legacy-команды не теряют пополнение)."""
    team = _team(join_mode=JOIN_PASSWORD, recruiting=False)
    team.set_password("pw123")
    assert svc.needs_password(team) is True
    # заполненная — нет
    full = _team(join_mode=JOIN_PASSWORD, recruiting=False)
    full.members = [1, 2, 3, 4]
    assert svc.needs_password(full) is False
    # другие режимы не затронуты
    assert svc.needs_password(
        _team(join_mode=JOIN_OPEN, recruiting=True)) is False
    assert svc.needs_password(
        _team(join_mode=JOIN_CLOSED, recruiting=True)) is False


@pytest.mark.asyncio
async def test_join_hint_and_button_for_password_team():
    team = _team(join_mode=JOIN_PASSWORD, recruiting=False)
    team.set_password("pw123")
    view = await __import__(
        "views.team_recruit_view", fromlist=["x"]
    ).render_recruit_card(None, team, {"avg_sr": None})
    text = _texts(view)
    assert "По паролю" in text
    assert "Набор закрыт" not in text.split("Вступление:")[-1]
    btns = _buttons(view)
    join = [b for b in btns if "rec:join" in (b.custom_id or "")]
    assert join and join[0].disabled is False
    manage = [b for b in btns if "rec:view" in (b.custom_id or "")]
    assert manage


@pytest.mark.asyncio
async def test_join_button_enabled_for_closed_recruiting():
    """3.0: кнопка «Вступить» всегда активна — закрытый набор
    обрабатывается приватным сообщением в обработчике."""
    team = _team(join_mode=JOIN_OPEN, recruiting=False)
    from views.team_recruit_view import render_recruit_card
    view = await render_recruit_card(None, team, {"avg_sr": None})
    text = _texts(view)
    assert "Набор закрыт" in text
    join = [b for b in _buttons(view)
            if "rec:join" in (b.custom_id or "")]
    assert join and join[0].disabled is False


# ----------------------------------------------------------------------
# P1 — компактность: без дублирующегося заголовка
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_public_card_has_no_duplicate_header():
    team = _team(name="UniqueName")
    from views.team_recruit_view import render_recruit_card
    view = await render_recruit_card(None, team, {"avg_sr": 1234.0})
    text = _texts(view)
    # название — ровно один раз (заголовок DesignView), без '##'
    assert text.count("UniqueName") == 1
    body_lines = [l for l in text.splitlines()
                  if not l.lstrip().startswith("> ###")]
    assert all(not l.lstrip().startswith("#") for l in body_lines)
    assert "Состав:** 1/4" in text
    assert "Свободное место" in text
    assert "♛" in text                      # маркер капитана
    assert "Вступление:" in text
    # три кнопки публичной карточки 3.0
    ids = [b.custom_id or "" for b in _buttons(view)]
    assert any("rec:join:" in c for c in ids)
    assert any("rec:view:" in c for c in ids)
    assert any("rec:leave:" in c for c in ids)


@pytest.mark.asyncio
async def test_private_panel_has_no_duplicate_header():
    from views import team_panel_view as tpv
    team = _team(name="PanelTeam")
    guild = SimpleNamespace(id=G, get_member=lambda uid: None)
    view = await tpv.render_team_panel(guild, team, 1)
    text = _texts(view)
    assert text.count("PanelTeam") == 1
    body_lines = [l for l in text.splitlines()
                  if not l.lstrip().startswith("> ###")]
    assert all(not l.lstrip().startswith("#") for l in body_lines)


# ----------------------------------------------------------------------
# P0 — приватность: «Управление»/«Вступить» не трогают публичное
# сообщение
# ----------------------------------------------------------------------


class _FakeFlags:
    def __init__(self, ephemeral: bool):
        self.ephemeral = ephemeral


class _FakeMessage:
    def __init__(self, ephemeral: bool):
        self.flags = _FakeFlags(ephemeral)


class _FakeResponse:
    def __init__(self):
        self.sent = []
        self.edited = []
        self.followups = []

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

    class _Followup:
        def __init__(self, outer):
            self._outer = outer

        async def send(self, **kw):
            self._outer.followups.append(kw)

    @property
    def followup(self):
        return self._Followup(self)


def _fake_interaction(*, ephemeral_msg: bool, uid: int = 1):
    return SimpleNamespace(
        guild=SimpleNamespace(id=G),
        user=SimpleNamespace(id=uid),
        type=discord.InteractionType.component,
        message=_FakeMessage(ephemeral_msg),
        response=_FakeResponse(),
        data={},
        client=SimpleNamespace(),
    )


@pytest.mark.asyncio
async def test_manage_button_sends_ephemeral_not_edit_public(
        monkeypatch):
    """«Управление» на публичной карточке → отдельное ephemeral
    сообщение; публичная карточка не редактируется."""
    from views import team_panel_view as tpv
    from storage.team_store import team_store

    team = _team()
    guild = SimpleNamespace(id=G)

    async def _refresh(team_id):
        return team

    async def _render(g, t, uid, *, notice=""):
        return object()

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(tpv, "render_team_panel", _render)

    inter = _fake_interaction(ephemeral_msg=False, uid=2)
    inter.guild = guild
    await tpv.open_team_panel(inter, team.team_id)
    assert inter.response.edited == []
    assert len(inter.response.sent) == 1
    assert inter.response.sent[0].get("ephemeral") is True


@pytest.mark.asyncio
async def test_panel_back_button_edits_ephemeral_message(
        monkeypatch):
    """Внутри приватной панели «Назад» редактирует ephemeral
    сообщение (не плодит новые)."""
    from views import team_panel_view as tpv
    from storage.team_store import team_store

    team = _team()
    guild = SimpleNamespace(id=G)

    async def _refresh(team_id):
        return team

    async def _render(g, t, uid, *, notice=""):
        return object()

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(tpv, "render_team_panel", _render)

    inter = _fake_interaction(ephemeral_msg=True, uid=1)
    inter.guild = guild
    await tpv.open_team_panel(inter, team.team_id)
    assert inter.response.sent == []
    assert len(inter.response.edited) == 1


@pytest.mark.asyncio
async def test_member_join_button_opens_ephemeral_panel(
        monkeypatch):
    """«Вступить» от действующего участника → ephemeral-панель,
    публичная карточка не меняется."""
    from views import team_panel_view as tpv
    from views import team_recruit_view as trv
    from storage.team_store import team_store

    team = _team()
    team.members = [5]  # uid=5 — участник
    guild = SimpleNamespace(id=G)

    async def _refresh(team_id):
        return team

    async def _render(g, t, uid, *, notice=""):
        return object()

    sent_panel = []

    async def _open_panel(i, tid, notice=""):
        sent_panel.append(tid)

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(tpv, "render_team_panel", _render)
    monkeypatch.setattr(tpv, "open_team_panel", _open_panel)

    inter = _fake_interaction(ephemeral_msg=False, uid=5)
    inter.guild = guild
    inter.data = {"custom_id": f"squad:rec:view:{team.team_id}"}
    await trv.handle_recruit_view(inter)
    # 3.0: «Управление» доступно только капитану — участнику отказ.
    assert sent_panel == []
    assert inter.response.edited == []
    assert any("капитан" in str(s) for s in inter.response.sent)

    inter2 = _fake_interaction(ephemeral_msg=False, uid=5)
    inter2.guild = guild
    inter2.data = {"custom_id": f"squad:rec:join:{team.team_id}"}
    await trv.handle_recruit_join(inter2)
    assert sent_panel == [team.team_id]
    assert inter2.response.edited == []


# ----------------------------------------------------------------------
# P1 — просмотр чужой команды не переносит/не удаляет карточку
# ----------------------------------------------------------------------


def _fake_response(status: int):
    return SimpleNamespace(
        status=status, reason="nf",
        getheader=lambda *a, **k: None,
        headers={}, text="", url="http://x")


class _FakeMsg:
    def __init__(self, mid: int):
        self.id = mid
        self.edited = False
        self.deleted = False

    async def edit(self, **kw):
        self.edited = True

    async def delete(self):
        self.deleted = True


class _FakeChannel:
    def __init__(self, cid: int):
        self.id = cid
        self.sent = []
        self._messages = {}
        self._next = 1000

    async def send(self, **kw):
        self._next += 1
        m = _FakeMsg(self._next)
        self.sent.append(m)
        return m

    async def fetch_message(self, mid: int):
        for m in self.sent:
            if m.id == mid:
                return m
        m = self._messages.get(mid)
        if m is None:
            raise discord.NotFound(_fake_response(404), "nf")
        return m

    def add_message(self, mid: int):
        m = _FakeMsg(mid)
        self._messages[mid] = m
        return m


class _FakeGuild:
    def __init__(self, gid: int, channels: dict):
        self.id = gid
        self._channels = channels

    def get_channel(self, cid: int):
        return self._channels.get(cid)

    def get_member(self, uid: int):
        return None


@pytest.mark.asyncio
async def test_view_from_other_channel_keeps_bound_card(
        monkeypatch):
    """/team status в другом канале: копия публикуется, но
    привязанное объявление не удаляется и не переносится."""
    from storage.team_store import team_store

    team = _team()
    team.recruitment_channel_id = 500
    team.recruitment_message_id = 42

    ch_a = _FakeChannel(500)
    old_msg = ch_a.add_message(42)
    ch_b = _FakeChannel(600)
    guild = _FakeGuild(G, {500: ch_a, 600: ch_b})

    async def _refresh(team_id):
        return team

    bind_calls = []

    async def _set_card(team_id, ch, mid):
        bind_calls.append((team_id, ch, mid))
        return True

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(team_store, "set_recruit_card", _set_card)

    msg = await svc.post_public_card(guild, team, ch_b)
    assert msg is not None
    assert len(ch_b.sent) == 1
    # старое объявление цело, привязка не менялась
    assert old_msg.deleted is False
    assert bind_calls == []
    # привязка команды не изменилась
    assert team.recruitment_channel_id == 500
    assert team.recruitment_message_id == 42


@pytest.mark.asyncio
async def test_view_same_channel_edits_bound_card(monkeypatch):
    from storage.team_store import team_store

    team = _team()
    team.recruitment_channel_id = 500
    team.recruitment_message_id = 42

    ch = _FakeChannel(500)
    msg = ch.add_message(42)
    guild = _FakeGuild(G, {500: ch})

    async def _refresh(team_id):
        return team

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)

    out = await svc.post_public_card(guild, team, ch)
    assert out is msg
    assert msg.edited is True
    assert ch.sent == []


@pytest.mark.asyncio
async def test_first_public_card_binds(monkeypatch):
    """Команда без карточки: /team status публикует и привязывает."""
    from storage.team_store import team_store

    team = _team()
    ch = _FakeChannel(700)
    guild = _FakeGuild(G, {700: ch})
    binds = []

    async def _refresh(team_id):
        return team

    async def _set_card(team_id, cid, mid):
        binds.append((cid, mid))
        team.recruitment_channel_id = cid
        team.recruitment_message_id = mid
        return True

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(team_store, "set_recruit_card", _set_card)

    msg = await svc.post_public_card(guild, team, ch)
    assert len(ch.sent) == 1
    assert binds == [(700, msg.id)]


@pytest.mark.asyncio
async def test_publish_prefers_configured_recruit_channel(
        monkeypatch):
    """Объявление капитана идёт в настроенный канал рекрутинга,
    даже если панель открыта в другом канале."""
    from storage.team_store import team_store

    team = _team()
    ch_recruit = _FakeChannel(800)
    ch_panel = _FakeChannel(900)
    guild = _FakeGuild(G, {800: ch_recruit, 900: ch_panel})

    async def _refresh(team_id):
        return team

    async def _set_card(team_id, cid, mid):
        team.recruitment_channel_id = cid
        team.recruitment_message_id = mid
        return True

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(team_store, "set_recruit_card", _set_card)
    monkeypatch.setattr(svc, "recruitment_channel_id",
                        lambda gid: 800)

    msg = await svc.publish_recruitment_card(
        SimpleNamespace(), guild, team, fallback_channel=ch_panel)
    assert msg is not None
    assert len(ch_recruit.sent) == 1
    assert ch_panel.sent == []
    assert team.recruitment_channel_id == 800


@pytest.mark.asyncio
async def test_publish_without_recruit_channel_uses_fallback(
        monkeypatch):
    from storage.team_store import team_store

    team = _team()
    ch_panel = _FakeChannel(900)
    guild = _FakeGuild(G, {900: ch_panel})

    async def _refresh(team_id):
        return team

    async def _set_card(team_id, cid, mid):
        team.recruitment_channel_id = cid
        team.recruitment_message_id = mid
        return True

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(team_store, "set_recruit_card", _set_card)
    monkeypatch.setattr(svc, "recruitment_channel_id",
                        lambda gid: None)

    msg = await svc.publish_recruitment_card(
        SimpleNamespace(), guild, team, fallback_channel=ch_panel)
    assert msg is not None
    assert len(ch_panel.sent) == 1


@pytest.mark.asyncio
async def test_publish_moves_card_to_configured_channel(
        monkeypatch):
    """Регрессия: привязанная карточка в канале A + настроенный
    канал рекрутинга B → явная публикация переносит объявление
    в B (а не редактирует на месте в A)."""
    from storage.team_store import team_store

    team = _team()
    team.recruitment_channel_id = 500
    team.recruitment_message_id = 42

    ch_a = _FakeChannel(500)
    old_msg = ch_a.add_message(42)
    ch_b = _FakeChannel(800)
    ch_panel = _FakeChannel(900)
    guild = _FakeGuild(G, {500: ch_a, 800: ch_b, 900: ch_panel})

    async def _refresh(team_id):
        return team

    async def _set_card(team_id, cid, mid):
        team.recruitment_channel_id = cid
        team.recruitment_message_id = mid
        return True

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(team_store, "set_recruit_card", _set_card)
    monkeypatch.setattr(svc, "recruitment_channel_id",
                        lambda gid: 800)

    msg = await svc.publish_recruitment_card(
        SimpleNamespace(), guild, team, fallback_channel=ch_panel)
    assert msg is not None
    # объявление переехало в настроенный канал B
    assert len(ch_b.sent) == 1
    assert team.recruitment_channel_id == 800
    assert team.recruitment_message_id == msg.id
    # старое сообщение в A удалено ПОСЛЕ успешной привязки
    assert old_msg.deleted is True
    # fallback-канал панели не тронут
    assert ch_panel.sent == []


@pytest.mark.asyncio
async def test_bind_failure_keeps_previous_card(monkeypatch):
    """Ошибка сохранения привязки → новая карточка удаляется,
    прежняя рабочая карточка и привязка сохраняются."""
    from storage.team_store import team_store

    team = _team()
    team.recruitment_channel_id = 500
    team.recruitment_message_id = 42

    # привязанное сообщение «умерло» → publish пойдёт на repost
    ch_old = _FakeChannel(500)
    ch_new = _FakeChannel(800)
    guild = _FakeGuild(G, {500: ch_old, 800: ch_new})

    async def _refresh(team_id):
        return team

    async def _set_card(team_id, cid, mid):
        raise RuntimeError("pg down")

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(team_store, "set_recruit_card", _set_card)
    monkeypatch.setattr(svc, "recruitment_channel_id",
                        lambda gid: 800)

    out = await svc.publish_recruitment_card(
        SimpleNamespace(), guild, team)
    assert out is None
    # новый пост удалён, старые id не тронуты
    assert len(ch_new.sent) == 1
    assert ch_new.sent[0].deleted is True
    assert team.recruitment_channel_id == 500
    assert team.recruitment_message_id == 42


@pytest.mark.asyncio
async def test_discord_error_during_view_keeps_binding(
        monkeypatch):
    """Сбой Discord API при просмотре — привязка не меняется."""
    from storage.team_store import team_store

    team = _team()
    ch = _FakeChannel(700)

    async def _boom(**kw):
        raise discord.HTTPException(_fake_response(500), "api error")

    ch.send = _boom
    guild = _FakeGuild(G, {700: ch})

    async def _refresh(team_id):
        return team

    bind_calls = []

    async def _set_card(*a):
        bind_calls.append(a)
        return True

    monkeypatch.setattr(team_store, "refresh_from_db", _refresh)
    monkeypatch.setattr(team_store, "set_recruit_card", _set_card)

    with pytest.raises(discord.HTTPException):
        await svc.post_public_card(guild, team, ch)
    assert bind_calls == []
    assert team.recruitment_channel_id is None


# ----------------------------------------------------------------------
# Persistent-кнопки после рестарта
# ----------------------------------------------------------------------


def test_recruit_card_persistent_items_registered():
    from views.team_recruit_view import (
        RecruitmentCardView, T_JOIN, T_VIEW)
    view = RecruitmentCardView()
    ids = [getattr(i, "custom_id", "") for i in view.children]
    assert any("squad:rec:join:" in c for c in ids)
    assert any("squad:rec:view:" in c for c in ids)
    # шаблоны матчат реальные custom_id карточек
    assert T_JOIN.match("squad:rec:join:team_abc")
    assert T_VIEW.match("squad:rec:view:team_abc")
    assert T_JOIN.match("squad:rec:view:team_abc") is None


@pytest.mark.asyncio
async def test_escaping_nicknames_in_card():
    """Markdown-символы в нике не ломают карточку."""
    team = _team()

    class _M:
        display_name = "*evil*_name"

    guild = SimpleNamespace(id=G, get_member=lambda uid: _M())
    team.members = [1]
    from views.team_recruit_view import card_lines
    lines = await card_lines(guild, team, {"avg_sr": None})
    roster = [l for l in lines if "\\*evil\\*" in l]
    assert roster
