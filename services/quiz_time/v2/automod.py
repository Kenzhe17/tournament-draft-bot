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
import math
import os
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


class AutoModIsolationError(RuntimeError):
    """Изоляция канала не подтверждена (enumeration/overflow/API).

    Fail-closed: engine обязан safety abort — продолжать игру с
    guild-wide правилом без полного exempt-списка запрещено."""
MAX_REGEX_PATTERNS = _v1.MAX_REGEX_PATTERNS
MAX_REGEX_LENGTH = _v1.MAX_REGEX_LENGTH
MAX_EXEMPT_CHANNELS = _v1.MAX_EXEMPT_CHANNELS
# Discord AutoMod rules per guild — консервативный soft-limit для
# preflight (оставляем запас на чужие правила модераторов).
GUILD_RULE_SOFT_LIMIT = 90
# Discord allows at most 6 KEYWORD-trigger AutoMod rules per guild
# (counts DISABLED rules too). V2 creates keyword rules, so this —
# а не общий лимит — является связывающим бюджетом.
KEYWORD_RULE_GUILD_LIMIT = 6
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
    - numeric -> канонический ключ NumericRule (литерал для одиночного
      значения, ``lo..hi/step`` для перечислимого диапазона) + aliases
      (канонические строковые формы — engine валидирует их наравне с
      правилом); конкретное число матчит движок (Agent 04), AutoMod
      лишь гарантирует, что ЛЮБОЕ возможное значение скрыто.
      Неперечислимое правило -> только aliases;
    - choice -> ``text`` каждой correct-ветки (``id`` — дополнительная
      форма ответа engine'а, покрывается в by_answer под тем же ключом;
      невыразимый id/text -> rejected, вопрос unsupported).
    """
    if spec.kind == AnswerKind.ALIASES:
        return [a for a in spec.aliases if str(a).strip()]
    if spec.kind == AnswerKind.COMPOSITE:
        parts = [str(p).strip() for p in spec.composite if str(p).strip()]
        return [" + ".join(parts)] if parts else []
    if spec.kind == AnswerKind.NUMERIC:
        keys: list[str] = []
        key = numeric_canonical_key(spec.numeric)
        if key:
            keys.append(key)
        keys.extend(a for a in spec.aliases if str(a).strip())
        return keys
    if spec.kind == AnswerKind.CHOICE:
        return [str(ch.text).strip() for ch in spec.choices
                if getattr(ch, "correct", False)
                and str(getattr(ch, "text", "") or "").strip()]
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

# V2-only answer-contract feature flag. ``QT2_ANSWER_CONTRACT=wm-2``
# switches ALIASES/COMPOSITE coverage + matching to the compiled
# whole-message artifact (``answer_contract_wm2``); anything else —
# including unset — keeps the legacy flex coverage. V1 is untouched.
_ANSWER_CONTRACT_ENV = "QT2_ANSWER_CONTRACT"


def answer_contract_mode() -> str:
    return os.environ.get(_ANSWER_CONTRACT_ENV, "").strip().lower()


_WM2_ARTIFACTS: dict[tuple, Any] = {}


def _wm2_spec_key(spec: AnswerSpec) -> tuple:
    """Deterministic cache key — the artifact is a pure function of
    these fields, so identical specs always share the pinned compile."""
    return (spec.kind.value, bool(spec.case_sensitive),
            tuple(str(a) for a in spec.aliases),
            tuple(str(p) for p in spec.composite))


def _wm2_artifact(spec: AnswerSpec) -> Any:
    """Compiled wm-2 artifact, cached per spec-content. Deterministic
    + cached => the same patterns serve matching and AutoMod for the
    whole process lifetime (per-session pinning happens in the gate,
    which stores the coverage built from this artifact)."""
    from services.quiz_time.v2 import answer_contract_wm2 as _W2
    key = _wm2_spec_key(spec)
    art = _WM2_ARTIFACTS.get(key)
    if art is None:
        art = _W2.compile_wm2(spec)
        _WM2_ARTIFACTS[key] = art
    return art


def _wm2_coverage(spec: AnswerSpec) -> AnswerCoverageV2:
    from services.quiz_time.v2 import answer_contract_wm2 as _W2
    art = _wm2_artifact(spec)
    rejected = [RejectedAnswer("<contract>", r) for r in art.rejected]
    diagnostics = [f"{src}:{why}" for src, why in art.omitted]
    return AnswerCoverageV2(
        patterns=list(art.patterns),
        by_answer={k: list(v) for k, v in art.by_answer.items()},
        rejected=rejected,
        contract_version=_W2.CONTRACT_VERSION,
        diagnostics=diagnostics)


def wm2_match_answer(spec: AnswerSpec, text: str) -> str | None:
    """Engine-side matcher under the wm-2 contract: runs THE SAME
    compiled patterns AutoMod receives. Returns the canonical
    matched_answer string (same shape as legacy
    ``session.match_answer_spec``)."""
    if not text or spec is None:
        return None
    from services.quiz_time.v2 import answer_contract_wm2 as _W2
    art = _wm2_artifact(spec)
    key = _W2.wm2_match(art, text)
    if key is None:
        return None
    if spec.kind == AnswerKind.COMPOSITE:
        # Canonical matched_answer must match legacy shape.
        if spec.case_sensitive:
            return "".join(spec.composite)
        return "".join(spec.composite).strip() or key
    return key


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
    # Pinned acceptance contract ("" = legacy flex coverage). When a
    # whole-message contract is active the session pins this version
    # plus the exact patterns above — matching and AutoMod derive
    # from the same compiled artifact.
    contract_version: str = ""
    diagnostics: list[str] = field(default_factory=list)

    @property
    def playable(self) -> bool:
        return bool(self.patterns) and not self.rejected


def _alias_patterns(alias: str) -> tuple[list[str], str | None]:
    """Паттерны для одного alias через V1 char/token-flex builder.

    ``require_phrase=True`` — V2-контракт: многословные ответы
    обязаны покрывать engine-subsequence (≤6 слов) либо быть
    отвергнуты (fail closed). V1-путь этот флаг не передаёт."""
    cov = _v1.build_answer_coverage([alias], require_phrase=True)
    if cov.rejected or not cov.patterns:
        return [], "alias_uncoverable"
    return list(cov.patterns), None


def _flex_bodies(text: str, level: str) -> list[str]:
    """Dedup flex-тела для строки на заданном уровне ('char'|'token'),
    surface + translit + phrase. char-flex subsumes token-flex; phrase
    (bounded gap) is REQUIRED semantics for multi-token parts — engine
    принимает слова части как subsequence в коротком сообщении, поэтому
    чередование слов внутри части обязано скрываться на любом уровне."""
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
    for translit in (False, True):
        body = _v1._phrase_flex_body(text, transliterate=translit)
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
    if not math.isfinite(lo):
        return None
    hi = rule.maximum
    step = rule.step
    if hi is None:
        if step not in (None, 0, 0.0):
            return None
        return [lo]
    hi = float(hi)
    if not math.isfinite(hi) or hi < lo:
        return None
    if step in (None, 0, 0.0):
        if abs(hi - lo) > 1e-12:
            return None
        return [lo]
    step = float(step)
    if step <= 0 or not math.isfinite(step):
        return None
    # Прогрессия min + k*step <= max. Покрытие точное: последний
    # элемент обязан совпасть с maximum (иначе «хвост» диапазона —
    # правильные ответы — остался бы видимым).
    values: list[float] = []
    v = lo
    for _ in range(MAX_NUMERIC_VALUES + 1):
        if v > hi + 1e-9:
            break
        if not math.isfinite(v):
            return None
        values.append(round(v, 9))
        v += step
    if not values:
        return None
    if len(values) > MAX_NUMERIC_VALUES:
        return None
    if abs(values[-1] - hi) > 1e-6 * max(1.0, abs(hi)):
        return None
    return values


def _num_variants(v: float) -> list[str]:
    """Regex-литералы числа: '.' и ',' десятичные формы.

    Engine ``_extract_number`` принимает оба разделителя — покрытие
    обязано скрывать обе, иначе «1,5» останется видимым верным ответом.
    """
    lit = _num_literal(v)
    out = [lit]
    if "." in lit:
        out.append(lit.replace(".", ","))
    return out


def _numeric_patterns(values: list[float]) -> str | None:
    """Regex для конечного множества чисел.

    Rust regex не поддерживает look-around, поэтому границы —
    контекстные char-class guards с обеих сторон:

    - prefix ``(?:^|[^\\w.,+\\-])``: «42» и «(42)» скрываются, но
      «x42»/«abc42» НЕ совпадают — «x42» не является корректным
      представлением числа (P1: частичное совпадение внутри слова
      блокировать нельзя). «-42»/«+42»/«3-42» тоже НЕ совпадают как
      42 — engine извлекает знаковое число;
    - suffix ``(?:[.,]?(?:[^\\w.,]|$))``: «42,5»/«42x» не совпадают
      как 42, но «42,»/«42.»/«42 » — совпадают (engine извлекает
      ровно 42 — trailing punctuation не меняет число);
    - «3.42», «42.5», «142» не совпадают — частичных блокировок
    неправильных чисел нет.
    """
    lits: list[str] = []
    for v in values:
        for x in _num_variants(v):
            if x and x not in lits:
                lits.append(x)
    lits.sort(key=len, reverse=True)
    if not lits:
        return None
    alt = "|".join(re.escape(x) for x in lits)
    pattern = rf"(?:^|[^\w.,+\-])(?:{alt})[.,]?(?:[^\w.,]|$)"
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


def _literal_exact_pattern(text: str) -> str | None:
    """Case-sensitive exact-match паттерн: engine принимает ответ
    только при ``content.strip() == alias`` — regex обязан требовать
    ВСЁ сообщение целиком (``\\A…\\z``), без flex/регистра."""
    lit = str(text).strip()
    if not lit:
        return None
    pat = rf"\A\s*{re.escape(lit)}\s*\z"
    return pat if len(pat) <= MAX_REGEX_LENGTH else None


def _candidate_patterns(text: str, *, case_sensitive: bool
                        ) -> tuple[list[str], str | None]:
    """Паттерны для одной строки-ответа: literal-exact при
    case_sensitive, иначе V1 flex (normalization/translit)."""
    if case_sensitive:
        pat = _literal_exact_pattern(text)
        return ([pat], None) if pat else ([], "literal_too_long")
    return _alias_patterns(text)


def build_answer_coverage(spec: AnswerSpec) -> AnswerCoverageV2:
    """AutoMod-покрытие для ``AnswerSpec``. Не бросает — rejected
    заполняется причинами; решение принимает ``require_coverage``.

    Семантика синхронизирована с engine ``match_answer_spec``:
    - ALIASES: каждый alias — равноправный ответ;
    - COMPOSITE: только ПОЛНАЯ последовательность частей (одна часть
      не является ответом и не скрывается);
    - NUMERIC: NumericRule авторитетен — скрываются ВСЕ перечислимые
      значения правила (число внутри любого текста); aliases —
      канонические строки, engine принимает их наравне;
    - CHOICE: скрываются ``text`` и ``id`` каждой correct-ветки
      (engine принимает обе формы); невыразимая форма -> rejected.
    """
    patterns: list[str] = []
    by_answer: dict[str, list[str]] = {}
    rejected: list[RejectedAnswer] = []
    _seen_pats: set[str] = set()

    def _pat_key(p: str) -> str:
        # (?i)-паттерны регистронезависимы: «С…» и «с…» — один и тот же
        # фильтр, дубликаты только раздувают правило (seq13 live E2E).
        return p.casefold() if p.startswith("(?i)") else p

    def _add_patterns(pats: Iterable[str]) -> None:
        for p in pats:
            k = _pat_key(p)
            if k not in _seen_pats:
                _seen_pats.add(k)
                patterns.append(p)

    def _alias_dedup(aliases: Iterable[str]) -> list[str]:
        """Уникальные aliases по нормализованному ключу — SIQ может
        содержать «Сорокдва»/«сорокдва»/«сорок два», что без дедупликации
        даёт дублирующие regex одной семантики."""
        out: list[str] = []
        seen: set[str] = set()
        for a in aliases:
            a = str(a).strip()
            if not a:
                continue
            k = a.casefold() if not case_sensitive else a
            if k in seen:
                continue
            seen.add(k)
            out.append(a)
        return out

    if spec is None:
        rejected.append(RejectedAnswer("<spec>", "missing_answer_spec"))
        return AnswerCoverageV2(patterns=[], by_answer={}, rejected=rejected)

    # wm-2 whole-message contract (V2-only flag): ALIASES/COMPOSITE
    # coverage IS the compiled artifact — the exact patterns below are
    # what AutoMod receives and what ``wm2_match_answer`` matches on.
    if spec.kind in (AnswerKind.ALIASES, AnswerKind.COMPOSITE) \
            and answer_contract_mode() == "wm-2":
        return _wm2_coverage(spec)

    # Explicit unsafe-spec exclusions (legacy contract only — wm-2
    # returned above). Specs whose accepted surface cannot be hidden
    # without engine/hide divergence are rejected fail-closed; the
    # questions simply never become playable.
    from services.quiz_time.v2 import answer_contract_exclusions as _EXCL
    _excl_reason = _EXCL.exclusion_reason(spec)
    if _excl_reason is not None:
        rejected.append(RejectedAnswer("<spec>", _excl_reason))
        return AnswerCoverageV2(patterns=[], by_answer={},
                                rejected=rejected)

    case_sensitive = bool(getattr(spec, "case_sensitive", False))

    if spec.kind == AnswerKind.NUMERIC:
        pats, rej = _numeric_coverage(spec.numeric)
        _add_patterns(pats)
        # Aliases — канонические строки ответов: engine принимает их
        # наравне с NumericRule, значит их тоже надо скрывать.
        alias_pats: list[str] = []
        for alias in _alias_dedup(spec.aliases):
            if not str(alias).strip():
                continue
            ap, reason = _candidate_patterns(alias,
                                             case_sensitive=case_sensitive)
            if reason:
                rejected.append(RejectedAnswer(str(alias), reason))
                continue
            alias_pats.extend(ap)
        _add_patterns(alias_pats)
        keys = accepted_answer_keys(spec)
        # Ключи: numeric-канон + aliases; numeric-паттерн общий для
        # числового ключа, alias-паттерны привязаны к своему ключу.
        num_key = numeric_canonical_key(spec.numeric)
        alias_keys = _alias_dedup(spec.aliases)
        by_answer = {}
        for k in keys:
            kp: list[str] = []
            if num_key and k == num_key:
                kp.extend(pats)
            if k in alias_keys:
                ap, _ = _candidate_patterns(k,
                                            case_sensitive=case_sensitive)
                kp.extend(ap)
            if kp:
                by_answer[k] = kp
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
        if case_sensitive:
            joined = "".join(str(p) for p in spec.composite).strip()
            pat = _literal_exact_pattern(joined)
            pats = [pat] if pat else []
            reason = None if pat else "literal_too_long"
        else:
            pats, reason = _composite_patterns(spec.composite)
        if reason or not pats:
            rejected.append(RejectedAnswer(
                keys[0], reason or "composite_uncoverable"))
            return AnswerCoverageV2(patterns=[], by_answer={},
                                    rejected=rejected)
        _add_patterns(pats)
        by_answer = {keys[0]: list(pats)}
        return AnswerCoverageV2(patterns=patterns, by_answer=by_answer,
                                rejected=rejected)

    if spec.kind == AnswerKind.CHOICE:
        correct = [ch for ch in spec.choices
                   if getattr(ch, "correct", False)]
        if not correct:
            rejected.append(
                RejectedAnswer("<choice>", "no_correct_choice"))
            return AnswerCoverageV2(patterns=[], by_answer={},
                                    rejected=rejected)
        per_choice: list[tuple[str, list[str]]] = []
        for ch in correct:
            label = str(getattr(ch, "text", "") or "").strip()
            cid = str(getattr(ch, "id", "") or "").strip()
            if not label and not cid:
                rejected.append(
                    RejectedAnswer("<choice>", "empty_choice_label"))
                continue
            key = label or cid
            kp: list[str] = []
            bad = False
            for cand in (label, cid):
                if not cand:
                    continue
                # Короткий/небезопасный id («a», «1») нельзя скрывать
                # regex'ом без блокировки обычного чата — если engine
                # принимает его как ответ, покрытие неполное ->
                # честный unsupported, а не дыра в фильтре.
                if cand == cid and len(cand) < 3:
                    rejected.append(RejectedAnswer(
                        key, f"choice_id_uncoverable:{cid!r}"))
                    bad = True
                    break
                cp, reason = _candidate_patterns(
                    cand, case_sensitive=case_sensitive)
                if reason:
                    rejected.append(RejectedAnswer(cand, reason))
                    bad = True
                    break
                kp.extend(cp)
            if bad:
                continue
            if kp:
                per_choice.append((key, kp))
                _add_patterns(kp)
        if len(patterns) > MAX_REGEX_PATTERNS:
            rejected.append(
                RejectedAnswer("<budget>",
                               f"too_many_patterns:{len(patterns)}"))
            return AnswerCoverageV2(patterns=[], by_answer={},
                                    rejected=rejected)
        by_answer = {k: list(p) for k, p in per_choice}
        return AnswerCoverageV2(patterns=patterns, by_answer=by_answer,
                                rejected=rejected)

    # ALIASES (default)
    aliases = _alias_dedup(spec.aliases)
    if not aliases:
        rejected.append(RejectedAnswer("<aliases>", "empty_answer"))
        return AnswerCoverageV2(patterns=[], by_answer={}, rejected=rejected)
    per_alias: list[tuple[str, list[str]]] = []
    for alias in aliases:
        pats, reason = _candidate_patterns(alias,
                                           case_sensitive=case_sensitive)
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
        # Паттерны — Rust-regex subset для Discord: ``\z`` там — конец
        # строки, в Python ``re`` это ``\Z``. Транслируем только для
        # Python-проверки (на API-границе уходит исходный ``\z``).
        py_patterns = [p.replace("\\z", "\\Z") for p in patterns]
        if _v1.content_matches_any(content, py_patterns):
            return key
    return None


# ------------------------------------------------- isolation / surfaces

def snowflakes(ids: Iterable[int]) -> list[discord.Object]:
    """int IDs -> Snowflake на API-границе (discord.py ждёт объекты
    с ``.id``; голые int роняют create/edit automod rule)."""
    return [discord.Object(id=int(c)) for c in ids]


def rule_name(session_id: str, generation: int,
              round_id: str | None = None) -> str:
    """Имя правила. ``generation`` — session-wide fencing (одинаков у
    всех вопросов сессии), поэтому для уникальности в parallel/
    последовательных раундах добавляем ``round_id``-префикс."""
    base = f"{RULE_PREFIX}{str(session_id)[:8]}"
    if round_id:
        base += f"-{str(round_id)[:8]}"
    return f"{base}-G{int(generation)}"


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
    """Exempt-список для AutoMod-правила, КРОМЕ игровой поверхности.

    Энумерация остаётся полной и fail closed (P0.2): собираются
    корневые messaging-каналы + ВСЕ активные threads гильдии
    (``guild.threads``) + archived threads (``guild.archived_threads``
    public/private, затем per-channel ветка). Любой сбой перечисления
    — RuntimeError ``automod_isolation_unconfirmed``.

    Результат сжимается ярусами под лимит Discord ``exempt_channels
    <= 50`` (см. хвост функции): полный per-surface список → корневые
    каналы → категории+uncategorized. Наследование exempt
    parent→thread и category→children подтверждено поведение Discord
    (BotGG/Aurinfer/Foxflare docs); полная энумерация сохраняется
    для гильдий, где она влезает в лимит — там per-thread IDs
    остаются явными.

    Невозможность перечислить archived — fail closed (RuntimeError
    ``automod_isolation_unconfirmed``), а не «надеемся». Остаточная
    гонка: канал/thread, созданный МЕЖДУ enumeration и create/edit
    правила — закрывается ``sync_isolation`` (engine вызывает на
    channel/thread create событиях) + лимитом 50 exempt (overflow ->
    PreflightFailed). Абсолютная изоляция при ПРОИЗВОЛЬНОЙ смене
    topology между sync и действием правила не гарантируется —
    это задокументированный residual race (§12.6).
    """
    ids = set(root_channel_ids(guild, int(game_channel.id)))
    # Все АКТИВНЫЕ threads гильдии — не только под игровым каналом:
    # exempt родителя не доказан для child threads.
    for t in getattr(guild, "threads", []) or []:
        tid = int(getattr(t, "id", 0) or 0)
        if tid and tid != int(game_channel.id):
            ids.add(tid)
    # Archived threads гильдии — глобальная энумерация, если доступна.
    guild_archived = getattr(guild, "archived_threads", None)
    if guild_archived is not None:
        for private in (False, True):
            try:
                agen = guild_archived(private=private, limit=None)
                async for t in agen:
                    tid = int(getattr(t, "id", 0) or 0)
                    if tid and tid != int(game_channel.id):
                        ids.add(tid)
            except discord.Forbidden as e:
                raise RuntimeError(
                    "automod_isolation_unconfirmed: cannot list "
                    f"{'private' if private else 'public'} archived "
                    f"guild threads ({e.status})") from e
            except AttributeError:
                # Метод есть, но сигнатура иная — пропускаем к
                # per-channel ветке.
                break
            except Exception as e:
                raise RuntimeError(
                    "automod_isolation_unconfirmed: guild "
                    "archived_threads enumeration failed"
                ) from e
    # Дублирующая ветка: archived threads игрового канала.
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
                    tid = int(getattr(t, "id", 0) or 0)
                    if tid and tid != int(game_channel.id):
                        ids.add(tid)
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
    all_ids = sorted(ids)
    # Exempt-каскад (verify: BotGG/Aurinfer docs, Foxflare API-parity —
    # exempt родительского канала покрывает его threads, exempt
    # категории — дочерние каналы и их threads): полный per-thread
    # список нужен только пока он влезает в лимит 50. На гильдиях с
    # сотнями активных threads (prod r!z3: 970) полная энумерация
    # всегда переполняет exempt_channels — сжимаем по ярусам:
    #   1) все поверхности явно (старое поведение, ≤50);
    #   2) корневые messaging-каналы (threads наследуют exempt
    #      родителя), ≤50;
    #   3) категории + uncategorized корневые каналы (категория
    #      наследуется на детей и их threads), ≤50;
    #   4) иначе возвращаем полный список — compute_exempt ниже
    #      поднимет AutoModPolicyError (fail closed, без truncation).
    if len(all_ids) <= MAX_EXEMPT_CHANNELS:
        return all_ids
    # Корневые messaging-каналы уже исключают игровой (и категории —
    # не messaging surface). Threads наследуют exempt родителя.
    roots = root_channel_ids(guild, int(game_channel.id))
    if len(roots) <= MAX_EXEMPT_CHANNELS:
        return sorted(roots)
    cats = _category_exempt_ids(guild, game_channel)
    if cats is not None and len(cats) <= MAX_EXEMPT_CHANNELS:
        return cats
    return all_ids


def _game_parent_category(guild: Any, game_channel: Any) -> int | None:
    """ID категории, содержащей игровой канал (если есть)."""
    pid = getattr(game_channel, "parent_id", None)
    if pid is None:
        return None
    try:
        return int(pid)
    except (TypeError, ValueError):
        return None


def _category_exempt_ids(guild: Any,
                         game_channel: Any) -> list[int] | None:
    """Ярус 3 сжатия: ID категорий + messaging-каналы без категории.

    Категория в ``exempt_channels`` покрывает дочерние каналы и их
    threads (тот же inheritance-контракт, что и channel→thread).
    Возвращает None, если у гильдии нет категорий — тогда сжатие
    невозможно и остаётся fail closed."""
    channels = list(getattr(guild, "channels", None) or [])
    cat_ids: set[int] = set()
    for c in channels:
        t = getattr(c, "type", None)
        v = getattr(t, "value", t)
        if v == 4:  # ChannelType.category
            cid = int(getattr(c, "id", 0) or 0)
            if cid:
                cat_ids.add(cid)
    if not cat_ids:
        return None
    game_cid = int(getattr(game_channel, "id", 0) or 0)
    game_cat = _game_parent_category(guild, game_channel)
    # Категория игрового канала НЕ exempt'ится целиком — иначе
    # правило перестало бы действовать и в самом игровом канале.
    cat_ids.discard(game_cat)
    out = set(cat_ids)
    for c in channels:
        cid = int(getattr(c, "id", 0) or 0)
        if not cid or cid == game_cid:
            continue
        if not is_messaging_surface(c):
            continue
        pid = getattr(c, "parent_id", None)
        try:
            pid_i = int(pid) if pid is not None else None
        except (TypeError, ValueError):
            pid_i = None
        if pid_i in cat_ids:
            continue  # покрыт exempt'нутой категорией
        # Uncategorized и каналы категории ИГРОВОГО канала (она не
        # exempt'нута) — добавляем явно.
        out.add(cid)
    return sorted(out)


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
    keyword_count = 0
    try:
        rules = await guild.fetch_automod_rules()
        rules = list(rules or [])
        rule_count = len(rules)
        kw = discord.AutoModRuleTriggerType.keyword.value
        for r in rules:
            t = getattr(getattr(r, "trigger", None), "type", None)
            if getattr(t, "value", t) == kw:
                keyword_count += 1
    except Exception:
        # Не смогли посчитать — не блокируем, но помечаем в warnings.
        rule_count = -1
        keyword_count = -1
    if 0 <= rule_count and rule_count >= GUILD_RULE_SOFT_LIMIT:
        raise PreflightFailed(
            f"automod_rule_budget: guild_rules={rule_count} "
            f">= {GUILD_RULE_SOFT_LIMIT}")
    # KEYWORD-лимит Discord: 6 на гильдию, включая disabled.
    # V2 создаёт keyword-правила — это связывающий бюджет.
    if 0 <= keyword_count and \
            keyword_count >= KEYWORD_RULE_GUILD_LIMIT:
        raise PreflightFailed(
            f"automod_keyword_budget: keyword_rules={keyword_count} "
            f">= {KEYWORD_RULE_GUILD_LIMIT}")
    return {"exempt": exempt, "rule_count": rule_count,
            "keyword_rules": keyword_count,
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


def _bot_id(guild: Any) -> int | None:
    """ID бота-владельца guild (``guild.me`` в discord.py)."""
    me = getattr(guild, "me", None)
    if me is not None and getattr(me, "id", None):
        return int(me.id)
    return None


def _rule_is_ours(rule: Any, guild: Any) -> bool:
    """Подтверждение ownership правила: наш префикс имени И
    creator_id == bot (когда bot id известен). Чужой prefix или
    чужой creator — правило не трогаем никогда."""
    name = str(getattr(rule, "name", "") or "")
    if not name.startswith(RULE_PREFIX):
        return False
    bot_id = _bot_id(guild)
    creator = getattr(rule, "creator_id", None)
    return not (bot_id is not None and creator is not None
                and int(creator) != int(bot_id))


def _create_outcome_uncertain(exc: BaseException) -> bool:
    """Исход create_automod_rule НЕИЗВЕСТЕН (timeout/сеть/5xx) —
    правило могло быть создано, 'failed' был бы ложным терминальным
    статусом. Определённые 4xx — безопасный 'failed'."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError,
                        ConnectionError)):
        return True
    status = getattr(exc, "status", None)
    if isinstance(exc, discord.HTTPException):
        if status is None:
            return True
        try:
            return int(status) >= 500 or int(status) == 429
        except (TypeError, ValueError):
            return True
    # Прочие исключения — тоже неоднозначны (локальная ошибка после
    # отправки запроса): obligation сохраняем.
    return True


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
        # Exempt-список ВСЕГДА вычисляется свежим перед созданием
        # правила (P0.1/P0.4): никаких cached/stale списков и никаких
        # guild-wide правил при неподтверждённой изоляции. Переданный
        # exempt_channel_ids допустим только в тестах.
        if exempt_channel_ids is None:
            try:
                surfaces = await messaging_channel_ids(guild, channel)
                exempt = compute_exempt(surfaces, int(channel.id))
            except AutoModIsolationError:
                raise
            except Exception as e:
                raise AutoModIsolationError(
                    f"isolation_unconfirmed:{type(e).__name__}") from e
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
                patterns=list(coverage.patterns), status="creating",
                contract_version=coverage.contract_version or None)
            try:
                rule = await guild.create_automod_rule(
                    name=rule_name(session_id, generation, round_id),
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
                if _create_outcome_uncertain(e):
                    # Timeout/5xx/сеть: правило МОГЛО быть создано —
                    # 'failed' было бы ложью. Оставляем 'creating' как
                    # durable recovery obligation (adopt/sweep добьёт
                    # по имени+creator+patterns).
                    return {"ok": False,
                            "reason": f"create_uncertain:"
                                      f"{type(e).__name__}",
                            "state_id": state_id}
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

    async def adopt_orphaned_rule(self, *, guild: Any, channel: Any,
                                  coverage: AnswerCoverageV2,
                                  session_id: str, round_id: str,
                                  generation: int,
                                  state: dict[str, Any] | None = None
                                  ) -> dict[str, Any] | None:
        """Найти и усыновить правило, созданное Discord'ом, но потерянное
        до persist (timeout/рестарт между create и update).

        Идентификация СТРОГАЯ: имя ``rule_name(...)`` + creator_id ==
        bot + event_type message_send + trigger regex == coverage
        patterns. Нет полного совпадения — None (ничего не трогаем).
        При успехе ledger-строка переводится в active+rule_id.
        Вызывать под ``_RULE_LOCK`` либо как часть open_round claim.
        """
        try:
            rules = await guild.fetch_automod_rules()
        except Exception:
            logger.exception("qt2 adopt: rule list failed")
            return None
        want_name = rule_name(session_id, generation, round_id)
        want_pats = set(coverage.patterns)
        bot_id = _bot_id(guild)
        for rule in rules or []:
            if str(getattr(rule, "name", "") or "") != want_name:
                continue
            creator = getattr(rule, "creator_id", None)
            if bot_id is not None and creator is not None \
                    and int(creator) != int(bot_id):
                continue
            trig = getattr(rule, "trigger", None)
            rtype = getattr(trig, "type", None)
            if rtype is not None and \
                    getattr(rtype, "value", rtype) != \
                    discord.AutoModRuleTriggerType.keyword.value:
                continue
            r_pats = set(getattr(trig, "regex_patterns", None) or [])
            if want_pats and r_pats != want_pats:
                continue
            # Полное identity-совпадение — усыновляем.
            sid = state.get("id") if state else None
            if sid is None:
                sid = await self.store.upsert_automod_state(
                    session_id=session_id, round_id=round_id,
                    guild_id=int(guild.id), channel_id=int(channel.id),
                    rule_id=None, generation=int(generation),
                    patterns=list(coverage.patterns), status="creating",
                    contract_version=coverage.contract_version or None)
            try:
                await self.store.update_automod_state(
                    int(sid), rule_id=int(rule.id), status="active")
            except Exception:
                logger.exception("qt2 adopt: state persist failed")
                return None
            logger.info("qt2 adopted orphaned rule %s name=%s",
                        getattr(rule, "id", "?"), want_name)
            return {"ok": True, "rule_id": int(rule.id),
                    "state_id": int(sid), "adopted": True}
        return None

    async def delete_rule(self, state: dict[str, Any],
                          channel: Any | None) -> str:
        """Удалить правило по ledger-строке.

        "deleted" | "notfound" | "foreign" — подтверждённое отсутствие
        или чужое правило (НЕ трогаем, state остаётся для разбора);
        "error" — durable obligation (статус НЕ меняем на deleted).
        'creating'-строки без rule_id -> "error": правило могло быть
        создано до падения persist — его добирает adopt/sweep по
        имени+creator+patterns.

        Ownership проверяется по СВЕЖЕМУ fetch: name prefix +
        creator_id == bot — без подтверждения rule не удаляется
        (stale snapshot не основание для delete)."""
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
        if not _rule_is_ours(rule, guild):
            logger.warning("qt2 refusing to delete foreign rule %s "
                           "(name=%r creator=%r)", rule_id,
                           getattr(rule, "name", "?"),
                           getattr(rule, "creator_id", "?"))
            return "foreign"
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
        ``{"deleted","pending","errors","foreign"}``; pending>0 —
        cleanup не подтверждён, intermission запускать нельзя.
        'foreign' — правило по ledger-id оказалось чужим: состояние
        помечается foreign (не pending — блокировать cleanup из-за
        чужого правила нельзя, но и не 'deleted')."""
        stats = {"deleted": 0, "pending": 0, "errors": 0,
                 "foreign": 0}
        states = await self.store.automod_states_for_session(
            session_id, ("active", "creating"))
        async with _RULE_LOCK:
            for st in states:
                res = await self.delete_rule(st, channel)
                if res in {"deleted", "notfound"}:
                    await self.store.update_automod_state(
                        int(st["id"]), status="deleted")
                    stats["deleted"] += 1
                elif res == "foreign":
                    await self.store.update_automod_state(
                        int(st["id"]), status="foreign")
                    stats["foreign"] += 1
                else:
                    stats["pending"] += 1
                    stats["errors"] += 1
        return stats

    async def sync_isolation(self, *, guild: Any, game_channel: Any,
                             guild_id: int | None = None
                             ) -> dict[str, int]:
        """Полная пересинхронизация exempt-списков активных правил
        гильдии с ТЕКУЩИМИ messaging-поверхностями (P0.4).

        Единый serialized read-modify-write под ``_RULE_LOCK``: fetch
        rule -> вычислить exempt из свежего перечисления surfaces ->
        edit при расхождении. Покрывает одновременно созданные каналы,
        threads, forum posts, voice text-chat — не только «один новый
        канал». Родитель-thread покрывается exempt родителя.

        Ошибка enumeration/overflow/API -> ``AutoModIsolationError``
        (fail closed: engine делает safety abort, игра не продолжается
        с дырявым фильтром). Возвращает stats по правилам.
        """
        stats = {"rules": 0, "updated": 0, "unchanged": 0,
                 "missing": 0, "errors": 0}
        try:
            surfaces = await messaging_channel_ids(guild, game_channel)
            exempt = compute_exempt(surfaces, int(game_channel.id))
        except AutoModIsolationError:
            raise
        except Exception as e:
            raise AutoModIsolationError(
                f"isolation_unconfirmed:{type(e).__name__}") from e
        want = set(exempt)

        states = await self.store.active_automod_states(
            int(guild_id) if guild_id is not None else None)
        async with _RULE_LOCK:
            for st in states:
                if guild_id is not None and \
                        int(st.get("guild_id") or 0) != int(guild_id):
                    continue
                if int(st.get("channel_id") or 0) != \
                        int(game_channel.id):
                    continue
                rule_id = st.get("rule_id")
                if not rule_id:
                    stats["missing"] += 1
                    continue
                stats["rules"] += 1
                try:
                    rule = await guild.fetch_automod_rule(int(rule_id))
                except discord.NotFound:
                    stats["missing"] += 1
                    continue
                except Exception:
                    logger.exception("qt2 sync fetch failed rule=%s",
                                     rule_id)
                    stats["errors"] += 1
                    continue
                cur = {int(x) for x in
                       (getattr(rule, "exempt_channel_ids", None) or [])}
                if cur == want:
                    stats["unchanged"] += 1
                    continue
                try:
                    await rule.edit(
                        exempt_channels=snowflakes(sorted(want)),
                        reason="Quiz Time V2 isolation sync")
                    stats["updated"] += 1
                except Exception:
                    logger.exception("qt2 sync edit failed rule=%s",
                                     rule_id)
                    stats["errors"] += 1
        if stats["errors"]:
            raise AutoModIsolationError(
                f"isolation_sync_failed:errors={stats['errors']}")
        return stats
