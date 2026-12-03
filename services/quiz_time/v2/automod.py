# ruff: noqa: BLE001, S110
"""Quiz Time V2 — безопасный адаптер Discord AutoMod.

Отличия от V1 (``services.quiz_time.automod`` + ``cogs.quiz_time``):

- Ответы берутся из типизированного ``AnswerSpec`` (aliases / composite /
  choice / numeric), а не из плоского ``right_answers``.
- Правила именуются ``QuizTimeV2-{session}-G{generation}`` и fencing по
  ``generation``/``round_id`` — stale-события и правила прошлых раундов
  не принимаются.
- Жизненный цикл правила (create intent -> active -> deleted) целиком
  здесь, сериализован общим lock; движок (Agent 04) только вызывает API.
- Изоляция канала — функции уровня модуля: работают с динамически
  созданным игровым каналом и учитывают voice text-chat, forum,
  threads (включая archived) и новые поверхности во время раунда.

Честность гарантии: AutoMod скрывает только то, что покрыто regex.
Администратор/Manage Guild обходит AutoMod — их ответы видимы, очки
начисляются скрытно через on_message-путь движка. Абсолютной секретности
админских ответов и «невидимости» для клиентов Discord НЕ обещаем.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import discord

from services.quiz_time import automod as _v1
from services.quiz_time.v2.contracts import (
    AnswerKind,
    AnswerSpec,
    NumericRule,
    PreflightFailed,
)
from storage.quiz_time_store import quiz_time_store

logger = logging.getLogger(__name__)

RULE_PREFIX = "QuizTimeV2-"
CUSTOM_MESSAGE = _v1.CUSTOM_MESSAGE
MAX_REGEX_PATTERNS = _v1.MAX_REGEX_PATTERNS
MAX_REGEX_LENGTH = _v1.MAX_REGEX_LENGTH
MAX_EXEMPT_CHANNELS = _v1.MAX_EXEMPT_CHANNELS
# Discord AutoMod rules per guild — консервативный soft-limit для
# preflight (оставляем запас на чужие правила модераторов).
GUILD_RULE_SOFT_LIMIT = 90
# Лимит значений numeric-правила, которые можно перечислить в regex.
MAX_NUMERIC_VALUES = 24
# Максимальная длина «моста» между частями composite-ответа.
COMPOSITE_GAP = r"[\s\S]{0,1500}?"

# Сериализует create/delete/edit правил и sweep во всём процессе —
# аналог _automod_lock из V1-cog, но на уровне сервиса.
_RULE_LOCK = asyncio.Lock()

_MSG_CHANNEL_TYPES = {0, 2, 5, 15, 16}  # text, voice, news, forum, media


# ------------------------------------------------------------ pure: keys

def accepted_answer_keys(spec: AnswerSpec) -> list[str]:
    """Канонические ключи принятых ответов для ``AnswerSpec``.

    Это seam для Agent 04 (session engine): matched_answer и дедуп
    «один принятый ответ на игрока/раунд» должны использовать те же
    ключи, что и AutoMod-coverage (``by_answer``).

    - aliases -> каждый alias;
    - composite -> одна строка ``"part1 + part2 + ..."`` (части сами по
      себе НЕ являются принятыми ответами);
    - numeric -> один канонический ключ правила (литерал для одиночного
      значения, ``lo..hi/step`` для перечислимого диапазона); конкретное
      число матчит движок (Agent 04), AutoMod лишь гарантирует, что
      ЛЮБОЕ возможное значение скрыто. Неперечислимое правило -> пусто;
    - choice -> пусто (unsupported для free-text окна).
    """
    if spec.kind == AnswerKind.ALIASES:
        return [a for a in spec.aliases if str(a).strip()]
    if spec.kind == AnswerKind.COMPOSITE:
        parts = [str(p).strip() for p in spec.composite if str(p).strip()]
        return [" + ".join(parts)] if parts else []
    if spec.kind == AnswerKind.NUMERIC:
        key = numeric_canonical_key(spec.numeric)
        return [key] if key else []
    return []


def numeric_canonical_key(rule: NumericRule | None) -> str | None:
    """Канонический ключ numeric-правила для by_answer/matched_answer.

    None — правило неперечислимо (AutoMod его не скрывает).
    """
    values = numeric_rule_values(rule)
    if values is None:
        return None
    if len(values) == 1:
        return _num_literal(values[0])
    lo, hi = _num_literal(min(values)), _num_literal(max(values))
    step = _num_literal(rule.step) if rule and rule.step else "1"
    return f"{lo}..{hi}/{step}"


def classify_answer_source(member: Any) -> str:
    """``"admin"`` для Administrator/Manage Guild (AutoMod bypass),
    иначе ``"player"``. Фактический bypass Discord AutoMod — именно
    эти два permission'а; остальных админ-путей нет."""
    return "admin" if _v1.is_admin_or_guild_manager(member) else "player"


