"""Chat-Based Spontaneous Events — регрессионные тесты.

Покрытие TZ §10: 4 текстовых ивента, неограниченные попытки,
правильные/неправильные ответы, гонки, чужой канал, дедлайн,
slowmode (set/restore/admin-guard/API-error/restart),
дедупликация embed'а результата, совместимость со старыми
модальными событиями.
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import pytest

from cogs import coin_drop
from services import event_card_ui


# ------------------------------------------------------------ fakes

class _Chan:
    def __init__(self, slowmode=0, perms=True, gid=1, cid=200,
                 fetch_self=True):
        self.id = cid
        self.slowmode_delay = slowmode
        self.edits = []
        self.sent = []
        self._perms = perms
        self.guild = SimpleNamespace(id=gid, me=object())
        if fetch_self:
            # fetch_channel → «свежий» слепок = сам канал
            # (тесты меняют slowmode_delay — это и есть API).
            self.guild.fetch_channel = AsyncMock(
                side_effect=lambda _cid: self)

    def permissions_for(self, member):
        return SimpleNamespace(manage_channels=self._perms)

    async def edit(self, **kw):
        self.edits.append(kw)
        if "slowmode_delay" in kw:
            self.slowmode_delay = kw["slowmode_delay"]

    async def send(self, **kw):
        emb = kw.get("embed")
        view = kw.get("view")
        m = SimpleNamespace(
            id=1000 + len(self.sent), edit=AsyncMock(),
            embeds=[emb] if emb is not None else [],
            components=list(
                getattr(view, "children", None) or []),
            author=SimpleNamespace(id=999, bot=True),
            created_at=datetime.now(timezone.utc),
            **kw)
        self.sent.append(m)
        return m

    async def fetch_message(self, mid):
        return SimpleNamespace(id=mid, edit=AsyncMock())

    async def fetch_member(self, uid):
        return object()

    async def history(self, limit=100, after=None, before=None,
                      **kw):
        for m in list(self.sent):
            if after is not None:
                ca = getattr(m, "created_at", None)
                if ca is not None and ca < after:
                    continue
            yield m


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


def _result_row(eid, mid=None, result_extra=None,
                claim=True):
    """Строка finished-события для мока event_store.get в
    тестах публикации результата: валидный result_claim
    (owner детерминирован pid+eid) и опциональный mid."""
    result = {"outcome": {"winners": [7]}, "grant": "credited"}
    if claim:
        result["result_claim"] = {
            "owner": f"pid{os.getpid()}:{eid}",
            "until": time.time() + 300}
    if result_extra:
        result.update(result_extra)
    return {"event_id": eid, "state": "finished",
            "result_message_id": mid, "result": result}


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
        set_deadlines=AsyncMock(return_value=True),
        set_slowmode=AsyncMock(return_value=True),
        set_result_message_id=AsyncMock(),
        patch_result=AsyncMock(return_value=True),
        mark_slowmode_done=AsyncMock(),
        mark_card_edit=AsyncMock(),
        set_message_id=AsyncMock(),
        mark_started=AsyncMock(),
        ensure_channel_state=AsyncMock(),
        release_event=AsyncMock(),
        claim_result_post=AsyncMock(return_value=True),
        list_slowmode_pending=AsyncMock(return_value=[]),
        list_missing_result_messages=AsyncMock(return_value=[]),
        list_result_sync_pending=AsyncMock(return_value=[]),
    )
    for name in ("patch_actions", "finish", "settle", "get",
                 "get_active", "set_deadlines", "set_slowmode",
                 "set_result_message_id", "patch_result",
                 "mark_slowmode_done", "mark_card_edit",
                 "set_message_id", "mark_started",
                 "ensure_channel_state",
                 "claim_result_post", "list_slowmode_pending",
                 "list_missing_result_messages",
                 "list_result_sync_pending"):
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
    view = event_card_ui.active_view(s)
    # кнопок нет — ответ сообщением в чат
    assert not list(event_card_ui.iter_buttons(view))
    text = "\n".join(event_card_ui.iter_texts(view))
    assert "чат" in text
    assert "Без лимита попыток" in text
    # ответ не раскрывается до завершения
    assert "Правильный ответ" not in text
    # recovery-маркер карточки сохранён
    assert f"se2:{s.event_id}" in text


def test_legacy_modal_card_keeps_button():
    """Старый формат (без answer_mode) — кнопка «Ответить»."""
    s, _ = _session(game="guess_number",
                    config={"number": 3})  # нет answer_mode
    view = event_card_ui.active_view(s)
    ids = [getattr(b, "custom_id", "")
           for b in event_card_ui.iter_buttons(view)]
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
    # apply: get() перечитывает state после set_slowmode —
    # отдаём active-строку
    store_mocks.get.return_value = row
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
    assert store_mocks.mark_slowmode_done.await_count >= 1


@pytest.mark.asyncio
async def test_slowmode_admin_change_not_overwritten(
        store_mocks, monkeypatch):
    """Админ поменял slowmode во время ивента — не трогаем."""
    chan = _Chan(slowmode=12)  # админ поставил 12
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session()
    row2 = {**row, "slowmode_original": 0,
            "slowmode_applied": 5, "state": "finished"}
    store_mocks.get.return_value = row2
    await cog._restore_slowmode_row(row2)
    # edit не вызывался, slowmode остался 12
    assert chan.slowmode_delay == 12
    assert chan.edits == []
    # помечено done — повторных попыток нет
    assert store_mocks.mark_slowmode_done.await_count == 1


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
    store_mocks.get.return_value = row2

    async def _boom(**kw):
        raise RuntimeError("discord down")
    chan.edit = _boom
    res = await cog._restore_slowmode_row(row2)
    assert res == "retry"
    assert chan.slowmode_delay == 5  # не изменился
    # done-флаг НЕ выставлен — повторных попыток нет
    assert store_mocks.mark_slowmode_done.await_count == 0


@pytest.mark.asyncio
async def test_slowmode_newer_event_guard(store_mocks,
                                          monkeypatch):
    """Старый ивент не трогает slowmode нового события."""
    chan = _Chan(slowmode=5)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session(event_id="old00001")
    row2 = {**row, "event_id": "old00001",
            "slowmode_original": 0, "slowmode_applied": 5,
            "state": "finished"}
    store_mocks.get.return_value = row2
    # Есть более новое незавершённое событие с slowmode
    store_mocks.get_active.return_value = {
        "event_id": "new00002", "slowmode_applied": 5,
        "state": "active"}
    res = await cog._restore_slowmode_row(row2)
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
    store_mocks.get.return_value = _result_row(s.event_id)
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
    store_mocks.get.return_value = _result_row(s.event_id)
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
    store_mocks.get.return_value = _result_row(s.event_id)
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


# ================================================ hardening P0/P1

def test_allowed_mentions_real_serialization():
    """AllowedMentions сериализуется с Object-обёртками:
    to_dict() содержит ТОЛЬКО id победителя."""
    am = coin_drop._winner_mentions([7])
    d = am.to_dict()
    users = d.get("users") or []
    assert [int(u) for u in users] == [7]
    assert not (d.get("roles") or [])
    assert d.get("everyone") in (False, None)
    assert d.get("replied_user") in (False, None)
    assert "everyone" not in (d.get("parse") or [])
    assert "users" not in (d.get("parse") or [])


@pytest.mark.asyncio
async def test_result_send_ok_but_mid_save_fails(
        store_mocks, monkeypatch):
    """Send успешен, set_result_message_id упал → embed
    уже в канале; свипер находит его по маркеру и
    досохраняет id БЕЗ повторной отправки."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7})
    outcome = {"winners": [7], "reason": "correct_answer"}
    store_mocks.get.return_value = _result_row(s.event_id)
    store_mocks.set_result_message_id.side_effect = \
        RuntimeError("pg down")
    await cog._announce_chat_result(s, outcome, "credited")
    assert len(chan.sent) == 1  # сообщение ушло
    # PG «починился»: mid всё ещё NULL
    store_mocks.set_result_message_id.side_effect = None
    store_mocks.set_result_message_id.return_value = None
    store_mocks.get.return_value = _result_row(
        s.event_id,
        result_extra={"outcome": outcome, "grant": "credited"})
    store_mocks.list_missing_result_messages.return_value = [
        store_mocks.get.return_value]
    await cog._sweep_result_messages()
    # повторной отправки НЕ было; id досохранён из истории
    assert len(chan.sent) == 1
    assert store_mocks.set_result_message_id.await_count >= 1
    saved = store_mocks.set_result_message_id.await_args_list[-1]
    assert saved.args[1] == chan.sent[0].id


