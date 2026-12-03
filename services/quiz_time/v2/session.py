# ruff: noqa: BLE001, S110
"""Quiz Time 2.0 — session & question playback engine (Agent 04).

Проигрыватель оригинальных SIQ-сценариев поверх существующего игрового
движка Quiz Time 1.0. Движок Discord-агностичен: все внешние эффекты
(публикация фаз, AutoMod/ограничения, slowmode) идут через порты-протоколы,
которые реализуют Agents 03 (renderer) и 05 (AutoMod/restrictions).
Хранение, скоринг, награды и watchdog — существующие
``storage.quiz_time_store`` / ``storage.quiz_time_v2_store`` /
``services.quiz_time.engine``; собственной параллельной экономики или
AutoMod-системы здесь нет.

Lifecycle (docs/QUIZ_TIME_V2_CONTRACT.md §1, §5, §6):

    preflight → announcement → prepare → publish → answer window →
    close → reveal → cleanup barrier → intermission → next → finalization

Зафиксированная механика:

- все отвечают одновременно в одном канале, без регистрации;
- неограниченные попытки, неверные ответы видны (движок их не считает);
- один правильный ответ на игрока за раунд (идемпотентность —
  ``quiz_answers`` UNIQUE (session, round, user));
- скоринг 1000→100 линейно по ФАКТИЧЕСКОМУ окну ответов
  (``engine.score_for_elapsed``), SIQ ``cost`` не влияет;
- admin silent scoring (source="admin" — без публичных уведомлений);
- полное время вопроса даже если все угадали;
- 15с (диапазон 10–15) свободного общения между вопросами — только
  после подтверждённого cleanup barrier;
- финальный рейтинг; prize по умолчанию 0; та же идемпотентность
  выплат (``record_reward`` grant_key) и ``apply_session_stats``.

Media window (§6.5–6.6, утверждено владельцем):

- ``playback_ms`` — сумма длительностей обязательных последовательных
  этапов QUESTION-фазы (``wait_for_finish`` items; внутри parallel
  group берётся max). Фоновые/необязательные элементы не учитываются.
- ``window_ms = max(configured_ms, playback_ms + media_buffer_ms)``,
  cap ``max_window_ms`` (default 180с, owner-configurable). Превышение —
  explicit skip причины ``window_exceeded``, вопрос НЕ считается
  использованным и не обрезается.
- Окно ответов открывается после подтверждённой публикации QUESTION-
  фазы и длительности обязательных медиа: ответы раньше
  ``open_mono = publish_mono + playback_ms`` отклоняются (too_early),
  после ``deadline_mono = publish_mono + window_ms`` — late.
- Скоринг нормализуется на фактическое окно ответа
  ``answer_span_ms = window_ms - playback_ms`` — длительность медиа не
  учитывается дважды (она не входит в окно ответа).

События: все входящие ответы/управление проходят через
``SessionEvent`` с wall+monotonic timestamps (``event_log`` —
диагностика, ``_answer_buf`` — буфер ответов до ``db_open``).

Reliability: PublishReceipt + generation fencing, никаких очков до
публикации, нет начислений после дедлайна (двойной guard: monotonic в
engine + ``deadline_at`` в ``record_answer``), подтверждённый cleanup
перед следующим вопросом (иначе fail closed), сбой одного вопроса не
роняет игру при безопасном восстановлении, отмена/pause/resume/skip/
stop, restart recovery через ``recover_session``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from services.quiz_time import engine as qm_engine
from services.quiz_time.v2 import contracts as c
from storage.quiz_time_store import quiz_time_store
from storage.quiz_time_v2_store import QuizTimeV2Store

logger = logging.getLogger(__name__)

# ------------------------------------------------------------ constants

BUFFER_AFTER_MEDIA_MS = 10_000      # §6.6: playback_duration + 10с
DEFAULT_MAX_WINDOW_MS = 180_000     # §6.6: default maximum window 180с
PAUSE_MIN_S = 10
PAUSE_MAX_S = 15
DEFAULT_PAUSE_S = 15

# Допустимые источники ответа. Как в V1: обычные игроки зачитываются
# только через AutoMod-block (source="automod"), admin/manage_guild —
# silent (source="admin"). Прочие сообщения не являются ответами.
ANSWER_SOURCES = frozenset({"automod", "admin"})


class WindowExceeded(c.V2Error):
    """Требуемое окно ответа превышает owner-лимит — вопрос не
    публикуется (explicit compatibility reason, без обрезки)."""


# ------------------------------------------------------------------ ports
# Shims для Agents 03 (renderer) и 05 (AutoMod/restrictions/slowmode).
# Движок работает только через эти протоколы — конкретные Discord-
# адаптеры реализуются в своих ветках и обязаны использовать существующие
# ledger-таблицы (quiz_automod_state / quiz_restrictions /
# quiz_sessions.slowmode_original), чтобы watchdog и emergency cleanup
# продолжали работать без изменений.


@dataclass(frozen=True)
class AssetRef:
    """Ссылка на подготовленный asset для renderer'а (native Discord
    attachment). Сам файл резолвит renderer через assets-пайплайн
    (Agent 02); engine передаёт только ключ/путь/метаданные."""

    asset_key: str
    kind: str = "image"
    storage_path: str = ""
    mime: str = ""
    source_ref: str = ""
    size: int = 0


@dataclass(frozen=True)
class RenderRequest:
    """Универсальный запрос к renderer'у.

    ``kind``:
    - ``announcement`` / ``notice`` / ``leaderboard`` — текстовые
      сообщения сессии (``text`` + ``info``);
    - ``phase`` — публикация RenderPlan фазы вопроса (QUESTION до
      дедлайна; ANSWER/EXPLANATION только на reveal, ``is_reveal=True``);
    - ``hint`` — серверная подсказка QUESTION-фазы, публикуемая по
      времени (``publish_after_ms`` — offset от publish receipt).
    """

    kind: str
    plan: c.RenderPlan | None = None
    question: c.QuestionIR | None = None
    round_id: str = ""
    generation: int = 0
    assets: tuple[AssetRef, ...] = ()
    text: str = ""
    info: dict[str, Any] = field(default_factory=dict)
    is_reveal: bool = False
    publish_after_ms: int | None = None
    idempotency_key: str = ""


@runtime_checkable
class PhaseRenderer(Protocol):
    """Agent 03 seam: RenderPlan -> Discord. Обязан возвращать
    ``PublishReceipt`` для kind in {phase, hint} и любое сообщение
    для announcement/notice/leaderboard. Никогда не получает
    AnswerSpec/правильные ответы для QUESTION-фаз."""

    async def render(self, request: RenderRequest) -> Any: ...


@dataclass
class GateHandle:
    """Opaque handle открытого answer-gate раунда (Agent 05)."""

    key: str
    round_id: str
    automod_state_id: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GateCloseReport:
    """Подтверждение снятия answer-gate. ``ok=False`` — обязательство
    не подтверждено, cleanup barrier провален → fail closed."""

    ok: bool
    detail: str = ""


@dataclass(frozen=True)
class GateContext:
    """Контекст для Agent 05 при открытии gate раунда."""

    session_id: str
    round_id: str
    question_key: str
    generation: int
    guild_id: int
    channel_id: int
    accepted_answers: tuple[str, ...]
    deadline_at: datetime | None


@runtime_checkable
class AnswerGate(Protocol):
    """Agent 05 seam: AutoMod-правило + per-user overwrite restrictions.

    Реализация обязана писать в СУЩЕСТВУЮЩИЕ ledger-таблицы
    (``quiz_automod_state``, ``quiz_restrictions``,
    ``quiz_sessions.slowmode_original``) — тогда watchdog,
    ``_emergency_cleanup`` и restart recovery работают без изменений.
    """

    async def preflight(self, *, guild_id: int, channel_id: int,
                        questions: tuple[c.QuestionIR, ...]) -> None:
        """Проверки до старта; raise ``PreflightFailed`` при невозможности
        безопасной изоляции (fail closed)."""
        ...

    async def open_round(self, ctx: GateContext) -> GateHandle:
        """Установить фильтр правильных ответов и вернуть handle.
        Должен быть идемпотентен по (round_id, generation)."""
        ...

    async def confirm_blocked(self, handle: GateHandle, *, user_id: int,
                              content: str, matched: str) -> bool:
        """Secondary gate для source='automod': подтвердить, что контент
        реально попал под AutoMod-покрытие (как V1 content_matches_any)."""
        ...

    async def restrict_user(self, handle: GateHandle, *, user_id: int,
                            release_at: datetime) -> bool:
        """Individual channel overwrite до конца вопроса (НЕ timeout,
        НЕ роли). True — подтверждено или безопасно не требуется."""
        ...

    async def close_round(self, handle: GateHandle) -> GateCloseReport:
        """Подтверждённое снятие gate (AutoMod rule + restrictions +
        slowmode restore). Вызывается под cleanup barrier."""
        ...


@runtime_checkable
class ChannelControl(Protocol):
    """Опциональный seam уровня канала (slowmode). Если None — slowmode
    не трогаем (допустимо только для тестов/не-Discord окружений)."""

    async def slowmode_zero(self) -> int | None:
        """Поставить slowmode=0, вернуть оригинал или None при сбое."""
        ...

    async def restore_slowmode(self, original: int | None) -> bool:
        ...


# ------------------------------------------------------------------ plan


@dataclass(frozen=True)
class V2SessionConfig:
    """Конфиг V2-сессии. Все значения seconds/ms — int.

    ``max_window_ms`` — owner-configurable cap медиа-окна (§6.6);
    ``media_buffer_ms`` — буфер после playback (§6.6, default 10с).
    """

    question_ms: int = 30_000
    pause_seconds: int = DEFAULT_PAUSE_S
    announcement_seconds: int = 60
    max_window_ms: int = DEFAULT_MAX_WINDOW_MS
    media_buffer_ms: int = BUFFER_AFTER_MEDIA_MS
    max_score: int = 1000
    min_score: int = 100
    leaderboard_every: int = 5
    reminder_seconds: int = 10
    require_answer_gate: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "pause_seconds",
            max(PAUSE_MIN_S, min(PAUSE_MAX_S, int(self.pause_seconds))))

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> V2SessionConfig:
        d = d or {}
        return cls(
            question_ms=int(d.get("question_ms",
                                  int(d.get("question_seconds", 30)) * 1000)),
            pause_seconds=int(d.get("pause_seconds", DEFAULT_PAUSE_S)),
            announcement_seconds=int(d.get("announcement_seconds", 60)),
            max_window_ms=int(d.get("max_window_ms",
                                    int(d.get("max_window_seconds", 180))
                                    * 1000)),
            media_buffer_ms=int(d.get("media_buffer_ms",
                                      BUFFER_AFTER_MEDIA_MS)),
            max_score=int(d.get("max_score", 1000)),
            min_score=int(d.get("min_score", 100)),
            leaderboard_every=int(d.get("leaderboard_every", 5)),
            reminder_seconds=int(d.get("reminder_seconds", 10)),
            require_answer_gate=bool(d.get("require_answer_gate", True)),
        )


@dataclass(frozen=True)
class StagePlan:
    """Один последовательный этап QUESTION-фазы. Элементы с общим
    ``parallel_group`` идут одновременно (parallel); элементы без группы —
    строго последовательные одиночные этапы. ``duration_ms`` — max
    длительность обязательных (``wait_for_finish``) элементов этапа."""

    index: int
    items: tuple[c.ContentItem, ...]
    parallel_group: str | None
    duration_ms: int


@dataclass(frozen=True)
class ScheduledHint:
    """Подсказка QUESTION-фазы, публикуемая сервером в момент
    ``publish_after_ms`` от publish receipt (не входит в playback)."""

    item: c.ContentItem
    publish_after_ms: int
    index: int


@dataclass
class QuestionPlan:
    """Полностью подготовленный вопрос: IR + окно + идентичность.

    ``skipped_reason`` — non-empty для вопросов, исключённых на
    preflight/prepare: они НЕ потребляют раунд и НЕ считаются
    использованными (не публиковались)."""

    question: c.QuestionIR
    round_id: str
    seq: int
    generation: int
    stages: tuple[StagePlan, ...] = ()
    playback_ms: int = 0
    window_ms: int = 0
    answer_span_ms: int = 0
    hints: tuple[ScheduledHint, ...] = ()
    assets: tuple[AssetRef, ...] = ()
    accepted_answers: tuple[str, ...] = ()
    public_question: c.QuestionIR | None = None
    skipped_reason: str | None = None

    @property
    def usable(self) -> bool:
        return self.skipped_reason is None


@dataclass
class QuestionGroup:
    """Группа вопросов, открываемых одновременно (parallel group).
    Последовательные группы — по одной в списке SessionPlan.groups."""

    questions: list[QuestionPlan] = field(default_factory=list)


@dataclass
class SessionPlan:
    """План сессии: последовательный список групп вопросов.

    ``assets`` — manifest revision (asset_key -> AssetManifestEntry);
    engine проверяет status==stored для каждого обязательного
    asset_key вопроса (AssetNotReady -> skip с причиной).
    """

    groups: list[QuestionGroup] = field(default_factory=list)
    assets: dict[str, c.AssetManifestEntry] = field(default_factory=dict)

    @property
    def questions(self) -> list[QuestionPlan]:
        return [q for g in self.groups for q in g.questions]


def idempotency_key(session_id: str, round_seq: int, question_key: str,
                    phase: str, generation: int,
                    step_index: int = 0) -> str:
    """Формат контракта §5:
    ``qt2:{session}:{round_seq}:{qkey}:{phase}:{step}:{generation}``.
    Одна публикация шага = один ключ; step_index — индекс шага
    ``phase_steps`` (0 для не-ступенчатых kind'ов: hint/notice)."""
    return (f"qt2:{session_id}:{round_seq}:{question_key}:{phase}:"
            f"{step_index}:{generation}")


# ------------------------------------------------------- pure plan logic


def _stage_duration(items: tuple[c.ContentItem, ...]) -> int:
    """Длительность этапа = max duration_ms обязательных элементов
    (``wait_for_finish``). Необязательные/фоновые элементы не продлевают
    окно; элементы без duration_ms считаются мгновенными (text)."""
    best = 0
    for it in items:
        if not it.wait_for_finish:
            continue
        dur = int(it.duration_ms or 0)
        best = max(best, dur)
    return best


def _hint_offset_ms(item: c.ContentItem) -> int | None:
    """publish_after_ms из options/extra — маркер будущей подсказки."""
    offset = item.options.get("publish_after_ms",
                              item.extra.get("publish_after_ms"))
    try:
        off = int(offset) if offset is not None else None
    except (TypeError, ValueError):
        off = None
    return off if off is not None and off > 0 else None


def plan_stages(question: c.QuestionIR) -> tuple[StagePlan, ...]:
    """Разбить QUESTION-фазу на последовательные этапы.

    Элементы с одинаковым ``parallel_group`` (идущие подряд) образуют
    один параллельный этап; элемент без группы — отдельный
    последовательный этап. Порядок исходный, без перестановок.
    Отложенные подсказки (``publish_after_ms``) в playback не входят —
    они публикуются сервером во время окна ответов.
    """
    phase = question.phase(c.PhaseKind.QUESTION)
    if phase is None:
        return ()
    items = tuple(it for it in phase.items
                  if _hint_offset_ms(it) is None)
    if not items:
        return ()
    if len(items) != len(phase.items):
        phase = replace(phase, items=items)
    # Та же декомпозиция, что и контрактный phase_steps: общий
    # parallel_group -> один шаг, item без группы -> отдельный шаг.
    stages: list[StagePlan] = []
    for i, step in enumerate(c.phase_steps(phase)):
        stages.append(StagePlan(
            index=i, items=step,
            parallel_group=(step[0].parallel_group
                            if len(step) > 1 else None),
            duration_ms=_stage_duration(step)))
    return tuple(stages)


def public_question(question: c.QuestionIR,
                    hint_indexes: set[int]) -> c.QuestionIR:
    """Копия QuestionIR для публичных RenderPlan: QUESTION-фаза без
    отложенных hint-items (``publish_after_ms``) — они публикуются
    сервером отдельно по offset и не должны попадать в шаги.
    Фазовый leak guard contracts.build_render_plan применяется
    к этой копии."""
    phases = []
    for ph in question.phases:
        if ph.kind is c.PhaseKind.QUESTION:
            items = tuple(it for i, it in enumerate(ph.items)
                          if i not in hint_indexes)
            ph = replace(ph, items=items)
        phases.append(ph)
    return replace(question, phases=tuple(phases))


def scheduled_hints(question: c.QuestionIR) -> tuple[ScheduledHint, ...]:
    """Элементы QUESTION-фазы с явным ``publish_after_ms`` — будущие
    подсказки, публикуемые сервером по времени. Никогда не входят в
    playback и не раскрывают ANSWER/EXPLANATION."""
    phase = question.phase(c.PhaseKind.QUESTION)
    if phase is None:
        return ()
    out: list[ScheduledHint] = []
    for idx, it in enumerate(phase.items):
        off = _hint_offset_ms(it)
        if off is not None:
            out.append(ScheduledHint(item=it, publish_after_ms=off,
                                     index=idx))
    return tuple(out)


def playback_ms_for(question: c.QuestionIR) -> int:
    """Сумма длительностей обязательных последовательных этапов."""
    return sum(s.duration_ms for s in plan_stages(question))


def answer_span_ms(window_ms: int, playback_ms: int) -> int:
    """Фактическое окно ответов = window - playback (медиа не входит
    в скоринговое окно — двойной учёт исключён по контракту §6.6)."""
    return max(0, int(window_ms) - int(playback_ms))


def compute_window_ms(config: V2SessionConfig,
                      playback_ms: int) -> int:
    """``max(configured, playback + buffer)``, cap ``max_window_ms``.

    Возвращает окно; если требуемое превышает cap — ``WindowExceeded``
    (explicit reason, вопрос исключается без обрезки контента)."""
    required = int(playback_ms) + int(config.media_buffer_ms)
    window = max(int(config.question_ms), required)
    if window > int(config.max_window_ms):
        raise WindowExceeded(
            f"window_exceeded:playback={playback_ms}ms+"
            f"buffer={config.media_buffer_ms}ms>cap={config.max_window_ms}ms")
    return window


def accepted_answer_strings(spec: c.AnswerSpec) -> tuple[str, ...]:
    """Канонические строки ответов для AutoMod coverage и matching.

    - aliases: сами aliases;
    - composite: склеенная строка (части идут подряд) + каждая часть
      как отдельный кандидат только если частей >1 не требуется —
      composite засчитывается только при совпадении ВСЕХ частей;
    - numeric: каноническое представление правила (не строка —
      AutoMod coverage для numeric строится по unit/границам если
      возможно, иначе вопрос fail-closed исключается gate'ом).
    """
    if spec.kind == c.AnswerKind.COMPOSITE:
        joined = "".join(spec.composite).strip()
        return (joined,) if joined else ()
    if spec.kind == c.AnswerKind.NUMERIC:
        # Строкового ответа нет — numeric матчится отдельной веткой;
        # для automod coverage отдаём unit-агностичные границы не можем,
        # поэтому возвращаем пусто и полагаемся на gate.preflight.
        return ()
    return tuple(a for a in spec.aliases if a.strip())


_NUMBER_RE = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


def _extract_number(text: str) -> float | None:
    m = _NUMBER_RE.search(text or "")
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", "."))
    except ValueError:
        return None


def match_answer_spec(spec: c.AnswerSpec, text: str) -> str | None:
    """Сопоставить сообщение с AnswerSpec. Возвращает канонический
    matched_answer (для ``quiz_answers.matched_answer``) или None.

    - ALIASES: ``engine.answer_matches`` (нормализация RU/KZ->LAT,
      ё/е, пунктуация, однозначность, negation/enumeration guard).
    - COMPOSITE: все части должны встретиться в тексте в исходном
      порядке (subsequence по нормализованным словам); ответ =
      склейка частей.
    - NUMERIC: явные правила NumericRule (min/max/step/tolerance/unit).
    - CHOICE: free-text не поддерживается -> всегда None (вопрос
      исключается на preflight как unsupported).
    """
    if not text or spec is None:
        return None
    if spec.kind == c.AnswerKind.CHOICE:
        return None
    if spec.case_sensitive:
        # Case-sensitive режим: только точное совпадение после strip —
        # нормализация регистра запрещена контрактом spec'а.
        t = text.strip()
        for a in spec.aliases:
            if t == a:
                return a
        if spec.kind == c.AnswerKind.COMPOSITE:
            joined = "".join(spec.composite)
            if t == joined:
                return joined
        return None
    if spec.kind == c.AnswerKind.NUMERIC:
        rule = spec.numeric
        num = _extract_number(text)
        if num is None or rule is None:
            return None
        if rule.minimum is not None and num < rule.minimum:
            return None
        if rule.maximum is not None and num > rule.maximum:
            return None
        if rule.step:
            # Значение должно попадать на сетку step (в пределах
            # tolerance, если задан).
            k = num / rule.step
            nearest = round(k) * rule.step
            tol = rule.tolerance if rule.tolerance is not None else 1e-9
            if abs(num - nearest) > tol:
                return None
        elif rule.tolerance is not None:
            # Без step tolerance трактуем как абсолютную точность —
            # но якоря нет; применяем только при composite min/max ок.
            pass
        unit = (rule.unit or "").strip().lower()
        if unit and unit not in text.lower():
            return None
        m = _NUMBER_RE.search(text)
        return m.group(0) if m else None
    if spec.kind == c.AnswerKind.COMPOSITE:
        norm = qm_engine.normalize_answer(text)
        if not norm:
            return None
        words = norm.split()
        compact = re.sub(r"[^0-9a-zа-яёқғұүңіә]+", "", norm)
        parts = [qm_engine.normalize_answer(p) for p in spec.composite]
        parts = [p for p in parts if p]
        if not parts:
            return None
        # Части обязаны идти в исходном порядке — два строго
        # упорядоченных прохода: word-level, затем compact (слитные
        # написания). Смешивать методы нельзя — иначе порядок теряется.
        def _ordered_word() -> bool:
            wpos = 0
            for pn in parts:
                pwords = pn.split()
                found = False
                for i in range(wpos, len(words) - len(pwords) + 1):
                    if words[i:i + len(pwords)] == pwords:
                        wpos = i + len(pwords)
                        found = True
                        break
                if not found:
                    return False
            return True

        def _ordered_compact() -> bool:
            cpos = 0
            for pn in parts:
                pc = re.sub(r"[^0-9a-zа-яёқғұүңіә]+", "", pn)
                if not pc:
                    continue
                idx = compact.find(pc, cpos)
                if idx < 0:
                    return False
                cpos = idx + len(pc)
            return True

        if not (_ordered_word() or _ordered_compact()):
            return None
        joined = "".join(spec.composite).strip()
        return joined or "|".join(spec.composite)
    # ALIASES (default)
    candidates = list(spec.aliases)
    if spec.composite:
        joined = "".join(spec.composite).strip()
        if joined:
            candidates.append(joined)
    candidates = [a for a in candidates if a and a.strip()]
    return qm_engine.answer_matches(text, candidates)


def build_session_plan(
    questions: list[c.QuestionIR],
    *,
    config: V2SessionConfig,
    assets: dict[str, c.AssetManifestEntry] | None = None,
    groups: list[list[c.QuestionIR]] | None = None,
    generation: int = 1,
) -> SessionPlan:
    """Построить SessionPlan из QuestionIR (server-side, с ответами).

    - фильтрует status!=active (skip reason ``question_{status}``);
    - проверяет playable: QUESTION-фаза, AnswerSpec, assets stored,
      window <= cap — иначе skipped_reason (вопрос не потребляется);
    - ``groups`` — явные parallel-группы (список списков QuestionIR);
      None -> каждая вопрос отдельная последовательная группа.
    """
    asset_map = dict(assets or {})
    if groups is None:
        groups = [[q] for q in questions]
    plan = SessionPlan(groups=[], assets=asset_map)
    seq = 0
    for grp in groups:
        qgroup = QuestionGroup()
        for q in grp:
            seq += 1
            qp = _plan_question(q, seq=seq, generation=generation,
                                config=config, assets=asset_map)
            qgroup.questions.append(qp)
        plan.groups.append(qgroup)
    return plan


def _plan_question(q: c.QuestionIR, *, seq: int, generation: int,
                   config: V2SessionConfig,
                   assets: dict[str, c.AssetManifestEntry]
                   ) -> QuestionPlan:
    qp = QuestionPlan(question=q, round_id=str(uuid.uuid4()), seq=seq,
                      generation=generation)
    if q.status != "active":
        qp.skipped_reason = f"question_{q.status}"
        return qp
    if q.phase(c.PhaseKind.QUESTION) is None:
        qp.skipped_reason = "missing_question_phase"
        return qp
    # AnswerSpec должен быть разрешим в free-text окне.
    spec = q.answer
    if spec.kind == c.AnswerKind.CHOICE:
        qp.skipped_reason = "unsupported:choice"
        return qp
    accepted = accepted_answer_strings(spec)
    if spec.kind == c.AnswerKind.NUMERIC:
        # Numeric без строк нет — проверяем, что правило задано.
        if spec.numeric is None:
            qp.skipped_reason = "empty_answer"
            return qp
    elif not accepted:
        qp.skipped_reason = "empty_answer"
        return qp
    # Assets: каждый обязательный asset_key обязан быть stored.
    refs: list[AssetRef] = []
    for key in q.media_asset_keys:
        entry = assets.get(key)
        if entry is None or entry.status != c.AssetStatus.STORED:
            qp.skipped_reason = f"asset_not_ready:{key}"
            return qp
        refs.append(AssetRef(
            asset_key=entry.key, kind=entry.kind.value,
            storage_path=entry.storage_path, mime=entry.mime,
            source_ref=entry.source_ref, size=entry.size))
    # Также собираем asset_key из items фазы (могут быть не в
    # media_asset_keys — покрываем оба источника).
    seen = {r.asset_key for r in refs}
    phase = q.phase(c.PhaseKind.QUESTION)
    for it in (phase.items if phase else ()):
        if it.asset_key and it.asset_key not in seen:
            entry = assets.get(it.asset_key)
            if entry is None or entry.status != c.AssetStatus.STORED:
                qp.skipped_reason = f"asset_not_ready:{it.asset_key}"
                return qp
            refs.append(AssetRef(
                asset_key=entry.key, kind=entry.kind.value,
                storage_path=entry.storage_path, mime=entry.mime,
                source_ref=entry.source_ref, size=entry.size))
            seen.add(it.asset_key)
    stages = plan_stages(q)
    if not stages:
        # Нет публикуемых шагов QUESTION-фазы (пусто или только
        # отложенные hints) — вопросу нечего показывать.
        qp.skipped_reason = "empty_question_content"
        return qp
    playback = sum(s.duration_ms for s in stages)
    try:
        window = compute_window_ms(config, playback)
    except WindowExceeded as e:
        qp.skipped_reason = str(e)
        return qp
    # Composite тоже даёт AutoMod coverage по склейке; numeric —
    # только если gate умеет (preflight gate'а решит финально).
    coverage_answers = list(accepted)
    if spec.kind == c.AnswerKind.COMPOSITE:
        coverage_answers = list(spec.composite) + coverage_answers
    qp.stages = stages
    qp.playback_ms = playback
    qp.window_ms = window
    qp.answer_span_ms = answer_span_ms(window, playback)
    qp.hints = scheduled_hints(q)
    qp.public_question = public_question(
        q, {h.index for h in qp.hints})
    qp.assets = tuple(refs)
    qp.accepted_answers = tuple(dict.fromkeys(coverage_answers))
    return qp


# ------------------------------------------------------------- events


@dataclass(frozen=True)
class SessionEvent:
    """Timestamped событие движка (wall + monotonic)."""

    kind: str
    at_wall: float
    at_mono: float
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class AnswerSubmission:
    user_id: int
    content: str
    source: str = "message"       # automod | admin | message
    received_wall: float = 0.0
    received_mono: float = 0.0


# ------------------------------------------------------------- runtime


@dataclass
class RuntimeQuestion:
    """Runtime-состояние одного QuestionPlan внутри параллельной группы.

    ``publish_*`` — момент подтверждённой публикации QUESTION-фазы
    (PublishReceipt); ``deadline_*`` — publish + window_ms. Окно ответов
    открывается в ``answer_open_*`` = publish + playback_ms (после
    обязательных медиа). Медиа-длительность входит в window ровно один
    раз — скоринговое окно = deadline - answer_open."""

    plan: QuestionPlan
    gate: GateHandle | None = None
    receipt: c.PublishReceipt | None = None
    message_id: int | None = None
    publish_wall: float = 0.0
    publish_mono: float = 0.0
    deadline_wall: float = 0.0
    deadline_mono: float = 0.0
    published: bool = False
    db_open: bool = False
    closed: bool = False
    hints_fired: set[int] = field(default_factory=set)
    revealed: bool = False

    @property
    def answer_open_mono(self) -> float:
        return self.publish_mono + self.plan.playback_ms / 1000.0

    @property
    def answer_open_wall(self) -> float:
        return self.publish_wall + self.plan.playback_ms / 1000.0

    @property
    def key(self) -> str:
        return self.plan.question.question_key


class V2SessionEngine:
    """Session & question playback engine для Quiz Time 2.0.

    Параметры ports:
    - ``renderer`` — Agent 03 PhaseRenderer (publish RenderPlan ->
      PublishReceipt; announcements/notices/hints);
    - ``gate`` — Agent 05 AnswerGate (AutoMod + restrictions +
      slowmode через существующие ledger-таблицы);
    - ``channel_control`` — опциональный slowmode seam;
    - ``store``/``v2store`` — QuizTimeStore / QuizTimeV2Store
      (default singletons; в тестах — fakes).

    Управление: ``submit_answer`` (Discord adapter), ``request_pause``,
    ``request_resume``, ``request_skip``, ``request_stop``,
    ``request_cancel``. Движок НЕ слушает Discord сам — подключение
    listeners/cog — задача интеграционного слоя.
    """

    def __init__(
        self,
        *,
        session_id: str,
        guild_id: int,
        channel_id: int,
        owner_id: int,
        plan: SessionPlan,
        config: V2SessionConfig | None = None,
        revision_id: int | None = None,
        pack_id: int | None = None,
        revision_pins: dict[int, int] | None = None,
        renderer: PhaseRenderer | None = None,
        gate: AnswerGate | None = None,
        channel_control: ChannelControl | None = None,
        store: Any = None,
        v2store: Any = None,
        mono: Any = None,
        wall: Any = None,
    ) -> None:
        self.session_id = session_id
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.owner_id = owner_id
        self.plan = plan
        self.config = config or V2SessionConfig()
        self.revision_id = revision_id
        self.pack_id = pack_id
        self.revision_pins = dict(revision_pins or {})
        self.renderer = renderer
        self.gate = gate
        self.channel_control = channel_control
        self.store = store if store is not None else quiz_time_store
        self.v2store = v2store if v2store is not None else QuizTimeV2Store()
        self._mono = mono or time.monotonic
        self._wall = wall or time.time

        self.state = "created"
        self.stop_event = asyncio.Event()
        self.pause_event = asyncio.Event()
        self.pause_event.set()
        self.skip_event = asyncio.Event()
        self._wake = asyncio.Event()
        self.task: asyncio.Task | None = None

        self.current: list[RuntimeQuestion] = []
        self.rounds_done = 0
        self.question_total = len([q for q in plan.questions if q.usable])
        self.stop_reason: str | None = None
        self.error: str | None = None
        self.finalized = False
        self.cleanup_ok: bool | None = None

        # Буфер ответов до db_open + общий буфер событий.
        self._answer_buf: deque[AnswerSubmission] = deque(maxlen=1000)
        self.event_log: deque[SessionEvent] = deque(maxlen=5000)
        self.inflight_answers = 0
        self.notifications: deque[str] = deque(maxlen=200)
        self.skipped: list[dict[str, str]] = []
        self._seq_counter = 0
        self._slowmode_original: int | None = None
        self._slowmode_saved = False

    # ------------------------------------------------------------ events

    def _emit(self, kind: str, **payload: Any) -> None:
        self.event_log.append(SessionEvent(
            kind=kind, at_wall=self._wall(), at_mono=self._mono(),
            payload=payload))

    def submit_answer(self, user_id: int, content: str,
                      source: str = "message",
                      received_wall: float | None = None,
                      received_mono: float | None = None) -> None:
        """Входная точка для Discord-слоя: ответ игрока в игровом окне.

        ``source``: ``automod`` (заблокирован AutoMod-правилом),
        ``admin`` (admin/manage_guild — silent scoring), ``message``
        (прочее — проходит matching как обычный ответ).
        """
        sub = AnswerSubmission(
            user_id=int(user_id), content=content or "",
            source=source,
            received_wall=self._wall() if received_wall is None
            else received_wall,
            received_mono=self._mono() if received_mono is None
            else received_mono)
        self._answer_buf.append(sub)
        self._emit("answer_submitted", user_id=sub.user_id,
                   source=sub.source)
        self._wake.set()

    def request_pause(self) -> None:
        self.pause_event.clear()
        self._emit("pause_requested")
        self._wake.set()

    def request_resume(self) -> None:
        self.pause_event.set()
        self._emit("resume_requested")
        self._wake.set()

    def request_skip(self) -> None:
        self.skip_event.set()
        self._emit("skip_requested")
        self._wake.set()

    def request_stop(self, reason: str = "owner_finish") -> None:
        if not self.stop_reason:
            self.stop_reason = reason
        self.stop_event.set()
        self.pause_event.set()
        self._emit("stop_requested", reason=reason)
        self._wake.set()

    def request_cancel(self) -> None:
        self.request_stop("owner_cancel")

    # ------------------------------------------------------------ state

    async def _set_state(self, state: str) -> None:
        self.state = state
        try:
            await self.store.update_session(self.session_id, state=state)
        except Exception:
            logger.exception("v2 set_state failed %s", state)
        self._emit("state", state=state)

    async def _pause_gate(self) -> bool:
        """Ждать снятия паузы. True — продолжаем; False — stop."""
        while not self.pause_event.is_set():
            if self.stop_event.is_set():
                return False
            await asyncio.sleep(0.1)
        return not self.stop_event.is_set()

    # ------------------------------------------------------------ run

    async def run(self) -> None:
        """Основной цикл сессии. Идемпотентен к повторному запуску после
        restart — см. ``recover_session``."""
        try:
            await self._preflight()
            await self._announcement()
            for group in self.plan.groups:
                if self.stop_event.is_set():
                    break
                if self.state in {"failed", "cancelled", "finished"}:
                    break
                if not await self._pause_gate():
                    break
                await self._set_state("preparing")
                await self._play_group(group)
                if self.state == "failed":
                    break
                if self.stop_event.is_set():
                    break
                await self._intermission()
            if self.state != "failed":
                await self._set_state("finished")
            await self._finalize(
                cancelled=self.stop_reason in {"owner_cancel",
                                              "safety_abort",
                                              "runtime_failure"}
                or self.state == "cancelled")
        except asyncio.CancelledError:
            raise
        except c.PlaybackCancelled:
            self._emit("playback_cancelled")
            if not self.stop_reason:
                self.stop_reason = "runtime_failure"
            try:
                await self._set_state("cancelled")
                await self._cleanup_all(publish_result=False)
            except Exception:
                logger.exception("v2 cancel cleanup failed")
            await self._finalize(cancelled=True)
        except Exception as e:
            logger.exception("v2 session failed %s", self.session_id)
            self.error = f"{type(e).__name__}: {e}"
            if not self.stop_reason:
                self.stop_reason = "runtime_failure"
            try:
                await self._set_state("failed")
                await self._cleanup_all(publish_result=False)
            except Exception:
                pass
            await self._notify_owner_failure(e)
            await self._finalize(cancelled=True)
        finally:
            self.stop_event.set()

    async def _preflight(self) -> None:
        """Preflight → announcement. Fail closed: исключения —
        PreflightFailed/V2Error, сессия не стартует."""
        usable = [q for q in self.plan.questions if q.usable]
        if not usable:
            raise c.PreflightFailed("empty_playable_plan")
        # Gateway/revision pin: сессия обязана существовать и быть
        # привязана к ревизии (pin immutable — RevisionConflict наружу).
        session = await self.store.get_session(self.session_id)
        if session is None:
            raise c.PreflightFailed(f"session_not_found:{self.session_id}")
        # Session pins (multi-pack immutable mapping): каждый
        # (pack_id -> revision_id) pin'ится один раз; конфликт —
        # RevisionConflict наружу (fail closed).
        pins: dict[int, int] = dict(self.revision_pins)
        if self.revision_id is not None:
            pid = self.pack_id
            if pid is None:
                try:
                    rev = await self.v2store.get_revision(
                        self.revision_id)
                    pid = int(rev["pack_id"]) if rev else None
                except Exception:
                    pid = None
            if pid is None:
                raise c.PreflightFailed(
                    f"revision_pack_unknown:{self.revision_id}")
            pins.setdefault(int(pid), int(self.revision_id))
        for pid, rid in pins.items():
            await self.v2store.pin_session_revision(
                self.session_id, int(pid), int(rid))
        # Gate preflight (Agent 05): AutoMod isolation, лимиты,
        # покрытие ответов. require_answer_gate -> обязателен.
        if self.renderer is None:
            raise c.PreflightFailed("renderer_required")
        if self.config.require_answer_gate:
            if self.gate is None:
                raise c.PreflightFailed("answer_gate_required")
            await self.gate.preflight(
                guild_id=self.guild_id, channel_id=self.channel_id,
                questions=tuple(q.question for q in usable))
        # Пропущенные вопросы — фиксируем, не потребляем.
        for q in self.plan.questions:
            if not q.usable:
                self.skipped.append({
                    "question_key": q.question.question_key,
                    "reason": q.skipped_reason or "unknown"})
                self._emit("question_skipped",
                           question_key=q.question.question_key,
                           reason=q.skipped_reason)
        if self.skipped:
            logger.info("v2 preflight skipped %d questions session=%s",
                        len(self.skipped), self.session_id)
        await self._set_state("announcement")

    async def _announcement(self) -> None:
        """Announcement — прерываемая паузой/остановкой."""
        if self.renderer is not None:
            try:
                await self.renderer.render(RenderRequest(
                    kind="announcement",
                    text=self._announcement_text(),
                    info={"question_count": self.question_total,
                          "groups": len(self.plan.groups),
                          "skipped": len(self.skipped)}))
            except Exception:
                logger.exception("v2 announcement render failed")
        secs = int(self.config.announcement_seconds)
        deadline = self._mono() + secs
        while self._mono() < deadline:
            if self.stop_event.is_set():
                return
            if not self.pause_event.is_set():
                # Пауза в announcement: ждём resume, таймер не
                # перезапускаем (объявление уже показано).
                if not await self._pause_gate():
                    return
                continue
            await asyncio.sleep(0.2)

    def _announcement_text(self) -> str:
        return (f"Quiz Time 2.0: {self.question_total} вопросов, "
                f"~{self.config.question_ms // 1000}с на вопрос. "
                "Ответы — в этом канале.")

    # ------------------------------------------------------- group play

    async def _play_group(self, group: QuestionGroup) -> None:
        """prepare → publish → answer window → close → reveal →
        cleanup barrier для одной группы (1+ вопросов параллельно)."""
        usable = [q for q in group.questions if q.usable]
        if not usable:
            return
        rqs = [RuntimeQuestion(plan=q) for q in usable]
        self.current = rqs

        # ---- prepare: rounds + gate open + playback 'publishing'.
        # Сбой подготовки одного вопроса не роняет группу: вопрос
        # помечается failed/unpublished и исключается, остальные
        # продолжают. 'publishing' + idempotency key пишутся ДО
        # publish — очков до публикации нет по построению.
        prepared: list[RuntimeQuestion] = []
        for rq in rqs:
            if self.stop_event.is_set():
                raise c.PlaybackCancelled("stopped during prepare")
            qp = rq.plan
            try:
                await self.store.create_round(
                    round_id=qp.round_id, session_id=self.session_id,
                    seq=qp.seq, question_id=None)
                await self.store.update_session(
                    self.session_id, current_round_id=qp.round_id,
                    question_index=qp.seq)
                # gate ДО публикации: правильные ответы фильтруются
                # с первого момента. Сбой gate — fail closed для
                # этого вопроса (не публикуем без фильтра).
                if self.config.require_answer_gate \
                        and self.gate is not None:
                    gate_ctx = GateContext(
                        session_id=self.session_id, round_id=qp.round_id,
                        question_key=qp.question.question_key,
                        generation=qp.generation, guild_id=self.guild_id,
                        channel_id=self.channel_id,
                        accepted_answers=qp.accepted_answers,
                        deadline_at=None)
                    rq.gate = await self.gate.open_round(gate_ctx)
                key = idempotency_key(
                    self.session_id, qp.seq, qp.question.question_key,
                    "question", qp.generation)
                await self.v2store.save_playback(
                    session_id=self.session_id, round_id=qp.round_id,
                    revision_id=self.revision_id or 0,
                    question_key=qp.question.question_key,
                    phase_index=0, phase_kind="question",
                    phase_state="publishing", idempotency_key=key)
                prepared.append(rq)
            except c.PlaybackCancelled:
                raise
            except Exception as e:
                self._emit("question_prepare_failed",
                           question_key=qp.question.question_key,
                           error=str(e)[:300])
                logger.warning("v2 prepare failed q=%s: %s",
                               qp.question.question_key, e)
                if rq.gate is not None and self.gate is not None:
                    try:
                        await self.gate.close_round(rq.gate)
                    except Exception:
                        pass
                try:
                    await self.store.update_round(
                        qp.round_id, state="cancelled",
                        closed_at=datetime.now(UTC))
                    await self.v2store.save_playback(
                        session_id=self.session_id, round_id=qp.round_id,
                        revision_id=self.revision_id or 0,
                        question_key=qp.question.question_key,
                        phase_index=0, phase_kind="question",
                        phase_state="failed",
                        last_error=f"prepare:{type(e).__name__}")
                except Exception:
                    pass
        if not prepared:
            self.current = []
            return

        # slowmode 0 один раз на группу (после prepare, до publish).
        # Сбой — как в V1: группа пропускается, сессия продолжается.
        if self.channel_control is not None and not self._slowmode_saved:
            orig = await self.channel_control.slowmode_zero()
            if orig is None:
                self._emit("slowmode_failed")
                await self._cleanup_partial(prepared)
                await self._abort_unpublished(prepared, cleanup=False)
                return
            self._slowmode_original = orig
            self._slowmode_saved = True
            try:
                await self.store.update_session(
                    self.session_id, slowmode_original=orig)
            except Exception:
                logger.exception("v2 slowmode_original persist failed")

        # ---- publish: renderer -> PublishReceipt ПО ШАГАМ
        # (generation fence + durable quiz_v2_publish_journal).
        # Шаги публикуются последовательно; QUESTION-окно ответов
        # открывается только после подтверждения последнего
        # обязательного QUESTIONшага каждого вопроса.
        try:
            for rq in prepared:
                if self.stop_event.is_set():
                    raise c.PlaybackCancelled("stopped during publish")
                qp = rq.plan
                pub_q = qp.public_question or qp.question
                qphase = pub_q.phase(c.PhaseKind.QUESTION)
                if qphase is None:
                    raise c.UnsupportedScenario(
                        "missing_phase",
                        f"{qp.question.question_key}:question")
                steps = c.phase_steps(qphase)
                if not steps:
                    raise c.UnsupportedScenario(
                        "empty_phase",
                        f"{qp.question.question_key}:question")
                last_receipt: c.PublishReceipt | None = None
                for step_index in range(len(steps)):
                    plan = c.build_render_plan(
                        pub_q, c.PhaseKind.QUESTION,
                        step_index=step_index,
                        idempotency_key=idempotency_key(
                            self.session_id, qp.seq,
                            qp.question.question_key, "question",
                            qp.generation, step_index))
                    receipt = await self._render_phase(plan, qp, rq)
                    self._verify_receipt(receipt, qp, "question",
                                         step_index)
                    await self._record_publish(
                        rq, c.PhaseKind.QUESTION.value, step_index,
                        plan, receipt)
                    if last_receipt is None and receipt.message_ids:
                        rq.message_id = int(receipt.message_ids[0])
                    last_receipt = receipt
                if last_receipt is None:
                    raise c.PublishFailed("no_steps_published")
                rq.receipt = last_receipt
                # Якорь окна — момент подтверждения последнего
                # обязательного QUESTIONшага этого вопроса.
                rq.publish_wall = self._wall()
                rq.publish_mono = self._mono()
        except Exception as e:
            # Publish failed для вопроса — вопрос не потребляется;
            # cleanup открытого обязателен (fail closed при его сбое).
            self._emit("publish_failed", error=str(e)[:300],
                       questions=[r.plan.question.question_key
                                  for r in prepared])
            ok = await self._cleanup_partial(prepared)
            if not ok:
                await self._set_state("failed")
                if not self.stop_reason:
                    self.stop_reason = "safety_abort"
                raise c.V2Error("cleanup_failed_after_publish_error")
            # Частичный publish: опубликованные вопросы закрываем
            # коротким reveal+cleanup, неопубликованные — cancelled.
            # Gate/slowmode уже сняты _cleanup_partial — повторно не
            # чистим (close_round обязан быть идемпотентен, но не
            # нагружаем ledger лишними вызовами).
            await self._abort_unpublished(prepared, cleanup=False)
            return

        # Всё подтверждено: открываем окна ответов. Якорь — момент
        # publish receipt последнего QUESTIONшага каждого вопроса
        # (publish_*), а не момент начала prepare: медленная
        # публикация не должна красть время у игроков.
        for rq in prepared:
            qp = rq.plan
            publish_wall = rq.publish_wall or self._wall()
            publish_mono = rq.publish_mono or self._mono()
            deadline_wall = publish_wall + qp.window_ms / 1000.0
            deadline_mono = publish_mono + qp.window_ms / 1000.0
            rq.publish_wall, rq.publish_mono = publish_wall, publish_mono
            rq.deadline_wall, rq.deadline_mono = deadline_wall, deadline_mono
            rq.published = True
            rq.db_open = True
            # automod_generation — fencing-колонка, обязательная для
            # record_answer guard (>0). rule_id берём из gate meta,
            # если Agent 05 его туда положил.
            rule_id = None
            if rq.gate is not None:
                rule_id = rq.gate.meta.get("rule_id")
            await self.store.update_round(
                qp.round_id, state="question_open",
                opened_at=datetime.fromtimestamp(publish_wall, tz=UTC),
                deadline_at=datetime.fromtimestamp(deadline_wall, tz=UTC),
                question_message_id=rq.message_id,
                automod_generation=qp.generation,
                automod_rule_id=(int(rule_id)
                                 if rule_id is not None else None))
            await self.v2store.save_playback(
                session_id=self.session_id, round_id=qp.round_id,
                revision_id=self.revision_id or 0,
                question_key=qp.question.question_key,
                phase_index=0, phase_kind="question",
                phase_state="published",
                published_message_id=rq.message_id,
                deadline_at=datetime.fromtimestamp(deadline_wall, tz=UTC),
                idempotency_key=(rq.receipt.idempotency_key
                                 if rq.receipt else ""))
            # Использованным вопрос считается только теперь — после
            # подтверждённой публикации.
        await self._set_state("question_open")
        self.rounds_done += len(prepared)
        self._emit("group_open",
                   questions=[r.plan.question.question_key
                              for r in prepared],
                   window_ms=max(r.plan.window_ms for r in prepared))

        # ---- answer window: события, подсказки, дедлайны, control
        outcome = await self._answer_window(prepared)
        if outcome == "annulled" or self.state == "failed":
            self.current = []
            return
        if outcome == "stopped" or self.stop_event.is_set():
            # Stop/cancel: закрываем группу штатно (reveal+cleanup),
            # финализация cancelled — без выплат.
            pass

        # ---- close + reveal + cleanup barrier
        await self._close_group(prepared)
        self.current = []

    async def _record_publish(self, rq: RuntimeQuestion,
                              phase_kind: str, step_index: int,
                              plan: c.RenderPlan,
                              receipt: c.PublishReceipt) -> None:
        """Durable per-step журнал ``quiz_v2_publish_journal``
        (first-receipt-wins): restart-recovery не дублирует
        сообщения. Сбой записи — PublishFailed (fail closed)."""
        await self.v2store.record_publish(
            session_id=self.session_id, round_id=rq.plan.round_id,
            revision_id=self.revision_id or 0,
            question_key=rq.key, phase_kind=phase_kind,
            step_index=step_index,
            idempotency_key=plan.idempotency_key,
            message_ids=receipt.message_ids)

    async def _render_phase(self, plan: c.RenderPlan,
                            qp: QuestionPlan,
                            rq: RuntimeQuestion) -> c.PublishReceipt:
        assert self.renderer is not None
        return await self.renderer.render(RenderRequest(
            kind="phase", plan=plan, question=qp.question,
            round_id=qp.round_id, generation=qp.generation,
            assets=qp.assets,
            idempotency_key=plan.idempotency_key))

    def _verify_receipt(self, receipt: Any, qp: QuestionPlan,
                        phase: str, step_index: int = 0
                        ) -> c.PublishReceipt:
        """Generation/idempotency/step fencing: receipt обязан
        подтверждать именно этот шаг плана. Несоответствие —
        PublishFailed."""
        if not isinstance(receipt, c.PublishReceipt):
            raise c.PublishFailed(
                f"bad_receipt:{type(receipt).__name__}")
        expected_key = idempotency_key(
            self.session_id, qp.seq, qp.question.question_key,
            phase, qp.generation, step_index)
        if receipt.idempotency_key and \
                receipt.idempotency_key != expected_key:
            raise c.PublishFailed(
                f"idempotency_mismatch:{receipt.idempotency_key}!="
                f"{expected_key}")
        if receipt.step_index != step_index:
            raise c.PublishFailed(
                f"step_mismatch:{receipt.step_index}!={step_index}")
        if receipt.generation and receipt.generation != qp.generation:
            raise c.PublishFailed(
                f"generation_mismatch:{receipt.generation}!="
                f"{qp.generation}")
        if not receipt.messages or not receipt.channel_id:
            raise c.PublishFailed("empty_receipt")
        return receipt

    async def _answer_window(self,
                             rqs: list[RuntimeQuestion]) -> str:
        """Окно ответов: полный срок даже если все угадали; параллельные
        группы разделяют wall-clock, у каждого вопроса свой дедлайн.

        Возвращает ``done`` (deadline/skip — ответы считаются),
        ``annulled`` (пауза — раунд аннулирован, reveal нет) или
        ``stopped`` (stop/cancel — закрываем штатно, финал cancelled).
        """
        group_deadline = max(r.deadline_mono for r in rqs)
        while self._mono() < group_deadline:
            if self.stop_event.is_set():
                return "stopped"
            # skip -> немедленное закрытие окна (ответы до now считаются).
            if self.skip_event.is_set():
                self.skip_event.clear()
                self._emit("group_skip")
                return "done"
            # Пауза внутри окна: раунд аннулируем (как V1) — ни очков,
            # ни reveal; вопрос уже потреблён (был опубликован).
            if not self.pause_event.is_set():
                await self._annul_group(rqs, reason="paused")
                return "annulled"
            self._drain_answers()
            await self._fire_due_hints(rqs)
            # Live-уведомления об угадавших (компактно, без пинга) —
            # admin-ответы сюда не попадают по построению.
            await self._flush_notifications()
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=0.2)
            except TimeoutError:
                pass
        # Финальный drain: ответы, пришедшие у самого дедлайна, ещё
        # могут быть в буфере — обрабатываем до закрытия.
        self._drain_answers()
        # Дедлайн группы наступил — дожидаемся in-flight и закрываем.
        await self._drain_inflight()
        return "done"

    async def _annul_group(self, rqs: list[RuntimeQuestion],
                           reason: str) -> None:
        """Пауза/аннулирование: ответы удаляются, gate снимается,
        cleanup подтверждается. Безопасно при частичном наборе."""
        self._emit("group_annulled", reason=reason)
        for rq in rqs:
            if rq.closed:
                continue
            rq.closed = True
            try:
                await self.store.annul_round(rq.plan.round_id)
            except Exception:
                logger.exception("v2 annul_round failed %s",
                                 rq.plan.round_id)
            await self.store.update_round(
                rq.plan.round_id, state="cancelled",
                closed_at=datetime.now(UTC))
            await self.v2store.save_playback(
                session_id=self.session_id, round_id=rq.plan.round_id,
                revision_id=self.revision_id or 0,
                question_key=rq.plan.question.question_key,
                phase_index=0, phase_kind="question",
                phase_state="failed", last_error=f"annulled:{reason}")
        ok = await self._cleanup_rqs(rqs)
        if not ok:
            await self._set_state("failed")
            if not self.stop_reason:
                self.stop_reason = "safety_abort"
        self.current = []

    async def _drain_inflight(self) -> None:
        for _ in range(100):
            if self.inflight_answers <= 0:
                return
            await asyncio.sleep(0.05)
        logger.error("v2 drain incomplete session=%s inflight=%s",
                     self.session_id, self.inflight_answers)

    async def _fire_due_hints(self, rqs: list[RuntimeQuestion]) -> None:
        """Запланированные подсказки: сервер публикует их в момент
        offset от publish receipt соответствующего вопроса."""
        if self.renderer is None:
            return
        now = self._mono()
        for rq in rqs:
            if not rq.published or rq.closed:
                continue
            pub_mono = rq.publish_mono
            for hint in rq.plan.hints:
                if hint.index in rq.hints_fired:
                    continue
                if now < pub_mono + hint.publish_after_ms / 1000.0:
                    continue
                rq.hints_fired.add(hint.index)
                plan = c.RenderPlan(
                    question_key=rq.key, phase=c.PhaseKind.QUESTION,
                    phase_index=0, step_index=hint.index,
                    steps_total=len(rq.plan.hints),
                    items=(hint.item,),
                    idempotency_key=idempotency_key(
                        self.session_id, rq.plan.seq, rq.key,
                        f"hint{hint.index}", rq.plan.generation))
                try:
                    receipt = await self.renderer.render(RenderRequest(
                        kind="hint", plan=plan, question=rq.plan.question,
                        round_id=rq.plan.round_id,
                        generation=rq.plan.generation, assets=rq.plan.assets,
                        publish_after_ms=hint.publish_after_ms,
                        idempotency_key=plan.idempotency_key))
                    if isinstance(receipt, c.PublishReceipt):
                        try:
                            await self.v2store.record_publish(
                                session_id=self.session_id,
                                round_id=rq.plan.round_id,
                                revision_id=self.revision_id or 0,
                                question_key=rq.key, phase_kind="hint",
                                step_index=hint.index,
                                idempotency_key=plan.idempotency_key,
                                message_ids=receipt.message_ids)
                        except Exception:
                            logger.exception(
                                "v2 hint journal failed q=%s i=%s",
                                rq.key, hint.index)
                    self._emit("hint_published", question_key=rq.key,
                               index=hint.index)
                except Exception:
                    logger.exception("v2 hint publish failed q=%s i=%s",
                                     rq.key, hint.index)

    # ------------------------------------------------------- answers

    def _drain_answers(self) -> None:
        """Обработать буфер ответов: matching по открытым раундам
        группы, fencing по времени, settle через store."""
        if not self._answer_buf:
            return
        buf = list(self._answer_buf)
        self._answer_buf.clear()
        for sub in buf:
            matched_rq = self._match_round(sub)
            if matched_rq is None:
                # Ответ без совпадения по времени/раунду — отбрасываем
                # (неверные ответы движку не нужны).
                continue
            rq = matched_rq
            try:
                # asyncio.ensure_future — settle асинхронен (store +
                # restrictions); inflight счётчик для drain barrier.
                self.inflight_answers += 1
                task = asyncio.ensure_future(
                    self._settle_answer(rq, sub))
                task.add_done_callback(
                    lambda _t: setattr(self, "inflight_answers",
                                       max(0, self.inflight_answers - 1)))
            except Exception:
                self.inflight_answers = max(0, self.inflight_answers - 1)
                logger.exception("v2 answer dispatch failed")

    def _match_round(self, sub: AnswerSubmission
                     ) -> RuntimeQuestion | None:
        """Найти открытый раунд, которому адресован ответ.

        Допустимы только source in {automod, admin} (как V1: обычные
        сообщения не являются ответами — правильные блокирует AutoMod,
        admins идут silent-путём). Проверяет окно по monotonic/wall и
        совпадение AnswerSpec. Ответ до конца обязательных медиа —
        too_early (не зачитывается)."""
        if sub.source not in ANSWER_SOURCES:
            return None
        now_mono = self._mono()
        now_wall = self._wall()
        saw_too_early = False
        for rq in self.current:
            if not rq.published or not rq.db_open or rq.closed:
                continue
            if now_mono > rq.deadline_mono or now_wall > rq.deadline_wall:
                continue
            matched = match_answer_spec(rq.plan.question.answer,
                                        sub.content)
            if matched is None:
                continue
            too_early = False
            if sub.received_mono and sub.received_mono < \
                    rq.answer_open_mono:
                too_early = True
            if sub.received_wall and sub.received_wall < \
                    rq.answer_open_wall:
                too_early = True
            if too_early:
                saw_too_early = True
                continue
            return rq
        if saw_too_early:
            self._emit("answer_too_early", user_id=sub.user_id)
        return None

    async def _settle_answer(self, rq: RuntimeQuestion,
                             sub: AnswerSubmission) -> None:
        """Финальное начисление: fencing → coverage → score →
        record_answer → restriction. Запускается как task."""
        try:
            now_mono = self._mono()
            now_wall = self._wall()
            # Re-check fencing на момент обработки (не постановки).
            if rq.closed or now_mono > rq.deadline_mono or \
                    now_wall > rq.deadline_wall:
                return
            if sub.received_wall and rq.receipt is not None:
                floor = (rq.receipt.published_at_ms or 0) / 1000.0
                if floor and sub.received_wall < floor - 1.0:
                    return
            if sub.received_mono and sub.received_mono < \
                    rq.answer_open_mono:
                return
            if sub.received_wall and sub.received_wall < \
                    rq.answer_open_wall:
                return
            matched = match_answer_spec(rq.plan.question.answer,
                                        sub.content)
            if matched is None:
                return
            if sub.source == "automod" and self.gate is not None and \
                    rq.gate is not None:
                try:
                    ok = await self.gate.confirm_blocked(
                        rq.gate, user_id=sub.user_id, content=sub.content,
                        matched=matched)
                except Exception:
                    ok = True  # gate не смог подтвердить — не блокируем
                if not ok:
                    return
            # Скоринг по фактическому окну ответа.
            elapsed_ms = max(0, int((sub.received_mono
                                    - rq.answer_open_mono) * 1000))
            duration_ms = max(1, int(rq.plan.answer_span_ms))
            score = qm_engine.score_for_elapsed(
                elapsed_ms=elapsed_ms, duration_ms=duration_ms,
                max_score=self.config.max_score,
                min_score=self.config.min_score)
            row = await self.store.record_answer(
                session_id=self.session_id, round_id=rq.plan.round_id,
                user_id=sub.user_id, answer_source=sub.source,
                score=score, elapsed_ms=elapsed_ms,
                matched_answer=matched[:200],
                received_at=sub.received_wall or now_wall)
            if row is None:
                self._emit("answer_duplicate", user_id=sub.user_id,
                           question_key=rq.key)
                return
            self._emit("answer_accepted", user_id=sub.user_id,
                       question_key=rq.key, score=score,
                       source=sub.source)
            # Per-user overwrite до конца вопроса — только обычные
            # игроки (automod source); admin — silent, без ограничений.
            if sub.source == "automod" and rq.gate is not None and \
                    self.gate is not None:
                release_at = datetime.fromtimestamp(
                    rq.deadline_wall, tz=UTC)
                try:
                    await self.gate.restrict_user(
                        rq.gate, user_id=sub.user_id,
                        release_at=release_at)
                except Exception:
                    logger.exception("v2 restrict_user failed u=%s",
                                     sub.user_id)
            # Публичное компактное уведомление без пинга; admin —
            # скрытное начисление, без уведомлений.
            if sub.source != "admin":
                self.notifications.append(
                    f"⚡ <@{sub.user_id}> угадал! **+{score} очков**")
        except Exception:
            logger.exception("v2 settle_answer failed")

    def drain_notifications(self) -> list[str]:
        """Забрать накопленные публичные уведомления (adapter отправляет
        их в канал). Admin-ответы сюда не попадают."""
        out = list(self.notifications)
        self.notifications.clear()
        return out

    # ------------------------------------------------------- close/reveal

    async def _close_group(self, rqs: list[RuntimeQuestion]) -> None:
        """close → reveal → cleanup barrier. Возвращает управление
        только после подтверждённого cleanup; при сбое — state=failed
        и остановка сессии (fail closed)."""
        await self._set_state("question_closing")
        # Финальный drain перед закрытием: ответы, поступившие в
        # processing у дедлайна, ещё легитимны (received_at < deadline).
        self._drain_answers()
        await self._drain_inflight()
        # Flush уведомлений перед reveal.
        await self._flush_notifications()

        for rq in rqs:
            if rq.closed:
                continue
            rq.closed = True
            closed_by_us = await self.store.begin_round_close(
                rq.plan.round_id)
            if not closed_by_us:
                logger.info("v2 round %s already closed",
                            rq.plan.round_id)
            # Reveal: ANSWER затем EXPLANATION фазы — только после
            # закрытия окна; RenderPlan не содержит ответов до этого.
            await self._reveal(rq)
            answers = await self.store.answers_for_round(rq.plan.round_id)
            await self.store.update_round(
                rq.plan.round_id, state="result",
                result_message_id=rq.message_id)
            await self.v2store.save_playback(
                session_id=self.session_id, round_id=rq.plan.round_id,
                revision_id=self.revision_id or 0,
                question_key=rq.plan.question.question_key,
                phase_index=0, phase_kind="question",
                phase_state="done",
                published_message_id=rq.message_id,
                deadline_at=(datetime.fromtimestamp(rq.deadline_wall,
                                                    tz=UTC)
                             if rq.deadline_wall else None))
            rq.revealed = True
            self._emit("question_closed", question_key=rq.key,
                       answers=len(answers))
        await self._set_state("cleanup")
        ok = await self._cleanup_rqs(rqs)
        self.cleanup_ok = ok
        if not ok:
            await self._set_state("failed")
            if not self.stop_reason:
                self.stop_reason = "safety_abort"
            self.error = "cleanup_barrier_failed"
            return
        await self._set_state("result")
        # Промежуточный рейтинг по leaderboard_every.
        every = int(self.config.leaderboard_every or 5)
        if every > 0 and (self.rounds_done % every) == 0:
            await self._publish_leaderboard("Промежуточный рейтинг")

    async def _reveal(self, rq: RuntimeQuestion) -> None:
        """Публикация ANSWER/EXPLANATION фаз после закрытия окна —
        по шагам ``phase_steps`` каждой фазы. ANSWER-план несёт
        ``reveal`` (фазовый leak guard contracts), QUESTION/EXPLANATION
        — reveal=None. Best-effort: сбой reveal не блокирует cleanup
        barrier, но фиксируется в playback.last_error."""
        if self.renderer is None:
            return
        q = rq.plan.question
        for phase in (c.PhaseKind.ANSWER, c.PhaseKind.EXPLANATION):
            target = q.phase(phase)
            if target is None:
                continue  # фазы нет — нормально
            try:
                steps = c.phase_steps(target)
            except Exception:
                steps = ()
            for step_index in range(len(steps)):
                try:
                    plan = c.build_render_plan(
                        q, phase, step_index=step_index,
                        idempotency_key=idempotency_key(
                            self.session_id, rq.plan.seq, rq.key,
                            phase.value, rq.plan.generation,
                            step_index))
                    receipt = await self.renderer.render(RenderRequest(
                        kind="phase", plan=plan, question=q,
                        round_id=rq.plan.round_id,
                        generation=rq.plan.generation, assets=rq.plan.assets,
                        is_reveal=True,
                        idempotency_key=plan.idempotency_key))
                    if isinstance(receipt, c.PublishReceipt):
                        self._verify_receipt(receipt, rq.plan,
                                             phase.value, step_index)
                        await self._record_publish(
                            rq, phase.value, step_index, plan, receipt)
                except c.UnsupportedScenario:
                    break  # фаза невыразима — переходим к следующей
                except Exception as e:
                    logger.exception("v2 reveal failed q=%s phase=%s "
                                     "step=%s", rq.key, phase.value,
                                     step_index)
                    try:
                        await self.v2store.save_playback(
                            session_id=self.session_id,
                            round_id=rq.plan.round_id,
                            revision_id=self.revision_id or 0,
                            question_key=rq.key, phase_index=0,
                            phase_kind=phase.value, phase_state="failed",
                            last_error=(f"reveal:{type(e).__name__}"
                                        f":step{step_index}"))
                    except Exception:
                        pass
                    break

    # ------------------------------------------------------- cleanup

    async def _cleanup_rqs(self, rqs: list[RuntimeQuestion]) -> bool:
        """Cleanup barrier для группы: gate.close_round (подтверждённое
        снятие AutoMod+restrictions) + slowmode restore. ok=False —
        обязательства остаются в ledger (watchdog/emergency)."""
        ok = True
        for rq in rqs:
            if rq.gate is not None and self.gate is not None:
                try:
                    report = await self.gate.close_round(rq.gate)
                    if not report.ok:
                        ok = False
                        self._emit("gate_close_failed",
                                   question_key=rq.key,
                                   detail=report.detail)
                except Exception as e:
                    ok = False
                    self._emit("gate_close_error", question_key=rq.key,
                               error=str(e)[:200])
        if self._slowmode_saved:
            if self.channel_control is not None:
                restored = await self.channel_control.restore_slowmode(
                    self._slowmode_original)
            else:
                restored = False
            if restored:
                self._slowmode_saved = False
                self._slowmode_original = None
                try:
                    await self.store.update_session(
                        self.session_id, slowmode_original=None)
                except Exception:
                    pass
            else:
                ok = False
                self._emit("slowmode_restore_failed")
        return ok

    async def _cleanup_partial(self, rqs: list[RuntimeQuestion]) -> bool:
        """Cleanup для prepare/publish-части: gate ещё мог быть открыт,
        publish не подтверждён — очков нет по построению."""
        return await self._cleanup_rqs(rqs)

    async def _abort_unpublished(self,
                                 rqs: list[RuntimeQuestion],
                                 cleanup: bool = True) -> None:
        """После publish/prepare-ошибки: подтверждённо опубликованные
        вопросы завершаем коротким reveal, остальные — cancelled.
        ``cleanup=False`` — gate/slowmode уже сняты вызывающим.
        Используется только когда cleanup barrier пройден."""
        for rq in rqs:
            if rq.receipt is not None:
                # Опубликован, но окно не открывалось — раскрываем
                # ответ сразу и закрываем без очков.
                rq.closed = True
                try:
                    await self._reveal(rq)
                except Exception:
                    pass
                try:
                    await self.store.update_round(
                        rq.plan.round_id, state="result",
                        closed_at=datetime.now(UTC))
                    await self.v2store.save_playback(
                        session_id=self.session_id,
                        round_id=rq.plan.round_id,
                        revision_id=self.revision_id or 0,
                        question_key=rq.key, phase_index=0,
                        phase_kind="question", phase_state="done",
                        published_message_id=rq.message_id,
                        last_error="publish_partial_abort")
                except Exception:
                    pass
            else:
                rq.closed = True
                try:
                    await self.store.update_round(
                        rq.plan.round_id, state="cancelled",
                        closed_at=datetime.now(UTC))
                    await self.v2store.save_playback(
                        session_id=self.session_id,
                        round_id=rq.plan.round_id,
                        revision_id=self.revision_id or 0,
                        question_key=rq.key, phase_index=0,
                        phase_kind="question", phase_state="failed",
                        last_error="unpublished")
                except Exception:
                    pass
        if cleanup:
            await self._cleanup_rqs(rqs)
        self.current = []

    async def _cleanup_all(self, publish_result: bool = False) -> None:
        """Глобальный cleanup при stop/cancel/fail — все текущие."""
        rqs = list(self.current)
        self.current = []
        if rqs:
            await self._cleanup_rqs(rqs)

    # ------------------------------------------------------- misc loop

    async def _intermission(self) -> None:
        """15с (10–15) свободного общения — только после подтверждённого
        cleanup. Прерывается pause/stop."""
        await self._set_state("intermission")
        if self.renderer is not None:
            try:
                await self.renderer.render(RenderRequest(
                    kind="notice",
                    text=f"Чат открыт. Следующий вопрос через "
                         f"{self.config.pause_seconds} секунд."))
            except Exception:
                logger.exception("v2 intermission notice failed")
        secs = int(self.config.pause_seconds)
        deadline = self._mono() + secs
        while self._mono() < deadline:
            if self.stop_event.is_set():
                return
            if not self.pause_event.is_set():
                if not await self._pause_gate():
                    return
                continue
            self._drain_answers()
            await self._fire_due_hints(self.current)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=0.2)
            except TimeoutError:
                pass

    async def _flush_notifications(self) -> None:
        notes = self.drain_notifications()
        if not notes or self.renderer is None:
            return
        try:
            await self.renderer.render(RenderRequest(
                kind="notice", text="\n".join(notes[:20])))
        except Exception:
            logger.exception("v2 notify flush failed")

    async def _publish_leaderboard(self, title: str) -> None:
        try:
            rows = await self.store.session_scores(self.session_id)
        except Exception:
            logger.exception("v2 leaderboard scores failed")
            return
        if not rows or self.renderer is None:
            return
        lines = [f"{i + 1}. <@{int(r['user_id'])}> — "
                 f"{int(r['total_score'])} очков"
                 for i, r in enumerate(rows[:10])]
        try:
            await self.renderer.render(RenderRequest(
                kind="leaderboard",
                text=f"🏆 **{title}**\n" + "\n".join(lines),
                info={"rows": [dict(r) for r in rows[:50]]}))
        except Exception:
            logger.exception("v2 leaderboard render failed")

    # ------------------------------------------------------- finalize

    async def _finalize(self, cancelled: bool) -> None:
        """Финальный рейтинг + призовые + stats — та же экономика и
        идемпотентность, что и V1 (grant_key, stats_applied,
        finalize_session_state)."""
        if self.finalized:
            return
        self.finalized = True
        try:
            session = await self.store.get_session(self.session_id)
        except Exception:
            session = None
        if session is None:
            return
        if session.get("state") == "failed" or \
                session.get("finalized_at") is not None:
            return
        no_payout = cancelled or self.state == "failed" or (
            self.stop_reason in {"owner_cancel", "safety_abort",
                                 "runtime_failure"})
        if no_payout:
            try:
                await self.store.finalize_session_state(
                    self.session_id, cancelled=True)
            except Exception:
                logger.exception("v2 finalize cancelled failed")
            return
        rows = await self.store.session_scores(self.session_id)
        prize = int(session.get("prize_pool") or 0)
        if self.renderer is not None and rows:
            if prize > 0:
                cfg = session.get("config") or {}
                if isinstance(cfg, str):
                    try:
                        cfg = json.loads(cfg)
                    except Exception:
                        cfg = {}
                shares = [0.5, 0.3, 0.2]
                raw = cfg.get("prize_shares") if isinstance(cfg, dict) \
                    else None
                if isinstance(raw, (list, tuple)) and raw:
                    try:
                        shares = [max(0.0, float(x)) for x in raw][:3]
                    except Exception:
                        shares = [0.5, 0.3, 0.2]
                total_w = sum(shares) or 1.0
                shares = [s / total_w for s in shares]
                amounts = [int(prize * s) for s in shares[:len(rows)]]
                if amounts:
                    amounts[0] += prize - sum(amounts)
                for i, amount in enumerate(amounts):
                    if amount <= 0:
                        continue
                    uid = int(rows[i]["user_id"])
                    await self.store.record_reward(
                        grant_key=f"quiz:{self.session_id}:{uid}",
                        session_id=self.session_id,
                        guild_id=self.guild_id, user_id=uid,
                        amount=amount, rank=i + 1)
            lines = [f"{i + 1}. <@{int(r['user_id'])}> — "
                     f"{int(r['total_score'])}"
                     for i, r in enumerate(rows[:10])]
            try:
                await self.renderer.render(RenderRequest(
                    kind="leaderboard",
                    text="🏁 **Quiz Time — финальный рейтинг**\n"
                         + "\n".join(lines)
                         + f"\nПризовой фонд: `{prize}`",
                    info={"prize": prize}))
            except Exception:
                logger.exception("v2 final leaderboard failed")
        if rows:
            try:
                await self.store.apply_session_stats(
                    self.session_id, self.guild_id, rows)
            except Exception:
                logger.exception("v2 apply_session_stats failed")
        try:
            await self.store.finalize_session_state(
                self.session_id, cancelled=False)
        except Exception:
            logger.exception("v2 finalize_session_state failed")

    async def _notify_owner_failure(self, exc: BaseException) -> None:
        logger.error("v2 session %s failed: %s", self.session_id, exc)