# ------------------------------------------------------- pure: coverage

@dataclass(frozen=True)
class RejectedAnswer:
    """Принятый ответ/правило, которое нельзя безопасно скрыть."""

    key: str
    reason: str


@dataclass(frozen=True)
class AnswerCoverageV2:
    """AutoMod-покрытие одного AnswerSpec.

    ``patterns`` — regex для Discord rule (общий бюджет
    MAX_REGEX_PATTERNS). ``by_answer`` — ключ accepted_answer_keys ->
    паттерны, которыми этот ответ реально скрывается (второй gate для
    скоринга: ответ засчитывается только если сообщение совпало и с
    matcher'ом движка, и с regex'ом AutoMod). ``rejected`` — причины,
    по которым часть/весь AnswerSpec нельзя фильтровать безопасно.
    """

    patterns: list[str] = field(default_factory=list)
    by_answer: dict[str, list[str]] = field(default_factory=dict)
    rejected: list[RejectedAnswer] = field(default_factory=list)

    @property
    def playable(self) -> bool:
        return bool(self.patterns) and not self.rejected


def _alias_patterns(alias: str) -> tuple[list[str], str | None]:
    """Паттерны для одного alias через V1 char/token-flex builder."""
    cov = _v1.build_answer_coverage([alias])
    if cov.rejected or not cov.patterns:
        return [], "alias_uncoverable"
    return list(cov.patterns), None


def _flex_bodies(text: str, level: str) -> list[str]:
    """Dedup flex-тела для строки на заданном уровне ('char'|'token'),
    surface + translit. char-flex subsumes token-flex."""
    bodies: list[str] = []
    for translit in (False, True):
        if level == "char":
            # _char_flex_body сам нормализует+транслитерирует при
            # transliterate=True.
            body = _v1._char_flex_body(text, transliterate=translit)
        else:
            src = _v1.normalize_answer(text) if translit else text
            body = _v1._token_flex_body(src)
        if body and body not in bodies:
            bodies.append(body)
    return bodies


def _composite_patterns(parts: tuple[str, ...]) -> tuple[list[str], str | None]:
    """Один regex, требующий ВСЕ части composite в исходном порядке.

    Отдельная часть составного ответа НЕ совпадает — lone fragment
    остаётся видимым и не засчитывается. Если полное покрытие не влезает
    в лимиты Discord — возвращаем None + reason (preflight unsupported).
    """
    clean = [str(p).strip() for p in parts if str(p).strip()]
    if not clean:
        return [], "composite_empty"
    if len(clean) == 1:
        return _alias_patterns(clean[0])
    if len(clean) > 8:
        return [], "composite_too_many_parts"

    # Попытка A: char-flex alternation на часть (максимальное покрытие
    # вариантов: «п а р и ж», «париж», «parizh», «п-а-р-и-ж»).
    # Попытка B: token-flex (короче — для длинных частей).
    for level in ("char", "token"):
        per_part: list[str] = []
        ok = True
        for part in clean:
            bodies = _flex_bodies(part, level)
            if not bodies:
                ok = False
                break
            # \b вокруг каждой части: «новыйи свет» не должен совпадать
            # как «новый»+gap+«свет» — часть обязана быть отдельным
            # словом, иначе lone/искажённый фрагмент скрылся бы.
            per_part.append(r"\b(?:" + "|".join(bodies) + r")\b")
        if not ok:
            continue
        pattern = _v1._wrap_pattern(COMPOSITE_GAP.join(per_part))
        if pattern:
            return [pattern], None
    return [], "composite_too_long"


def _num_literal(v: float) -> str:
    """Канонический литерал числа для regex/ключа (без экспоненты)."""
    if float(v).is_integer():
        return str(int(v))
    s = repr(float(v))
    return s


