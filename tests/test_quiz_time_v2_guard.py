"""Quiz Time V2 — Agent 05: AutoMod coverage (AnswerSpec), rule
lifecycle, channel restrictions, slowmode, recovery.

Покрытие: regex fixtures (Python re == Discord/Rust subset), lifecycle
create->active->deleted с durable intents, admin bypass, stale
events/generation fencing, concurrent cleanup, чужие правила/каналы.
"""
from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import discord
import pytest

from services.quiz_time import restrictions as v1_res
from services.quiz_time.v2 import automod as am
from services.quiz_time.v2 import guard_recovery as rec
from services.quiz_time.v2 import restrictions as res
from services.quiz_time.v2.contracts import (
    AnswerKind,
    AnswerSpec,
    Choice,
    NumericRule,
    PreflightFailed,
    QuestionIR,
)

# ----------------------------------------------------------------- fakes

class _OW:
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

    def __init__(self, member=None, channel=None):
        self._member = member
        self._channel = channel
        self.fetch_member = AsyncMock(return_value=member)
        self.fetch_channel = AsyncMock(return_value=channel)

    def get_member(self, uid):
        return self._member if self._member and self._member.id == uid \
            else None


class _Channel:
    def __init__(self, cid: int = 42, guild=None, overwrite=None,
                 slowmode=0):
        self.id = cid
        self.guild = guild
        self._overwrite = overwrite
        self.slowmode_delay = slowmode
        self.set_permissions = AsyncMock()
        self.edits: list[dict] = []
        self.type = discord.ChannelType.text

    def overwrites_for(self, member):
        if isinstance(self._overwrite, Exception):
            raise self._overwrite
        return self._overwrite

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        if "slowmode_delay" in kwargs:
            self.slowmode_delay = kwargs["slowmode_delay"]


class _Rule:
    def __init__(self, rid: int = 111, name="QuizTimeV2-x", exempt=(),
                 creator_id=7):
        self.id = rid
        self.name = name
        self.creator_id = creator_id
        self.exempt_channel_ids = list(exempt)
        self.deleted = False
        self.edits: list[dict] = []
        self.delete = AsyncMock(side_effect=self._delete)
        self.edit = AsyncMock(side_effect=self._edit)

    async def _delete(self, **kw):
        self.deleted = True

    async def _edit(self, **kw):
        self.edits.append(kw)
        if "exempt_channels" in kw:
            self.exempt_channel_ids = [
                int(getattr(o, "id", o)) for o in kw["exempt_channels"]]


class _GuildAuto:
    """Guild с create/fetch automod rule для guard-тестов."""

    def __init__(self, gid: int = 1, rules: list[_Rule] | None = None,
                 create_error: Exception | None = None,
                 manage_guild: bool = True):
        self.id = gid
        self.me = SimpleNamespace(
            id=7,
            guild_permissions=SimpleNamespace(manage_guild=manage_guild))
        self._rules = list(rules or [])
        self._create_error = create_error
        self.created: list[dict] = []
        self.create_automod_rule = AsyncMock(side_effect=self._create)
        self.fetch_automod_rules = AsyncMock(return_value=self._rules)
        self.fetch_automod_rule = AsyncMock(side_effect=self._fetch_one)
        self.channels: list[Any] = []
        self.threads: list[Any] = []

    async def _create(self, **kw):
        self.created.append(kw)
        if self._create_error is not None:
            raise self._create_error
        r = _Rule(rid=900 + len(self.created), name=kw.get("name", ""),
                  creator_id=7)
        r.exempt_channel_ids = [
            int(getattr(o, "id", o))
            for o in (kw.get("exempt_channels") or [])]
        self._rules.append(r)
        return r

    async def _fetch_one(self, rid: int):
        for r in self._rules:
            if r.id == rid and not r.deleted:
                return r
        raise discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "nf")


class _Store:
    """In-memory ledger store с тем же интерфейсом, что нужен guard."""

    def __init__(self):
        self.automod_states: list[dict] = []
        self.restrictions: list[dict] = []
        self.sessions: dict[str, dict] = {}
        self._next = 0
        self.calls: list[str] = []

    def _id(self):
        self._next += 1
        return self._next

    async def upsert_automod_state(self, **kw):
        self.calls.append("creating")
        sid = self._id()
        row = {"id": sid, "session_id": kw["session_id"],
               "round_id": kw.get("round_id"), "guild_id": kw["guild_id"],
               "channel_id": kw["channel_id"], "rule_id": kw.get("rule_id"),
               "generation": kw.get("generation"),
               "patterns": list(kw.get("patterns") or []),
               "status": kw.get("status"),
               "created_at": datetime.now(UTC)}
        self.automod_states.append(row)
        return sid

    async def update_automod_state(self, state_id: int, **fields):
        for st in self.automod_states:
            if st["id"] == state_id:
                st.update(fields)
                return

    async def automod_states_for_session(self, session_id, statuses=("active",)):
        return [s for s in self.automod_states
                if s["session_id"] == session_id
                and s["status"] in set(statuses)]

    async def active_automod_states(self, guild_id=None):
        return [s for s in self.automod_states if s["status"] == "active"
                and (guild_id is None or s["guild_id"] == guild_id)]

    async def creating_automod_states(self, older_than_seconds=600,
                                      guild_id=None):
        out = []
        for s in self.automod_states:
            if s["status"] != "creating":
                continue
            if guild_id is not None and s["guild_id"] != guild_id:
                continue
            out.append(s)
        return out

    async def overdue_restrictions(self, limit=200):
        return []

    async def pending_release_restrictions(self, session_id=None,
                                           round_id=None):
        rows = [r for r in self.restrictions
                if r["status"] in {"pending_apply", "active",
                                   "pending_release", "failed"}]
        if session_id:
            rows = [r for r in rows if r["session_id"] == session_id]
        if round_id:
            rows = [r for r in rows if r["round_id"] == round_id]
        return rows

    async def sessions_with_slowmode_original(self, guild_id=None):
        return [s for s in self.sessions.values()
                if s.get("slowmode_original") is not None
                and (guild_id is None or s["guild_id"] == guild_id)]

    async def get_session(self, session_id):
        return self.sessions.get(session_id)

    async def active_session_for_guild(self, guild_id):
        for s in self.sessions.values():
            if int(s.get("guild_id") or 0) == int(guild_id) and \
                    str(s.get("state") or "") not in {
                        "finished", "cancelled", "failed"}:
                return s
        return None

    async def update_session(self, session_id, **fields):
        s = self.sessions.setdefault(session_id, {"id": session_id})
        s.update(fields)

    # restrictions ledger (для release_all)
    async def add_restriction(self, **kw):
        rid = self._id()
        self.restrictions.append({"id": rid, **kw,
                                  "status": "pending_apply"})
        return rid

    async def mark_restriction_applied(self, rid):
        for r in self.restrictions:
            if r["id"] == rid and r["status"] == "pending_apply":
                r["status"] = "active"
                return True
        return False

    async def mark_restriction_failed(self, rid, note):
        for r in self.restrictions:
            if r["id"] == rid:
                r["status"] = "failed"
                r["conflict_note"] = note

    async def mark_restriction_released(self, rid, conflict=None):
        for r in self.restrictions:
            if r["id"] == rid:
                r["status"] = "conflict" if conflict else "released"

    async def get_restriction(self, rid):
        for r in self.restrictions:
            if r["id"] == rid:
                return dict(r)
        return None


def _aliases_spec(*aliases: str) -> AnswerSpec:
    return AnswerSpec(kind=AnswerKind.ALIASES, aliases=tuple(aliases))


def _question(spec: AnswerSpec) -> QuestionIR:
    return QuestionIR(question_key="pkg#1", ordinal=1, answer=spec)


@pytest.fixture(autouse=True)
def _clean_locks():
    v1_res._MEMBER_LOCKS.clear()
    res._CLEANUP_LOCKS.clear()
    yield
    v1_res._MEMBER_LOCKS.clear()
    res._CLEANUP_LOCKS.clear()


# ============================================================ coverage

def test_aliases_coverage_and_hidden_gate():
    cov = am.build_answer_coverage(
        _aliases_spec("Санкт-Петербург", "Париж"))
    assert cov.playable and not cov.rejected
    # Python re и Rust-regex subset: запрещённых конструкций нет.
    for p in cov.patterns:
        for bad in ("(?<=", "(?<!", "(?=", "(?!", "\\1", "\\g<"):
            assert bad not in p
        re.compile(p)  # Python re принимает
    assert am.match_hidden_answer("ПАРИЖ!", cov) == "Париж"
    assert am.match_hidden_answer("п а р и ж", cov) == "Париж"
    assert am.match_hidden_answer("sankt peterburg", cov) == \
        "Санкт-Петербург"
    # Regex-level: «Париж» внутри сообщения скрывается; однозначность
    # перечислений — зона ответственности matcher'а движка (Agent 04).
    assert am.match_hidden_answer("Лондон", cov) is None
    assert am.match_hidden_answer("", cov) is None