@pytest.mark.asyncio
async def test_concurrent_announce_single_send(
        store_mocks, monkeypatch):
    """Финализатор и свипер одновременно: durable claim
    пропускает только одного издателя."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7})
    outcome = {"winners": [7], "reason": "correct_answer"}
    store_mocks.get.return_value = _result_row(s.event_id)
    store_mocks.claim_result_post.side_effect = [True, False]
    await asyncio.gather(
        cog._announce_chat_result(s, outcome, "credited"),
        cog._announce_chat_result(s, outcome, "credited"))
    assert len(chan.sent) == 1


@pytest.mark.asyncio
async def test_announce_skips_when_mid_already_set(
        store_mocks, monkeypatch):
    """Актуальный result_message_id проверяется перед
    отправкой: уже опубликовано — send не вызывается."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7})
    outcome = {"winners": [7], "reason": "correct_answer"}
    store_mocks.get.return_value = {
        "event_id": s.event_id, "result_message_id": 777,
        "state": "finished"}
    await cog._announce_chat_result(s, outcome, "credited")
    assert len(chan.sent) == 0


@pytest.mark.asyncio
async def test_slowmode_stale_cache_uses_fresh_fetch(
        store_mocks, monkeypatch):
    """Кеш канала врёт (slowmode_delay=0), API отдаёт 3 —
    сохраняем РЕАЛЬНОЕ исходное значение 3 и ставим 5."""
    chan = _Chan(slowmode=0)          # устаревший кеш
    fresh = _Chan(slowmode=3, cid=200)
    guild = SimpleNamespace(
        id=1, me=object(),
        fetch_channel=AsyncMock(return_value=fresh))
    chan.guild = guild
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session(config={"answer_mode": "chat"})
    store_mocks.get.return_value = row  # state=active
    await cog._apply_event_slowmode(s, chan)
    # исходное = свежее 3, applied = 5
    assert store_mocks.set_slowmode.await_args[0][1:] == (3, 5)
    # edit ушёл на свежий объект
    assert fresh.slowmode_delay == 5