def numeric_rule_values(rule: NumericRule | None
                        ) -> list[float] | None:
    """Конечное множество значений numeric-правила или None.

    Поддерживается только точная безопасная фильтрация:
    - minimum задан; tolerance отсутствует/0 (иначе непрерывный диапазон);
    - step отсутствует/0 -> только minimum==maximum (одно значение);
    - step задан -> арифметическая прогрессия min..max, которая
      ТОЧНО покрывает диапазон (step должен делить max-min), иначе
      хвост диапазона остался бы видимым — unsupported;
    - unit должен быть пустым (семантика «42 км» в regex не выражается
      безопасно);
    - не более MAX_NUMERIC_VALUES значений.
    """
    if rule is None or rule.minimum is None:
        return None
    if rule.unit and str(rule.unit).strip():
        return None
    tol = rule.tolerance
    if tol is not None and abs(float(tol)) > 1e-12:
        return None
    lo = float(rule.minimum)
    hi = rule.maximum
    step = rule.step
    if hi is None:
        if step not in (None, 0, 0.0):
            return None
        return [lo]
    hi = float(hi)
    if hi < lo:
        return None
    if step in (None, 0, 0.0):
        if abs(hi - lo) > 1e-12:
            return None
        return [lo]
    step = float(step)
    if step <= 0:
        return None
    # Прогрессия min + k*step <= max. Покрытие точное: последний
    # элемент обязан совпасть с maximum (иначе «хвост» диапазона —
    # правильные ответы — остался бы видимым).
    values: list[float] = []
    v = lo
    for _ in range(MAX_NUMERIC_VALUES + 1):
        if v > hi + 1e-9:
            break
        values.append(round(v, 9))
        v += step
    if not values:
        return None
    if len(values) > MAX_NUMERIC_VALUES:
        return None
    if abs(values[-1] - hi) > 1e-6 * max(1.0, abs(hi)):
        return None
    return values


def _numeric_patterns(values: list[float]) -> str | None:
    """Regex для конечного множества чисел.

    Границы ``[^\\d.,]`` с обеих сторон: Rust regex не поддерживает
    look-around, поэтому «\\b42\\b» заменить нельзя — «3.42» и «42.5»
    не должны совпадать. Компромисс: «42.» и «42,» (пунктуация после
    числа) НЕ скрываются — консервативно, такие ответы просто не
    получат очков (second gate), что зафиксировано в preflight.
    """
    lits = sorted({_num_literal(v) for v in values}, key=len, reverse=True)
    lits = [x for x in lits if x]
    if not lits:
        return None
    alt = "|".join(re.escape(x) for x in lits)
    # \b вокруг числа + контекстные guard'ы [^\d.,]: «3.42», «42.5»,
    # «x42» не совпадают; «42.» совпадает через \.?$.
    pattern = rf"(?i)(?:^|[^\d.,])\b(?:{alt})\b(?:[^\d.,]|\.?$)"
    if len(pattern) > MAX_REGEX_LENGTH:
        return None
    return pattern


def _numeric_coverage(rule: NumericRule | None
                      ) -> tuple[list[str], list[RejectedAnswer]]:
    values = numeric_rule_values(rule)
    if values is None:
        return [], [RejectedAnswer("<numeric>", "numeric_unbounded")]
    pat = _numeric_patterns(values)
    if pat is None:
        return [], [RejectedAnswer("<numeric>", "numeric_pattern_too_long")]
    return [pat], []