def test_composite_requires_all_parts_in_order():
    spec = AnswerSpec(kind=AnswerKind.COMPOSITE,
                      composite=("Новый", "свет"))
    cov = am.build_answer_coverage(spec)
    assert cov.playable, cov.rejected
    key = am.accepted_answer_keys(spec)[0]
    assert key == "Новый + свет"
    # Полный составной ответ скрывается (включая разрядку/транслит).
    assert am.match_hidden_answer("Новый свет", cov) == key
    assert am.match_hidden_answer("новый   свет", cov) == key
    # Lone fragment НЕ является принятым ответом и не скрывается.
    assert am.match_hidden_answer("Новый", cov) is None
    assert am.match_hidden_answer("свет", cov) is None
    # Обратный порядок и искажённые склейки — не совпадают.
    assert am.match_hidden_answer("свет новый", cov) is None
    assert am.match_hidden_answer("новыйи свет", cov) is None
    assert am.match_hidden_answer("новый светильник", cov) is None


def test_composite_too_long_is_rejected():
    spec = AnswerSpec(
        kind=AnswerKind.COMPOSITE,
        composite=tuple(f"очень длинная часть ответа номер {i} "
                        for i in range(8)))
    cov = am.build_answer_coverage(spec)
    assert not cov.playable
    assert any(r.reason.startswith("composite") for r in cov.rejected)


def test_numeric_exact_and_range():
    single = AnswerSpec(kind=AnswerKind.NUMERIC,
                        numeric=NumericRule(minimum=4, maximum=4))
    cov = am.build_answer_coverage(single)
    assert cov.playable
    assert am.accepted_answer_keys(single) == ["4"]
    for t, expect in (("4", "4"), ("ответ 4", "4"), ("4.", "4"),
                      ("14", None), ("4.5", None), ("x4", None)):
        assert am.match_hidden_answer(t, cov) == expect, t

    rng = AnswerSpec(kind=AnswerKind.NUMERIC,
                     numeric=NumericRule(minimum=1, maximum=9, step=2))
    cov2 = am.build_answer_coverage(rng)
    assert cov2.playable
    assert am.accepted_answer_keys(rng) == ["1..9/2"]
    assert am.match_hidden_answer("5", cov2) == "1..9/2"
    assert am.match_hidden_answer("10", cov2) is None  # 10 не в {1,3,5,7,9}
    # 10 содержит '1'+'0' — не должно ложно совпасть.

    bad_step = AnswerSpec(kind=AnswerKind.NUMERIC,
                          numeric=NumericRule(minimum=1, maximum=10,
                                              step=3))
    # 1,4,7,10 — последний==max, точное покрытие.
    assert am.build_answer_coverage(bad_step).playable
    gap = AnswerSpec(kind=AnswerKind.NUMERIC,
                     numeric=NumericRule(minimum=0, maximum=10, step=3))
    # 0,3,6,9 — 10 не покрыт -> unsupported.
    cov3 = am.build_answer_coverage(gap)
    assert not cov3.playable
    assert cov3.rejected[0].reason == "numeric_unbounded"


def test_numeric_unsupported_variants():
    for rule in (
            NumericRule(minimum=1, maximum=10),               # range w/o step
            NumericRule(minimum=1, maximum=10, tolerance=0.5),
            NumericRule(minimum=1, maximum=10, step=1, unit="км"),
            NumericRule(),                                    # no minimum
    ):
        spec = AnswerSpec(kind=AnswerKind.NUMERIC, numeric=rule)
        cov = am.build_answer_coverage(spec)
        assert not cov.playable, rule
        assert cov.rejected


def test_choice_and_empty_are_unsupported():
    # Без correct-ветки choice непокрываем — честный unsupported.
    choice = AnswerSpec(kind=AnswerKind.CHOICE,
                        choices=(Choice(id="a", text="Вариант A"),
                                 Choice(id="b", text="Вариант B")))
    cov = am.build_answer_coverage(choice)
    assert not cov.playable
    assert cov.rejected[0].reason == "no_correct_choice"
    # Typed Choice с correct -> playable (P1: labels/id скрываются);
    # короткий id («a») честно uncoverable -> используем длинные id.
    good = AnswerSpec(kind=AnswerKind.CHOICE, choices=(
        Choice(id="alpha", text="Вариант А", correct=True),
        Choice(id="beta", text="Вариант Б")))
    gcov = am.build_answer_coverage(good)
    assert gcov.playable, gcov.rejected
    empty = AnswerSpec(kind=AnswerKind.ALIASES, aliases=())
    assert not am.build_answer_coverage(empty).playable
    with pytest.raises(PreflightFailed, match="automod_unsafe"):
        am.require_coverage(choice, question_key="pkg#9")


def test_choice_correct_labels_covered():
    spec = AnswerSpec(kind=AnswerKind.CHOICE, choices=(
        Choice(id="alpha", text="Париж", correct=True),
        Choice(id="beta", text="Лондон")))
    cov = am.build_answer_coverage(spec)
    assert cov.playable, cov.rejected
    assert am.match_hidden_answer("Париж", cov) == "Париж"
    assert am.match_hidden_answer("Лондон", cov) is None
    # Engine принимает и id варианта как ответ — id тоже скрыт.
    if len("alpha") >= 3:
        assert am.match_hidden_answer("alpha", cov) is not None


def test_budget_overflow_fails_closed():
    # Короткие одиночные aliases покрываемы по одному, но 12 штук
    # превышают бюджет MAX_REGEX_PATTERNS -> fail closed.
    spec = _aliases_spec(*[f"вариант{i}" for i in range(12)])
    cov = am.build_answer_coverage(spec)
    assert not cov.playable
    assert any("too_many_patterns" in r.reason for r in cov.rejected)


def test_require_coverage_returns_playable():
    cov = am.require_coverage(_aliases_spec("Париж"), question_key="k")
    assert cov.playable


def test_classify_answer_source_admin_bypass():
    admin = SimpleNamespace(guild_permissions=SimpleNamespace(
        administrator=True, manage_guild=False))
    mgr = SimpleNamespace(guild_permissions=SimpleNamespace(
        administrator=False, manage_guild=True))
    pleb = SimpleNamespace(guild_permissions=SimpleNamespace(
        administrator=False, manage_guild=False))
    assert am.classify_answer_source(admin) == "admin"
    assert am.classify_answer_source(mgr) == "admin"
    assert am.classify_answer_source(pleb) == "player"


# ------------------------------------------------------------- isolation

def test_root_channel_ids_covers_types_and_skips_game():
    game = SimpleNamespace(id=10)
    guild = SimpleNamespace(channels=[
        game,
        SimpleNamespace(id=11, type=discord.ChannelType.text),
        SimpleNamespace(id=12, type=discord.ChannelType.voice),
        SimpleNamespace(id=13, type=discord.ChannelType.forum),
        SimpleNamespace(id=14, type=discord.ChannelType.media),
        SimpleNamespace(id=15, type=discord.ChannelType.stage_voice),
        SimpleNamespace(id=16, type=discord.ChannelType.category),
    ])
    ids = am.root_channel_ids(guild, 10)
    assert set(ids) == {11, 12, 13, 14}
    assert 10 not in ids and 15 not in ids and 16 not in ids


@pytest.mark.asyncio
async def test_messaging_channel_ids_includes_game_threads():
    game = SimpleNamespace(id=10, parent_id=None)
    guild = SimpleNamespace(
        channels=[game, SimpleNamespace(id=11, type=discord.ChannelType.text)],
        threads=[SimpleNamespace(id=20, parent_id=10),
                 SimpleNamespace(id=21, parent_id=11)],
    )
    game.archived_threads = None
    ids = await am.messaging_channel_ids(guild, game)
    # P0.2: ВСЕ threads гильдии exempt'ятся явно — наследование exempt
    # родителем для child threads не гарантировано Discord API.
    assert set(ids) == {11, 20, 21}


@pytest.mark.asyncio
async def test_messaging_channel_ids_archived_threads():
    class _GameChan:
        id = 10
        type = discord.ChannelType.text

        async def archived_threads(self, private=False, limit=None):
            yield SimpleNamespace(id=30, parent_id=10)
            yield SimpleNamespace(id=31, parent_id=99)

    game = _GameChan()
    guild = SimpleNamespace(channels=[game], threads=[])
    ids = await am.messaging_channel_ids(guild, game)
    # P0.2: archived threads ЛЮБОГО родителя exempt'ятся явно.
    assert 30 in ids and 31 in ids


@pytest.mark.asyncio
async def test_exempt_isolation_limit():
    with pytest.raises(am._v1.AutoModPolicyError):
        am.compute_exempt(list(range(1, 60)), 999)


@pytest.mark.asyncio
async def test_preflight_guild_failures():
    guild = _GuildAuto()
    game_ch = SimpleNamespace(id=10, archived_threads=None)
    guild.channels = [game_ch]
    bad_cov = am.AnswerCoverageV2(patterns=[], by_answer={},
                                rejected=[am.RejectedAnswer("x", "r")])
    with pytest.raises(PreflightFailed):
        await am.preflight_guild(guild, game_ch, bad_cov)
    good_cov = am.build_answer_coverage(_aliases_spec("Париж"))
    plan = await am.preflight_guild(guild, game_ch, good_cov)
    assert "exempt" in plan