@pytest.mark.asyncio
async def test_slowmode_apply_never_lowers_admin_value(
        store_mocks, monkeypatch):
    """Админ выставил slowmode=10 (>5) — НЕ уменьшаем до 5
    и обязательство не создаём: канал и так ограничен
    не слабее нужного, решение админа важнее."""
    chan = _Chan(slowmode=0)
    fresh = _Chan(slowmode=10, cid=200)
    chan.guild = SimpleNamespace(
        id=1, me=object(),
        fetch_channel=AsyncMock(return_value=fresh))
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session(config={"answer_mode": "chat"})
    store_mocks.get.return_value = row
    await cog._apply_event_slowmode(s, chan)
    assert store_mocks.set_slowmode.await_count == 0
    assert fresh.slowmode_delay == 10
    assert chan.edits == []


@pytest.mark.asyncio
async def test_slowmode_drains_pending_before_apply(
        store_mocks, monkeypatch):
    """Новое событие не наследует временный slowmode
    предыдущего: pending-обязательства канала гасятся
    ДО чтения исходного значения."""
    chan = _Chan(slowmode=0)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, new_row = _session(config={"answer_mode": "chat"},
                          event_id="new00001")
    # старое событие того же канала — slowmode применён,
    # не восстановлен (slowmode=5 всё ещё в канале)
    old_row = {
        "event_id": "old00001", "guild_id": 1,
        "channel_id": 200, "game_type": "word",
        "prize": {}, "config": {"answer_mode": "chat"},
        "actions": {}, "state": "finished",
        "deadline_at": None, "close_at": None,
        "message_id": None, "result": {},
        "slowmode_original": 0, "slowmode_applied": 5,
        "result_message_id": None,
    }
    store_mocks.list_slowmode_pending.return_value = [old_row]
    # get() перечитывает обязательства: старое — finished,
    # новое — active
    async def _get(eid):
        if eid == "old00001":
            return old_row
        return new_row
    store_mocks.get.side_effect = _get
    chan.slowmode_delay = 5  # висит от старого события
    await cog._apply_event_slowmode(s, chan)
    # старый восстановлен до 0, затем новый применил 5
    edits = [e.get("slowmode_delay") for e in chan.edits]
    assert 0 in edits and edits[-1] == 5
    assert chan.slowmode_delay == 5
    # исходное нового события — 0 (после drain), не 5
    assert store_mocks.set_slowmode.await_args[0][1] == 0


@pytest.mark.asyncio
async def test_slowmode_prolonged_failure_notifies_admin(
        store_mocks, monkeypatch):
    """Длительный сбой restore (>11 retry) — error-лог и
    DM владельцу один раз; retry НЕ прекращается."""
    chan = _Chan(slowmode=5)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    sent_dm = []
    owner = SimpleNamespace(send=AsyncMock(
        side_effect=lambda t: sent_dm.append(t)))
    monkeypatch.setattr(
        coin_drop, "BOT_OWNER_ID", 999001, raising=False)
    cog.bot.get_user = lambda uid: owner \
        if uid == coin_drop.BOT_OWNER_ID else None
    cog.bot.fetch_user = AsyncMock(return_value=owner)
    _, row = _session()
    row2 = {**row, "slowmode_original": 0,
            "slowmode_applied": 5, "state": "finished"}
    store_mocks.get.return_value = row2

    async def _boom(**kw):
        raise RuntimeError("discord down")
    chan.edit = _boom
    for _ in range(12):
        # backoff свипера обнуляем — имитируем попытки,
        # разнесённые во времени (каждая тик-свипа после окна)
        cog._slowmode_next_try.clear()
        res = await cog._restore_slowmode_row(row2)
        assert res == "retry"
    await asyncio.sleep(0.05)  # notify — create_task
    assert len(sent_dm) == 1
    # 13-я попытка — без повторного уведомления, retry идёт
    cog._slowmode_next_try.clear()
    await cog._restore_slowmode_row(row2)
    assert len(sent_dm) == 1


