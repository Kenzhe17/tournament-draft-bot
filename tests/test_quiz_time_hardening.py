"""P0 regression tests: restriction lock/fetch integrity, answer matcher
unambiguity. Discord API errors инъецируются моками."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from cogs.quiz_time import QuizTimeCog, Runtime
from services.quiz_time import engine as qm_engine
from services.quiz_time import restrictions as qm_restrictions
from storage.quiz_time_store import quiz_time_store

# ---------------------------------------------------------------- fakes

class _OW:
    """Минимальный PermissionOverwrite-совместимый объект для fake-канала."""

    def __init__(self, send_messages=None):
        self.send_messages = send_messages
        self._empty = send_messages is None

    def is_empty(self):
        return self._empty


class _Member:
    def __init__(self, uid: int):
        self.id = uid


class _Guild:
    id = 1

    def __init__(self, member=None, fetch_error=None, channel=None):
        self._member = member
        self._fetch_error = fetch_error
        self._channel = channel
        self.fetch_member = AsyncMock(
            side_effect=fetch_error) if fetch_error else AsyncMock(
            return_value=member)
        self.fetch_channel = AsyncMock(return_value=channel)

    def get_member(self, uid):
        return self._member if self._member and self._member.id == uid else None


class _Channel:
    def __init__(self, cid: int = 42, guild=None, overwrite=None):
        self.id = cid
        self.guild = guild
        self._overwrite = overwrite
        self.set_permissions = AsyncMock()
        self.slowmode_delay = 0
        self.type = discord.ChannelType.text

    def overwrites_for(self, member):
        if isinstance(self._overwrite, Exception):
            raise self._overwrite
        return self._overwrite


def _mgr(channel):
    return qm_restrictions.RestrictionManager(channel)


def _row(**kw):
    base = {"id": 7, "user_id": 100, "original_send_messages": None,
            "applied_send_messages": False,
            "status": "active", "session_id": "s", "round_id": "r",
            "guild_id": 1, "channel_id": 42}
    base.update(kw)
    return base


@pytest.fixture(autouse=True)
def _clean_member_locks():
    qm_restrictions._MEMBER_LOCKS.clear()
    yield
    qm_restrictions._MEMBER_LOCKS.clear()


# ------------------------------------------------------- P0.1 deadlock

@pytest.mark.asyncio
async def test_apply_fenced_out_no_deadlock(monkeypatch):
    """mark_restriction_applied=False → внутренний release под тем же
    member lock. Раньше release_one реентерабельно захватывал lock →
    deadlock; wait_for(2s) ловит регрессию."""
    ow = _OW(send_messages=True)
    ch = _Channel(overwrite=ow)
    member = _Member(100)
    guild = _Guild(member=member, channel=ch)
    ch.guild = guild
    guild._channel = ch
    mgr = _mgr(ch)

    calls = []

    async def fake_add(**kw):
        calls.append("add")
        return 7

    async def fake_applied(rid):
        calls.append("applied")
        return False  # ledger уже ушёл дальше → fenced_out

    async def fake_get(rid):
        return _row()

    async def fake_released(rid, conflict=None):
        calls.append("released")

    async def fake_failed(rid, note):
        calls.append(("failed", note))

    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "add_restriction", fake_add)
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "mark_restriction_applied", fake_applied)
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "get_restriction", fake_get)
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "mark_restriction_released", fake_released)
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "mark_restriction_failed", fake_failed)

    import datetime as _dt
    res = await asyncio.wait_for(
        mgr.apply(guild_id=1, user_id=100, session_id="s" * 32,
                  round_id="r" * 32,
                  release_after=_dt.datetime.now(_dt.UTC)
                  + _dt.timedelta(seconds=30)),
        timeout=2.0)
    assert res["ok"] is False and res["reason"] == "fenced_out"
    assert "released" in calls  # внутренний release отработал


# ------------------------------------------------- P0.2 fresh fetch

@pytest.mark.asyncio
async def test_apply_forbidden_fetch_keeps_no_blind_mute(monkeypatch):
    """Forbidden при fetch_channel → state_unavailable, ledger не создаётся,
    mute не ставится."""
    ch = _Channel(overwrite=_OW(send_messages=True))
    member = _Member(100)
    guild = _Guild(member=member, channel=ch)
    resp = SimpleNamespace(status=403, reason="Forbidden")
    guild.fetch_channel = AsyncMock(
        side_effect=discord.Forbidden(response=resp, message="no"))
    ch.guild = guild
    mgr = _mgr(ch)
    add = AsyncMock()
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "add_restriction", add)
    res = await mgr.apply(guild_id=1, user_id=100, session_id="s" * 32,
                          round_id="r" * 32, release_after=None)
    assert res["ok"] is False
    assert res["reason"].startswith("state_unavailable:forbidden")
    add.assert_not_called()
    ch.set_permissions.assert_not_called()


@pytest.mark.asyncio
async def test_release_member_fetch_transient_keeps_obligation(
        monkeypatch):
    """Timeout/HTTP при fetch_member → obligation сохраняется (failed),
    а не member_left/released."""
    ch = _Channel(overwrite=None)
    guild = _Guild(member=None,
                   fetch_error=TimeoutError("slow"), channel=ch)
    ch.guild = guild
    mgr = _mgr(ch)
    failed = AsyncMock()
    released = AsyncMock()
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "get_restriction", AsyncMock(return_value=_row()))
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "mark_restriction_failed", failed)
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "mark_restriction_released", released)
    res = await mgr.release_one(_row())
    assert res["ok"] is False
    failed.assert_awaited_once()
    released.assert_not_called()


@pytest.mark.asyncio
async def test_release_skips_when_ledger_already_done(monkeypatch):
    """После lock ledger перечитывается: released/conflict → no-op."""
    ch = _Channel(overwrite=_OW(send_messages=False))
    member = _Member(100)
    guild = _Guild(member=member, channel=ch)
    ch.guild = guild
    mgr = _mgr(ch)
    monkeypatch.setattr(
        qm_restrictions.quiz_time_store, "get_restriction",
        AsyncMock(return_value=_row(status="released")))
    sp = ch.set_permissions
    res = await mgr.release_one(_row())
    assert res["reason"] == "already_done"
    sp.assert_not_called()


@pytest.mark.asyncio
async def test_concurrent_apply_release_serialized(monkeypatch):
    """apply и release одного member не пересекаются (per-member lock)."""
    ch = _Channel(overwrite=_OW(send_messages=True))
    member = _Member(100)
    guild = _Guild(member=member, channel=ch)
    ch.guild = guild
    mgr = _mgr(ch)
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "get_restriction",
                        AsyncMock(return_value=_row(status="released")))
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "add_restriction", AsyncMock(return_value=7))
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "mark_restriction_applied", AsyncMock(
                            return_value=True))
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "mark_restriction_released", AsyncMock())
    monkeypatch.setattr(qm_restrictions.quiz_time_store,
                        "mark_restriction_failed", AsyncMock())

    async def slow_apply(**kw):
        await asyncio.sleep(0.05)
        return {"ok": True, "restriction_id": 7}

    # apply через mgr.apply напрямую (статический путь уже покрыт),
    # здесь проверяем что release_one не падает при параллельном apply.
    async def apply_bg():
        async with qm_restrictions._member_lock(ch.id, 100):
            await asyncio.sleep(0.05)

    async def release_bg():
        return await mgr.release_one(_row())

    await asyncio.wait_for(
        asyncio.gather(apply_bg(), release_bg()), timeout=2.0)


# ------------------------------------------------------- P0.9 matcher

def test_answer_matches_rejects_negation_and_enumeration():
    acc = ["Москва"]
    assert qm_engine.answer_matches("Москва", acc) == "Москва"
    assert qm_engine.answer_matches("Это точно не Москва", acc) is None
    assert qm_engine.answer_matches("Москва или Санкт-Петербург", acc) is None
    assert qm_engine.answer_matches("не Москва", acc) is None
    # Длинная подсказка с ответом внутри — не очки.
    long_msg = "я долго думал и наконец-то вспомнил что ответ это Москва"
    assert qm_engine.answer_matches(long_msg, acc) is None
    # Перечисление двух принятых ответов — неоднозначно.
    acc2 = ["Москва", "Санкт-Петербург"]
    assert qm_engine.answer_matches("Москва или Санкт-Петербург",
                                    acc2) is None
    assert qm_engine.answer_matches("Санкт-Петербург", acc2) == \
        "Санкт-Петербург"


def _fake_bot():
    return SimpleNamespace(
        get_guild=lambda gid: None,
        fetch_guild=AsyncMock(side_effect=RuntimeError("no guild")))


# ------------------------------------------------- admin notification leak

@pytest.mark.asyncio
async def test_admin_answer_never_public_notification():
    """_queue_notification отсекает source=admin на входе — ни buffer,
    ни task, ни публичных сообщений."""
    cog = QuizTimeCog(bot=_fake_bot())
    rt = Runtime(session_id="s" * 32, guild_id=1, channel_id=2)
    await cog._queue_notification(
        rt, {"user_id": 1, "score": 500, "source": "admin",
             "elapsed_ms": 100})
    assert rt.notify_buffer == []
    assert rt.notify_task is None


# ------------------------------------------------- finalize no-payout

@pytest.mark.asyncio
async def test_finalize_safety_abort_no_payouts(monkeypatch):
    """stop_reason=safety_abort → cancelled-финализация без rewards."""
    sid = "a" * 32
    rt = Runtime(session_id=sid, guild_id=1, channel_id=2,
                 stop_reason="safety_abort")
    session = {"id": sid, "state": "finished", "finalized_at": None,
               "prize_pool": 300, "config": {}}
    monkeypatch.setattr(quiz_time_store, "get_session",
                        AsyncMock(return_value=session))
    fin = AsyncMock(return_value=True)
    rew = AsyncMock()
    monkeypatch.setattr(quiz_time_store, "finalize_session_state", fin)
    monkeypatch.setattr(quiz_time_store, "record_reward", rew)
    monkeypatch.setattr(quiz_time_store, "session_scores",
                        AsyncMock(return_value=[{"user_id": 5}]))
    await QuizTimeCog(bot=_fake_bot())._finalize_session(rt, cancelled=False)
    fin.assert_awaited_once_with(sid, cancelled=True)
    rew.assert_not_called()


@pytest.mark.asyncio
async def test_finalize_owner_finish_pays(monkeypatch):
    """owner_finish → обычная финализация с rewards и finished."""
    sid = "b" * 32
    rt = Runtime(session_id=sid, guild_id=1, channel_id=2,
                 stop_reason="owner_finish")
    session = {"id": sid, "state": "finished", "finalized_at": None,
               "prize_pool": 0, "config": {}}
    monkeypatch.setattr(quiz_time_store, "get_session",
                        AsyncMock(return_value=session))
    fin = AsyncMock(return_value=True)
    monkeypatch.setattr(quiz_time_store, "finalize_session_state", fin)
    monkeypatch.setattr(quiz_time_store, "session_scores",
                        AsyncMock(return_value=[]))
    await QuizTimeCog(bot=_fake_bot())._finalize_session(rt, cancelled=False)
    fin.assert_awaited_once_with(sid, cancelled=False)


# ------------------------------------------- AutoMod Snowflake boundary

_RULE_DATA = {
    "id": 111, "name": "QuizTime-x", "creator_id": 5,
    "event_type": 1, "trigger_type": 1,
    "trigger_metadata": {"keyword_filter": [], "regex_patterns": ["a"]},
    "actions": [{"type": 2, "metadata": {}}],
    "enabled": True, "exempt_roles": [], "exempt_channels": ["1"],
}


def _automod_state(rule_data=None):
    data = dict(rule_data or _RULE_DATA)
    return SimpleNamespace(
        http=SimpleNamespace(
            create_auto_moderation_rule=AsyncMock(return_value=data),
            edit_auto_moderation_rule=AsyncMock(return_value=data)))


@pytest.mark.asyncio
async def test_automod_create_exempt_channels_snowflakes():
    """discord.py 2.7.1 create_automod_rule ожидает
    Sequence[Snowflake] и делает ``c.id`` — голые int падают
    AttributeError (staging session 7167b2b8). Тестируем РЕАЛЬНЫЙ
    Guild.create_automod_rule с мокнутым HTTP transport."""
    state = _automod_state()
    guild = SimpleNamespace(id=1, _state=state)
    rule = await discord.Guild.create_automod_rule(
        guild,
        name="t", event_type=discord.AutoModRuleEventType.message_send,
        trigger=discord.AutoModTrigger(
            type=discord.AutoModRuleTriggerType.keyword,
            regex_patterns=["a"]),
        actions=[discord.AutoModRuleAction(
            type=discord.AutoModRuleActionType.block_message)],
        enabled=True, exempt_roles=[],
        exempt_channels=[discord.Object(id=2), discord.Object(id=3)])
    assert rule.id == 111
    kw = state.http.create_auto_moderation_rule.await_args.kwargs
    assert kw["exempt_channels"] == ["2", "3"]

    # Документируем регрессию: int-список ломает реальный код.
    with pytest.raises(AttributeError):
        await discord.Guild.create_automod_rule(
            guild,
            name="t",
            event_type=discord.AutoModRuleEventType.message_send,
            trigger=discord.AutoModTrigger(
                type=discord.AutoModRuleTriggerType.keyword),
            actions=[], enabled=True, exempt_channels=[2, 3])


@pytest.mark.asyncio
async def test_automod_edit_exempt_channels_snowflakes():
    """AutoModRule.edit — тот же контракт Snowflake."""
    state = _automod_state()
    guild = SimpleNamespace(id=1)
    rule = discord.AutoModRule(
        data=dict(_RULE_DATA), guild=guild, state=state)
    await rule.edit(exempt_channels=[discord.Object(id=9)])
    kw = state.http.edit_auto_moderation_rule.await_args.kwargs
    assert kw["exempt_channels"] == [9]
    with pytest.raises(AttributeError):
        await rule.edit(exempt_channels=[9])


def test_snowflakes_helper():
    from cogs.quiz_time import _snowflakes
    objs = _snowflakes([1, "2", 3])
    assert all(isinstance(o, discord.Object) for o in objs)
    assert [o.id for o in objs] == [1, 2, 3]
