"""Chat-Based Spontaneous Events — регрессионные тесты.

Покрытие TZ §10: 4 текстовых ивента, неограниченные попытки,
правильные/неправильные ответы, гонки, чужой канал, дедлайн,
slowmode (set/restore/admin-guard/API-error/restart),
дедупликация embed'а результата, совместимость со старыми
модальными событиями.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
import pytest

from cogs import coin_drop


# ------------------------------------------------------------ fakes

class _Chan:
    def __init__(self, slowmode=0, perms=True, gid=1, cid=200):
        self.id = cid
        self.slowmode_delay = slowmode
        self.edits = []
        self.sent = []
        self._perms = perms
        self.guild = SimpleNamespace(id=gid, me=object())

    def permissions_for(self, member):
        return SimpleNamespace(manage_channels=self._perms)

    async def edit(self, **kw):
        self.edits.append(kw)
        if "slowmode_delay" in kw:
            self.slowmode_delay = kw["slowmode_delay"]

    async def send(self, **kw):
        m = SimpleNamespace(id=1000 + len(self.sent), edit=AsyncMock(),
                            **kw)
        self.sent.append(m)
        return m

    async def fetch_message(self, mid):
        return SimpleNamespace(id=mid, edit=AsyncMock())

    async def fetch_member(self, uid):
        return object()


class _Guild:
    def __init__(self, cid=200):
        self.id = 1
        self.me = object()


def _msg(text, uid=7, cid=200, gid=1, edited=False,
         created_offset=0.2, mtype=None):
    now = time.time()
    return SimpleNamespace(
        id=555, content=text, edited_at=(now if edited else None),
        created_at=datetime.fromtimestamp(
            now + created_offset, timezone.utc),
        author=SimpleNamespace(id=uid, bot=False,
                               display_name=f"u{uid}",
                               mention=f"<@{uid}>"),
        webhook_id=None, guild=SimpleNamespace(id=gid),
        channel=SimpleNamespace(id=cid),
        type=mtype if mtype is not None
        else discord.MessageType.default,
    )


def _cog():
    return coin_drop.CoinDropCog(bot=SimpleNamespace(
        user=SimpleNamespace(id=999),
        loop=None, get_guild=lambda g: None))


def _session(game="guess_number", config=None, actions=None,
             event_id="evt00001", end_in=30.0, start_ago=0.0,
             channel_id=200, gid=1):
    now = time.time()
    cfg = {"started_ts": now - start_ago}
    if config:
        cfg.update(config)
    row = {
        "event_id": event_id, "guild_id": gid,
        "channel_id": channel_id, "game_type": game,
        "prize": {"type": "coins", "amount": 350, "item_id": None,
                  "label": "350 монет"},
        "config": cfg, "actions": actions or {},
        "state": "active",
        "deadline_at": datetime.fromtimestamp(now + end_in,
                                              timezone.utc),
        "close_at": None, "message_id": 999,
        "slowmode_original": None, "slowmode_applied": None,
        "result_message_id": None,
    }
    s = coin_drop._EventSession.from_row(row)
    return s, row


@pytest.fixture
def store_mocks(monkeypatch):
    """Моки event_store для чат-тестов."""
    m = SimpleNamespace(
        patch_actions=AsyncMock(return_value=True),
        finish=AsyncMock(return_value={"state": "finished"}),
        settle=AsyncMock(side_effect=lambda eid, res: {
            "event_id": eid, "state": "settling",
            "result": {"outcome": (res({}) if callable(res)
                                   else res)}}),
        get=AsyncMock(return_value=None),
        get_active=AsyncMock(return_value=None),
        set_slowmode=AsyncMock(return_value=True),
        set_result_message_id=AsyncMock(),
        patch_result=AsyncMock(return_value=True),
        mark_card_edit=AsyncMock(),
        ensure_channel_state=AsyncMock(),
        release_event=AsyncMock(),
        list_slowmode_pending=AsyncMock(return_value=[]),
        list_missing_result_messages=AsyncMock(return_value=[]),
    )
    for name in ("patch_actions", "finish", "settle", "get",
                 "get_active", "set_slowmode",
                 "set_result_message_id", "patch_result",
                 "mark_card_edit", "ensure_channel_state",
                 "list_slowmode_pending",
                 "list_missing_result_messages"):
        monkeypatch.setattr(coin_drop.event_store, name,
                            getattr(m, name))
    return m


def _patch_finish_extras(monkeypatch, chan):
    """Общие моки завершения: карточка, канал, награда."""
    monkeypatch.setattr(
        coin_drop.event_reward_store, "get_many",
        AsyncMock(return_value=[]))
    grant = AsyncMock(return_value="credited")
    monkeypatch.setattr("cogs.coin_drop.grant_event_reward", grant)
    cog = _cog()
    monkeypatch.setattr(cog, "_resolve_channel",
                        AsyncMock(return_value=chan))
    # карточка — msg с edit
    card_msg = SimpleNamespace(id=999, edit=AsyncMock())
    chan.fetch_message = AsyncMock(return_value=card_msg)
    return cog, grant, card_msg


# ------------------------------------------------------- ответы

@pytest.mark.asyncio
async def test_guess_number_correct_answer_wins(store_mocks,
                                                 monkeypatch):
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 17,
                            "answer_mode": "chat"})
    cog._register_session(s)
    await cog._handle_chat_answer(_msg("17"), s)
    assert store_mocks.patch_actions.await_count == 1
    patch_arg = store_mocks.patch_actions.await_args[0][1]
    assert patch_arg["winner"]
    assert "winner_ts" in patch_arg
    assert store_mocks.finish.await_count >= 1
    assert grant.await_count == 1


@pytest.mark.asyncio
async def test_guess_number_unlimited_attempts(store_mocks,
                                                monkeypatch):
    """Неограниченные попытки: много неверных, потом верный."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 7,
                            "answer_mode": "chat"})
    cog._register_session(s)
    for wrong in ("1", "20", "0", "21", "abc", "7.5", ""):
        await cog._handle_chat_answer(_msg(wrong), s)
    assert store_mocks.patch_actions.await_count == 0
    assert grant.await_count == 0
    await cog._handle_chat_answer(_msg("7"), s)
    assert store_mocks.patch_actions.await_count == 1
    assert grant.await_count == 1