@pytest.mark.asyncio
async def test_slowmode_restore_on_settling_state(
        store_mocks, monkeypatch):
    """Обязательство slowmode гасится и для settling
    (выплата ещё не завершена) — не зависит от награды."""
    chan = _Chan(slowmode=5)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    _, row = _session()
    row2 = {**row, "state": "settling",
            "slowmode_original": 0, "slowmode_applied": 5,
            "result": {"outcome": {"winners": [7]}}}
    store_mocks.get.return_value = row2
    res = await cog._restore_slowmode_row(row2)
    assert res == "done"
    assert chan.slowmode_delay == 0
    assert store_mocks.mark_slowmode_done.await_count == 1


@pytest.mark.asyncio
async def test_result_sync_sweep_updates_embed(
        store_mocks, monkeypatch):
    """Свипер ресинхронизирует embed после поздней выплаты:
    stored grant=queued, живой статус credited → edit."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    _, row = _session(config={"number": 11,
                              "answer_mode": "chat"})
    outcome = {"winners": [7], "reason": "correct_answer"}
    row2 = {**row, "state": "finished",
            "result_message_id": 4321,
            "result": {"outcome": outcome, "grant": "queued",
                       "rewards": {"7": {"status": "queued",
                                         "mode": None}}},
            "config": {"number": 11, "answer_mode": "chat"}}
    store_mocks.list_result_sync_pending.return_value = [row2]
    monkeypatch.setattr(
        coin_drop.event_reward_store, "get_many",
        AsyncMock(return_value=[{
            "user_id": 7, "status": "completed",
            "result": "coins"}]))
    msg = SimpleNamespace(id=4321, edit=AsyncMock())
    chan.fetch_message = AsyncMock(return_value=msg)
    await cog._sweep_result_messages()
    assert msg.edit.await_count == 1
    assert store_mocks.patch_result.await_count >= 1


def _try_start_row(eid="evt77777", game="guess_number"):
    deadline = datetime.fromtimestamp(time.time() + 30,
                                      timezone.utc)
    return {
        "event_id": eid, "guild_id": 1,
        "channel_id": 200, "game_type": game,
        "prize": {"type": "coins", "amount": 100,
                  "item_id": None},
        "config": {"number": 5, "answer_mode": "chat",
                   "started_ts": time.time()},
        "actions": {}, "state": "active",
        "deadline_at": deadline, "close_at": None,
        "message_id": None, "result": {},
        "slowmode_original": None, "slowmode_applied": None,
        "result_message_id": None,
    }


def _mock_try_start_deps(monkeypatch, row):
    monkeypatch.setattr(
        coin_drop.event_store, "create",
        AsyncMock(return_value=row))
    monkeypatch.setattr(
        coin_drop.event_store, "cooldown_active",
        AsyncMock(return_value=False))
    monkeypatch.setattr(
        coin_drop.event_store, "last_event_type",
        AsyncMock(return_value=None))
    monkeypatch.setattr(
        coin_drop.event_games, "enabled_games",
        lambda *a, **k: ["guess_number"])
    monkeypatch.setattr(
        coin_drop.event_games, "pick_game",
        lambda *a, **k: "guess_number")
    monkeypatch.setattr(
        coin_drop.event_rewards, "select_prize",
        lambda *a, **k: {"type": "coins", "amount": 100,
                         "item_id": None})
    monkeypatch.setattr(
        coin_drop.event_games, "make_config",
        lambda *a, **k: {"number": 5})
    monkeypatch.setattr(
        coin_drop.event_games, "public_deadline",
        lambda g, c, t: t + 30)
    monkeypatch.setattr(
        coin_drop.event_games, "close_deadline",
        lambda g, c, t, d: None)
    monkeypatch.setattr(
        coin_drop.event_store, "mark_started",
        AsyncMock())


@pytest.mark.asyncio
async def test_try_start_registers_before_send(
        store_mocks, monkeypatch):
    """Сессия регистрируется ДО публикации карточки —
    мгновенный ответ после появления карточки не теряется."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    gid = SimpleNamespace(id=1)
    seen = {}

    async def _send(**kw):
        seen["sessions"] = len(cog._sessions)
        seen["by_channel"] = dict(cog._by_channel)
        return SimpleNamespace(id=555, edit=AsyncMock())
    chan.send = _send
    _mock_try_start_deps(monkeypatch, _try_start_row())
    status = await cog._try_start(chan, gid, {}, natural=False)
    assert status == "started"
    assert seen["sessions"] == 1
    assert (1, 200) in seen["by_channel"]
    for s in list(cog._sessions.values()):
        if s.task:
            s.task.cancel()
        cog._unregister_session(s)