def build_answer_coverage(spec: AnswerSpec) -> AnswerCoverageV2:
    """AutoMod-покрытие для ``AnswerSpec``. Не бросает — rejected
    заполняется причинами; решение принимает ``require_coverage``."""
    patterns: list[str] = []
    by_answer: dict[str, list[str]] = {}
    rejected: list[RejectedAnswer] = []

    def _add_patterns(pats: Iterable[str]) -> None:
        for p in pats:
            if p not in patterns:
                patterns.append(p)

    if spec is None or spec.kind == AnswerKind.CHOICE:
        rejected.append(
            RejectedAnswer("<choice>", "answer_kind_unsupported:choice"))
        return AnswerCoverageV2(patterns=[], by_answer={}, rejected=rejected)

    if spec.kind == AnswerKind.NUMERIC:
        pats, rej = _numeric_coverage(spec.numeric)
        _add_patterns(pats)
        keys = accepted_answer_keys(spec)
        if pats and keys:
            by_answer = {k: list(pats) for k in keys}
        rejected.extend(rej)
        return AnswerCoverageV2(patterns=patterns, by_answer=by_answer,
                                rejected=rejected)

    if spec.kind == AnswerKind.COMPOSITE:
        keys = accepted_answer_keys(spec)
        if not keys:
            rejected.append(
                RejectedAnswer("<composite>", "composite_empty"))
            return AnswerCoverageV2(patterns=[], by_answer={},
                                    rejected=rejected)
        pats, reason = _composite_patterns(spec.composite)
        if reason:
            rejected.append(RejectedAnswer(keys[0], reason))
            return AnswerCoverageV2(patterns=[], by_answer={},
                                    rejected=rejected)
        _add_patterns(pats)
        by_answer = {keys[0]: list(pats)}
        return AnswerCoverageV2(patterns=patterns, by_answer=by_answer,
                                rejected=rejected)

    # ALIASES (default)
    aliases = [a for a in spec.aliases if str(a).strip()]
    if not aliases:
        rejected.append(RejectedAnswer("<aliases>", "empty_answer"))
        return AnswerCoverageV2(patterns=[], by_answer={}, rejected=rejected)
    per_alias: list[tuple[str, list[str]]] = []
    for alias in aliases:
        pats, reason = _alias_patterns(alias)
        if reason:
            rejected.append(RejectedAnswer(alias, reason))
            continue
        per_alias.append((alias, pats))
        _add_patterns(pats)
    if len(patterns) > MAX_REGEX_PATTERNS:
        rejected.append(
            RejectedAnswer("<budget>",
                           f"too_many_patterns:{len(patterns)}"))
        return AnswerCoverageV2(patterns=[], by_answer={}, rejected=rejected)
    by_answer = {a: list(p) for a, p in per_alias}
    return AnswerCoverageV2(patterns=patterns, by_answer=by_answer,
                            rejected=rejected)


def require_coverage(spec: AnswerSpec,
                     *, question_key: str = "") -> AnswerCoverageV2:
    """Построить покрытие или поднять ``PreflightFailed`` с причинами.

    Fail-closed: любой rejected ответ делает вопрос непригодным —
    иначе Python-семантика могла бы засчитать вариант, который AutoMod
    не скрыл (нарушение «правильные ответы скрываются до публикации»).
    """
    cov = build_answer_coverage(spec)
    problems = _v1.validate_patterns(cov.patterns)
    reasons = [r.reason for r in cov.rejected] + problems
    if reasons or not cov.patterns:
        detail = ";".join(reasons) if reasons else "no_patterns"
        raise PreflightFailed(
            f"automod_unsafe:{question_key or '?'}:{detail}")
    return cov


def match_hidden_answer(content: str,
                        coverage: AnswerCoverageV2) -> str | None:
    """Канонический ключ принятого ответа, который AutoMod реально скрыл.

    Второй gate скоринга для source="player": ответ засчитывается
    только если сообщение совпало и с matcher'ом движка (Agent 04), и
    с regex-покрытием этого конкретного ответа. None — не скрыто/
    не совпало.
    """
    if not content or not coverage.by_answer:
        return None
    for key, patterns in coverage.by_answer.items():
        if _v1.content_matches_any(content, patterns):
            return key
    return None


# ------------------------------------------------- isolation / surfaces

def snowflakes(ids: Iterable[int]) -> list[discord.Object]:
    """int IDs -> Snowflake на API-границе (discord.py ждёт объекты
    с ``.id``; голые int роняют create/edit automod rule)."""
    return [discord.Object(id=int(c)) for c in ids]


def rule_name(session_id: str, generation: int) -> str:
    return f"{RULE_PREFIX}{str(session_id)[:8]}-G{int(generation)}"


def is_messaging_surface(channel: Any) -> bool:
    """Text/voice/news/forum/media + любой Thread. Неизвестный тип —
    консервативно True (лучше лишний exempt, чем утечка)."""
    if isinstance(channel, discord.Thread):
        return True
    t = getattr(channel, "type", None)
    if t is None:
        return True
    v = getattr(t, "value", t)
    return v in _MSG_CHANNEL_TYPES


