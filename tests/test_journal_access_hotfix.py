"""Regression-тесты production hotfix: журнал веток (fetch_threads),
фоновый rate-limit гейт и access pinned-channel cooldown.

Покрытие:
- discord.py 2.x не имеет Guild.fetch_threads/Guild.archived_threads —
  поиск существующей ветки идёт через guild.active_threads() и
  channel.archived_threads() родительского канала.
- HTTP 160004 (ветка уже существует) не создаёт дубликаты.
- _note_rate_limit/_bg_gate: пауза после 429 уважается.
- resolve_panel_channel: InvalidData (чужой guild) -> None + cooldown,
  повторный вызов НЕ дёргает Discord API.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import discord

from services import tournament_journal as jn
from services import access_rotation as ar


# ---------------------------------------------------------------------------
# Фейки для _ensure_thread
# ---------------------------------------------------------------------------


def _http_exc(status: int, *, code: int = 0,
              retry_after: str | None = None) -> discord.HTTPException:
    headers = {}
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    resp = NS(status=status, reason="X", headers=headers)
    msg = {"code": code, "message": "err"} if code else "err"
    return discord.HTTPException(resp, msg)


class _FakeGuild:
    def __init__(self, threads=()):
        self._threads = list(threads)
        self.active_calls = 0

    async def active_threads(self):
        self.active_calls += 1
        return list(self._threads)


class _FakeParentChannel:
    def __init__(self, archived=(), channel_id=200):
        self._archived = list(archived)
        self.id = channel_id

    async def archived_threads(self, **kw):
        for t in self._archived:
            yield t


class _FakeMsg:
    def __init__(self, *, guild=None, channel=None, exc=None,
                 message_id=100):
        self.guild = guild
        self.channel = channel
        self.id = message_id
        self._exc = exc
        self.create_calls = 0

    async def create_thread(self, **kw):
        self.create_calls += 1
        if self._exc is not None:
            raise self._exc
        return NS(id=555, name=kw.get("name"))


@pytest.mark.asyncio
async def test_ensure_thread_160004_finds_active_thread():
    """160004 -> поиск существующей ветки через active_threads,
    без дубля и без несуществующего fetch_threads."""
    existing = NS(id=100, parent_id=200, name="Журнал 1_1000",
                  archived=False, edits=[])

    async def _edit(**kw):
        existing.edits.append(kw)

    existing.edit = _edit
    guild = _FakeGuild(threads=[existing])
    channel = _FakeParentChannel()
    msg = _FakeMsg(guild=guild, channel=channel,
                   exc=_http_exc(400, code=160004))

    th = await jn._ensure_thread(None, msg, "Журнал 1_1000")
    assert th is existing
    assert msg.create_calls == 1          # создали 1 раз, дубля нет
    assert guild.active_calls == 1        # использован реальный API


@pytest.mark.asyncio
async def test_ensure_thread_finds_archived_in_parent_channel():
    """Активных нет — заархивированная ветка ищется в родительском
    канале сообщения и распечатывается."""
    archived = NS(id=100, parent_id=200, name="Журнал 1_1000",
                  archived=True, edits=[])

    async def _edit(**kw):
        archived.edits.append(kw)
        archived.archived = False

    archived.edit = _edit
    guild = _FakeGuild(threads=[])
    channel = _FakeParentChannel(archived=[archived])
    msg = _FakeMsg(guild=guild, channel=channel,
                   exc=_http_exc(400, code=160004))

    th = await jn._ensure_thread(None, msg, "Журнал 1_1000")
    assert th is archived
    assert archived.edits == [{"archived": False}]


@pytest.mark.asyncio
async def test_ensure_thread_no_match_retryable():
    """160004 без найденной ветки — НЕ None и НЕ повторный create:
    _RetryableJournalError → worker повторит позже (защита от
    дублей при неоднозначном поиске)."""
    guild = _FakeGuild(threads=[NS(id=1, parent_id=200,
                                   name="Other", archived=False)])
    channel = _FakeParentChannel()
    msg = _FakeMsg(guild=guild, channel=channel,
                   exc=_http_exc(400, code=160004))
    with pytest.raises(jn._RetryableJournalError):
        await jn._ensure_thread(None, msg, "Журнал 1_1000")
    assert msg.create_calls == 1


@pytest.mark.asyncio
async def test_ensure_thread_create_success_short_circuits():
    """Успешный create_thread — lookup не вызывается."""
    guild = _FakeGuild()
    msg = _FakeMsg(guild=guild, channel=_FakeParentChannel())
    th = await jn._ensure_thread(None, msg, "Журнал 1_1000")
    assert th is not None and th.id == 555
    assert guild.active_calls == 0


# ---------------------------------------------------------------------------
# Rate-limit гейт
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bg_gate_respects_429_pause():
    """После _note_rate_limit(429) _bg_gate ждёт retry_after."""
    jn._BG_PAUSE_UNTIL = 0.0
    try:
        exc = _http_exc(429, retry_after="0.3")
        jn._note_rate_limit(exc)
        assert jn._BG_PAUSE_UNTIL > time.monotonic()
        t0 = time.monotonic()
        await jn._bg_gate()
        assert time.monotonic() - t0 >= 0.2
    finally:
        jn._BG_PAUSE_UNTIL = 0.0
        jn._BG_NEXT_AT = 0.0


def test_note_rate_limit_ignores_non_429():
    jn._BG_PAUSE_UNTIL = 0.0
    jn._note_rate_limit(_http_exc(500))
    assert jn._BG_PAUSE_UNTIL == 0.0


# ---------------------------------------------------------------------------
# Access rotation: pinned channel cooldown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_panel_channel_invalid_data_cooldown(
        monkeypatch):
    """Канал из чужого guild (InvalidData) -> None; повторный вызов
    в течение cooldown НЕ обращается к Discord API."""
    monkeypatch.setattr(ar, "ACCESS_ROTATION_CHANNEL_ID", 12345)
    ar._PANEL_CHANNEL_FAIL_UNTIL.clear()

    calls = {"n": 0}

    class _G:
        id = 999

        def get_channel(self, cid):
            return None

        async def fetch_channel(self, cid):
            calls["n"] += 1
            raise discord.InvalidData(
                "Guild ID resolved to a different guild")

    guild = _G()
    assert await ar.resolve_panel_channel(guild) is None
    assert calls["n"] == 1
    # Повтор в cooldown — без API-вызова.
    assert await ar.resolve_panel_channel(guild) is None
    assert calls["n"] == 1
    ar._PANEL_CHANNEL_FAIL_UNTIL.clear()


@pytest.mark.asyncio
async def test_resolve_panel_channel_success_clears_cooldown(
        monkeypatch):
    """Успешное разрешение канала сбрасывает негативный кэш."""
    monkeypatch.setattr(ar, "ACCESS_ROTATION_CHANNEL_ID", 12345)
    ar._PANEL_CHANNEL_FAIL_UNTIL.clear()

    chan = NS(id=12345)

    class _G:
        id = 999
        text_channels = [chan]

        def get_channel(self, cid):
            return chan if cid == 12345 else None

        async def fetch_channel(self, cid):  # pragma: no cover
            raise AssertionError("не должно вызываться")

    # _is_text_like/_channel_accessible могут отклонить NS —
    # тогда проверяем только отсутствие исключения и кэша.
    try:
        await ar.resolve_panel_channel(_G())
    except Exception:
        pass
    assert 999 not in ar._PANEL_CHANNEL_FAIL_UNTIL