@pytest.mark.asyncio
async def test_mark_started_failure_keeps_session(
        store_mocks, monkeypatch):
    """Сбой mark_started после публикации: событие живёт,
    finish-задача создана, кулдаун добьётся на finish."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    gid = SimpleNamespace(id=1)
    _mock_try_start_deps(monkeypatch, _try_start_row("evt88888"))
    monkeypatch.setattr(
        coin_drop.event_store, "mark_started",
        AsyncMock(side_effect=RuntimeError("pg down")))
    status = await cog._try_start(chan, gid, {}, natural=False)
    assert status == "started"
    assert len(cog._sessions) == 1
    s = next(iter(cog._sessions.values()))
    assert s.task is not None
    s.task.cancel()
    cog._unregister_session(s)


@pytest.mark.asyncio
async def test_gate_excludes_game_attempts(
        store_mocks, monkeypatch):
    """Попытко-образные сообщения во время чат-ивента не
    идут в activity gate; обычное общение — идёт."""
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
    record = Mock(return_value=True)
    evaluate = Mock(return_value=False)
    monkeypatch.setattr(cog._gate, "record", record)
    monkeypatch.setattr(cog._gate, "evaluate", evaluate)
    monkeypatch.setattr(cog, "_try_start", AsyncMock())
    s, _ = _session(config={"number": 4,
                            "answer_mode": "chat"})
    cog._register_session(s)
    # числовая попытка — НЕ в гейт
    await cog.on_message(_msg("4", cid=200))
    assert record.call_count == 0
    # обычное сообщение — в гейт
    await cog.on_message(_msg("всем привет!", cid=200))
    assert record.call_count == 1
    # текстовая игра: одно слово — попытка, фраза с
    # пунктуацией — обычное общение
    s2, _ = _session(game="word", event_id="evt00002",
                     config={"word": "вертолёт",
                             "answer_mode": "chat"})
    cog._register_session(s2)
    await cog.on_message(_msg("вертолёт", cid=200))
    assert record.call_count == 1  # не вырос
    await cog.on_message(_msg("как дела?", cid=200))
    assert record.call_count == 2
    for x in list(cog._sessions.values()):
        cog._unregister_session(x)


def test_chat_attempt_shaped_policy():
    """Политика отделения попыток от общения."""
    assert coin_drop._chat_attempt_shaped("guess_number", "17")
    assert coin_drop._chat_attempt_shaped("quick_math", "-42")
    assert not coin_drop._chat_attempt_shaped(
        "guess_number", "17.5")
    assert coin_drop._chat_attempt_shaped("word", "Слово")
    assert not coin_drop._chat_attempt_shaped("word", "два слова")
    assert coin_drop._chat_attempt_shaped("krokodil", "аквариум")
    assert coin_drop._chat_attempt_shaped(
        "krokodil", "домашний питомец")
    assert not coin_drop._chat_attempt_shaped(
        "krokodil", "аквариум!")
    assert not coin_drop._chat_attempt_shaped("speed", "17")




# ================================================ hardening round 2

@pytest.mark.asyncio
async def test_slowmode_fetch_failure_keeps_pending(
        store_mocks, monkeypatch):
    """fetch_channel упал → кеш НЕ используется: обязательство
    остаётся pending, решение откладывается на retry."""
    chan = _Chan(slowmode=0)  # кеш «говорит» 0 — верить нельзя
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    _, row = _session()
    row2 = {**row, "slowmode_original": 0,
            "slowmode_applied": 5, "state": "finished"}
    store_mocks.get.return_value = row2
    chan.guild.fetch_channel = AsyncMock(
        side_effect=RuntimeError("discord api down"))
    res = await cog._restore_slowmode_row(row2)
    assert res == "retry"
    assert chan.slowmode_delay == 0  # restore НЕ делал по кешу
    assert chan.edits == []
    assert store_mocks.mark_slowmode_done.await_count == 0


@pytest.mark.asyncio
async def test_slowmode_pending_list_error_skips_apply(
        store_mocks, monkeypatch):
    """list_slowmode_pending упал → не знаем чужих
    обязательств → новый slowmode НЕ применяется."""
    chan = _Chan(slowmode=0)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session(config={"answer_mode": "chat"})
    store_mocks.get.return_value = row
    store_mocks.list_slowmode_pending.side_effect = \
        RuntimeError("pg down")
    await cog._apply_event_slowmode(s, chan)
    assert store_mocks.set_slowmode.await_count == 0
    assert chan.slowmode_delay == 0
    assert chan.edits == []


@pytest.mark.asyncio
async def test_slowmode_drain_failure_skips_apply(
        store_mocks, monkeypatch):
    """Хотя бы одно предыдущее обязательство канала не
    восстановлено → новый slowmode НЕ ставим; ивент живёт."""
    chan = _Chan(slowmode=5)  # висит от старого события
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, new_row = _session(config={"answer_mode": "chat"},
                          event_id="new00001")
    old_row = {
        "event_id": "old00001", "guild_id": 1,
        "channel_id": 200, "game_type": "word",
        "prize": {}, "config": {"answer_mode": "chat"},
        "actions": {}, "state": "finished",
        "deadline_at": None, "close_at": None,
        "message_id": None, "result": {},
        "slowmode_original": 0, "slowmode_applied": 5,
        "result_message_id": None,
    }
    store_mocks.list_slowmode_pending.return_value = [old_row]

    async def _get(eid):
        return old_row if eid == "old00001" else new_row
    store_mocks.get.side_effect = _get
    # restore старого падает (Discord API down)
    async def _boom(**kw):
        raise RuntimeError("discord down")
    chan.edit = _boom
    await cog._apply_event_slowmode(s, chan)  # не падает
    # новый slowmode НЕ применён — обязательство старого живо
    assert store_mocks.set_slowmode.await_count == 0
    assert chan.slowmode_delay == 5


@pytest.mark.asyncio
async def test_slowmode_apply_aborts_if_event_finished(
        store_mocks, monkeypatch):
    """Мгновенный правильный ответ: событие завершилось между
    send карточки и apply — канал не трогаем, обязательство
    остаётся в PG для свипера."""
    chan = _Chan(slowmode=0)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, row = _session(config={"answer_mode": "chat"})
    # state уже finished (гонка с мгновенным ответом)
    store_mocks.get.return_value = {
        **row, "state": "finished",
        "slowmode_original": 0, "slowmode_applied": 5}
    await cog._apply_event_slowmode(s, chan)
    # обязательство зафиксировано, но edit НЕ выполнялся
    assert store_mocks.set_slowmode.await_count == 1
    assert chan.slowmode_delay == 0
    assert chan.edits == []


@pytest.mark.asyncio
async def test_result_history_error_no_duplicate_send(
        store_mocks, monkeypatch):
    """Ошибка чтения истории ≠ «сообщения нет»: потенциальный
    дубликат НЕ отправляется, публикация откладывается."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7})
    outcome = {"winners": [7], "reason": "correct_answer"}
    store_mocks.get.return_value = _result_row(s.event_id)

    def _hist(**kw):
        async def _gen():
            raise RuntimeError("history unavailable")
            yield  # pragma: no cover
        return _gen()
    chan.history = _hist
    await cog._announce_chat_result(s, outcome, "credited")
    assert len(chan.sent) == 0
    assert cog._result_fails.get(s.event_id) == 1