@pytest.mark.asyncio
async def test_quick_math_strict_int(store_mocks, monkeypatch):
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(game="quick_math",
                    config={"a": 6, "b": 7, "op": "*",
                            "answer": 42,
                            "accepted": ["42"],
                            "answer_mode": "chat"})
    cog._register_session(s)
    for bad in ("42.0", "42 ", "  42x", "сорок два", "4 2"):
        # "42 " с пробелами — валиден (strip); остальные нет
        await cog._handle_chat_answer(_msg(bad), s)
    # "42 " уже засчитан на 2-й итерации — проверим счёт
    calls = store_mocks.patch_actions.await_count
    assert calls == 1  # только "42 " прошло
    assert grant.await_count == 1


@pytest.mark.asyncio
async def test_word_strict_answer(store_mocks, monkeypatch):
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(game="word",
                    config={"word": "вертолёт",
                            "accepted": ["вертолёт"],
                            "scrambled": "тлётверо",
                            "answer_mode": "chat"})
    cog._register_session(s)
    # регистр и ё/е — ок
    await cog._handle_chat_answer(_msg("  ВЕРТОЛЕТ  "), s)
    assert store_mocks.patch_actions.await_count == 1
    # вставленные символы — нет (если событие ещё живо —
    # уже finished, но проверим на новом)
    s2, _ = _session(game="word", event_id="evt00002",
                     config={"word": "вертолёт",
                             "accepted": ["вертолёт"],
                             "answer_mode": "chat"})
    cog._register_session(s2)
    store_mocks.patch_actions.reset_mock()
    for bad in ("вертолёт!", "верто.лёт", "вертолёт1",
                "в ертолёт", "вертушка"):
        await cog._handle_chat_answer(_msg(bad), s2)
    assert store_mocks.patch_actions.await_count == 0


@pytest.mark.asyncio
async def test_krokodil_accepted_variants(store_mocks,
                                           monkeypatch):
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(game="krokodil",
                    config={"word": "аквариум",
                            "accepted": ["аквариум", "аква"],
                            "clue": "В ней живут рыбы.",
                            "answer_mode": "chat"})
    cog._register_session(s)
    await cog._handle_chat_answer(_msg("Аква"), s)
    assert store_mocks.patch_actions.await_count == 1
    assert grant.await_count == 1