def root_channel_ids(guild: Any, game_channel_id: int) -> list[int]:
    """Корневые messaging-каналы для exempt (кроме игрового).

    Exempt родителя покрывает его threads/forum-posts/voice-chat,
    поэтому threads под другими каналами в список не добавляем —
    иначе можно сжечь лимит 50 exemptions.
    """
    channels = getattr(guild, "channels", None)
    if channels is None:
        channels = (list(getattr(guild, "text_channels", []) or [])
                    + list(getattr(guild, "voice_channels", []) or [])
                    + list(getattr(guild, "forums", []) or []))
    ids: list[int] = []
    for c in channels or []:
        cid = int(getattr(c, "id", 0) or 0)
        if cid == int(game_channel_id):
            continue
        if not is_messaging_surface(c):
            continue
        ids.append(cid)
    return ids


async def messaging_channel_ids(guild: Any,
                                game_channel: Any) -> list[int]:
    """Все messaging-поверхности, которые нужно exempt, КРОМЕ игровой.

    Включает threads игрового канала — они НЕ покрываются exempt
    родителя (игровой канал сам не exempt). Учитывает archived public/
    private threads; невозможность перечислить archived — fail closed
    (RuntimeError automod_isolation_unconfirmed), а не «надеемся».
    """
    ids = set(root_channel_ids(guild, int(game_channel.id)))
    for t in getattr(guild, "threads", []) or []:
        if getattr(t, "parent_id", None) == game_channel.id \
                and int(t.id) != int(game_channel.id):
            ids.add(int(t.id))
    archived = getattr(game_channel, "archived_threads", None)
    if archived is not None:
        supports_private = isinstance(game_channel, discord.TextChannel)
        for private in ([False, True] if supports_private else [False]):
            try:
                if supports_private:
                    agen = game_channel.archived_threads(
                        private=private, limit=None)
                else:
                    agen = game_channel.archived_threads(limit=None)
                async for t in agen:
                    if getattr(t, "parent_id", None) == game_channel.id \
                            and int(t.id) != int(game_channel.id):
                        ids.add(int(t.id))
            except discord.Forbidden as e:
                raise RuntimeError(
                    "automod_isolation_unconfirmed: cannot list "
                    f"{'private' if private else 'public'} archived "
                    f"threads under channel {game_channel.id} "
                    f"({e.status})") from e
            except Exception as e:
                raise RuntimeError(
                    "automod_isolation_unconfirmed: archived_threads "
                    f"enumeration failed for channel {game_channel.id}"
                ) from e
    ids.discard(int(game_channel.id))
    return sorted(ids)


def compute_exempt(channel_ids: Iterable[int],
                   game_channel_id: int) -> list[int]:
    """exempt-список для rule: все messaging-поверхности кроме игровой.
    Больше MAX_EXEMPT_CHANNELS -> AutoModPolicyError (isolation
    невозможна, preflight обязан отказаться)."""
    return _v1.compute_exempt_channels(channel_ids, game_channel_id)


async def preflight_guild(guild: Any, game_channel: Any,
                          coverage: AnswerCoverageV2) -> dict[str, Any]:
    """Preflight Discord-лимитов ДО старта раунда.

    Проверяет: regex-паттерны (бюджет/длина/конструкции), exempt-лимит
    и возможность перечислить все поверхности (включая archived
    threads), запас по правилам гильдии. Возвращает план
    ``{"exempt": [...], "rule_count": n}``; при невозможности изоляции
    бросает ``PreflightFailed`` — движок исключает вопрос/сессию,
    а не запускает её с дырявым фильтром.
    """
    problems = _v1.validate_patterns(coverage.patterns)
    if problems or not coverage.patterns:
        raise PreflightFailed(
            f"automod_patterns_invalid:{';'.join(problems) or 'empty'}")
    try:
        surfaces = await messaging_channel_ids(guild, game_channel)
    except RuntimeError as e:
        raise PreflightFailed(str(e)) from e
    try:
        exempt = compute_exempt(surfaces, int(game_channel.id))
    except _v1.AutoModPolicyError as e:
        raise PreflightFailed(f"automod_isolation:{e}") from e
    rule_count = 0
    try:
        rules = await guild.fetch_automod_rules()
        rule_count = len(list(rules or []))
    except Exception:
        # Не смогли посчитать — не блокируем, но помечаем в warnings.
        rule_count = -1
    if 0 <= rule_count and rule_count >= GUILD_RULE_SOFT_LIMIT:
        raise PreflightFailed(
            f"automod_rule_budget: guild_rules={rule_count} "
            f">= {GUILD_RULE_SOFT_LIMIT}")
    return {"exempt": exempt, "rule_count": rule_count,
            "surfaces": len(surfaces)}


# ------------------------------------------------------- rule lifecycle