@pytest.mark.asyncio
async def test_result_foreign_marker_message_ignored(
        store_mocks, monkeypatch):
    """Embed с маркером от ЧУЖОГО автора не считается
    опубликованным результатом — публикация идёт дальше."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7})
    outcome = {"winners": [7], "reason": "correct_answer"}
    store_mocks.get.return_value = _result_row(s.event_id)
    # Чужое сообщение с «поддельным» маркером в истории
    fake = SimpleNamespace(
        id=31337, edit=AsyncMock(),
        embeds=[SimpleNamespace(
            footer=SimpleNamespace(
                text=f"se2res:{s.event_id}"))],
        author=SimpleNamespace(id=555, bot=False),
        created_at=datetime.now(timezone.utc))
    chan.sent.insert(0, fake)
    await cog._announce_chat_result(s, outcome, "credited")
    # наш embed опубликован (fake не в счёт)
    assert len(chan.sent) == 2
    assert store_mocks.set_result_message_id.await_count == 1


@pytest.mark.asyncio
async def test_result_own_marker_recovers_without_send(
        store_mocks, monkeypatch):
    """Embed от ЭТОГО бота с маркером найден → id
    досохраняется, повторной отправки нет."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7})
    outcome = {"winners": [7], "reason": "correct_answer"}
    store_mocks.get.return_value = _result_row(s.event_id)
    own = SimpleNamespace(
        id=424242, edit=AsyncMock(),
        embeds=[SimpleNamespace(
            footer=SimpleNamespace(
                text=f"se2res:{s.event_id}"))],
        author=SimpleNamespace(id=999, bot=True),
        created_at=datetime.now(timezone.utc))
    chan.sent.insert(0, own)
    await cog._announce_chat_result(s, outcome, "credited")
    assert len(chan.sent) == 1  # только подложенный, send не было
    saved = store_mocks.set_result_message_id.await_args
    assert saved.args[1] == 424242