# ------------------------------------------------------- recovery


async def recover_session(session_id: str, *,
                          store: Any = None,
                          v2store: Any = None) -> dict[str, Any]:
    """Restart recovery для прерванной V2-сессии (fail closed).

    - playback-строки в ``publishing``/``published`` помечаются
      ``failed`` (in-flight вопрос не воспроизводится повторно —
      недопоказанный вопрос не считается использованным корректно,
      а показанный уже имеет 'done');
    - quiz_rounds в не-терминальных состояниях → ``cancelled``;
    - answers, записанные до падения, сохраняются (они легитимны —
      record_answer уже применил deadline/duplicate guards);
    - сессия в терминал: ``finished`` без finalized_at финализируется
      идемпотентно через ``finalize_session_state`` путь стора
      (rewards по grant_key, stats по stats_applied); незавершённые —
      cancelled без выплат.

    Возвращает отчёт для диагностики. Реальные ограничения канала
    (restrictions/automod/slowmode) добивает существующий watchdog и
    ``_emergency_cleanup`` — движок их не дублирует.
    """
    store = store if store is not None else quiz_time_store
    v2store = v2store if v2store is not None else QuizTimeV2Store()
    report: dict[str, Any] = {"session_id": session_id,
                              "playback_failed": 0, "rounds_cancelled": 0,
                              "publishes": 0, "finalized": False}
    session = await store.get_session(session_id)
    if session is None:
        report["error"] = "session_not_found"
        return report
    state = str(session.get("state") or "")

    # 1) Playback: незавершённые фазы → failed (не 'done', не повторяем).
    try:
        rows = await v2store.playback_for_session(session_id)
    except Exception:
        rows = []
        logger.exception("v2 recovery playback read failed %s",
                         session_id)
    for row in rows:
        if str(row.get("phase_state")) in {"publishing", "published"}:
            try:
                await v2store.save_playback(
                    session_id=session_id,
                    round_id=row["round_id"],
                    revision_id=int(row.get("revision_id") or 0),
                    question_key=str(row.get("question_key") or ""),
                    phase_index=int(row.get("phase_index") or 0),
                    phase_kind=str(row.get("phase_kind") or "question"),
                    phase_state="failed",
                    last_error="engine_restart")
                report["playback_failed"] += 1
            except Exception:
                logger.exception("v2 recovery playback mark failed")

    # 1b) Publish journal: durable per-step записи — диагностика
    # (first-receipt-wins гарантирует, что повторный publish шага
    # не дублирует сообщения при resume-путях).
    try:
        list_pub = getattr(v2store, "list_publishes", None)
        if list_pub is not None:
            pubs = await list_pub(session_id)
            report["publishes"] = len(pubs or [])
    except Exception:
        logger.exception("v2 recovery journal read failed %s",
                         session_id)

    # 2) Rounds: незакрытые → cancelled (begin_round_close/annul семантика
    # сохраняется — answers уже записанные не трогаем).
    try:
        rounds = await store.session_rounds(session_id)
    except Exception:
        rounds = []
    for r in rounds:
        st = str(r.get("state") or "")
        if st in {"prepared", "question_open", "closing", "cleanup",
                  "result"}:
            try:
                if st == "question_open":
                    await store.begin_round_close(str(r["id"]))
                await store.update_round(
                    str(r["id"]), state="cancelled",
                    closed_at=datetime.now(UTC))
                report["rounds_cancelled"] += 1
            except Exception:
                logger.exception("v2 recovery round cancel failed %s",
                                 r.get("id"))

    # 3) Session finalize: finished → идемпотентная финализация
    # (награды/статы — существующая экономика); остальные → cancelled.
    if state == "finished" and session.get("finalized_at") is None:
        # Награды/статистика — через тот же код, что и V1 recovery:
        # prizes по grant_key идемпотентны, stats — stats_applied.
        try:
            rows_scores = await store.session_scores(session_id)
            prize = int(session.get("prize_pool") or 0)
            cfg = session.get("config") or {}
            if isinstance(cfg, str):
                try:
                    cfg = json.loads(cfg)
                except Exception:
                    cfg = {}
            if prize > 0 and rows_scores:
                shares = [0.5, 0.3, 0.2]
                raw = cfg.get("prize_shares") if isinstance(cfg, dict) \
                    else None
                if isinstance(raw, (list, tuple)) and raw:
                    try:
                        shares = [max(0.0, float(x)) for x in raw][:3]
                    except Exception:
                        shares = [0.5, 0.3, 0.2]
                tw = sum(shares) or 1.0
                shares = [s / tw for s in shares]
                amounts = [int(prize * s) for s in shares[:len(rows_scores)]]
                if amounts:
                    amounts[0] += prize - sum(amounts)
                for i, amount in enumerate(amounts):
                    if amount <= 0:
                        continue
                    uid = int(rows_scores[i]["user_id"])
                    await store.record_reward(
                        grant_key=f"quiz:{session_id}:{uid}",
                        session_id=session_id,
                        guild_id=int(session["guild_id"]),
                        user_id=uid, amount=amount, rank=i + 1)
            if rows_scores:
                await store.apply_session_stats(
                    session_id, int(session["guild_id"]), rows_scores)
            await store.finalize_session_state(session_id,
                                               cancelled=False)
            report["finalized"] = True
        except Exception:
            logger.exception("v2 recovery finalize failed %s",
                             session_id)
    elif state not in {"finished", "cancelled", "failed"}:
        try:
            await store.finalize_session_state(session_id,
                                               cancelled=True)
            report["finalized"] = True
        except Exception:
            logger.exception("v2 recovery cancel finalize failed %s",
                             session_id)
    return report