# --------------------------------------------------------- rule lifecycle

@pytest.mark.asyncio
async def test_create_rule_durable_intent_and_snowflakes():
    store = _Store()
    guild = _GuildAuto()
    game_ch = SimpleNamespace(id=10)
    guild.channels = []
    guard = am.AutoModGuard(store=store)
    cov = am.build_answer_coverage(_aliases_spec("Париж"))
    res = await guard.create_rule(
        guild=guild, channel=game_ch, coverage=cov,
        session_id="s" * 32, round_id="r" * 32, generation=3,
        exempt_channel_ids=[11, 12])
    assert res["ok"] and res["rule_id"]
    # Durable intent ДО Discord create: первая запись store — 'creating'.
    assert store.calls[0] == "creating"
    assert guild.created[0]["name"].startswith("QuizTimeV2-")
    assert "G3" in guild.created[0]["name"]
    # exempt_channels — Snowflake-объекты, не int.
    ex = guild.created[0]["exempt_channels"]
    assert all(isinstance(o, discord.Object) for o in ex)
    assert sorted(o.id for o in ex) == [11, 12]
    st = store.automod_states[0]
    assert st["status"] == "active" and st["rule_id"] == res["rule_id"]


@pytest.mark.asyncio
async def test_create_rule_failure_marks_failed():
    store = _Store()
    guild = _GuildAuto(create_error=discord.HTTPException(
        SimpleNamespace(status=400, reason="bad request"), "bad"))
    game_ch = SimpleNamespace(id=10)
    guard = am.AutoModGuard(store=store)
    cov = am.build_answer_coverage(_aliases_spec("Париж"))
    res = await guard.create_rule(
        guild=guild, channel=game_ch, coverage=cov,
        session_id="s" * 32, round_id="r" * 32, generation=1,
        exempt_channel_ids=[])
    assert res["ok"] is False
    assert store.automod_states[0]["status"] == "failed"


@pytest.mark.asyncio
async def test_create_rule_uncertain_outcome_stays_creating():
    """P0.5: timeout после create — исход неизвестен, строка остаётся
    'creating' как recovery obligation, а не terminal 'failed'."""
    store = _Store()
    guild = _GuildAuto(create_error=TimeoutError("read timed out"))
    guard = am.AutoModGuard(store=store)
    cov = am.build_answer_coverage(_aliases_spec("Париж"))
    res = await guard.create_rule(
        guild=guild, channel=SimpleNamespace(id=10), coverage=cov,
        session_id="s" * 32, round_id="r" * 32, generation=1,
        exempt_channel_ids=[])
    assert res["ok"] is False
    assert "uncertain" in res["reason"]
    assert store.automod_states[0]["status"] == "creating"


@pytest.mark.asyncio
async def test_create_rule_rejects_bad_patterns():
    store = _Store()
    guard = am.AutoModGuard(store=store)
    bad = am.AnswerCoverageV2(patterns=["(?<=x)y"], by_answer={"k": ["(?<=x)y"]})
    res = await guard.create_rule(
        guild=_GuildAuto(), channel=SimpleNamespace(id=1), coverage=bad,
        session_id="s" * 32, round_id="r" * 32, generation=1,
        exempt_channel_ids=[])
    assert res["ok"] is False
    assert "automod_patterns_invalid" in res["reason"]
    assert not store.automod_states  # даже intent не создавался


@pytest.mark.asyncio
async def test_delete_rule_confirmations():
    store = _Store()
    guard = am.AutoModGuard(store=store)
    guild = _GuildAuto(rules=[_Rule(rid=5)])
    ch = SimpleNamespace(guild=guild)
    assert await guard.delete_rule({"rule_id": 5}, ch) == "deleted"
    assert guild._rules[0].deleted
    assert await guard.delete_rule({"rule_id": 5}, ch) == "notfound"
    assert await guard.delete_rule({"rule_id": None}, ch) == "error"
    assert await guard.delete_rule({"rule_id": 5}, None) == "error"


@pytest.mark.asyncio
async def test_delete_session_rules_only_own_states():
    store = _Store()
    guild = _GuildAuto(rules=[_Rule(rid=5), _Rule(rid=6, name="Other-Rule")])
    ch = SimpleNamespace(guild=guild)
    store.automod_states = [
        {"id": 1, "session_id": "s" * 32, "rule_id": 5, "status": "active",
         "guild_id": 1, "channel_id": 10, "generation": 1},
        {"id": 2, "session_id": "s" * 32, "rule_id": 6, "status": "active",
         "guild_id": 1, "channel_id": 10, "generation": 1},
        {"id": 3, "session_id": "x" * 32, "rule_id": 7, "status": "active",
         "guild_id": 1, "channel_id": 10, "generation": 1},
    ]
    guard = am.AutoModGuard(store=store)
    stats = await guard.delete_session_rules("s" * 32, ch)
    # P0.5: ownership verification — правило id=6 названо 'Other-Rule'
    # (не наш префикс), ledger-строка есть, но реальное правило чужое
    # -> НЕ удаляем, state -> 'foreign'.
    assert stats["deleted"] == 1
    assert stats["foreign"] == 1
    assert store.automod_states[0]["status"] == "deleted"
    assert store.automod_states[1]["status"] == "foreign"
    assert store.automod_states[2]["status"] == "active"  # чужая сессия


@pytest.mark.asyncio
async def test_sync_isolation_serialized_rmw():
    """P0.4: sync_isolation — единый serialized read-modify-write:
    fetch surfaces -> fetch rule -> edit при расхождении."""
    store = _Store()
    guild = _GuildAuto(rules=[_Rule(rid=5, exempt=[11])])
    # Поверхность 20 — новый канал, должен попасть в exempt.
    guild.channels = [SimpleNamespace(id=20, type=None)]
    game_ch = SimpleNamespace(id=10, guild=guild)
    store.automod_states = [
        {"id": 1, "session_id": "s" * 32, "rule_id": 5,
         "status": "active", "guild_id": 1, "channel_id": 10,
         "generation": 1}]
    guard = am.AutoModGuard(store=store)
    stats = await guard.sync_isolation(guild=guild, game_channel=game_ch,
                                       guild_id=1)
    assert stats["updated"] == 1
    # exempt = все messaging-поверхности кроме игрового (id=10).
    assert 20 in guild._rules[0].exempt_channel_ids
    assert 10 not in guild._rules[0].exempt_channel_ids
    # Повтор — already in sync.
    stats2 = await guard.sync_isolation(guild=guild, game_channel=game_ch,
                                        guild_id=1)
    assert stats2["unchanged"] == 1


@pytest.mark.asyncio
async def test_sync_isolation_fail_closed_on_overflow():
    """P0.4: exempt overflow -> AutoModIsolationError, правило не
    трогаем (safety abort на стороне engine)."""
    store = _Store()
    guild = _GuildAuto(rules=[_Rule(rid=5)])
    guild.channels = [SimpleNamespace(id=i, type=None)
                      for i in range(1, 60)]
    game_ch = SimpleNamespace(id=10, guild=guild)
    store.automod_states = [
        {"id": 1, "session_id": "s" * 32, "rule_id": 5,
         "status": "active", "guild_id": 1, "channel_id": 10,
         "generation": 1}]
    guard = am.AutoModGuard(store=store)
    with pytest.raises(am.AutoModIsolationError):
        await guard.sync_isolation(guild=guild, game_channel=game_ch,
                                   guild_id=1)
    assert guild._rules[0].edits == []


@pytest.mark.asyncio
async def test_sync_isolation_concurrent_channels_one_lock():
    """P0.4: два новых канала, созданных «одновременно» — оба
    покрываются одним sync (нет stale read-modify-write)."""
    store = _Store()
    guild = _GuildAuto(rules=[_Rule(rid=5)])
    guild.channels = [SimpleNamespace(id=20, type=None),
                      SimpleNamespace(id=21, type=None)]
    game_ch = SimpleNamespace(id=10, guild=guild)
    store.automod_states = [
        {"id": 1, "session_id": "s" * 32, "rule_id": 5,
         "status": "active", "guild_id": 1, "channel_id": 10,
         "generation": 1}]
    guard = am.AutoModGuard(store=store)
    stats = await guard.sync_isolation(guild=guild, game_channel=game_ch,
                                       guild_id=1)
    assert stats["updated"] == 1
    assert {20, 21} <= set(guild._rules[0].exempt_channel_ids)


# ------------------------------------------------------------- fencing

def test_state_matches_generation_round_fencing():
    st = {"session_id": "s" * 32, "round_id": "r" * 32, "generation": 3}
    assert am.state_matches(st, session_id="s" * 32, generation=3,
                            round_id="r" * 32)
    assert not am.state_matches(st, session_id="s" * 32, generation=2)
    assert not am.state_matches(st, session_id="s" * 32,
                                round_id="x" * 32)
    assert not am.state_matches(st, session_id="t" * 32)