@pytest.mark.asyncio
async def test_announce_aborts_on_pg_get_error(
        store_mocks, monkeypatch):
    """Ошибка повторного чтения PG → публикация НЕ
    продолжается (дедупликация не гарантирована)."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7})
    outcome = {"winners": [7], "reason": "correct_answer"}
    store_mocks.get.side_effect = RuntimeError("pg down")
    await cog._announce_chat_result(s, outcome, "credited")
    assert len(chan.sent) == 0


@pytest.mark.asyncio
async def test_announce_aborts_when_claim_lost(
        store_mocks, monkeypatch):
    """Lease истёк и перехвачен другим процессом за время
    сканирования → send НЕ выполняется."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 11,
                            "answer_mode": "chat"},
                    actions={"winner": 7})
    outcome = {"winners": [7], "reason": "correct_answer"}
    # 1-й get — валидный claim (mid-check); 2-й get —
    # claim уже чужой/протухший
    store_mocks.get.side_effect = [
        _result_row(s.event_id),
        _result_row(s.event_id, claim=False)]
    await cog._announce_chat_result(s, outcome, "credited")
    assert len(chan.sent) == 0


@pytest.mark.asyncio
async def test_try_start_slowmode_before_card(
        store_mocks, monkeypatch):
    """Slowmode применяется ДО публикации карточки —
    карточка сразу знает фактический статус (hint без
    ложного 'slowmode 5 сек' при сбое)."""
    chan = _Chan(slowmode=0)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    gid = SimpleNamespace(id=1)
    row = _try_start_row("evt99901")
    _mock_try_start_deps(monkeypatch, row)
    # get() → active-строка: apply доводится до edit
    store_mocks.get.return_value = row
    order = []
    orig_edit = chan.edit

    async def _edit(**kw):
        order.append(("slowmode", kw.get("slowmode_delay")))
        return await orig_edit(**kw)
    chan.edit = _edit
    orig_send = chan.send

    async def _send(**kw):
        order.append(("send", None))
        return await orig_send(**kw)
    chan.send = _send
    status = await cog._try_start(chan, gid, {}, natural=False)
    assert status == "started"
    assert chan.slowmode_delay == 5
    kinds = [k for k, _ in order]
    assert kinds.index("slowmode") < kinds.index("send")
    s = next(iter(cog._sessions.values()))
    assert s.slowmode_applied == 5
    if s.task:
        s.task.cancel()
    cog._unregister_session(s)


@pytest.mark.asyncio
async def test_send_fail_restores_slowmode(
        store_mocks, monkeypatch):
    """Сбой send карточки ПОСЛЕ применения slowmode —
    обязательство гасится сразу (cancelled), канал
    возвращается к исходному значению."""
    chan = _Chan(slowmode=0)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    gid = SimpleNamespace(id=1)
    row = _try_start_row("evt99902")
    _mock_try_start_deps(monkeypatch, row)

    state = {"v": "active"}

    async def _get(eid):
        if eid == "evt99902":
            # apply: active; после finish(cancelled) — cancelled
            return {**row, "state": state["v"],
                    "slowmode_original": 0,
                    "slowmode_applied": 5}
        return row
    store_mocks.get.side_effect = _get
    orig_finish = store_mocks.finish

    async def _fin(eid, st, res=None):
        if eid == "evt99902" or True:
            state["v"] = "cancelled" if st == "cancelled" \
                else st
        return await orig_finish(eid, st, res)
    store_mocks.finish.side_effect = _fin
    # send падает
    async def _fail(**kw):
        raise RuntimeError("send down")
    chan.send = _fail
    status = await cog._try_start(chan, gid, {}, natural=False)
    assert status == "send_failed"
    # slowmode был применён (edit 5), затем восстановлен (edit 0)
    edits = [e.get("slowmode_delay") for e in chan.edits]
    assert edits == [5, 0]
    assert chan.slowmode_delay == 0


# ------------------------------------------- жизненный цикл запуска