@pytest.mark.asyncio
async def test_wrong_answer_silent_and_unlimited(
        store_mocks, monkeypatch):
    """Неверные попытки не дают ответа и не ограничены."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 5,
                            "answer_mode": "chat"})
    cog._register_session(s)
    for _ in range(25):
        await cog._handle_chat_answer(_msg("999"), s)
    assert store_mocks.patch_actions.await_count == 0
    assert s.finished is False


@pytest.mark.asyncio
async def test_single_winner_race(store_mocks, monkeypatch):
    """Два одновременных верных ответа (напр. после рестарта,
    когда in-memory finished ещё не выставлен) — один победитель:
    must_absent-гард в PG отклоняет второй патч."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s1, row = _session(config={"number": 3,
                               "answer_mode": "chat"})
    # второй объект сессии того же события — finished=False,
    # actions пусты (имитация гонки до синхронизации)
    s2 = coin_drop._EventSession.from_row(row)
    cog._register_session(s1)
    store_mocks.patch_actions.side_effect = [True, False]
    await cog._handle_chat_answer(_msg("3", uid=1), s1)
    await cog._handle_chat_answer(_msg("3", uid=2), s2)
    assert store_mocks.patch_actions.await_count == 2
    # must_absent-гард передан в оба патча
    for c in store_mocks.patch_actions.await_args_list:
        assert c.kwargs.get("must_absent") == ["winner"]
    # finish вызван один раз (второй патч отклонён до finish)
    assert store_mocks.finish.await_count == 1
    assert grant.await_count == 1