def test_find_state_for_rule():
    states = [{"rule_id": 5}, {"rule_id": 6}, {"rule_id": None}]
    assert am.find_state_for_rule(states, 6)["rule_id"] == 6
    assert am.find_state_for_rule(states, 9) is None


def test_snowflakes_and_rule_name():
    objs = am.snowflakes([1, "2", 3])
    assert all(isinstance(o, discord.Object) for o in objs)
    assert [o.id for o in objs] == [1, 2, 3]
    assert am.rule_name("abcdef123456", 7) == "QuizTimeV2-abcdef12-G7"


# ------------------------------------------- real discord.py serialization

_AUTOMOD_STATE = SimpleNamespace(
    http=SimpleNamespace(
        create_auto_moderation_rule=AsyncMock(return_value={
            "id": 111, "name": "QuizTimeV2-x", "creator_id": 7,
            "event_type": 1, "trigger_type": 1,
            "trigger_metadata": {"regex_patterns": ["a"]},
            "actions": [{"type": 2, "metadata": {}}],
            "enabled": True, "exempt_roles": [],
            "exempt_channels": ["1"]}),
        edit_auto_moderation_rule=AsyncMock(return_value={
            "id": 111, "name": "QuizTimeV2-x", "creator_id": 7,
            "event_type": 1, "trigger_type": 1,
            "trigger_metadata": {}, "actions": [],
            "enabled": True, "exempt_roles": [], "exempt_channels": []})))


@pytest.mark.asyncio
async def test_real_discord_create_automod_rule_snowflake_serialization():
    """Реальный discord.Guild.create_automod_rule с мокнутым HTTP:
    exempt_channels из am.snowflakes сериализуются как ['2','3']."""
    guild = SimpleNamespace(id=1, _state=_AUTOMOD_STATE)
    rule = await discord.Guild.create_automod_rule(
        guild,
        name="QuizTimeV2-t-G1",
        event_type=discord.AutoModRuleEventType.message_send,
        trigger=discord.AutoModTrigger(
            type=discord.AutoModRuleTriggerType.keyword,
            regex_patterns=["a"]),
        actions=[discord.AutoModRuleAction(
            type=discord.AutoModRuleActionType.block_message)],
        enabled=True, exempt_roles=[],
        exempt_channels=am.snowflakes([2, 3]))
    assert rule.id == 111
    kw = _AUTOMOD_STATE.http.create_auto_moderation_rule.await_args.kwargs
    assert kw["exempt_channels"] == ["2", "3"]


# ------------------------------------------------------- restrictions

@pytest.mark.asyncio
async def test_apply_answer_restriction_success_and_late_release(
        monkeypatch):
    ow = _OW(send_messages=True)
    ch = _Channel(overwrite=ow)
    member = _Member(100)
    guild = _Guild(member=member, channel=ch)
    ch.guild = guild
    monkeypatch.setattr(v1_res.quiz_time_store, "add_restriction",
                        AsyncMock(return_value=7))
    monkeypatch.setattr(v1_res.quiz_time_store, "mark_restriction_applied",
                        AsyncMock(return_value=True))
    monkeypatch.setattr(v1_res.quiz_time_store, "mark_restriction_failed",
                        AsyncMock())
    monkeypatch.setattr(v1_res.quiz_time_store, "get_restriction",
                        AsyncMock(return_value={
                            "id": 7, "user_id": 100,
                            "original_send_messages": True,
                            "applied_send_messages": False,
                            "status": "active"}))
    monkeypatch.setattr(v1_res.quiz_time_store,
                        "mark_restriction_released", AsyncMock())

    future = datetime.now(UTC) + timedelta(seconds=30)
    out = await res.apply_answer_restriction(
        ch, guild_id=1, user_id=100, session_id="s" * 32,
        round_id="r" * 32, release_after=future)
    assert out["ok"] and out["restriction_id"] == 7
    ch.set_permissions.assert_awaited()

    # Просроченный deadline -> ok, но released_late=True.
    ch2 = _Channel(overwrite=_OW(send_messages=True))
    g2 = _Guild(member=member, channel=ch2)
    ch2.guild = g2
    past = datetime.now(UTC) - timedelta(seconds=5)
    out2 = await res.apply_answer_restriction(
        ch2, guild_id=1, user_id=100, session_id="s" * 32,
        round_id="r" * 32, release_after=past)
    assert out2.get("ok") or out2.get("reason") == "round_closed"


@pytest.mark.asyncio
async def test_apply_answer_restriction_bad_inputs():
    ch = _Channel()
    assert (await res.apply_answer_restriction(
        ch, guild_id=1, user_id=1, session_id="s", round_id="r",
        release_after=None))["ok"] is False
    assert (await res.apply_answer_restriction(
        ch, guild_id=1, user_id=1, session_id="s", round_id="r",
        release_after="not-a-date"))["ok"] is False


@pytest.mark.asyncio
async def test_open_question_channel_durable_order():
    """Обязательство slowmode пишется в store ДО channel.edit."""
    store = _Store()
    store.sessions["s" * 32] = {"id": "s" * 32, "slowmode_original": None}
    ch = _Channel(slowmode=12)
    order: list[str] = []

    orig_update = store.update_session

    async def spy_update(sid, **kw):
        order.append("store")
        return await orig_update(sid, **kw)

    store.update_session = spy_update
    orig_edit = ch.edit

    async def spy_edit(**kw):
        order.append("edit")
        return await orig_edit(**kw)

    ch.edit = spy_edit
    out = await res.open_question_channel(ch, session_id="s" * 32,
                                          store=store)
    assert out["ok"] and out["slowmode_original"] == 12
    assert ch.slowmode_delay == 0
    assert order[:2] == ["store", "edit"]
    assert store.sessions["s" * 32]["slowmode_original"] == 12


@pytest.mark.asyncio
async def test_restore_session_slowmode_conflict_and_pending():
    store = _Store()
    sess = {"id": "s" * 32, "slowmode_original": 10}
    store.sessions["s" * 32] = dict(sess)
    # Канал уже восстановлен -> already, флаг очищен.
    ch = _Channel(slowmode=10)
    out = await res.restore_session_slowmode(ch, sess, store=store)
    assert out == "already"
    assert store.sessions["s" * 32]["slowmode_original"] is None
    # Модератор поменял slowmode -> conflict, чужое значение цело.
    sess2 = {"id": "t" * 32, "slowmode_original": 10}
    store.sessions["t" * 32] = dict(sess2)
    ch2 = _Channel(slowmode=99)
    out2 = await res.restore_session_slowmode(ch2, sess2, store=store)
    assert out2 == "conflict"
    assert ch2.slowmode_delay == 99  # не перезаписали
    assert store.sessions["t" * 32]["slowmode_original"] is None
    # API ошибка -> pending, обязательство живо.
    sess3 = {"id": "u" * 32, "slowmode_original": 10}
    store.sessions["u" * 32] = dict(sess3)
    ch3 = _Channel(slowmode=0)
    ch3.edit = AsyncMock(side_effect=RuntimeError("api down"))
    out3 = await res.restore_session_slowmode(ch3, sess3, store=store)
    assert out3 == "pending"
    assert store.sessions["u" * 32]["slowmode_original"] == 10


@pytest.mark.asyncio
async def test_cleanup_round_state_barrier(monkeypatch):
    store = _Store()
    store.sessions["s" * 32] = {"id": "s" * 32, "slowmode_original": 10}
    guild = _GuildAuto(rules=[_Rule(rid=5)])
    ch = _Channel(guild=guild, slowmode=0, overwrite=_OW(send_messages=True))
    guard = am.AutoModGuard(store=store)
    store.automod_states = [
        {"id": 1, "session_id": "s" * 32, "rule_id": 5,
         "status": "active", "guild_id": 1, "channel_id": 42,
         "generation": 1}]
    # RestrictionManager ходит в общий v1 store — пустой ledger.
    monkeypatch.setattr(v1_res.quiz_time_store,
                        "pending_release_restrictions",
                        AsyncMock(return_value=[]))
    stats = await res.cleanup_round_state(
        channel=ch, session_id="s" * 32, round_id="r" * 32,
        guild_id=1, store=store, automod_guard=guard)
    assert stats["ok"] is True
    assert stats["slowmode"] == "restored"
    assert store.automod_states[0]["status"] == "deleted"
    assert guild._rules[0].deleted


@pytest.mark.asyncio
async def test_cleanup_round_state_not_ok_on_pending():
    store = _Store()
    ch = None  # канал недоступен
    stats = await res.cleanup_round_state(
        channel=ch, session_id="s" * 32, round_id=None,
        guild_id=1, store=store)
    assert stats["ok"] is False and stats["channel_missing"]


