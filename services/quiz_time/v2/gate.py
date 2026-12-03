# ruff: noqa: BLE001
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
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from services.quiz_time.v2 import contracts as c
from services.quiz_time.v2.automod import (
    AutoModGuard,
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


# ------------------------------------------------------------------ gate


class DiscordAnswerGate:
    """AnswerGate-адаптер: AutoMod rule + restrictions для V2.

    ``preflight`` — guild-level проверки (изоляция, лимиты Discord,
    exempt-каналы, резолв канала) + кэш AnswerSpec по question_key.
    Per-question покрытие ответов проверяется в ``open_round`` —
    отказ помечает только этот вопрос (engine ловит per-question).

    Параллельные группы: у каждого раунда своё правило; ``close_round``
    снимает только обязательства этого round_id (generation fencing).
    """

    def __init__(self, *, resolve_channel: ChannelResolverT,
                 store: Any | None = None,
                 guard: AutoModGuard | None = None) -> None:
        self.resolve_channel = resolve_channel
        self.store = store or quiz_time_store
        self.guard = guard or AutoModGuard(store=self.store)
        self._specs: dict[str, c.AnswerSpec] = {}
        self._exempt: list[int] | None = None
        self._guild_id: int | None = None
        self._channel_id: int | None = None
        self._handles: dict[tuple[str, int], GateHandle] = {}

    # ------------------------------------------------------------ preflight

    async def preflight(self, *, guild_id: int, channel_id: int,
                        questions: Sequence[c.QuestionIR]) -> None:
        """Guild-level preflight + кэш спецификаций.

        Raise ``PreflightFailed`` при невозможности безопасной
        изоляции канала/правил. Непокрываемые ОТВЕТЫ здесь не валим —
        они отбрасываются на open_round (per-question fail closed)."""
        channel = await self._resolve(guild_id, channel_id)
        guild = getattr(channel, "guild", None)
        if guild is None:
            raise c.PreflightFailed("channel_has_no_guild")
        try:
            surfaces = await messaging_channel_ids(guild, channel)
            exempt = compute_exempt(surfaces, int(channel.id))
        except c.PreflightFailed:
            raise
        except Exception as e:
            raise c.PreflightFailed(f"automod_isolation:{e}") from e
        self._guild_id = int(guild_id)
        self._channel_id = int(channel_id)
        self._exempt = exempt
        self._specs.clear()
        for q in questions:
            spec = getattr(q, "answer", None)
            if spec is None:
                raise c.PreflightFailed(
                    f"question_missing_answer:{q.question_key}")
            self._specs[q.question_key] = spec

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

    async def _exempt_for(self, guild: Any, channel: Any) -> list[int]:
        if self._exempt is not None:
            return self._exempt
        try:
            surfaces = await messaging_channel_ids(guild, channel)
            self._exempt = compute_exempt(surfaces, int(channel.id))
        except Exception:
            self._exempt = []
        return self._exempt

    # ------------------------------------------------------------ open

    async def open_round(self, ctx: Any) -> GateHandle:
        """Открыть gate раунда: AutoMod-правило правильных ответов.

        Идемпотентно по (round_id, generation). Покрытие строится из
        AnswerSpec (кэш preflight) либо fallback по accepted_answers
        строкам (aliases-семантика; composite joined — эквивалентно
        char-flex'у, numeric без spec — fail closed)."""
        key = (str(ctx.round_id), int(ctx.generation))
        existing = self._handles.get(key)
        if existing is not None:
            return existing

        spec = self._specs.get(ctx.question_key)
        if spec is None:
            spec = self._spec_from_accepted(ctx)
        coverage = require_coverage(spec, question_key=ctx.question_key)
        channel = await self._resolve(ctx.guild_id, ctx.channel_id)
        guild = getattr(channel, "guild", None)
        if guild is None:
            raise c.PreflightFailed("channel_has_no_guild")
        exempt = await self._exempt_for(guild, channel)

        res = await self.guard.create_rule(
            guild=guild, channel=channel, coverage=coverage,
            session_id=str(ctx.session_id), round_id=str(ctx.round_id),
            generation=int(ctx.generation),
            exempt_channel_ids=exempt)
        if not res.get("ok"):
            raise c.PreflightFailed(
                f"automod_rule_failed:{res.get('reason')}")
        meta = {
            "rule_id": res["rule_id"], "state_id": res["state_id"],
            "coverage": coverage, "channel_id": int(ctx.channel_id),
            "guild_id": int(ctx.guild_id),
            "session_id": str(ctx.session_id),
            "generation": int(ctx.generation),
        }
        handle = GateHandle(
            key=f"{ctx.session_id}:{ctx.round_id}:{ctx.generation}",
            round_id=str(ctx.round_id),
            automod_state_id=res.get("state_id"), meta=meta)
        self._handles[key] = handle
        logger.info("qt2 gate open round=%s gen=%s rule=%s",
                    ctx.round_id, ctx.generation, res["rule_id"])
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

    # ------------------------------------------------------- answer path

    async def confirm_blocked(self, handle: GateHandle, *, user_id: int,
                              content: str, matched: str) -> bool:
        """Secondary gate: контент реально попадает под AutoMod-
        покрытие раунда (regex replay по by_answer). ``matched`` —
        канонический matched_answer от engine; мы проверяем
        hidden-совпадение, привязка к конкретному accepted answer
        уже сделана engine через match_answer_spec."""
        coverage = handle.meta.get("coverage")
        if coverage is None:
            return True  # нет покрытия — не блокируем (engine сам отсеял)
        try:
            return match_hidden_answer(content, coverage) is not None
        except Exception:
            logger.exception("qt2 confirm_blocked failed")
            return True

    async def restrict_user(self, handle: GateHandle, *, user_id: int,
                            release_at: datetime) -> bool:
        """Individual channel overwrite до ``release_at`` (deadline).

        True — подтверждено или безопасно не требуется; False —
        ошибка (engine логирует, но мы фиксируем явно — не silent)."""
        channel = await self._channel()
        session_id = str(handle.meta.get("session_id")
                         or self._session_of(handle))
        if channel is None:
            logger.warning("qt2 restrict_user: channel unresolved "
                           "round=%s u=%s", handle.round_id, user_id)
            return False
        res = await apply_answer_restriction(
            channel, guild_id=int(handle.meta.get("guild_id") or 0),
            user_id=int(user_id), session_id=session_id,
            round_id=handle.round_id, release_after=release_at)
        if not res.get("ok"):
            logger.warning("qt2 restrict_user failed round=%s u=%s: %s",
                           handle.round_id, user_id, res.get("error"))
            return False
        return True

    @staticmethod
    def _session_of(handle: GateHandle) -> str:
        # key = "session:round:generation"
        return str(handle.key).split(":", 1)[0]

    # ------------------------------------------------------------ close

    async def close_round(self, handle: GateHandle) -> GateCloseReport:
        """Подтверждённое снятие gate ОДНОГО раунда.

        Снимает: restrictions этого round_id + AutoMod-правило этого
        раунда (generation fencing). Slowmode — обязанность engine
        через channel_control, здесь не трогаем. ``ok=False`` —
        обязательство не подтверждено (engine fail closed)."""
        session_id = str(handle.meta.get("session_id")
                         or self._session_of(handle))
        generation = handle.meta.get("generation")
        channel = await self._channel()
        errors: list[str] = []
        try:
            # Только round_id (session_id=None): параллельные раунды
            # группы не задеваем; round_id — uuid, коллизий нет.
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
            if stats.get("pending"):
                errors.append("automod_rules_pending")
        except Exception as e:
            errors.append(f"automod:{e}")
        self._handles = {k: v for k, v in self._handles.items()
                         if v.round_id != handle.round_id}
        if errors:
            logger.warning("qt2 gate close incomplete round=%s: %s",
                           handle.round_id, "; ".join(errors))
            return GateCloseReport(ok=False,
                                   detail="; ".join(errors)[:400])
        logger.info("qt2 gate closed round=%s", handle.round_id)
        return GateCloseReport(ok=True)
