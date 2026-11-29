"""Regression-тесты hotfix Squad Hub (InteractionType + edit safety).

Покрытие production-дефекта: discord.InteractionType.MESSAGE_COMPONENT
/ APPLICATION_COMMAND не существуют в discord.py 2.x — любое обращение
падало с AttributeError, и open_team_panel не работал ни для одного
типа interaction. Дополнительно: компонент на ПУБЛИЧНОЙ карточке
(Squad Hub «Моя команда», squad:td:panel) не должен перезаписывать
публичное сообщение приватной панелью.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import discord

from views import team_panel_view as tpv

GUILD_ID = 1196165488565289012
USER_ID = 777
TEAM_ID = "team-1"


class FakeResponse:
    def __init__(self, *, done: bool = False):
        self._done = done
        self.edits = []
        self.sends = []
        self.modals = []

    def is_done(self):
        return self._done

    async def edit_message(self, **kwargs):
        self.edits.append(kwargs)

    async def send_message(self, content=None, **kwargs):
        self.sends.append((content, kwargs))
        self._done = True

    async def send_modal(self, modal):
        self.modals.append(modal)


class FakeFollowup:
    def __init__(self):
        self.sends = []

    async def send(self, *args, **kwargs):
        self.sends.append((args, kwargs))


def make_interaction(*, itype, done=False, ephemeral_msg=None):
    msg = None
    if ephemeral_msg is not None:
        msg = NS(flags=NS(ephemeral=ephemeral_msg))
    return NS(
        guild=NS(id=GUILD_ID),
        user=NS(id=USER_ID),
        type=itype,               # настоящий discord.InteractionType
        message=msg,
        data={},
        response=FakeResponse(done=done),
        followup=FakeFollowup(),
        client=NS(),
    )


@pytest.fixture
def panel_env(monkeypatch):
    """Подменяем только данные: render_team_panel -> sentinel view,
    team_store.refresh_from_db -> минимальная команда."""
    sentinel = object()

    async def _render(guild, team, user_id, *, notice=""):
        return sentinel

    async def _refresh(team_id):
        return NS(guild_id=GUILD_ID, team_id=TEAM_ID)

    monkeypatch.setattr(tpv, "render_team_panel", _render)
    monkeypatch.setattr(tpv.team_store, "refresh_from_db", _refresh)
    return sentinel


async def _open(ix):
    await tpv.open_team_panel(ix, TEAM_ID)


@pytest.mark.asyncio
async def test_component_on_ephemeral_edits_in_place(panel_env):
    """Кнопка «Обновить» на ephemeral-панели — edit_message."""
    ix = make_interaction(
        itype=discord.InteractionType.component,
        ephemeral_msg=True)
    await _open(ix)
    assert len(ix.response.edits) == 1
    assert ix.response.edits[0]["view"] is panel_env
    assert not ix.response.sends
    assert not ix.followup.sends


@pytest.mark.asyncio
async def test_component_on_public_card_sends_ephemeral(panel_env):
    """«Моя команда» на ПУБЛИЧНОЙ карточке Squad Hub — НЕ edit:
    публичное сообщение не должно перезаписываться приватной
    панелью. Отправляется новое ephemeral-сообщение."""
    ix = make_interaction(
        itype=discord.InteractionType.component,
        ephemeral_msg=False)
    await _open(ix)
    assert not ix.response.edits
    assert len(ix.response.sends) == 1
    assert ix.response.sends[0][1].get("ephemeral") is True
    assert ix.response.sends[0][1]["view"] is panel_env


@pytest.mark.asyncio
async def test_component_without_message_flag_sends_ephemeral(
        panel_env):
    """Консервативно: message/flags недоступны -> не редактируем
    (иначе можно затереть публичную карточку)."""
    ix = make_interaction(
        itype=discord.InteractionType.component,
        ephemeral_msg=None)
    await _open(ix)
    assert not ix.response.edits
    assert len(ix.response.sends) == 1
    assert ix.response.sends[0][1].get("ephemeral") is True


@pytest.mark.asyncio
async def test_application_command_deferred_uses_followup(panel_env):
    """/team status делает defer(ephemeral=True) до open_team_panel —
    response.is_done() == True -> только followup."""
    ix = make_interaction(
        itype=discord.InteractionType.application_command,
        done=True)
    await _open(ix)
    assert not ix.response.edits
    assert not ix.response.sends
    assert len(ix.followup.sends) == 1
    assert ix.followup.sends[0][1].get("ephemeral") is True
    assert ix.followup.sends[0][1]["view"] is panel_env


@pytest.mark.asyncio
async def test_application_command_fresh_sends_ephemeral(panel_env):
    ix = make_interaction(
        itype=discord.InteractionType.application_command,
        done=False)
    await _open(ix)
    assert len(ix.response.sends) == 1
    assert ix.response.sends[0][1].get("ephemeral") is True


@pytest.mark.asyncio
async def test_modal_submit_edits_panel(panel_env):
    """Модалки настроек команды (название/описание/пароль) открыты
    из ephemeral-панели — modal_submit обновляет её на месте."""
    ix = make_interaction(
        itype=discord.InteractionType.modal_submit)
    await _open(ix)
    assert len(ix.response.edits) == 1
    assert ix.response.edits[0]["view"] is panel_env


@pytest.mark.asyncio
async def test_modal_submit_edit_failure_falls_back(panel_env,
                                                    monkeypatch):
    async def _boom(**kwargs):
        raise discord.HTTPException(
            NS(status=400, reason="Bad Request"), "cannot update")

    ix = make_interaction(
        itype=discord.InteractionType.modal_submit)
    monkeypatch.setattr(ix.response, "edit_message", _boom)
    await _open(ix)
    assert len(ix.followup.sends) == 1
    assert ix.followup.sends[0][1].get("ephemeral") is True


@pytest.mark.asyncio
async def test_deferred_component_uses_followup(panel_env):
    """Component interaction, у которого ответ уже отложен —
    followup, а не повторный send/edit."""
    ix = make_interaction(
        itype=discord.InteractionType.component,
        done=True, ephemeral_msg=True)
    await _open(ix)
    assert not ix.response.edits
    assert len(ix.followup.sends) == 1
    assert ix.followup.sends[0][1].get("ephemeral") is True


@pytest.mark.asyncio
async def test_missing_team_still_responds(panel_env, monkeypatch):
    """Команда не найдена — ephemeral-ошибка, без падения."""
    async def _none(team_id):
        return None
    monkeypatch.setattr(tpv.team_store, "refresh_from_db", _none)
    ix = make_interaction(
        itype=discord.InteractionType.component,
        ephemeral_msg=True)
    await _open(ix)
    assert len(ix.response.sends) == 1
    assert ix.response.sends[0][1].get("ephemeral") is True