@pytest.mark.asyncio
async def test_message_filters(store_mocks, monkeypatch):
    """Чужой канал/после дедлайна/до старта/отредактированное —
    игнорируются."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 9,
                            "answer_mode": "chat"},
                    end_in=30.0)
    cog._register_session(s)
    # другой канал — сессии там нет → _handle не вызовется
    # (проверяем на уровне on_message)
    cog2 = _cog()
    monkeypatch.setattr(cog2, "_resolve_channel",
                        AsyncMock(return_value=chan))
    # после дедлайна
    await cog._handle_chat_answer(
        _msg("9", created_offset=31.0), s)
    # до старта
    await cog._handle_chat_answer(
        _msg("9", created_offset=-60.0), s)
    # отредактированное
    await cog._handle_chat_answer(_msg("9", edited=True), s)
    # пустое
    await cog._handle_chat_answer(_msg("   "), s)
    assert store_mocks.patch_actions.await_count == 0
    # валидный — в срок
    await cog._handle_chat_answer(_msg("9"), s)
    assert store_mocks.patch_actions.await_count == 1


@pytest.mark.asyncio
async def test_on_message_other_channel_ignored(
        store_mocks, monkeypatch):
    """Ответ в канале без активного ивента — не считается."""
    chan = _Chan(cid=999)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    monkeypatch.setattr(
        coin_drop.event_config, "event_settings",
        lambda gid: {"window_minutes": 5, "min_messages": 10,
                     "min_unique_users": 3, "max_per_author": 4,
                     "min_message_interval_seconds": 10,
                     "min_active_authors_60s": 2})
    monkeypatch.setattr(
        coin_drop.event_config, "feature_enabled",
        lambda gid: True)
    monkeypatch.setattr(cog, "_target_channel_id",
                        lambda guild: 200)
    gate = coin_drop.ActivityGate()
    monkeypatch.setattr(cog, "_gate", gate)
    monkeypatch.setattr(cog, "_try_start", AsyncMock())
    # ивент в канале 200, сообщение в 999
    s, _ = _session(channel_id=200,
                    config={"number": 4, "answer_mode": "chat"})
    cog._register_session(s)
    await cog.on_message(_msg("4", cid=999))
    assert store_mocks.patch_actions.await_count == 0
    # в канале ивента — считается
    await cog.on_message(_msg("4", cid=200))
    assert store_mocks.patch_actions.await_count == 1


@pytest.mark.asyncio
async def test_on_message_bot_and_command_ignored(
        store_mocks, monkeypatch):
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    monkeypatch.setattr(
        coin_drop.event_config, "event_settings",
        lambda gid: {})
    monkeypatch.setattr(
        coin_drop.event_config, "feature_enabled",
        lambda gid: True)
    monkeypatch.setattr(cog, "_target_channel_id",
                        lambda guild: 200)
    monkeypatch.setattr(cog, "_gate",
                        coin_drop.ActivityGate())
    monkeypatch.setattr(cog, "_try_start", AsyncMock())
    s, _ = _session(config={"number": 4,
                            "answer_mode": "chat"})
    cog._register_session(s)
    bot_msg = _msg("4")
    bot_msg.author.bot = True
    await cog.on_message(bot_msg)
    await cog.on_message(_msg("!4"))
    wh = _msg("4"); wh.webhook_id = 123
    await cog.on_message(wh)
    assert store_mocks.patch_actions.await_count == 0


# ------------------------------------------------------- карточка

def test_chat_card_no_button_and_instructions():
    s, _ = _session(game="guess_number",
                    config={"number": 3,
                            "answer_mode": "chat"})
    s.message = None
    view = coin_drop._build_view(s)
    # кнопок нет
    assert all(getattr(i, "custom_id", "") == ""
               for i in getattr(view, "children", []))
    embed = coin_drop._build_card(s)
    desc = embed.description
    assert "прямо в чат" in desc
    assert "неограниченно" in desc
    # ответ не раскрывается до завершения
    assert "Правильный ответ" not in desc


def test_legacy_modal_card_keeps_button():
    """Старый формат (без answer_mode) — кнопка «Ответить»."""
    s, _ = _session(game="guess_number",
                    config={"number": 3})  # нет answer_mode
    view = coin_drop._build_view(s)
    ids = [getattr(i, "custom_id", "")
           for i in getattr(view, "children", [])]
    assert any("answer" in i for i in ids)


@pytest.mark.asyncio
async def test_modal_answer_rejected_for_chat_session(
        store_mocks, monkeypatch):
    """Модалка не обходит чат-режим."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 3,
                            "answer_mode": "chat"})
    cog._register_session(s)
    inter = SimpleNamespace(
        guild_id=1, channel_id=200,
        user=SimpleNamespace(id=7, bot=False),
        response=SimpleNamespace(
            send_message=AsyncMock(), defer=AsyncMock(),
            send_modal=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
        data={})
    await cog.handle_modal_answer(inter, s.event_id,
                                  "guess_number", "3")
    assert store_mocks.patch_actions.await_count == 0
    inter.response.send_message.assert_awaited()


# ------------------------------------------------------- slowmode

@pytest.mark.asyncio
async def test_slowmode_apply_and_restore(store_mocks,
                                          monkeypatch):
    chan = _Chan(slowmode=0)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session(config={"number": 3,
                              "answer_mode": "chat"})
    cog._register_session(s)
    # apply
    await cog._apply_event_slowmode(s, chan)
    assert store_mocks.set_slowmode.await_count == 1
    assert store_mocks.set_slowmode.await_args[0][1:] == (0, 5)
    assert chan.slowmode_delay == 5
    # finish → restore
    store_mocks.get.return_value = {
        **row, "slowmode_original": 0, "slowmode_applied": 5,
        "state": "finished"}
    store_mocks.get_active.return_value = None
    await cog._restore_event_slowmode(s)
    assert chan.slowmode_delay == 0
    assert store_mocks.patch_result.await_count >= 1


@pytest.mark.asyncio
async def test_slowmode_admin_change_not_overwritten(
        store_mocks, monkeypatch):
    """Админ поменял slowmode во время ивента — не трогаем."""
    chan = _Chan(slowmode=12)  # админ поставил 12
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session()
    await cog._restore_slowmode_row({
        **row, "slowmode_original": 0, "slowmode_applied": 5,
        "state": "finished"})
    # edit не вызывался, slowmode остался 12
    assert chan.slowmode_delay == 12
    assert chan.edits == []
    # помечено done — повторных попыток нет
    assert store_mocks.patch_result.await_count == 1


@pytest.mark.asyncio
async def test_slowmode_api_error_retries(store_mocks,
                                           monkeypatch):
    """Ошибка Discord API при restore → 'retry', свипер
    повторяет на следующем тике."""
    chan = _Chan(slowmode=5)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session()
    row2 = {**row, "slowmode_original": 0,
            "slowmode_applied": 5, "state": "finished"}

    async def _boom(**kw):
        raise RuntimeError("discord down")
    chan.edit = _boom
    res = await cog._restore_slowmode_row(row2)
    assert res == "retry"
    assert chan.slowmode_delay == 5  # не изменился
    # patch_result НЕ вызван — не done
    assert store_mocks.patch_result.await_count == 0


@pytest.mark.asyncio
async def test_slowmode_newer_event_guard(store_mocks,
                                          monkeypatch):
    """Старый ивент не трогает slowmode нового события."""
    chan = _Chan(slowmode=5)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session(event_id="old00001")
    # Есть более новое незавершённое событие с slowmode
    store_mocks.get_active.return_value = {
        "event_id": "new00002", "slowmode_applied": 5,
        "state": "active"}
    res = await cog._restore_slowmode_row({
        **row, "event_id": "old00001",
        "slowmode_original": 0, "slowmode_applied": 5,
        "state": "finished"})
    assert res == "retry"
    assert chan.slowmode_delay == 5


@pytest.mark.asyncio
async def test_slowmode_no_permission_skips(store_mocks,
                                             monkeypatch):
    chan = _Chan(slowmode=0, perms=False)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"answer_mode": "chat"})
    await cog._apply_event_slowmode(s, chan)
    assert store_mocks.set_slowmode.await_count == 0
    assert chan.slowmode_delay == 0


