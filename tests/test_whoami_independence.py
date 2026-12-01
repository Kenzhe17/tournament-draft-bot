"""Regression-тесты hotfix /whoami — независимость от Squad Hub.

Покрытие production-дефекта: whoami показывал блок «Команда»
(team_store) и статус «Ищу команду» (squad_store). По ТЗ команда
должна вернуть прежнее поведение: заголовок «Кто я?» + случайный
ответ из WHOAMI_RESPONSES, без единого обращения к team_store /
squad_store — для капитана, участника, игрока без команды и
игрока в поиске команды.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cogs.tournament as tmod
import storage.db as db_mod
import storage.squad_store as squad_mod
from storage.team_store import team_store
from storage.whoami_responses import WHOAMI_RESPONSES

GUILD_ID = 1196165488565289012
USER_ID = 777


class _Conn:
    def __init__(self, record=None):
        self._record = record
        self.executed = []

    async def fetchrow(self, query, *args):
        return self._record

    async def execute(self, query, *args):
        self.executed.append((query, args))


class _Acquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


class _Pool:
    def __init__(self, conn):
        self._conn = conn

    def acquire(self):
        return _Acquire(self._conn)


class FakeResponse:
    def __init__(self):
        self.sent = []
        self._done = False

    def is_done(self):
        return self._done

    async def send_message(self, content=None, **kwargs):
        self.sent.append((content, kwargs))
        self._done = True


class FakeFollowup:
    async def send(self, *a, **k):
        pass


def make_interaction(user_id=USER_ID):
    return NS(
        guild_id=GUILD_ID,
        user=NS(id=user_id),
        response=FakeResponse(),
        followup=FakeFollowup(),
    )


@pytest.fixture
def env(monkeypatch):
    conn = _Conn(record=None)  # кулдаун не активен
    monkeypatch.setattr(db_mod, "get_pool",
                        lambda: _async_ret(_Pool(conn)))

    sent_embeds = []

    def fake_compose(embed=None, *a, **k):
        sent_embeds.append(embed)
        return object()

    monkeypatch.setattr(tmod, "compose", fake_compose)

    # Squad Hub stores не должны вызываться ВООБЩЕ — для любого
    # состояния игрока (капитан/участник/без команды/LFG).
    def _forbidden(*a, **k):
        raise AssertionError("whoami не должен обращаться к Squad Hub")

    monkeypatch.setattr(team_store, "get_by_member_in_guild", _forbidden)
    monkeypatch.setattr(squad_mod, "get_lfg", _forbidden)

    cog = tmod.TournamentCog(NS())
    return NS(cog=cog, conn=conn, embeds=sent_embeds)


async def _async_ret(value):
    return value


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [
    "captain", "member", "no_team", "lfg",
])
async def test_whoami_only_random_response(env, scenario):
    """Во всех состояниях игрока whoami показывает только
    случайный ответ — без полей «Команда»/«Статус»."""
    ix = make_interaction()
    await env.cog.whoami.callback(env.cog, ix)

    assert env.embeds, "embed не отправлен"
    embed = env.embeds[0]
    assert embed.title == "**Кто я?**"
    assert embed.fields == [], \
        f"неожиданные поля embed для сценария {scenario}: {embed.fields}"
    assert embed.description.strip() in WHOAMI_RESPONSES or \
        any(r in embed.description for r in WHOAMI_RESPONSES)
    # cooldown записан в PG
    assert env.conn.executed, "last_use не сохранён"


@pytest.mark.asyncio
async def test_whoami_cooldown_still_3h(env, monkeypatch):
    """Кулдаун 3 часа сохранён: повторный вызов — ephemeral-ответ."""
    conn = _Conn(record={"last_use": datetime.now()})
    monkeypatch.setattr(db_mod, "get_pool",
                        lambda: _async_ret(_Pool(conn)))
    ix = make_interaction()
    await env.cog.whoami.callback(env.cog, ix)

    assert not env.embeds, "embed не должен отправляться в кулдауне"
    assert ix.response.sent, "cooldown-сообщение не отправлено"
    content, kwargs = ix.response.sent[0]
    assert kwargs.get("ephemeral") is True
    assert "уже узнали" in (content or "")