@pytest.mark.asyncio
async def test_concurrent_cleanup_serialized(monkeypatch):
    """Два параллельных cleanup одной сессии сериализуются lock'ом —
    второй не ломает состояние первого."""
    store = _Store()
    store.sessions["s" * 32] = {"id": "s" * 32,
                                "slowmode_original": None}
    guild = _GuildAuto()
    ch = _Channel(guild=guild, slowmode=0)
    guard = am.AutoModGuard(store=store)
    monkeypatch.setattr(v1_res.quiz_time_store,
                        "pending_release_restrictions",
                        AsyncMock(return_value=[]))
    entered = asyncio.Event()
    release = asyncio.Event()

    orig = res._cleanup_round_state_locked

    async def slow(**kw):
        entered.set()
        await release.wait()
        return await orig(**kw)

    res._cleanup_round_state_locked = slow  # type: ignore[assignment]
    try:
        t1 = asyncio.create_task(res.cleanup_round_state(
            channel=ch, session_id="s" * 32, round_id=None,
            guild_id=1, store=store, automod_guard=guard))
        await entered.wait()
        t2 = asyncio.create_task(res.cleanup_round_state(
            channel=ch, session_id="s" * 32, round_id=None,
            guild_id=1, store=store, automod_guard=guard))
        await asyncio.sleep(0.05)
        assert not t2.done()  # ждёт lock
        release.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1["ok"] and r2["ok"]
    finally:
        res._cleanup_round_state_locked = orig  # type: ignore[assignment]


# ------------------------------------------------------------- recovery

@pytest.mark.asyncio
async def test_watchdog_reconcile_deletes_dead_session_rules():
    store = _Store()
    guild = _GuildAuto(rules=[_Rule(rid=5), _Rule(rid=6, name="Mod-Rule")])
    ch = SimpleNamespace(guild=guild, id=10)

    async def resolve(gid, cid):
        return ch

    store.automod_states = [
        {"id": 1, "session_id": "dead" + "0" * 28, "rule_id": 5,
         "status": "active", "guild_id": 1, "channel_id": 10,
         "generation": 1, "created_at": datetime.now(UTC)},
        {"id": 2, "session_id": "live" + "0" * 27, "rule_id": 6,
         "status": "active", "guild_id": 1, "channel_id": 10,
         "generation": 1, "created_at": datetime.now(UTC)},
    ]
    stats = await rec.reconcile_automod_states(
        store=store, resolve_channel=resolve,
        is_session_active=lambda sid: sid.startswith("live"))
    assert stats["deleted"] == 1
    assert store.automod_states[0]["status"] == "deleted"
    assert store.automod_states[1]["status"] == "active"
    # Чужое правило 'Mod-Rule' не тронуто (не наш префикс).
    assert not guild._rules[1].deleted


@pytest.mark.asyncio
async def test_watchdog_orphan_sweep_only_own_prefix_and_creator():
    store = _Store()
    guild = _GuildAuto(rules=[
        _Rule(rid=50, name="QuizTimeV2-dead-G1", creator_id=7),
        _Rule(rid=51, name="QuizTimeV2-foreign-G1", creator_id=999),
        _Rule(rid=52, name="OtherMod-Rule", creator_id=7),
    ])
    # Guild попадает в sweep только при наличии ledger-строк —
    # свежий creating-intent мёртвой сессии (не stale -> не failed,
    # но guild_id учитывается).
    store.automod_states = [
        {"id": 1, "session_id": "dead" + "0" * 28, "rule_id": None,
         "status": "creating", "guild_id": 1, "channel_id": 10,
         "generation": 1, "created_at": datetime.now(UTC)}]

    async def resolve(gid, cid):
        return SimpleNamespace(guild=guild, id=cid)

    stats = await rec.reconcile_automod_states(
        store=store, resolve_channel=resolve,
        is_session_active=lambda sid: False)
    assert stats["orphans"] == 1
    assert guild._rules[0].deleted           # свой orphan
    assert not guild._rules[1].deleted       # чужой creator
    assert not guild._rules[2].deleted       # чужой префикс


@pytest.mark.asyncio
async def test_emergency_unlock_releases_guild():
    store = _Store()
    guild = _GuildAuto(rules=[_Rule(rid=5)])
    ch = _Channel(guild=guild, slowmode=0)
    store.automod_states = [
        {"id": 1, "session_id": "s" * 32, "rule_id": 5,
         "status": "active", "guild_id": 1, "channel_id": 42,
         "generation": 1, "created_at": datetime.now(UTC)}]
    store.sessions["s" * 32] = {"id": "s" * 32, "guild_id": 1,
                                "channel_id": 42,
                                "slowmode_original": None,
                                "state": "finished"}

    async def resolve(gid, cid):
        return ch

    out = await rec.emergency_unlock(1, resolve_channel=resolve,
                                     store=store)
    assert out["ok"] is True
    assert store.automod_states[0]["status"] == "deleted"
    assert guild._rules[0].deleted


@pytest.mark.asyncio
async def test_stale_creating_state_marked_failed():
    store = _Store()
    old = datetime.now(UTC) - timedelta(seconds=700)
    store.automod_states = [
        {"id": 1, "session_id": "dead" + "0" * 28, "rule_id": None,
         "status": "creating", "guild_id": 1, "channel_id": 10,
         "generation": 1, "created_at": old}]

    async def resolve(gid, cid):
        return None

    stats = await rec.reconcile_automod_states(
        store=store, resolve_channel=resolve,
        is_session_active=lambda sid: False)
    assert stats["failed_intents"] == 1
    assert store.automod_states[0]["status"] == "failed"


# ============================================================ gate seam

from services.quiz_time.v2 import gate as gt


def _gate_fakes(store: _Store, *, member: bool = True):
    """Канал+гильдия, достаточные для preflight/open_round/
    restrict_user/close_round DiscordAnswerGate."""
    guild = _GuildAuto(gid=1)
    ch = _Channel(cid=42, guild=guild, overwrite=_OW(), slowmode=0)
    guild.channels = []
    guild.threads = []
    guild.fetch_channel = AsyncMock(return_value=ch)
    m = _Member(555) if member else None
    guild.get_member = lambda uid: m if m and m.id == uid else None
    guild.fetch_member = AsyncMock(return_value=m)
    ch.guild = guild
    return guild, ch


def _patch_v1_store(monkeypatch, store: _Store):
    """RestrictionManager ходит в общий v1 store — подменяем методы."""
    s = v1_res.quiz_time_store
    for name in ("add_restriction", "mark_restriction_applied",
                 "mark_restriction_failed", "get_restriction",
                 "mark_restriction_released",
                 "pending_release_restrictions"):
        monkeypatch.setattr(s, name, getattr(store, name))


def _ctx(**kw):
    base = {"session_id": "sess-gate-1", "round_id": "round-1",
            "question_key": "pkg#1", "generation": 1, "guild_id": 1,
            "channel_id": 42, "accepted_answers": ("Париж",),
            "deadline_at": None}
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_gate_preflight_and_open_round(monkeypatch):
    store = _Store()
    guild, ch = _gate_fakes(store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(_aliases_spec("Париж"))])
    h1 = await gate.open_round(_ctx())
    h2 = await gate.open_round(_ctx())
    assert h1 is h2  # идемпотентно по (round_id, generation)
    assert h1.meta["rule_id"]
    assert len(guild._rules) == 1
    # Новый generation — новое правило.
    h3 = await gate.open_round(_ctx(generation=2))
    assert h3 is not h1 and len(guild._rules) == 2


@pytest.mark.asyncio
async def test_gate_preflight_unresolved_channel():
    store = _Store()
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=None), store=store)
    with pytest.raises(PreflightFailed):
        await gate.preflight(guild_id=1, channel_id=42,
                             questions=[_question(_aliases_spec("x"))])


@pytest.mark.asyncio
async def test_gate_unsafe_answer_fails_per_question():
    store = _Store()
    _guild, ch = _gate_fakes(store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    # preflight кэширует spec; open_round валит только этот вопрос.
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(AnswerSpec(
                             kind=AnswerKind.CHOICE,
                             choices=(Choice(id="a", text="x"),
                                      Choice(id="b", text="y"))))])
    with pytest.raises(PreflightFailed):
        await gate.open_round(_ctx())


@pytest.mark.asyncio
async def test_gate_confirm_blocked_replay():
    """P0.2: confirm_blocked — ТОЛЬКО по фактическому AutoMod
    block-event. Regex replay без события не засчитывается."""
    store = _Store()
    _guild, ch = _gate_fakes(store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(_aliases_spec("Париж"))])
    h = await gate.open_round(_ctx())

    def _action(**kw):
        base = {"rule_id": h.meta["rule_id"], "guild_id": 1,
                "channel_id": 42, "user_id": 1,
                "content": "париж", "matched_keyword": "Париж",
                "message_id": 99,
                "action": SimpleNamespace(
                    type=discord.AutoModRuleActionType.block_message)}
        base.update(kw)
        return SimpleNamespace(**base)

    # Без event — False даже при совпадающем контенте (fail closed).
    assert await gate.confirm_blocked(h, user_id=1, content="париж",
                                      matched="Париж") is False
    # Чужой rule_id не маршрутизируется.
    assert await gate.record_automod_action(
        _action(rule_id=999999)) is False
    # Фактический block-event -> True.
    assert await gate.record_automod_action(_action()) is True
    assert await gate.confirm_blocked(h, user_id=1, content="париж",
                                      matched="Париж") is True
    # Тот же event повторно не засчитывается (used).
    assert await gate.confirm_blocked(h, user_id=1, content="париж",
                                      matched="Париж") is False
    # Контент события не соответствует ответу -> False.
    assert await gate.record_automod_action(
        _action(user_id=2, content="совсем другой текст",
                matched_keyword="Париж")) is True
    assert await gate.confirm_blocked(h, user_id=2, content="париж",
                                      matched="Париж") is False
    # Неблокирующее action_type (не block_message) не принимается.
    assert await gate.record_automod_action(
        _action(user_id=3,
                action=SimpleNamespace(
                    type=discord.AutoModRuleActionType.send_alert_message))
    ) is False
    assert await gate.confirm_blocked(h, user_id=3, content="париж",
                                      matched="Париж") is False