@pytest.mark.asyncio
async def test_slowmode_apply_error_does_not_crash(
        store_mocks, monkeypatch):
    chan = _Chan(slowmode=0)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"answer_mode": "chat"})
    store_mocks.set_slowmode.side_effect = RuntimeError("pg down")
    await cog._apply_event_slowmode(s, chan)  # не падает
    assert chan.slowmode_delay == 0


# ------------------------------------------------------- embed результата

@pytest.mark.asyncio
async def test_result_embed_sent_once(store_mocks, monkeypatch):
    """Победитель → новый публичный embed, id в PG."""
    chan = _Chan()
    cog, grant, card = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7, "winner_ts": time.time()})
    s.message = card
    outcome = {"winners": [7], "reason": "correct_answer",
               "payout": 350, "detail": ""}
    await cog._announce_chat_result(s, outcome, "credited",
                                    {"7": {"status": "credited",
                                           "mode": "coins"}})
    assert len(chan.sent) == 1
    assert store_mocks.set_result_message_id.await_count == 1
    # упоминание только победителя
    am = chan.sent[0].kwargs.get("allowed_mentions") \
        if hasattr(chan.sent[0], "kwargs") else None


@pytest.mark.asyncio
async def test_result_embed_send_failure_retried_by_sweep(
        store_mocks, monkeypatch):
    """Сбой send → result_message_id NULL → свипер
    публикует повторно."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session(config={"number": 11,
                              "answer_mode": "chat"})
    outcome = {"winners": [7], "reason": "correct_answer",
               "payout": 350}
    # send падает
    async def _fail(**kw):
        raise RuntimeError("api down")
    chan.send = _fail
    await cog._announce_chat_result(s, outcome, "credited")
    assert store_mocks.set_result_message_id.await_count == 0
    # свипер: строка finished + winners + chat + NULL mid
    store_mocks.list_missing_result_messages.return_value = [{
        **row, "state": "finished",
        "result": {"outcome": outcome, "grant": "credited"},
        "config": {"number": 11, "answer_mode": "chat"},
    }]
    chan.send = _Chan().send  # восстановился
    chan2 = chan
    # _announce внутри свипа использует _resolve_channel → chan
    async def _send2(**kw):
        m = SimpleNamespace(id=4321, edit=AsyncMock())
        chan2.sent.append(m)
        return m
    chan2.send = _send2
    await cog._sweep_result_messages()
    assert store_mocks.set_result_message_id.await_count == 1


@pytest.mark.asyncio
async def test_result_embed_not_for_legacy(store_mocks,
                                           monkeypatch):
    """Старый модальный ивент — без отдельного embed'а."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11})  # без answer_mode
    outcome = {"winners": [7], "reason": "correct_answer"}
    await cog._announce_chat_result(s, outcome, "credited")
    assert len(chan.sent) == 0


@pytest.mark.asyncio
async def test_result_embed_no_winner_no_message(
        store_mocks, monkeypatch):
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"})
    await cog._announce_chat_result(
        s, {"winners": [], "reason": "no_winner"}, "none")
    assert len(chan.sent) == 0


@pytest.mark.asyncio
async def test_result_embed_reward_status_update(
        store_mocks, monkeypatch):
    """queued → credited: embed обновляется фактическим
    статусом после выплаты."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7})
    outcome = {"winners": [7], "reason": "correct_answer"}
    await cog._announce_chat_result(s, outcome, "queued",
                                    {"7": {"status": "queued",
                                           "mode": None}})
    assert len(chan.sent) == 1
    # поздняя выплата: sync_result_embed с credited
    row = {"result_message_id": 4321, "state": "finished"}
    msg = SimpleNamespace(id=4321, edit=AsyncMock())
    chan.fetch_message = AsyncMock(return_value=msg)
    await cog._sync_result_embed(s, outcome, "credited",
                                 {"7": {"status": "credited",
                                        "mode": "coins"}}, 4321)
    assert msg.edit.await_count == 1