def state_matches(state: dict[str, Any], *, session_id: str,
                  generation: int | None = None,
                  round_id: str | None = None) -> bool:
    """Generation/round fencing для ledger-строки и входящих событий."""
    if str(state.get("session_id") or "") != str(session_id):
        return False
    if round_id is not None and \
            str(state.get("round_id") or "") != str(round_id):
        return False
    return generation is None or \
        int(state.get("generation") or 0) == int(generation)


def find_state_for_rule(states: Iterable[dict[str, Any]],
                        rule_id: int) -> dict[str, Any] | None:
    for st in states:
        if st.get("rule_id") is not None \
                and int(st["rule_id"]) == int(rule_id):
            return st
    return None


class AutoModGuard:
    """Жизненный цикл одного AutoMod-правила V2 с durable ledger.

    Порядок create: ledger 'creating' -> Discord create -> ledger
    'active'+rule_id. Падение между create и persist оставляет строку
    'creating', которую watchdog/orphan-sweep добивает по имени
    ``QuizTimeV2-*`` + creator_id бота. Никогда не трогает чужие
    moderation rules (другой prefix или другой creator).
    """

    def __init__(self, store: Any | None = None) -> None:
        self.store = store or quiz_time_store

    async def create_rule(self, *, guild: Any, channel: Any,
                          coverage: AnswerCoverageV2,
                          session_id: str, round_id: str,
                          generation: int,
                          exempt_channel_ids: list[int] | None = None
                          ) -> dict[str, Any]:
        """Создать правило с durable intent. Возвращает
        ``{"ok": True, "rule_id", "state_id", "exempt"}`` либо
        ``{"ok": False, "reason"}``; Discord-исключения пробрасываются
        после пометки ledger 'failed' (fail closed — вопрос не
        публикуется без подтверждённого фильтра)."""
        problems = _v1.validate_patterns(coverage.patterns)
        if problems or not coverage.patterns:
            return {"ok": False,
                    "reason": f"automod_patterns_invalid:"
                              f"{';'.join(problems) or 'empty'}"}
        if exempt_channel_ids is None:
            try:
                surfaces = await messaging_channel_ids(guild, channel)
                exempt = compute_exempt(surfaces, int(channel.id))
            except Exception as e:
                return {"ok": False, "reason": f"isolation_failed:{e}"}
        else:
            exempt = sorted({int(c) for c in exempt_channel_ids
                             if int(c) != int(channel.id)})
            if len(exempt) > MAX_EXEMPT_CHANNELS:
                return {"ok": False,
                        "reason": "cannot_isolate_channel:exempt_overflow"}

        async with _RULE_LOCK:
            state_id = await self.store.upsert_automod_state(
                session_id=session_id, round_id=round_id,
                guild_id=int(guild.id), channel_id=int(channel.id),
                rule_id=None, generation=int(generation),
                patterns=list(coverage.patterns), status="creating")
            try:
                rule = await guild.create_automod_rule(
                    name=rule_name(session_id, generation),
                    event_type=discord.AutoModRuleEventType.message_send,
                    trigger=discord.AutoModTrigger(
                        type=discord.AutoModRuleTriggerType.keyword,
                        regex_patterns=list(coverage.patterns)),
                    actions=[discord.AutoModRuleAction(
                        type=discord.AutoModRuleActionType.block_message,
                        custom_message=CUSTOM_MESSAGE)],
                    enabled=True,
                    exempt_roles=[],
                    exempt_channels=snowflakes(exempt),
                    reason="Quiz Time V2 answer filter",
                )
            except Exception as e:
                await self.store.update_automod_state(
                    state_id, status="failed")
                return {"ok": False,
                        "reason": f"create_failed:{type(e).__name__}",
                        "state_id": state_id}
            try:
                await self.store.update_automod_state(
                    state_id, rule_id=int(rule.id), status="active")
            except Exception:
                # Ledger не записался — правило-сирота недопустимо.
                try:
                    await rule.delete(reason="Quiz Time V2 state persist")
                except Exception:
                    pass
                await self.store.update_automod_state(
                    state_id, status="failed")
                return {"ok": False,
                        "reason": "state_persist_failed",
                        "state_id": state_id}
            return {"ok": True, "rule_id": int(rule.id),
                    "state_id": state_id, "exempt": exempt}

    async def delete_rule(self, state: dict[str, Any],
                          channel: Any | None) -> str:
        """Удалить правило по ledger-строке.

        "deleted" | "notfound" — подтверждённое отсутствие;
        "error" — durable obligation (статус НЕ меняем на deleted).
        'creating'-строки без rule_id -> "error": правило могло быть
        создано до падения persist, его добивает name-sweep по
        ``QuizTimeV2-*`` + creator_id (recovery.orphan sweep).
        """
        rule_id = state.get("rule_id")
        guild = getattr(channel, "guild", None) if channel is not None \
            else None
        if not rule_id or guild is None:
            return "error"
        try:
            rule = await guild.fetch_automod_rule(int(rule_id))
        except discord.NotFound:
            return "notfound"
        except Exception:
            logger.exception("qt2 automod rule fetch failed id=%s", rule_id)
            return "error"
        try:
            await rule.delete(reason="Quiz Time V2 cleanup")
            return "deleted"
        except discord.NotFound:
            return "notfound"
        except Exception:
            logger.exception("qt2 automod rule delete failed id=%s", rule_id)
            return "error"

    async def delete_rules_for_round(self, session_id: str,
                                     round_id: str,
                                     channel: Any | None,
                                     generation: int | None = None
                                     ) -> dict[str, int]:
        """Удалить правила ОДНОГО раунда (parallel groups: у каждого
        вопроса своё правило — закрытие одного не трогает соседние).
        Generation fencing: при переданном generation строка с чужой
        генерацией пропускается."""
        stats = {"deleted": 0, "pending": 0, "errors": 0, "skipped": 0}
        states = await self.store.automod_states_for_session(
            session_id, ("active", "creating"))
        async with _RULE_LOCK:
            for st in states:
                if str(st.get("round_id") or "") != str(round_id):
                    stats["skipped"] += 1
                    continue
                if generation is not None and \
                        int(st.get("generation") or 0) != int(generation):
                    stats["skipped"] += 1
                    continue
                res = await self.delete_rule(st, channel)
                if res in {"deleted", "notfound"}:
                    await self.store.update_automod_state(
                        int(st["id"]), status="deleted")
                    stats["deleted"] += 1
                else:
                    stats["pending"] += 1
                    stats["errors"] += 1
        return stats

    async def delete_session_rules(self, session_id: str,
                                   channel: Any | None) -> dict[str, int]:
        """Удалить все active/creating правила сессии. Возвращает
        ``{"deleted","pending","errors"}``; pending>0 — cleanup не
        подтверждён, intermission запускать нельзя."""
        stats = {"deleted": 0, "pending": 0, "errors": 0}
        states = await self.store.automod_states_for_session(
            session_id, ("active", "creating"))
        async with _RULE_LOCK:
            for st in states:
                res = await self.delete_rule(st, channel)
                if res in {"deleted", "notfound"}:
                    await self.store.update_automod_state(
                        int(st["id"]), status="deleted")
                    stats["deleted"] += 1
                else:
                    stats["pending"] += 1
                    stats["errors"] += 1
        return stats

    async def exempt_new_surface(self, *, guild: Any, channel: Any,
                                 rule_id: int) -> str:
        """Новый канал/thread во время активного вопроса -> exempt.

        "exempted" | "covered" (parent уже exempt) | "missing"
        (канал уже в списке) | "limit" (50 exemptions — fail closed,
        движок обязан остановить сессию) | "error".
        """
        try:
            async with _RULE_LOCK:
                rule = await guild.fetch_automod_rule(int(rule_id))
        except Exception:
            logger.critical("qt2 cannot fetch rule %s for new surface",
                            rule_id)
            return "error"
        exempt = {int(x) for x in (getattr(rule, "exempt_channel_ids", None)
                                   or [])}
        parent_id = getattr(channel, "parent_id", None)
        if parent_id and int(parent_id) in exempt:
            return "covered"
        if int(channel.id) in exempt:
            return "missing"
        if len(exempt) >= MAX_EXEMPT_CHANNELS:
            logger.critical("qt2 exempt limit reached; cannot isolate "
                            "new channel %s", channel.id)
            return "limit"
        try:
            async with _RULE_LOCK:
                await rule.edit(
                    exempt_channels=snowflakes(
                        sorted(exempt | {int(channel.id)})),
                    reason="Quiz Time V2 new surface isolation")
        except Exception:
            logger.exception("qt2 failed to exempt new channel %s",
                             channel.id)
            return "error"
        return "exempted"