@pytest.mark.asyncio
async def test_gate_confirm_blocked_no_coverage_fails():
    store = _Store()
    _guild, ch = _gate_fakes(store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(_aliases_spec("Париж"))])
    h = await gate.open_round(_ctx())
    h.meta["coverage"] = None
    assert await gate.confirm_blocked(h, user_id=1, content="париж",
                                      matched="Париж") is False


@pytest.mark.asyncio
async def test_gate_restrict_and_close_round(monkeypatch):
    store = _Store()
    guild, ch = _gate_fakes(store)
    _patch_v1_store(monkeypatch, store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(_aliases_spec("Париж"))])
    h = await gate.open_round(_ctx())
    release_at = datetime.now(UTC) + timedelta(seconds=30)
    assert await gate.restrict_user(h, user_id=555,
                                     release_at=release_at) is True
    assert store.restrictions  # ledger-запись создана
    rep = await gate.close_round(h)
    assert rep.ok is True
    assert guild._rules[0].deleted
    assert store.restrictions[0]["status"] == "released"


@pytest.mark.asyncio
async def test_gate_close_round_scoped_to_round(monkeypatch):
    """Parallel groups: close одного раунда не трогает правило
    соседнего раунда той же сессии."""
    store = _Store()
    guild, ch = _gate_fakes(store)
    _patch_v1_store(monkeypatch, store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(_aliases_spec("Париж"))])
    h1 = await gate.open_round(_ctx(round_id="r-1"))
    await gate.open_round(_ctx(round_id="r-2"))
    rep = await gate.close_round(h1)
    assert rep.ok is True
    # Одно из двух правил удалено, второе живо.
    deleted = [r.deleted for r in guild._rules]
    assert deleted.count(True) == 1
    # close_round идемпотентен: повторный вызов — ok.
    rep2 = await gate.close_round(h1)
    assert rep2.ok is True


@pytest.mark.asyncio
async def test_channel_control_slowmode_seam(monkeypatch):
    store = _Store()
    store.sessions["sess-1"] = {"id": "sess-1", "slowmode_original": None}
    _guild, ch = _gate_fakes(store)
    ch.slowmode_delay = 7
    ctl = res.QuizChannelControl(
        session_id="sess-1",
        resolve_channel=AsyncMock(return_value=ch), store=store)
    ctl.bind(1, 42)
    orig = await ctl.slowmode_zero()
    assert orig == 7
    assert ch.slowmode_delay == 0
    assert store.sessions["sess-1"]["slowmode_original"] == 7
    assert await ctl.restore_slowmode(orig) is True
    assert ch.slowmode_delay == 7
    # Конфликт: модератор поменял slowmode — не перезаписываем.
    await ctl.slowmode_zero()
    ch.slowmode_delay = 3
    assert await ctl.restore_slowmode(7) is True
    assert ch.slowmode_delay == 3


# ------------------------------------------- P0 hardening regressions


@pytest.mark.asyncio
async def test_preflight_fails_without_manage_guild():
    """P0.1: нет Manage Guild -> preflight fail closed до анонса."""
    store = _Store()
    guild = _GuildAuto(manage_guild=False)
    ch = _Channel(cid=42, guild=guild, overwrite=_OW())
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    with pytest.raises(PreflightFailed, match="manage_guild"):
        await gate.preflight(guild_id=1, channel_id=42,
                             questions=[_question(_aliases_spec("x"))])


@pytest.mark.asyncio
async def test_preflight_fails_when_rule_count_unavailable():
    """P0.1: fetch_automod_rules упал -> PreflightFailed, не
    «предположим что влезет»."""
    store = _Store()
    guild, ch = _gate_fakes(store)
    guild.fetch_automod_rules = AsyncMock(
        side_effect=RuntimeError("api down"))
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    with pytest.raises(PreflightFailed,
                       match="rule_count_unavailable"):
        await gate.preflight(guild_id=1, channel_id=42,
                             questions=[_question(_aliases_spec("x"))])


@pytest.mark.asyncio
async def test_preflight_fails_when_isolation_enumeration_fails():
    """P0.1: сбой перечисления поверхностей -> fail closed."""
    store = _Store()
    guild, _ch = _gate_fakes(store)

    class _BadChannel(_Channel):
        @property
        def archived_threads(self):
            raise RuntimeError("cannot list")

    bad = _BadChannel(cid=42, guild=guild, overwrite=_OW())
    bad.guild = guild
    # archived_threads — property, бросающее при доступе: enumeration
    # падает -> PreflightFailed.
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=bad), store=store)
    with pytest.raises(PreflightFailed):
        await gate.preflight(guild_id=1, channel_id=42,
                             questions=[_question(_aliases_spec("x"))])


@pytest.mark.asyncio
async def test_restore_pending_slowmodes_skips_live_round():
    """P0.3: slowmode живого открытого раунда НЕ восстанавливается."""
    store = _Store()
    store.sessions["live" + "0" * 28] = {
        "id": "live" + "0" * 28, "guild_id": 1, "channel_id": 10,
        "slowmode_original": 5, "state": "question_open"}
    store.sessions["dead" + "0" * 28] = {
        "id": "dead" + "0" * 28, "guild_id": 1, "channel_id": 10,
        "slowmode_original": 7, "state": "finished"}
    ch = _Channel(cid=10, slowmode=0)

    async def resolve(gid, cid):
        return ch

    stats = await rec.restore_pending_slowmodes(
        store=store, resolve_channel=resolve)
    assert stats["skipped_live"] == 1
    # Живое обязательство НЕ снято.
    assert store.sessions["live" + "0" * 28]["slowmode_original"] == 5
    # Мёртвая сессия — восстановлено (shared channel: последняя
    # операция wins, но obligation снят).
    assert stats["restored"] + stats["already"] >= 1


@pytest.mark.asyncio
async def test_emergency_unlock_fails_on_unresolved():
    """P0.6: unresolved канал/ошибки -> ok=False, не молчаливый
    «всё хорошо»."""
    store = _Store()
    store.automod_states = [
        {"id": 1, "session_id": "s" * 32, "rule_id": 5,
         "status": "active", "guild_id": 1, "channel_id": 42,
         "generation": 1, "created_at": datetime.now(UTC)}]

    async def resolve(gid, cid):
        return None  # канал недоступен

    out = await rec.emergency_unlock(1, resolve_channel=resolve,
                                     store=store)
    assert out["ok"] is False
    # State НЕ помечен deleted — обязательство живо для retry.
    assert store.automod_states[0]["status"] == "active"


@pytest.mark.asyncio
async def test_emergency_unlock_stops_active_session():
    """P0.6: активная игра останавливается ДО cleanup."""
    store = _Store()
    store.sessions["sess-x"] = {
        "id": "sess-x", "guild_id": 1, "channel_id": 42,
        "state": "question_open", "slowmode_original": None}
    calls: list[str] = []

    async def stop(sid):
        calls.append(sid)

    out = await rec.emergency_unlock(
        1, resolve_channel=AsyncMock(return_value=None),
        store=store, stop_session=stop)
    assert calls == ["sess-x"]
    assert out["stopped_sessions"] == ["sess-x"]


@pytest.mark.asyncio
async def test_gate_late_restrict_after_close_rejected(monkeypatch):
    """P0.8: restrict_user после close_round не доходит до Discord."""
    store = _Store()
    _guild, ch = _gate_fakes(store)
    _patch_v1_store(monkeypatch, store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(_aliases_spec("Париж"))])
    h = await gate.open_round(_ctx())
    rep = await gate.close_round(h)
    assert rep.ok is True
    release_at = datetime.now(UTC) + timedelta(seconds=30)
    assert await gate.restrict_user(h, user_id=555,
                                     release_at=release_at) is False
    assert not store.restrictions  # late apply не создал запись


@pytest.mark.asyncio
async def test_gate_restrict_after_deadline_rejected(monkeypatch):
    """P0.8: restrict с уже прошедшим deadline — не ограничиваем
    пользователя после завершения вопроса."""
    store = _Store()
    _guild, ch = _gate_fakes(store)
    _patch_v1_store(monkeypatch, store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(_aliases_spec("Париж"))])
    h = await gate.open_round(_ctx())
    past = datetime.now(UTC) - timedelta(seconds=1)
    assert await gate.restrict_user(h, user_id=555,
                                     release_at=past) is False


