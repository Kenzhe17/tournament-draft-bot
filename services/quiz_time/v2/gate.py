# ruff: noqa: BLE001, S110
"""Quiz Time V2 — Discord-адаптер answer-gate (seam Agent 04).

Реализует протокол ``AnswerGate`` из ``session.py`` БЕЗ импорта
session-модуля (duck-typing): engine передаёт ``GateContext`` и ждёт
объект с ``.key/.round_id/.automod_state_id/.meta`` — мы возвращаем
свой ``GateHandle`` с теми же полями; ``meta["rule_id"]`` читается
engine для ``quiz_rounds.automod_rule_id``.

Границы ответственности:
- AutoMod-правило + per-user channel overwrite — ТОЛЬКО через
  ``AutoModGuard``/``RestrictionManager`` (ledger-таблицы общие с V1:
  ``quiz_automod_state``, ``quiz_restrictions``,
  ``quiz_sessions.slowmode_original``) — watchdog/emergency cleanup
  работают без изменений.
- Slowmode уровня канала — отдельный ``QuizChannelControl``
  (restrictions.py), engine вызывает его сам.
- Никаких импортов ``services.quiz_time.session``/Agent-04 файлов:
  контракт соблюдается структурно.

P0-инварианты:
- Изоляция fail-closed: нет подтверждённого exempt-списка — нет
  правила; cached exempt не используется (fresh surfaces на каждый
  create и на каждый sync).
- ``confirm_blocked`` — ТОЛЬКО по фактическому AutoMod block-event
  (``record_automod_action`` из ``on_automod_action`` Agent 07):
  rule_id+guild+channel+user+block_message+окно+контент. Regex replay
  сам по себе очков не даёт; видимые сообщения — не ответы.
- ``open_round`` — атомарный claim через ledger (active/creating
  state того же round_id+generation) + per-gate lock; повторный вызов
  после рестарта усыновляет существующее правило, а не плодит дубли.
- ``restrict_user``/``close_round`` — per-handle lock: late restrict
  после close не доходит до Discord; чужие раунды не задеваются.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import discord

from services.quiz_time.v2 import contracts as c
from services.quiz_time.v2.automod import (
    AnswerCoverageV2,
    AutoModGuard,
    AutoModIsolationError,
    compute_exempt,
    match_hidden_answer,
    messaging_channel_ids,
    require_coverage,
)
from services.quiz_time.v2.restrictions import (
    RestrictionManager,
    apply_answer_restriction,
)
from storage.quiz_time_store import quiz_time_store

logger = logging.getLogger(__name__)

ChannelResolverT = Callable[[int, int], Any]
"""async (guild_id, channel_id) -> discord.TextChannel-подобный объект."""

# Свежесть 'creating'-строки: моложе — create ещё может идти в другом
# процессе/после рестарта; старше — кандидат на adopt/sweep.
_CREATING_FRESH_SECONDS = 300.0
# Допуск на skew часов при проверке окна block-event.
_EVENT_SKEW_SECONDS = 5.0
_EVENT_GRACE_SECONDS = 30.0
_MAX_EVENTS_PER_HANDLE = 500


# ------------------------------------------------------------------ DTO


@dataclass
class GateHandle:
    """Структурный аналог session.GateHandle (Agent 04)."""

    key: str
    round_id: str
    automod_state_id: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GateCloseReport:
    """Структурный аналог session.GateCloseReport."""

    ok: bool
    detail: str = ""


@dataclass
class BlockedEvent:
    """Нормализованный AutoMod block-event для secondary gate.

    Discord AutoModAction не несёт timestamp — окно проверяется по
    локальному времени приёма (``received_wall``) + deadline раунда.
    """

    rule_id: int
    guild_id: int
    channel_id: int
    user_id: int
    content: str
    matched_keyword: str
    message_id: int
    received_wall: float
    used: bool = False


# ------------------------------------------------------------------ gate


class DiscordAnswerGate:
    """AnswerGate-адаптер: AutoMod rule + restrictions для V2.

    ``preflight`` — guild-level проверки (permissions, изоляция,
    лимиты, резолв канала) + кэш AnswerSpec/coverage по question_key.
    Невыразимые ответы фиксируются в ``unsupported`` и отклоняются на
    ``open_round`` — до публикации вопроса (per-question fail closed).
    """

    def __init__(self, *, resolve_channel: ChannelResolverT,
                 store: Any | None = None,
                 guard: AutoModGuard | None = None) -> None:
        self.resolve_channel = resolve_channel
        self.store = store or quiz_time_store
        self.guard = guard or AutoModGuard(store=self.store)
        self._specs: dict[str, c.AnswerSpec] = {}
        self._coverages: dict[str, AnswerCoverageV2] = {}
        self._unsupported: dict[str, str] = {}
        self._handles: dict[tuple[str, int], GateHandle] = {}
        self._handle_locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._open_keys: set[tuple[str, int]] = set()
        self._events: dict[str, deque[BlockedEvent]] = {}
        self._open_lock = asyncio.Lock()
        self._guild_id: int | None = None
        self._channel_id: int | None = None

    # ------------------------------------------------------------ preflight

    async def preflight(self, *, guild_id: int, channel_id: int,
                        questions: Sequence[c.QuestionIR]) -> None:
        """Guild-level preflight ДО анонса игры (fail closed).

        Проверяет: резолв канала, ``manage_guild`` у бота (без него
        AutoMod-правила не создать/не доверять), ПОЛНОЕ перечисление
        messaging-поверхностей + exempt-лимит (никаких fail-open
        cached списков), лимит правил гильдии, покрытие ответов
        каждого вопроса (невыразимые — в ``self.unsupported``)."""
        channel = await self._resolve(guild_id, channel_id)
        guild = getattr(channel, "guild", None)
        if guild is None:
            raise c.PreflightFailed("channel_has_no_guild")
        self._check_bot_permissions(guild)
        # Полная изоляция: любой сбой enumeration/overflow — отказ.
        try:
            surfaces = await messaging_channel_ids(guild, channel)
            compute_exempt(surfaces, int(channel.id))
        except c.PreflightFailed:
            raise
        except AutoModIsolationError as e:
            raise c.PreflightFailed(str(e)) from e
        except Exception as e:
            raise c.PreflightFailed(
                f"automod_isolation_unconfirmed:{type(e).__name__}"
            ) from e
        # Бюджет правил гильдии (§12.6): KEYWORD AutoMod rules —
        # max 6 на guild. Наши правила все keyword-trigger -> считаем
        # именно их; превышение — PreflightFailed, не silent truncation.
        try:
            rules = await guild.fetch_automod_rules()
            rules = list(rules or [])
        except Exception as e:
            raise c.PreflightFailed(
                f"automod_rule_count_unavailable:{type(e).__name__}"
            ) from e
        keyword_count = 0
        for r in rules:
            trig = getattr(r, "trigger", None)
            rtype = getattr(trig, "type", None)
            rtype_v = getattr(rtype, "value", rtype)
            if rtype_v == discord.AutoModRuleTriggerType.keyword.value:
                keyword_count += 1
        if keyword_count >= 6:
            raise c.PreflightFailed(
                f"automod_rule_budget: guild_keyword_rules="
                f"{keyword_count} >= 6")
        self._guild_id = int(guild_id)
        self._channel_id = int(channel_id)
        self._specs.clear()
        self._coverages.clear()
        self._unsupported.clear()
        for q in questions:
            spec = getattr(q, "answer", None)
            if spec is None:
                self._unsupported[q.question_key] = "missing_answer_spec"
                continue
            # §12.6/final scope: playable — только ALIASES/COMPOSITE;
            # numeric/choice не playable -> gate для них не открывается
            # (даже если покрытие формально выразимо).
            if getattr(spec, "kind", None) not in c.PLAYABLE_ANSWER_KINDS:
                self._unsupported[q.question_key] = \
                    c.R_ANSWER_KIND_NOT_PLAYABLE
                continue
            self._specs[q.question_key] = spec
            try:
                self._coverages[q.question_key] = require_coverage(
                    spec, question_key=q.question_key)
            except c.PreflightFailed as e:
                self._unsupported[q.question_key] = str(e)

    @property
    def unsupported(self) -> dict[str, str]:
        """question_key -> причина, по которой AutoMod-покрытие
        невозможно (для Agent 07 compat/reporting)."""
        return dict(self._unsupported)

    @staticmethod
    def _check_bot_permissions(guild: Any) -> None:
        """Бот обязан иметь Manage Guild — иначе AutoMod-правила
        недоступны и доверять фильтру нельзя (fail closed)."""
        me = getattr(guild, "me", None)
        perms = getattr(me, "guild_permissions", None)
        if perms is None or not getattr(perms, "manage_guild", False):
            raise c.PreflightFailed("bot_lacks_manage_guild")

    async def _resolve(self, guild_id: int, channel_id: int) -> Any:
        try:
            ch = await self.resolve_channel(int(guild_id), int(channel_id))
        except Exception as e:
            raise c.PreflightFailed(
                f"channel_unresolved:{guild_id}/{channel_id}") from e
        if ch is None:
            raise c.PreflightFailed(
                f"channel_unresolved:{guild_id}/{channel_id}")
        return ch

    async def _channel(self) -> Any:
        if self._guild_id is None or self._channel_id is None:
            return None
        try:
            return await self.resolve_channel(self._guild_id,
                                              self._channel_id)
        except Exception:
            return None

    # ------------------------------------------------------------ open

    async def open_round(self, ctx: Any) -> GateHandle:
        """Открыть gate раунда: AutoMod-правило правильных ответов.

        Атомарный claim по (round_id, generation): ledger-состояние
        проверяется и создаётся/усыновляется под ``_open_lock``;
        существующее active-правило возвращается как handle (идемпотентно
        даже после рестарта процесса), 'creating' — adopt по
        имени+creator+patterns либо fail closed."""
        key = (str(ctx.round_id), int(ctx.generation))
        async with self._open_lock:
            existing = self._handles.get(key)
            if existing is not None:
                return existing
            channel = await self._resolve(ctx.guild_id, ctx.channel_id)
            guild = getattr(channel, "guild", None)
            if guild is None:
                raise c.PreflightFailed("channel_has_no_guild")

            spec = self._specs.get(ctx.question_key)
            if spec is None:
                spec = self._spec_from_accepted(ctx)
            coverage = self._coverage_for(ctx.question_key, spec)

            # ---- ledger claim: ищем существующее состояние раунда
            states = await self.store.automod_states_for_session(
                str(ctx.session_id), ("active", "creating"))
            for st in states:
                if str(st.get("round_id") or "") != str(ctx.round_id):
                    continue
                if int(st.get("generation") or 0) != int(ctx.generation):
                    # Другая генерация на том же round_id — stale
                    # состояние fencing'а: НЕ трогаем (его снимет
                    # close_round своей генерации / watchdog), но и
                    # не считаем claim'ом — создаём правило новой
                    # генерации.
                    continue
                self._verify_state_pin(ctx, st, coverage)
                if st.get("status") == "active" and st.get("rule_id"):
                    handle = await self._adopt_active(
                        ctx, st, coverage, channel)
                    if handle is not None:
                        return handle
                    # rule_id есть, но правило исчезло — строку в
                    # deleted и идём создавать заново.
                    await self.store.update_automod_state(
                        int(st["id"]), status="deleted")
                    continue
                if st.get("status") == "creating":
                    handle = await self._resolve_creating(
                        ctx, st, coverage, guild, channel)
                    if handle is not None:
                        return handle
                    # stale 'creating' без adopt — помечаем failed и
                    # создаём чистое правило ниже.
                    await self.store.update_automod_state(
                        int(st["id"]), status="failed")

            res = await self.guard.create_rule(
                guild=guild, channel=channel, coverage=coverage,
                session_id=str(ctx.session_id), round_id=str(ctx.round_id),
                generation=int(ctx.generation),
                exempt_channel_ids=None)  # fresh surfaces всегда
            if not res.get("ok"):
                raise c.PreflightFailed(
                    f"automod_rule_failed:{res.get('reason')}")
            handle = self._make_handle(ctx, res, coverage)
            self._handles[key] = handle
            self._open_keys.add(key)
            self._handle_locks[key] = asyncio.Lock()
            self._events[handle.key] = deque(maxlen=_MAX_EVENTS_PER_HANDLE)
            logger.info("qt2 gate open round=%s gen=%s rule=%s",
                        ctx.round_id, ctx.generation, res["rule_id"])
            return handle

    @staticmethod
    def _verify_state_pin(ctx: Any, st: dict[str, Any],
                          coverage: AnswerCoverageV2) -> None:
        """Fail closed, если сохранённый pin правила расходится с
        только что скомпилированным coverage.

        Персистентный pin — ``quiz_automod_state.patterns`` (точный
        артефакт, ушедший в Discord) + ``contract_version``. После
        рестарта coverage пересобирается из spec'а; при смене
        answer-contract кода/флага посреди сессии recompile может
        отличаться от уже созданного правила — тогда scoring-gate
        (by_answer) разошёлся бы с реальным AutoMod-фильтром.
        """
        stored = st.get("patterns") or []
        if isinstance(stored, str):
            try:
                stored = json.loads(stored)
            except Exception:
                stored = []
        if stored and list(stored) != list(coverage.patterns):
            raise c.PreflightFailed(
                f"automod_pin_mismatch:{ctx.question_key}:patterns")
        sv = st.get("contract_version") or ""
        cv = coverage.contract_version or ""
        if sv and cv and sv != cv:
            raise c.PreflightFailed(
                f"automod_pin_mismatch:{ctx.question_key}:"
                f"contract_version:{sv}!={cv}")

    def _coverage_for(self, question_key: str,
                      spec: c.AnswerSpec) -> AnswerCoverageV2:
        if question_key in self._unsupported:
            raise c.PreflightFailed(
                f"automod_unsafe:{question_key}:"
                f"{self._unsupported[question_key]}")
        if getattr(spec, "kind", None) not in c.PLAYABLE_ANSWER_KINDS:
            raise c.PreflightFailed(
                f"automod_unsafe:{question_key}:"
                f"{c.R_ANSWER_KIND_NOT_PLAYABLE}")
        cov = self._coverages.get(question_key)
        if cov is not None:
            return cov
        return require_coverage(spec, question_key=question_key)

    def _make_handle(self, ctx: Any, res: dict[str, Any],
                     coverage: AnswerCoverageV2) -> GateHandle:
        meta = {
            "rule_id": res["rule_id"], "state_id": res["state_id"],
            "coverage": coverage, "channel_id": int(ctx.channel_id),
            "guild_id": int(ctx.guild_id),
            "session_id": str(ctx.session_id),
            "generation": int(ctx.generation),
            "opened_wall": time.time(),
            "deadline_wall": None,
        }
        return GateHandle(
            key=f"{ctx.session_id}:{ctx.round_id}:{ctx.generation}",
            round_id=str(ctx.round_id),
            automod_state_id=res.get("state_id"), meta=meta)

    async def _adopt_active(self, ctx: Any, st: dict[str, Any],
                            coverage: AnswerCoverageV2,
                            channel: Any) -> GateHandle | None:
        """Verify, что active-правило ещё существует в Discord."""
        guild = getattr(channel, "guild", None)
        try:
            await guild.fetch_automod_rule(int(st["rule_id"]))
        except discord.NotFound:
            return None
        except Exception:
            # Не смогли проверить — не считаем handle открытым:
            # fail closed, пусть watchdog разберётся.
            raise c.PreflightFailed(
                "automod_rule_verify_failed")
        key = (str(ctx.round_id), int(ctx.generation))
        res = {"rule_id": int(st["rule_id"]), "state_id": int(st["id"])}
        handle = self._make_handle(ctx, res, coverage)
        handle.meta["adopted"] = True
        self._handles[key] = handle
        self._open_keys.add(key)
        self._handle_locks[key] = asyncio.Lock()
        self._events[handle.key] = deque(maxlen=_MAX_EVENTS_PER_HANDLE)
        return handle

    async def _resolve_creating(self, ctx: Any, st: dict[str, Any],
                                coverage: AnswerCoverageV2,
                                guild: Any, channel: Any
                                ) -> GateHandle | None:
        """'creating'-строка: свежая — create ещё идёт (fail closed);
        старая — пробуем adopt по точной identity."""
        created = st.get("created_at")
        if created is not None:
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            age = (datetime.now(UTC) - created).total_seconds()
            if age < _CREATING_FRESH_SECONDS:
                raise c.PreflightFailed(
                    f"gate_create_in_progress:{ctx.round_id}")
        adopted = await self.guard.adopt_orphaned_rule(
            guild=guild, channel=channel, coverage=coverage,
            session_id=str(ctx.session_id), round_id=str(ctx.round_id),
            generation=int(ctx.generation), state=st)
        if adopted is None:
            return None
        key = (str(ctx.round_id), int(ctx.generation))
        handle = self._make_handle(ctx, adopted, coverage)
        handle.meta["adopted"] = True
        self._handles[key] = handle
        self._open_keys.add(key)
        self._handle_locks[key] = asyncio.Lock()
        self._events[handle.key] = deque(maxlen=_MAX_EVENTS_PER_HANDLE)
        return handle

    @staticmethod
    def _spec_from_accepted(ctx: Any) -> c.AnswerSpec:
        """Fallback: accepted_answers -> AnswerSpec.aliases.

        Composite: engine отдаёт единую склейку ``"".join(parts)`` —
        char-flex сохраняет порядок символов, отдельные части по
        отдельности НЕ скрываются (часть составного не является
        верным ответом — корректно)."""
        answers = tuple(a for a in (getattr(ctx, "accepted_answers", ())
                                    or ()) if str(a).strip())
        if not answers:
            raise c.PreflightFailed(
                f"no_accepted_answers:{ctx.question_key}")
        return c.AnswerSpec(kind=c.AnswerKind.ALIASES,
                            aliases=answers)

    # ------------------------------------------------- automod events

    async def record_automod_action(self, action: Any) -> bool:
        """Зарегистрировать фактический AutoMod block-event
        (``discord.AutoModAction`` из ``on_automod_action``).

        Маршрутизация по rule_id -> handle. Проверяются guild/channel/
        user/action-type на входе; окно и контент — в confirm_blocked.
        True — событие относится к открытому gate и сохранено."""
        try:
            rule_id = int(getattr(action, "rule_id", 0) or 0)
        except (TypeError, ValueError):
            return False
        if not rule_id:
            return False
        handle = self._handle_for_rule(rule_id)
        if handle is None or handle.key not in self._events:
            return False  # чужое/stale правило или уже закрытый gate
        meta = handle.meta
        try:
            if int(getattr(action, "guild_id", 0) or 0) != \
                    int(meta.get("guild_id") or 0):
                return False
            if int(getattr(action, "channel_id", 0) or 0) != \
                    int(meta.get("channel_id") or 0):
                return False
            act = getattr(action, "action", None)
            act_type = getattr(act, "type", None)
            if act_type is not None and \
                    getattr(act_type, "value", act_type) != \
                    discord.AutoModRuleActionType.block_message.value:
                return False
            user_id = int(getattr(action, "user_id", 0) or 0)
            if not user_id:
                return False
            content = str(getattr(action, "content", "") or "")
            matched_kw = str(getattr(action, "matched_keyword", "")
                             or getattr(action, "matched_content", "")
                             or "")
            message_id = int(getattr(action, "message_id", 0) or 0)
        except Exception:
            return False
        dq = self._events.get(handle.key)
        if dq is None:
            return False
        ev = BlockedEvent(
            rule_id=rule_id,
            guild_id=int(meta["guild_id"]),
            channel_id=int(meta["channel_id"]),
            user_id=user_id, content=content,
            matched_keyword=matched_kw, message_id=message_id,
            received_wall=time.time())
        dq.append(ev)
        return True

    def _handle_for_rule(self, rule_id: int) -> GateHandle | None:
        for h in self._handles.values():
            if int(h.meta.get("rule_id") or 0) == int(rule_id):
                return h
        return None

    # ------------------------------------------------------- answer path

    async def confirm_blocked(self, handle: GateHandle, *, user_id: int,
                              content: str, matched: str) -> bool:
        """Secondary gate для source='automod': подтвердить, что ответ
        пришёл из ФАКТИЧЕСКОГО AutoMod block-event открытого раунда.

        Fail closed: нет coverage / нет события / исключение -> False.
        Regex replay здесь НЕ используется — он не доказывает
        фактическую блокировок; проверяется реальный event:
        rule_id+guild+channel+user+block_message+окно+контент.
        """
        try:
            coverage = handle.meta.get("coverage")
            events = self._events.get(handle.key)
            if coverage is None:
                logger.info("qt2 confirm_blocked rejected round=%s "
                            "user=%s reason=no_coverage",
                            handle.round_id, user_id)
                return False
            if not events:
                logger.info("qt2 confirm_blocked rejected round=%s "
                            "user=%s reason=no_events_recorded",
                            handle.round_id, user_id)
                return False
            meta = handle.meta
            now = time.time()
            opened = float(meta.get("opened_wall") or 0)
            deadline = meta.get("deadline_wall")
            deadline = float(deadline) if deadline else None
            reasons: set[str] = set()
            for ev in events:
                if ev.user_id != int(user_id):
                    continue
                if ev.used:
                    reasons.add("event_already_used")
                    continue
                if ev.rule_id != int(meta.get("rule_id") or -1):
                    reasons.add("rule_mismatch")
                    continue
                if ev.guild_id != int(meta.get("guild_id") or -1) or \
                        ev.channel_id != int(meta.get("channel_id") or -1):
                    reasons.add("guild_channel_mismatch")
                    continue
                # Окно: не раньше открытия gate (skew-допуск), не позже
                # deadline+grace и не в будущем.
                if opened and ev.received_wall < opened - _EVENT_SKEW_SECONDS:
                    reasons.add("before_gate_open")
                    continue
                if deadline and ev.received_wall > \
                        deadline + _EVENT_GRACE_SECONDS:
                    reasons.add("after_deadline")
                    continue
                if ev.received_wall > now + _EVENT_SKEW_SECONDS:
                    reasons.add("future_timestamp")
                    continue
                # Контент: событие обязано соответствовать ответу.
                # Точное совпадение строки либо скрытие event-контента
                # покрытием (на случай нормализации на стороне engine).
                if ev.content.strip() != str(content).strip() and \
                        match_hidden_answer(ev.content, coverage) is None:
                    reasons.add("event_content_mismatch")
                    continue
                # Ответ обязан быть покрыт (engine уже сматчил —
                # дублирующая проверка на нашей стороне).
                if match_hidden_answer(str(content), coverage) is None:
                    reasons.add("answer_not_covered")
                    continue
                ev.used = True
                return True
            logger.info("qt2 confirm_blocked rejected round=%s user=%s "
                        "reasons=%s events=%d",
                        handle.round_id, user_id,
                        sorted(reasons) or ["no_event_for_user"],
                        len(events))
            return False
        except Exception:
            logger.exception("qt2 confirm_blocked failed")
            return False

    async def restrict_user(self, handle: GateHandle, *, user_id: int,
                            release_at: datetime) -> bool:
        """Individual channel overwrite до ``release_at`` (deadline).

        Per-handle lock + open-check: restrict после close_round не
        доходит до Discord (P0.8). True — подтверждено; False —
        закрыто/ошибка (engine логирует, мы фиксируем явно)."""
        key = (handle.round_id, int(handle.meta.get("generation") or 0))
        lock = self._handle_locks.get(key) or asyncio.Lock()
        async with lock:
            if key not in self._open_keys:
                logger.info("qt2 restrict_user on closed gate round=%s",
                            handle.round_id)
                return False
            if release_at <= datetime.now(UTC):
                # Дедлайн уже прошёл — вопрос закрыт, не ограничиваем.
                return False
            channel = await self._channel()
            session_id = str(handle.meta.get("session_id")
                             or self._session_of(handle))
            if channel is None:
                logger.warning("qt2 restrict_user: channel unresolved "
                               "round=%s u=%s", handle.round_id, user_id)
                return False
            res = await apply_answer_restriction(
                channel,
                guild_id=int(handle.meta.get("guild_id") or 0),
                user_id=int(user_id), session_id=session_id,
                round_id=handle.round_id, release_after=release_at)
            if res.get("ok"):
                # Запоминаем deadline для окна block-event'ов.
                try:
                    handle.meta["deadline_wall"] = \
                        release_at.timestamp()
                except Exception:
                    pass
                return True
            logger.warning("qt2 restrict_user failed round=%s u=%s: %s",
                           handle.round_id, user_id, res.get("reason"))
            return False

    @staticmethod
    def _session_of(handle: GateHandle) -> str:
        # key = "session:round:generation"
        return str(handle.key).split(":", 1)[0]

    # ------------------------------------------------------------ close

    async def close_round(self, handle: GateHandle) -> GateCloseReport:
        """Подтверждённое снятие gate ОДНОГО раунда.

        Сначала (под per-handle lock) помечаем раунд закрытым —
        запоздалый restrict_user после этого не дойдёт до Discord.
        Затем: restrictions этого round_id + AutoMod-правило этого
        раунда (generation fencing). Slowmode — обязанность engine
        через channel_control. ``ok=False`` — обязательство не
        подтверждено (engine fail closed)."""
        key = (handle.round_id,
               int(handle.meta.get("generation") or 0))
        lock = self._handle_locks.get(key) or asyncio.Lock()
        async with lock:
            self._open_keys.discard(key)
            handle.meta["deadline_wall"] = time.time()
            session_id = str(handle.meta.get("session_id")
                             or self._session_of(handle))
            generation = handle.meta.get("generation")
            channel = await self._channel()
            errors: list[str] = []
            try:
                # Только round_id (session_id=None): параллельные
                # раунды группы не задеваем; round_id — uuid.
                mgr = RestrictionManager(channel)
                rel = await mgr.release_all(round_id=handle.round_id)
                if int(rel.get("failed") or 0) or \
                        int(rel.get("conflict") or 0):
                    errors.append(
                        f"restrictions:f={rel.get('failed')},"
                        f"c={rel.get('conflict')}")
            except Exception as e:
                errors.append(f"restrictions:{e}")
            try:
                stats = await self.guard.delete_rules_for_round(
                    session_id, handle.round_id, channel,
                    generation=(int(generation)
                                if generation is not None else None))
                if stats.get("pending") or stats.get("errors"):
                    errors.append("automod_rules_pending")
            except Exception as e:
                errors.append(f"automod:{e}")
            self._events.pop(handle.key, None)
            if errors:
                logger.warning("qt2 gate close incomplete round=%s: %s",
                               handle.round_id, "; ".join(errors))
                return GateCloseReport(ok=False,
                                       detail="; ".join(errors)[:400])
            logger.info("qt2 gate closed round=%s", handle.round_id)
            return GateCloseReport(ok=True)

    # ------------------------------------------------- dynamic surfaces

    async def refresh_isolation(self, *, guild_id: int,
                                channel_id: int) -> dict[str, int]:
        """Новая messaging-поверхность во время игры -> пересинхронизация
        exempt всех активных правил (P0.4). Бросает
        ``AutoModIsolationError`` при невозможности — engine обязан
        сделать safety abort."""
        channel = await self._resolve(guild_id, channel_id)
        guild = getattr(channel, "guild", None)
        if guild is None:
            raise c.PreflightFailed("channel_has_no_guild")
        try:
            return await self.guard.sync_isolation(
                guild=guild, game_channel=channel, guild_id=guild_id)
        except AutoModIsolationError:
            raise
        except Exception as e:
            raise AutoModIsolationError(
                f"isolation_sync_failed:{type(e).__name__}") from e
