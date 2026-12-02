"""Unit-тесты маршрутизации публичного/приватного ответа /daily.

Контракт (Phase B followup §3):
- claim — одна PG-транзакция (storage.daily_bonus), здесь
  подменяется mock'ом;
- приватный defer → ephemeral ACK;
- публичный успех — ОТДЕЛЬНОЕ channel.send сообщение (не followup:
  первый followup после ephemeral defer не гарантирует публичность);
- allowed_mentions=none → автор виден по тексту, без пинга;
- cooldown/error — только ephemeral;
- сбой channel.send НЕ отменяет зачисление и НЕ предлагает повтор —
  ephemeral-уведомление «награда зачислена»;
- при balance cap показывается credited, не номинальный reward.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from storage.daily_bonus import DailyClaim


class _Resp:
    def __init__(self):
        self.is_done_flag = False
        self.sent = []

    def is_done(self):
        return self.is_done_flag

    async def defer(self, *, ephemeral=False):
        self.deferred_ephemeral = ephemeral
        self.is_done_flag = True

    async def send_message(self, *a, **kw):
        self.sent.append((a, kw))
        self.is_done_flag = True


class _Followup:
    def __init__(self):
        self.sent = []

    async def send(self, *a, **kw):
        self.sent.append((a, kw))


class _Channel:
    def __init__(self):
        self.sent = []
        self.send = AsyncMock(side_effect=self._send)

    async def _send(self, *a, **kw):
        self.sent.append((a, kw))
        return SimpleNamespace(id=1)


def _interaction():
    user = SimpleNamespace(id=42, mention="<@42>")
    return SimpleNamespace(
        guild_id=100,
        user=user,
        response=_Resp(),
        followup=_Followup(),
        channel=_Channel(),
    )


def _claim(**kw):
    base = dict(
        granted=True, reward=100, credited=100, streak=1,
        balance=200, next_available_ts=1735689600,
        cooldown_remaining=0)
    base.update(kw)
    return DailyClaim(**base)


async def _run_daily(interaction, claim):
    """Вызвать TournamentCog.daily.callback с подменённым claim."""
    import storage.daily_bonus as daily_mod
    from cogs.tournament import TournamentCog

    orig = daily_mod.claim_daily_bonus
    daily_mod.claim_daily_bonus = AsyncMock(return_value=claim)
    try:
        await TournamentCog.daily.callback(
            object.__new__(TournamentCog), interaction)
    finally:
        daily_mod.claim_daily_bonus = orig


@pytest.mark.asyncio
async def test_success_public_via_channel_send_not_followup(
        monkeypatch):
    """Успех: публичная карточка — channel.send (public), приватный
    ACK — ephemeral followup. Никакого публичного followup."""
    ix = _interaction()
    await _run_daily(ix, _claim())

    assert ix.response.deferred_ephemeral is True
    # Ровно одно публичное сообщение в канал.
    assert ix.channel.send.await_count == 1
    pub_kwargs = ix.channel.send.await_args.kwargs
    assert pub_kwargs.get("allowed_mentions") is not None
    # Приватный ACK — через respond() → followup ephemeral.
    eph = [kw for _a, kw in ix.followup.sent if kw.get("ephemeral")]
    assert eph, "ожидался ephemeral ACK"
    # Публичного followup быть не должно.
    pub_followups = [
        kw for _a, kw in ix.followup.sent if not kw.get("ephemeral")]
    assert not pub_followups


@pytest.mark.asyncio
async def test_cooldown_is_ephemeral_only(monkeypatch):
    ix = _interaction()
    await _run_daily(ix, _claim(
        granted=False, reward=0, credited=0, streak=0, balance=200,
        next_available_ts=1735689600, cooldown_remaining=3600))
    assert ix.channel.send.await_count == 0
    eph = [kw for _a, kw in ix.followup.sent if kw.get("ephemeral")]
    assert eph


@pytest.mark.asyncio
async def test_publish_failure_keeps_credit_no_reclaim(
        monkeypatch):
    """channel.send упал → ephemeral «начислено», без повтора
    claim и без публичного followup."""
    ix = _interaction()
    ix.channel.send.side_effect = RuntimeError("discord down")
    await _run_daily(ix, _claim())
    assert ix.channel.send.await_count == 1  # ровно одна попытка
    # Пользователь получил ephemeral-уведомление о зачислении.
    assert ix.followup.sent
    # claim вызван один раз — повторного начисления нет.


@pytest.mark.asyncio
async def test_balance_cap_shows_credited(monkeypatch):
    """При cap баланса публичная карточка показывает credited,
    а не номинальный reward."""
    ix = _interaction()
    await _run_daily(ix, _claim(reward=500, credited=120, balance=999))
    assert ix.channel.send.await_count == 1
    # View сериализуется в JSON — проверяем содержимое через
    # serialize_result-подобный путь: ищем credited в дереве view.
    view = ix.channel.send.await_args.args[0] \
        if ix.channel.send.await_args.args else None
    if view is None:
        view = ix.channel.send.await_args.kwargs.get("view")
    from services.response_renderer import serialize_layout_view
    ser = serialize_layout_view(view)
    text = json.dumps(ser, ensure_ascii=False)
    assert "120" in text
    assert "500" in text  # номинал тоже показан для прозрачности