@pytest.mark.asyncio
async def test_adopt_orphaned_rule_strict_identity():
    """P0.5: adopt только при полном identity match
    (name+creator+trigger patterns)."""
    store = _Store()
    cov = am.build_answer_coverage(_aliases_spec("Париж"))
    sid, rid, gen = "s" * 32, "round-1", 1
    want_name = am.rule_name(sid, gen, rid)
    rule = _Rule(rid=77, name=want_name, creator_id=7)
    rule.trigger = SimpleNamespace(
        type=discord.AutoModRuleTriggerType.keyword,
        regex_patterns=list(cov.patterns))
    guild = _GuildAuto(rules=[rule])
    ch = SimpleNamespace(id=10, guild=guild)
    guard = am.AutoModGuard(store=store)
    adopted = await guard.adopt_orphaned_rule(
        guild=guild, channel=ch, coverage=cov,
        session_id=sid, round_id=rid, generation=gen)
    assert adopted is not None and adopted["rule_id"] == 77
    assert store.automod_states[0]["status"] == "active"
    assert store.automod_states[0]["rule_id"] == 77
    # Чужой creator — не усыновляем.
    store2 = _Store()
    rule2 = _Rule(rid=78, name=want_name, creator_id=999)
    rule2.trigger = rule.trigger
    guild2 = _GuildAuto(rules=[rule2])
    guard2 = am.AutoModGuard(store=store2)
    assert await guard2.adopt_orphaned_rule(
        guild=guild2, channel=SimpleNamespace(id=10, guild=guild2),
        coverage=cov, session_id=sid, round_id=rid,
        generation=gen) is None
    # Другие patterns — не усыновляем.
    store3 = _Store()
    rule3 = _Rule(rid=79, name=want_name, creator_id=7)
    rule3.trigger = SimpleNamespace(
        type=discord.AutoModRuleTriggerType.keyword,
        regex_patterns=["other.*pattern"])
    guild3 = _GuildAuto(rules=[rule3])
    guard3 = am.AutoModGuard(store=store3)
    assert await guard3.adopt_orphaned_rule(
        guild=guild3, channel=SimpleNamespace(id=10, guild=guild3),
        coverage=cov, session_id=sid, round_id=rid,
        generation=gen) is None

def test_numeric_negative_fraction_nan():
    """P1: NumericRule — точная семантика: отрицательные, дроби,
    NaN/Inf невыразимы -> honest unsupported."""
    # Отрицательное точное значение скрывается со знаком.
    spec = AnswerSpec(kind=AnswerKind.NUMERIC,
                      numeric=NumericRule(minimum=-4, maximum=-4))
    cov = am.build_answer_coverage(spec)
    assert cov.playable, cov.rejected
    assert am.match_hidden_answer("-4", cov) is not None
    assert am.match_hidden_answer("4", cov) is None
    # Дробное значение.
    spec2 = AnswerSpec(kind=AnswerKind.NUMERIC,
                       numeric=NumericRule(minimum=1.5, maximum=1.5))
    cov2 = am.build_answer_coverage(spec2)
    assert cov2.playable, cov2.rejected
    assert am.match_hidden_answer("1.5", cov2) is not None
    assert am.match_hidden_answer("1,5", cov2) is not None
    assert am.match_hidden_answer("15", cov2) is None
    # NaN/Inf не перечислимы -> unsupported.
    bad = AnswerSpec(kind=AnswerKind.NUMERIC,
                     numeric=NumericRule(minimum=float("nan"),
                                         maximum=float("nan")))
    assert not am.build_answer_coverage(bad).playable
    inf = AnswerSpec(kind=AnswerKind.NUMERIC,
                     numeric=NumericRule(minimum=float("inf"),
                                         maximum=float("inf")))
    assert not am.build_answer_coverage(inf).playable


def test_case_sensitive_aliases_exact_match():
    """P1: case_sensitive=True — regex требует точного регистра."""
    spec = AnswerSpec(kind=AnswerKind.ALIASES, aliases=("AbC",),
                      case_sensitive=True)
    cov = am.build_answer_coverage(spec)
    assert cov.playable, cov.rejected
    assert am.match_hidden_answer("AbC", cov) is not None
    assert am.match_hidden_answer("abc", cov) is None
    assert am.match_hidden_answer("xAbC", cov) is None


# ------------------------------------------- P0.5 final regressions


def _keyword_rule(rid: int) -> _Rule:
    r = _Rule(rid=rid, name=f"QuizTimeV2-q{rid}-G1")
    r.trigger = SimpleNamespace(
        type=discord.AutoModRuleTriggerType.keyword)
    return r


@pytest.mark.asyncio
async def test_preflight_fails_on_full_keyword_rule_quota():
    """P0.3: 6 KEYWORD rules на guild — лимит Discord, fail closed."""
    store = _Store()
    guild = _GuildAuto(rules=[_keyword_rule(i) for i in range(1, 7)])
    ch = _Channel(cid=42, guild=guild, overwrite=_OW())
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    with pytest.raises(PreflightFailed, match="rule_budget"):
        await gate.preflight(guild_id=1, channel_id=42,
                             questions=[_question(_aliases_spec("x"))])
    # 5 keyword + 1 non-keyword (spam) — влезает.
    other = _Rule(rid=99, name="SpamFilter")
    other.trigger = SimpleNamespace(
        type=discord.AutoModRuleTriggerType.spam)
    guild2 = _GuildAuto(rules=[_keyword_rule(i) for i in range(1, 6)]
                        + [other])
    ch2 = _Channel(cid=42, guild=guild2, overwrite=_OW())
    gate2 = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch2), store=_Store())
    await gate2.preflight(guild_id=1, channel_id=42,
                          questions=[_question(_aliases_spec("x"))])


@pytest.mark.asyncio
async def test_record_automod_action_rejects_foreign_ids():
    """P0.5: события чужой гильдии/канала не маршрутизируются."""
    store = _Store()
    _guild, ch = _gate_fakes(store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(_aliases_spec("Париж"))])
    h = await gate.open_round(_ctx())
    rid = h.meta["rule_id"]

    def _a(**kw):
        base = {"rule_id": rid, "guild_id": 1, "channel_id": 42,
                "user_id": 7, "content": "париж",
                "matched_keyword": "Париж", "message_id": 1,
                "action": SimpleNamespace(
                    type=discord.AutoModRuleActionType.block_message)}
        base.update(kw)
        return SimpleNamespace(**base)

    assert await gate.record_automod_action(_a(guild_id=2)) is False
    assert await gate.record_automod_action(_a(channel_id=43)) is False
    assert await gate.record_automod_action(_a(user_id=0)) is False
    # Duplicate delivery: два одинаковых event — второй тоже
    # записывается, но used-флаг не даёт зачесть один ответ дважды.
    assert await gate.record_automod_action(_a()) is True
    assert await gate.record_automod_action(_a(message_id=2)) is True
    assert await gate.confirm_blocked(h, user_id=7, content="париж",
                                      matched="Париж") is True
    assert await gate.confirm_blocked(h, user_id=7, content="париж",
                                      matched="Париж") is True  # 2nd ev
    assert await gate.confirm_blocked(h, user_id=7, content="париж",
                                      matched="Париж") is False  # exhausted


@pytest.mark.asyncio
async def test_create_rule_no_empty_exempt_fallback():
    """P0.1: сбой enumeration -> AutoModIsolationError ДО ledger-intent
    и ДО Discord create — правило с пустым exempt не создаётся."""
    store = _Store()

    class _BadGuild(_GuildAuto):
        @property
        def archived_threads(self):
            raise RuntimeError("boom")

    guild = _BadGuild()
    game_ch = SimpleNamespace(id=10, guild=guild)
    cov = am.build_answer_coverage(_aliases_spec("Париж"))
    guard = am.AutoModGuard(store=store)
    with pytest.raises(am.AutoModIsolationError):
        await guard.create_rule(
            guild=guild, channel=game_ch, coverage=cov,
            session_id="s" * 32, round_id="r" * 32, generation=1,
            exempt_channel_ids=None)
    assert store.automod_states == []      # нет durable intent
    assert guild.created == []             # нет Discord create
    assert guild._rules == []


@pytest.mark.asyncio
async def test_sync_isolation_picks_up_foreign_parent_thread():
    """P0.2 topology: новый thread под ЧУЖИМ каналом появляется после
    open — sync_isolation добавляет его в exempt явно."""
    store = _Store()
    guild = _GuildAuto(rules=[_Rule(rid=5)])
    guild.channels = [SimpleNamespace(id=11, type=None)]
    game_ch = SimpleNamespace(id=10, guild=guild)
    store.automod_states = [
        {"id": 1, "session_id": "s" * 32, "rule_id": 5,
         "status": "active", "guild_id": 1, "channel_id": 10,
         "generation": 1}]
    guard = am.AutoModGuard(store=store)
    await guard.sync_isolation(guild=guild, game_channel=game_ch,
                               guild_id=1)
    # Новый private thread под каналом 11 — не под игровым.
    guild.threads = [SimpleNamespace(id=77, parent_id=11)]
    stats = await guard.sync_isolation(guild=guild, game_channel=game_ch,
                                       guild_id=1)
    assert stats["updated"] == 1
    assert 77 in guild._rules[0].exempt_channel_ids
    assert 10 not in guild._rules[0].exempt_channel_ids