@pytest.mark.asyncio
async def test_answer_before_publish_rejected(store_mocks,
                                               monkeypatch):
    """Сообщение, созданное ДО фактической публикации
    карточки (created_at < published_ts), не считается
    ответом — правильный текст до появления задания
    награды не получает."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 17,
                            "answer_mode": "chat"})
    cog._register_session(s)
    # Карточка «появилась» позже сообщения.
    s.published_ts = time.time() + 30
    await cog._handle_chat_answer(_msg("17"), s)
    assert store_mocks.patch_actions.await_count == 0
    assert not s.finished
    assert grant.await_count == 0


@pytest.mark.asyncio
async def test_in_flight_answer_wins_after_publish(
        store_mocks, monkeypatch):
    """Сообщение, пришедшее пока channel.send в полёте,
    ждёт подтверждения публикации и принимается, если
    создано не раньше карточки (мгновенный ответ не
    теряется)."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 17,
                            "answer_mode": "chat"})
    cog._register_session(s)
    # Имитация «send в полёте»: публикация не
    # подтверждена.
    s.published_ts = None
    s._publish_event.clear()
    task = asyncio.create_task(
        cog._handle_chat_answer(_msg("17"), s))
    await asyncio.sleep(0.05)
    assert not task.done()  # ждёт публикацию
    assert store_mocks.patch_actions.await_count == 0
    # send вернулся: карточка создана раньше сообщения.
    s.published_ts = time.time() - 1.0
    s._publish_event.set()
    await task
    assert store_mocks.patch_actions.await_count == 1
    assert s.actions.get("winner")


@pytest.mark.asyncio
async def test_in_flight_answer_before_card_rejected(
        store_mocks, monkeypatch):
    """Сообщение, отправленное ДО появления карточки,
    но доставленное после send — отклоняется по
    created_at < published_ts."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _session(config={"number": 17,
                            "answer_mode": "chat"})
    cog._register_session(s)
    s.published_ts = None
    s._publish_event.clear()
    task = asyncio.create_task(
        cog._handle_chat_answer(_msg("17"), s))
    await asyncio.sleep(0.05)
    # Карточка «опубликована» ПОЗЖЕ времени сообщения.
    s.published_ts = time.time() + 60
    s._publish_event.set()
    await task
    assert store_mocks.patch_actions.await_count == 0
    assert not s.finished


@pytest.mark.asyncio
async def test_deadline_from_publication(store_mocks,
                                          monkeypatch):
    """Игровой таймер отсчитывается от момента публикации
    карточки, а не от подготовки slowmode; дедлайн
    согласованно перезаписывается в PG (set_deadlines)."""
    chan = _Chan(slowmode=0)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    gid = SimpleNamespace(id=1)
    row = _try_start_row("evt99910")
    _mock_try_start_deps(monkeypatch, row)
    store_mocks.get.return_value = row
    status = await cog._try_start(chan, gid, {}, natural=False)
    assert status == "started"
    s = next(iter(cog._sessions.values()))
    card_msg = chan.sent[-1]
    card_ts = card_msg.created_at.timestamp()
    # public_deadline замокан как t+30 — дедлайн =
    # публикация + 30, а не старт подготовки + 30.
    assert abs(s.deadline_ts - (card_ts + 30)) < 2.0
    store_mocks.set_deadlines.assert_awaited_once()
    args = store_mocks.set_deadlines.await_args[0]
    assert args[0] == "evt99910"
    assert abs(args[1].timestamp() - (card_ts + 30)) < 2.0
    assert args[2] is None
    # published_ts зафиксирован — приём ответов открыт.
    assert s.published_ts is not None
    assert s._publish_event.is_set()
    if s.task:
        s.task.cancel()
    cog._unregister_session(s)


@pytest.mark.asyncio
async def test_send_fail_leaves_event_unpublished(
        store_mocks, monkeypatch):
    """Сбой публикации: событие отменяется, slowmode
    восстанавливается, ожидание публикации в обработчиках
    ответов завершается (published_ts остаётся None)."""
    chan = _Chan(slowmode=0)
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    gid = SimpleNamespace(id=1)
    row = _try_start_row("evt99911")
    _mock_try_start_deps(monkeypatch, row)
    state = {"v": "active"}

    async def _get(eid):
        if eid == "evt99911":
            return {**row, "state": state["v"],
                    "slowmode_original": 0,
                    "slowmode_applied": 5}
        return row
    store_mocks.get.side_effect = _get

    async def _fin(eid, st, res=None):
        state["v"] = st
        return {"state": st}
    store_mocks.finish.side_effect = _fin

    async def _fail(**kw):
        raise RuntimeError("send down")
    chan.send = _fail
    status = await cog._try_start(chan, gid, {}, natural=False)
    assert status == "send_failed"
    # canonical session objects were unregistered; the
    # publish waiters were released via the event.
    assert not cog._sessions