@pytest.mark.asyncio
async def test_gate_open_uses_fresh_surfaces_not_stale():
    """P0.1: open_round вычисляет exempt свежим — канал, созданный
    между preflight и open, попадает в exempt созданного правила."""
    store = _Store()
    guild, ch = _gate_fakes(store)
    gate = gt.DiscordAnswerGate(
        resolve_channel=AsyncMock(return_value=ch), store=store)
    await gate.preflight(guild_id=1, channel_id=42,
                         questions=[_question(_aliases_spec("Париж"))])
    # Новый канал ПОСЛЕ preflight — stale cache недопустим.
    guild.channels = [SimpleNamespace(id=55, type=None)]
    h = await gate.open_round(_ctx())
    assert h.meta["rule_id"]
    rule = guild._rules[-1]
    assert 55 in [int(getattr(o, "id", o))
                  for o in (rule.exempt_channel_ids or [])]
    assert 42 not in [int(getattr(o, "id", o))
                      for o in (rule.exempt_channel_ids or [])]


def test_alias_dedupe_case_variant_patterns():
    """P0 live E2E seq13: aliases «Сорокдва»/«сорокдва» давали два
    regex, различающихся только регистром первой буквы — семантический
    дубликат раздувал правило. Dedup по casefold-ключу (?i)-паттернов
    + dedup aliases по нормализованному ключу."""
    cov = am.build_answer_coverage(
        _aliases_spec("Сорокдва", "сорокдва", "СОРОКДВА", "сорок два"))
    assert cov.playable and not cov.rejected
    keys = [p.casefold() for p in cov.patterns]
    assert len(keys) == len(set(keys))
    # Все варианты матчатся скрытием.
    for text in ("сорокдва", "Сорокдва", "сорок два", "С О Р О К-Д В А"):
        assert am.match_hidden_answer(text, cov) is not None


# ------------------------------------------- exempt compression (P0 hotfix)


@pytest.mark.asyncio
async def test_messaging_channel_ids_compresses_to_roots_over_limit():
    """Prod-инцидент: 970 активных threads -> need_~1000_exemptions.
    При переполнении exempt-лимита список сжимается до корневых
    messaging-каналов (parent->thread exempt inheritance)."""
    game = SimpleNamespace(id=10, parent_id=None)
    roots = [game] + [
        SimpleNamespace(id=100 + i, type=discord.ChannelType.text)
        for i in range(5)]
    threads = [SimpleNamespace(id=1000 + i, parent_id=11)
               for i in range(120)]
    guild = SimpleNamespace(channels=roots, threads=threads)
    game.archived_threads = None
    ids = await am.messaging_channel_ids(guild, game)
    assert set(ids) == {100, 101, 102, 103, 104}
    assert all(i < 1000 for i in ids)
    # compute_exempt больше не падает: 5 exempt <= 50.
    assert am.compute_exempt(ids, 10) == sorted(ids)


@pytest.mark.asyncio
async def test_messaging_channel_ids_category_tier():
    """Ярус 3: >50 корневых каналов, но они покрываются категориями —
    exempt = category IDs + uncategorized roots."""
    game = SimpleNamespace(id=10, parent_id=None)
    cat_a = SimpleNamespace(id=500, type=discord.ChannelType.category)
    cat_b = SimpleNamespace(id=501, type=discord.ChannelType.category)
    channels = [game, cat_a, cat_b,
                SimpleNamespace(id=600, type=discord.ChannelType.text,
                                parent_id=500)]
    # 55 categorized channels -> roots tier переполнен (57 > 50).
    for i in range(55):
        channels.append(SimpleNamespace(
            id=700 + i, type=discord.ChannelType.text,
            parent_id=500 if i % 2 == 0 else 501))
    guild = SimpleNamespace(channels=channels,
                            threads=[SimpleNamespace(id=900 + i,
                                                     parent_id=700)
                                     for i in range(80)])
    game.archived_threads = None
    ids = await am.messaging_channel_ids(guild, game)
    # Все categorized каналы покрыты категориями; game (uncategorized)
    # исключён -> exempt = {500, 501}.
    assert set(ids) == {500, 501}
    assert am.compute_exempt(ids, 10) == [500, 501]


@pytest.mark.asyncio
async def test_messaging_channel_ids_still_fails_closed():
    """Без категорий и >50 корней — fail closed через compute_exempt."""
    game = SimpleNamespace(id=10, parent_id=None)
    channels = [game] + [
        SimpleNamespace(id=100 + i, type=discord.ChannelType.text,
                        parent_id=None)
        for i in range(60)]
    guild = SimpleNamespace(channels=channels, threads=[])
    game.archived_threads = None
    ids = await am.messaging_channel_ids(guild, game)
    assert len(ids) == 60  # полный список возвращён для policy error
    with pytest.raises(am._v1.AutoModPolicyError):
        am.compute_exempt(ids, 10)


def _guild_with(n_roots: int, n_threads: int, *, cats: int = 0,
                game_cat: int | None = None, game_id: int = 10):
    """Параметризованная топология: game + n_roots messaging roots
    (+cats категорий, game может лежать в game_cat) + n_threads."""
    game = SimpleNamespace(id=game_id, parent_id=game_cat,
                           type=discord.ChannelType.text)
    channels = [game]
    cat_objs = []
    for i in range(cats):
        c = SimpleNamespace(id=5000 + i,
                            type=discord.ChannelType.category)
        cat_objs.append(c)
        channels.append(c)
    for i in range(n_roots):
        parent = None
        if cats:
            parent = 5000 + (i % cats)
            if game_cat is not None and i % cats == game_cat - 5000:
                parent = game_cat
        channels.append(SimpleNamespace(
            id=100 + i, type=discord.ChannelType.text, parent_id=parent))
    threads = [SimpleNamespace(id=9000 + i, parent_id=100 + (i % max(1, n_roots)))
               for i in range(n_threads)]
    return SimpleNamespace(channels=channels, threads=threads), game


@pytest.mark.asyncio
@pytest.mark.parametrize("n_roots,n_threads,expect", [
    (20, 30, "full"),     # ~50 граница: все поверхности явно
    (25, 40, "roots"),    # 56 exempt кейс из prod-лога -> roots tier
    (40, 100, "roots"),
    (200, 300, "fail"),   # 200+ каналов без категорий -> fail closed
])
async def test_exempt_compression_scales(n_roots, n_threads, expect):
    """Масштабирование по ярусам: <=50 surfaces -> full; roots<=50 ->
    roots; иначе без категорий — fail closed (compute_exempt raise)."""
    guild, game = _guild_with(n_roots, n_threads)
    game.archived_threads = None
    ids = await am.messaging_channel_ids(guild, game)
    if expect == "full":
        assert len(ids) == n_roots + n_threads
        assert 10 not in ids
    elif expect == "roots":
        assert set(ids) == {100 + i for i in range(n_roots)}
        assert am.compute_exempt(ids, 10) == sorted(ids)
    else:
        assert len(ids) > am.MAX_EXEMPT_CHANNELS
        with pytest.raises(am._v1.AutoModPolicyError):
            am.compute_exempt(ids, 10)


@pytest.mark.asyncio
async def test_game_category_never_exempted_whole():
    """Категория игрового канала НЕ exempt'ится целиком — иначе
    правило не действовало бы и в самом игровом канале."""
    # 60 roots под 2 категориями; game внутри cat 5000.
    guild, game = _guild_with(60, 200, cats=2, game_cat=5000)
    game.archived_threads = None
    ids = await am.messaging_channel_ids(guild, game)
    assert 5000 not in ids, "категория игрового канала exempt'нута!"
    # Соседи по категории игрового канала — exempt'нуты явно.
    sibling_ids = [i for i in ids if 100 <= i < 200]
    assert sibling_ids, "каналы категории игры потеряны"
    assert am.compute_exempt(ids, 10) == sorted(ids)


@pytest.mark.asyncio
async def test_category_tier_uncategorized_and_mixed():
    """Tier-3: categorized каналы покрыты категориями, uncategorized
    и каналы категории игры — явно."""
    guild, game = _guild_with(60, 100, cats=3, game_cat=None)
    # Делаем часть каналов uncategorized.
    for i, c in enumerate(guild.channels):
        if getattr(c, "id", 0) and 100 <= c.id < 160 and c.id % 2:
            c.parent_id = None
    game.archived_threads = None
    ids = await am.messaging_channel_ids(guild, game)
    cats = {5000, 5001, 5002}
    assert cats <= set(ids)
    # Uncategorized roots присутствуют явно.
    assert any(100 <= i < 160 and i % 2 == 1 for i in ids)
    assert len(ids) <= am.MAX_EXEMPT_CHANNELS
