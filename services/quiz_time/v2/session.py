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

Media window (§6.5–6.6, §12.4 — утверждено, финальный контракт):

- ``playback_ms`` — сумма длительностей обязательных последовательных
  этапов QUESTION-фазы (``wait_for_finish`` items; внутри parallel
  group берётся max). Фоновые/необязательные элементы не учитываются.
- ``window_ms = max(configured_ms, playback_ms + media_buffer_ms)``,
  cap ``max_window_ms`` (default 180с, owner-configurable). Превышение —
  explicit ``window_exceeded``, вопрос НЕ считается использованным
  и не обрезается.
- **Один активный вопрос на чат** (§6.11/§12.5): ``parallel_group``
  группирует только items ОДНОГО вопроса; несколько QuestionIR
  одновременно не планируются и не запускаются.
- **Playable admission** (§12.1–12.3): только ``AnswerKind`` из
  ``contracts.PLAYABLE_ANSWER_KINDS`` (aliases free-text; composite —
  только как свободный текст). NumericRule/choice/специальные
  composite — ``answer_kind_not_playable``; канонические reason
  codes — ``contracts.R_*``.
- **Timeline** (§12.4): обязательные QUESTION-шаги публикуются
  последовательно с реальными задержками/длительностями; окно
  ответов открывается в момент подтверждённой публикации
  ПОСЛЕДНЕГО обязательного шага: ``open_*`` = receipt последнего
  mandatory-шага, ``deadline_*`` = open + window_ms. Ответы,
  полученные раньше open (во время playback), принимаются по
  умолчанию и скорятся с elapsed=0 (максимум — скорость важнее,
  P0.2); ``require_full_playback`` отклоняет их (accept=open).
- Scheduled hints — только внутри answer window (не раньше open,
  не позже deadline), offset от publish receipt первого шага.
- Скоринг нормализуется на фактическое окно ответа
  ``answer_span_ms = window_ms``; длительность медиа входит в
  формулу окна ровно один раз (double counting исключён — ANSWER/
  EXPLANATION/background/replic в окно не входят).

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
from storage.db import get_pool
from storage.quiz_time_store import quiz_time_store
from storage.quiz_time_v2_store import QuizTimeV2Store
from utils.design.emojis import em

logger = logging.getLogger(__name__)

# ------------------------------------------------------------ constants

BUFFER_AFTER_MEDIA_MS = 10_000      # §6.6: playback_duration + 10с
DEFAULT_MAX_WINDOW_MS = 180_000     # §6.6: default maximum window 180с
PAUSE_MIN_S = 5
PAUSE_MAX_S = 120
DEFAULT_PAUSE_S = 10
# Consecutive publish failures до безопасной остановки сессии.
PUBLISH_FAIL_BREAKER = 2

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
    (Agent 02); engine передаёт только ключ/путь/метаданные.

    ``prepared_path`` — производный файл Agent 02 (пусто →
    ``storage_path``). ``actual_duration_ms`` — фактическая
    длительность prepared media по probe Agent 02, если известна:
    используется для реального sequential playback вместо
    декларативного ``ContentItem.duration_ms``."""

    asset_key: str
    kind: str = "image"
    storage_path: str = ""
    prepared_path: str = ""
    mime: str = ""
    source_ref: str = ""
    size: int = 0
    actual_duration_ms: int | None = None


@dataclass(frozen=True)
class RenderContext:
    """Публичный контекст отображения — зеркало ``render.RenderContext``
    Agent 03 (структурная совместимость, без импорта).

    Содержит ТОЛЬКО публичные display-метаданные: номер вопроса,
    оригинальные имена темы/раунда, generation fence, idempotency key
    и дедлайн таймера. ``QuestionIR``/``AnswerSpec``/showman-метаданные
    сюда не попадают (P0.3). Идентификаторы сессии/раунда — в
    ``extra`` (нужны только для журнала, не для отображения)."""

    question_number: int = 0
    total_questions: int = 0
    theme_name: str = ""
    round_name: str = ""
    max_points: int = 1000
    generation: int = 0
    idempotency_key: str = ""
    deadline_ts: float | None = None
    show_instructions: bool = True
    accent_color: int = 0x3498DB
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RenderRequest:
    """Универсальный запрос к renderer'у (public boundary).

    ``kind``:
    - ``announcement`` / ``notice`` / ``leaderboard`` / ``result`` —
      текстовые сообщения сессии (``text`` + ``info``);
    - ``phase`` — публикация RenderPlan ОДНОГО шага (QUESTION до
      дедлайна; ANSWER/EXPLANATION только на reveal);
    - ``hint`` — серверная подсказка QUESTION-фазы, публикуемая по
      времени (``publish_after_ms`` — offset от publish receipt).

    Никогда не содержит ``QuestionIR``/``AnswerSpec``: план уже
    публичен по построению (leak guard), ``media`` — только assets,
    реально используемые items текущего плана/шага."""

    kind: str
    plan: c.RenderPlan | None = None
    context: RenderContext | None = None
    media: tuple[AssetRef, ...] = ()
    text: str = ""
    info: dict[str, Any] = field(default_factory=dict)
    publish_after_ms: int | None = None
    idempotency_key: str = ""


@runtime_checkable
class PhaseRenderer(Protocol):
    """Agent 03 seam: RenderPlan -> Discord. Обязан возвращать
    ``PublishReceipt`` для kind in {phase, hint} и любое сообщение
    для announcement/notice/leaderboard/result. Никогда не получает
    AnswerSpec/правильные ответы/полный QuestionIR."""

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
    # AutoMod propagation settle: пауза между активацией gate
    # (create_rule) и публикацией вопроса — НЕ часть answer window.
    gate_settle_ms: int = 2000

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
            gate_settle_ms=int(d.get("gate_settle_ms", 2000)),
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
    # P0.6 — иммутабельная привязка раунда к pack/revision
    # (question_pins; None -> fallback на engine-level pack/rev).
    pack_id: int | None = None
    revision_id: int | None = None
    # P0.2 — явный opt-in «ответы только после обязательных этапов».
    require_full_playback: bool = False

    @property
    def usable(self) -> bool:
        return self.skipped_reason is None


@dataclass
class QuestionGroup:
    """Один вопрос одной группы. §6.11/§12.5: один активный вопрос
    на чат — группа всегда содержит ровно один QuestionPlan;
    ``parallel_group`` — только items внутри вопроса. Несколько
    QuestionIR одновременно не планируются."""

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


def _asset_duration_ms(item: c.ContentItem,
                       by_key: dict[str, AssetRef]) -> int:
    """Эффективная длительность элемента: фактическая длительность
    prepared media (probe Agent 02, ``AssetRef.actual_duration_ms``)
    имеет приоритет над декларативным ``item.duration_ms``."""
    if item.asset_key:
        ref = by_key.get(item.asset_key)
        if ref is not None and ref.actual_duration_ms:
            return int(ref.actual_duration_ms)
    return int(item.duration_ms or 0)


SEQ_GROUP_PREFIX = "__seq"
# Кадр sequential-image композиции без явной duration_ms.
SEQ_FRAME_DEFAULT_MS = 2000


def _message_duration_ms(
        items: tuple[c.ContentItem, ...],
        by_key: dict[str, AssetRef] | None = None) -> int:
    """Длительность единого сообщения: max по обычным обязательным
    элементам и по сумме длительностей каждой __seq группы
    (sequential media компонуется в один файл — сумма member-
    длительностей ≈ длительность композиции)."""
    assets = by_key or {}
    best = 0
    seq_groups: dict[str, list[c.ContentItem]] = {}
    for it in items:
        if not it.wait_for_finish:
            continue
        g = it.parallel_group or ""
        if g.startswith(SEQ_GROUP_PREFIX):
            seq_groups.setdefault(g, []).append(it)
        else:
            best = max(best, _asset_duration_ms(it, assets))
    for members in seq_groups.values():
        total = 0
        for m in members:
            d = _asset_duration_ms(m, assets)
            total += d if d > 0 else SEQ_FRAME_DEFAULT_MS
        best = max(best, total)
    return best


def _stage_duration(items: tuple[c.ContentItem, ...],
                    by_key: dict[str, AssetRef] | None = None
                    ) -> int:
    """Длительность этапа = max duration_ms обязательных элементов
    (``wait_for_finish``). Необязательные/фоновые элементы не продлевают
    окно; элементы без duration_ms считаются мгновенными (text)."""
    assets = by_key or {}
    best = 0
    for it in items:
        if not it.wait_for_finish:
            continue
        best = max(best, _asset_duration_ms(it, assets))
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


def plan_stages(question: c.QuestionIR,
                assets: dict[str, AssetRef] | None = None
                ) -> tuple[StagePlan, ...]:
    """Разбить QUESTION-фазу на последовательные этапы.

    Элементы с одинаковым ``parallel_group`` (идущие подряд) образуют
    один параллельный этап; элемент без группы — отдельный
    последовательный этап. Порядок исходный, без перестановок.
    Отложенные подсказки (``publish_after_ms``) в playback не входят —
    они публикуются сервером во время окна ответов.
    ``assets`` — prepared AssetRef по asset_key: фактическая длительность
    media (Agent 02 probe) переопределяет декларативную.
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
    by_key = dict(assets) if assets else {}
    # Single-message модель: вся QUESTION-фаза — один показ в одном
    # сообщении. Длительность = max(обычные обязательные элементы,
    # суммарная длительность каждой __seq последовательной группы) —
    # seq-медиа компонуется в один файл и играется последовательно
    # внутри сообщения, остальное — одновременно.
    return (StagePlan(
        index=0, items=items, parallel_group=None,
        duration_ms=_message_duration_ms(items, by_key)),)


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


def playback_ms_for(question: c.QuestionIR,
                    assets: dict[str, AssetRef] | None = None) -> int:
    """Сумма длительностей обязательных последовательных этапов."""
    return sum(s.duration_ms for s in plan_stages(question, assets))


def answer_span_ms(window_ms: int) -> int:
    """Фактическое окно ответов = ``window_ms`` (§12.4): окно
    открывается на последнем обязательном QUESTION-шаге и длится
    ``window_ms`` — формула §6.6 уже учитывает playback ровно один
    раз (``playback + buffer``), повторное вычитание было бы двойным
    учётом в обратную сторону."""
    return max(0, int(window_ms))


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

    Только playable kinds (§12.1): aliases — сами aliases;
    composite — склеенная строка (части идут подряд) + части для
    coverage. Прочие kinds не playable → пустое покрытие (вопрос
    отсекается планом раньше)."""
    if spec.kind not in c.PLAYABLE_ANSWER_KINDS:
        return ()
    if spec.kind == c.AnswerKind.COMPOSITE:
        joined = "".join(spec.composite).strip()
        return (joined,) if joined else ()
    return tuple(a for a in spec.aliases if a.strip())


def match_answer_spec(spec: c.AnswerSpec, text: str) -> str | None:
    """Сопоставить сообщение с AnswerSpec. Возвращает канонический
    matched_answer (для ``quiz_answers.matched_answer``) или None.

    Единая семантика с Agent 05: только playable kinds
    (``PLAYABLE_ANSWER_KINDS``) и ровно то покрытие, что уходит в
    gate — accepted answers НЕ расширяются за пределы AutoMod
    coverage. Прочие kinds → None (вопрос не playable, до matching
    не доходит).

    - ALIASES: ``engine.answer_matches`` (нормализация RU/KZ->LAT,
      ё/е, пунктуация, однозначность, negation/enumeration guard).
      Plain numeric text — обычные aliases-строки.
    - COMPOSITE: свободный текст — все части должны встретиться
      в исходном порядке (subsequence по нормализованным словам);
      ответ = склейка частей. Специальные composite-правила не
      поддерживаются и не матчатся.
    """
    if not text or spec is None:
        return None
    if spec.kind not in c.PLAYABLE_ANSWER_KINDS:
        return None
    # wm-2 answer contract (V2-only flag): matching runs the SAME
    # compiled artifact that AutoMod coverage was built from —
    # ``build_answer_coverage`` returns those exact patterns, so the
    # engine gate and the hide gate cannot drift apart.
    from services.quiz_time.v2 import automod as _AM
    if _AM.answer_contract_mode() == "wm-2":
        return _AM.wm2_match_answer(spec, text)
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


def _requires_full_playback(q: c.QuestionIR) -> bool:
    """Явный opt-in сценария «ответы только после обязательных
    этапов» (P0.2): ``answer_opens_after_playback`` /
    ``require_full_playback`` в extra вопроса, фазы или любого
    item.options/extra. По умолчанию False — ответы принимаются
    сразу после подтверждённой публикации (скорость важнее)."""
    truthy = {"1", "true", "yes", "on"}

    def _flag(d: dict[str, Any] | None) -> bool:
        if not d:
            return False
        for k in ("answer_opens_after_playback", "require_full_playback"):
            v = d.get(k)
            if v is True or (isinstance(v, str)
                             and v.strip().lower() in truthy):
                return True
        return False

    if _flag(getattr(q, "extra", None)):
        return True
    for ph in getattr(q, "phases", ()) or ():
        if _flag(getattr(ph, "extra", None)):
            return True
        for it in getattr(ph, "items", ()) or ():
            if _flag(getattr(it, "options", None)) or \
                    _flag(getattr(it, "extra", None)):
                return True
    return False


def build_session_plan(
    questions: list[c.QuestionIR],
    *,
    config: V2SessionConfig,
    assets: dict[str, c.AssetManifestEntry] | None = None,
    generation: int = 1,
    question_pins: dict[str, tuple[int, int]] | None = None,
) -> SessionPlan:
    """Построить SessionPlan из QuestionIR (server-side, с ответами).

    - фильтрует status!=active (skip reason ``question_{status}``);
    - проверяет playable: QUESTION-фаза, playable AnswerSpec
      (``PLAYABLE_ANSWER_KINDS``), assets stored, window <= cap —
      иначе skipped_reason с каноническим ``R_*`` кодом (вопрос не
      потребляется);
    - **один активный вопрос на чат** (§6.11/§12.5): каждый
      QuestionIR — отдельная последовательная группа; одновременные
      вопросы/раунды не планируются;
    - ``question_pins`` — question_key -> (pack_id, revision_id)
      иммутабельная привязка раунда (P0.6, multi-pack).
    """
    asset_map = dict(assets or {})
    plan = SessionPlan(groups=[], assets=asset_map)
    for seq, q in enumerate(questions, start=1):
        pin = (question_pins or {}).get(q.question_key)
        qp = _plan_question(q, seq=seq, generation=generation,
                            config=config, assets=asset_map,
                            pin=pin)
        plan.groups.append(QuestionGroup(questions=[qp]))
    return plan


def _plan_question(q: c.QuestionIR, *, seq: int, generation: int,
                   config: V2SessionConfig,
                   assets: dict[str, c.AssetManifestEntry],
                   pin: tuple[int, int] | None = None
                   ) -> QuestionPlan:
    qp = QuestionPlan(question=q, round_id=str(uuid.uuid4()), seq=seq,
                      generation=generation)
    if pin is not None:
        qp.pack_id, qp.revision_id = pin
    if q.status != "active":
        qp.skipped_reason = f"question_{q.status}"
        return qp
    if q.phase(c.PhaseKind.QUESTION) is None:
        qp.skipped_reason = c.R_MISSING_PHASE
        return qp
    # Playable admission (§12.1–12.3): только AnswerKind из
    # PLAYABLE_ANSWER_KINDS (aliases free-text; composite — только
    # как свободный текст). NumericRule/choice/специальные composite
    # исключены — IR сохраняется для diagnostics, но в игру не идёт.
    spec = q.answer
    if spec is None or spec.kind not in c.PLAYABLE_ANSWER_KINDS:
        qp.skipped_reason = c.R_ANSWER_KIND_NOT_PLAYABLE
        return qp
    accepted = accepted_answer_strings(spec)
    if not accepted:
        qp.skipped_reason = c.R_EMPTY_ANSWER
        return qp
    if not c.answer_display_text(spec).strip():
        # Обязательный reveal без контента невозможен — вопрос
        # не потребляем (reveal-only step не скрывает ошибку).
        qp.skipped_reason = c.R_EMPTY_ANSWER
        return qp
    # Assets: каждый обязательный asset_key обязан быть stored.
    def _ref(entry: c.AssetManifestEntry) -> AssetRef:
        extra = getattr(entry, "extra", None) or {}
        actual = extra.get("actual_duration_ms") or extra.get(
            "duration_ms")
        try:
            actual_ms = int(actual) if actual else None
        except (TypeError, ValueError):
            actual_ms = None
        return AssetRef(
            asset_key=entry.key, kind=entry.kind.value,
            storage_path=entry.storage_path,
            prepared_path=entry.prepared_path,
            mime=entry.mime, source_ref=entry.source_ref,
            size=entry.size, actual_duration_ms=actual_ms)

    refs: list[AssetRef] = []
    for key in q.media_asset_keys:
        entry = assets.get(key)
        if entry is None or entry.status != c.AssetStatus.STORED:
            qp.skipped_reason = c.R_ASSET_NOT_READY
            return qp
        refs.append(_ref(entry))
    # Также собираем asset_key из items фазы (могут быть не в
    # media_asset_keys — покрываем оба источника).
    seen = {r.asset_key for r in refs}
    phase = q.phase(c.PhaseKind.QUESTION)
    for it in (phase.items if phase else ()):
        if it.asset_key and it.asset_key not in seen:
            entry = assets.get(it.asset_key)
            if entry is None or entry.status != c.AssetStatus.STORED:
                qp.skipped_reason = c.R_ASSET_NOT_READY
                return qp
            refs.append(_ref(entry))
            seen.add(it.asset_key)
    # Single-message UX gate: контент, не влезающий в одно
    # Discord-сообщение без потери смысла, исключается ДО publish
    # (иначе PreflightFailed на renderer'е ушёл бы в breaker).
    try:
        from services.quiz_time.v2 import preflight as _pf
        _, ux_violation = _pf._ux_playback_eval(q)
    except Exception:  # preflight недоступен: не блокируем план
        ux_violation = ""
    if ux_violation:
        qp.skipped_reason = ux_violation
        return qp
    ref_map = {r.asset_key: r for r in refs}
    stages = plan_stages(q, ref_map)
    if not stages:
        # Нет публикуемых шагов QUESTION-фазы (пусто или только
        # отложенные hints) — вопросу нечего показывать.
        qp.skipped_reason = c.R_EMPTY_PHASE
        return qp
    playback = sum(s.duration_ms for s in stages)
    try:
        window = compute_window_ms(config, playback)
    except WindowExceeded:
        qp.skipped_reason = c.R_WINDOW_EXCEEDED
        return qp
    # AutoMod coverage = ровно accepted answers playable spec'а
    # (для composite — части + склейка); gate без покрытия —
    # fail closed на open_round (Agent 05).
    coverage_answers = list(accepted)
    if spec.kind == c.AnswerKind.COMPOSITE:
        coverage_answers = list(spec.composite) + coverage_answers
    qp.stages = stages
    qp.playback_ms = playback
    qp.window_ms = window
    # §12.4: окно ответов = window_ms от последнего обязательного
    # QUESTION-шага — формула уже содержит playback один раз.
    qp.answer_span_ms = answer_span_ms(window)
    qp.hints = scheduled_hints(q)
    qp.public_question = public_question(
        q, {h.index for h in qp.hints})
    qp.assets = tuple(refs)
    qp.accepted_answers = tuple(dict.fromkeys(coverage_answers))
    qp.require_full_playback = _requires_full_playback(q)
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
    """Runtime-состояние одного QuestionPlan (один активный вопрос
    на чат — §6.11/§12.5).

    Якоря времени (§12.4):
    - ``publish_*`` — t0: подтверждённая публикация ПЕРВОГО шага
      (anti-stale fencing + база offset для hints);
    - ``open_*`` — подтверждённая публикация ПОСЛЕДНЕГО обязательного
      (``wait_for_finish``) QUESTION-шага = момент открытия окна
      ответов и якорь скоринга;
    - ``deadline_*`` = open + window_ms;
    - ``accept_*`` — момент открытия приёма (= publish_* по
      умолчанию, чтобы speed-ответы не терялись; для
      ``require_full_playback`` — = open_*)."""

    plan: QuestionPlan
    gate: GateHandle | None = None
    receipt: c.PublishReceipt | None = None
    message_id: int | None = None
    # ``publish_*`` — t0: момент подтверждённой публикации ПЕРВОГО
    # шага вопроса (anti-stale fencing, база hint offsets).
    # ``open_*`` — момент подтверждённой публикации ПОСЛЕДНЕГО
    # обязательного шага: открытие окна ответов, якорь дедлайна
    # и скоринга (§12.4).
    # ``accept_*`` — приём ответов (= publish_* по умолчанию;
    # для require_full_playback — = open_*).
    publish_wall: float = 0.0
    publish_mono: float = 0.0
    open_wall: float = 0.0
    open_mono: float = 0.0
    accept_wall: float = 0.0
    accept_mono: float = 0.0
    deadline_wall: float = 0.0
    deadline_mono: float = 0.0
    published: bool = False
    db_open: bool = False
    closed: bool = False
    hints_fired: set[int] = field(default_factory=set)
    revealed: bool = False

    @property
    def answer_open_mono(self) -> float:
        """Монотонный якорь скоринга (окончание playback)."""
        return self.open_mono or self.publish_mono

    @property
    def answer_open_wall(self) -> float:
        return self.open_wall or self.publish_wall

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
        selection: Any = None,
        block_source: Any = None,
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
        # Agent 09 selection runtime (feature-flagged host wiring);
        # None → legacy behavior, zero overhead.
        self.selection = selection
        # V3 vote mode: incremental block source (None → frozen plan).
        self.block_source = block_source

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
        self._inflight: set[asyncio.Task] = set()
        self._gate_breach = False
        self._unresolved_cleanup: list[RuntimeQuestion] = []
        self._durable_obligations: list[str] = []
        self.notifications: deque[str] = deque(maxlen=200)
        self.skipped: list[dict[str, str]] = []
        self._seq_counter = 0
        self._slowmode_original: int | None = None
        self._slowmode_saved = False
        # Periodic channel-permission reconciliation task (active
        # only while session permissions obligation exists).
        self._perms_reconcile_task: asyncio.Task | None = None
        # Publication circuit breaker: подряд идущие publish-сбои —
        # системная ошибка (Discord/renderer), а не «плохой вопрос».
        # После порога сессия безопасно останавливается вместо сжигания
        # всего списка вопросов (live E2E: generation=0 ломал КАЖДЫЙ
        # publish, цикл молча прожигал все 10 вопросов).
        self._publish_fail_streak = 0
        # Diagnostic shadow matcher: (round_id, user_id) уже залогированных
        # automod_coverage_miss — один лог на игрока за раунд.
        self._miss_logged: set[tuple[str, int]] = set()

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

    def diagnose_unblocked_answer(self, user_id: int, content: str,
                                  *, message_id: int = 0,
                                  received_wall: float | None = None
                                  ) -> None:
        """Diagnostic shadow matcher (P0 live E2E caa66049).

        ``on_message`` доставляет ТОЛЬКО сообщения, которые AutoMod не
        заблокировал. Если Answer Engine считает контент верным ответом
        внутри открытого окна — покрытие AutoMod пропустило блок
        (``automod_coverage_miss``: удалённое/недоехавшее правило,
        регекс-промах, exemptions). Фиксируем session/question/
        generation/message_id/time-to-deadline.

        Ответ НЕ начисляется (scoring policy не меняется), содержимое
        правильного ответа в логи не пишется — только факт промаха.
        """
        try:
            rw = self._wall() if received_wall is None else received_wall
            for rq in self.current:
                if rq.closed or not rq.published or not rq.deadline_wall:
                    continue
                t0 = rq.accept_wall or rq.publish_wall
                if not (t0 <= rw <= rq.deadline_wall):
                    continue
                matched = match_answer_spec(
                    rq.plan.question.answer, content or "")
                if matched is None:
                    continue
                rid = str(getattr(rq.plan, "round_id", "") or "")
                mkey = (rid or rq.key, int(user_id))
                if mkey in self._miss_logged:
                    return
                self._miss_logged.add(mkey)
                gen = None
                if rq.gate is not None:
                    gen = (rq.gate.meta or {}).get("generation")
                tt_deadline_ms = max(
                    0, int((rq.deadline_wall - rw) * 1000))
                logger.info(
                    "automod_coverage_miss session=%s round=%s "
                    "question=%s generation=%s user=%s message_id=%s "
                    "tt_deadline_ms=%d",
                    self.session_id, rid, rq.key, gen, int(user_id),
                    int(message_id or 0), tt_deadline_ms)
                self._emit("automod_coverage_miss",
                           round_id=rid, question_key=rq.key,
                           generation=gen, user_id=int(user_id),
                           message_id=int(message_id or 0),
                           tt_deadline_ms=tt_deadline_ms)
                return
        except Exception:
            logger.exception("v2 diagnose_unblocked_answer failed")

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

    async def _perms_reconcile_loop(self) -> None:
        """Periodic channel-permission drift check пока сессия
        активна (15s). Снятие deny или новый granting overwrite
        mid-session -> reconcile_session_permissions переприменяет
        denies и дополняет durable snapshot. Ошибки — только лог:
        restrictions уже применены, transient API failure не должен
        ронять сессию."""
        interval = 15.0
        while not self.stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self.stop_event.wait(), timeout=interval)
            except TimeoutError:
                pass
            if self.stop_event.is_set() \
                    or self.channel_control is None:
                break
            try:
                await self.channel_control \
                    .reconcile_session_permissions()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("v2 perms reconcile failed")

    # ------------------------------------------------------------ run

    async def run(self) -> None:
        """Основной цикл сессии. Идемпотентен к повторному запуску после
        restart — см. ``recover_session``."""
        try:
            await self._preflight()
            # Session channel permissions (threads/voice deny) —
            # ДО announcement, на всю сессию. Fail closed: нельзя
            # безопасно ограничить канал -> сессия не стартует.
            if self.channel_control is not None:
                _apply_perms = getattr(
                    self.channel_control, "apply_session_permissions",
                    None)
                if _apply_perms is not None:
                    if not await _apply_perms():
                        raise c.PreflightFailed(
                            "channel_permissions_unsafe")
                    # Dynamic reconciliation DURING the session:
                    # admin, добавивший granting overwrite или
                    # снявший deny mid-session, не обходит
                    # restrictions до конца сессии.
                    _reconcile = getattr(
                        self.channel_control,
                        "reconcile_session_permissions", None)
                    if _reconcile is not None:
                        self._perms_reconcile_task = \
                            asyncio.create_task(
                                self._perms_reconcile_loop())
            await self._announcement()
            groups = list(self.plan.groups)
            gi = 0
            while True:
                if self.stop_event.is_set():
                    break
                if self.state in {"failed", "cancelled", "finished"}:
                    break
                if not await self._pause_gate():
                    break
                if gi >= len(groups):
                    # V3: план исчерпан — incremental block source
                    # (vote mode) может дать следующую порцию.
                    more = await self._fetch_block()
                    if not more:
                        break
                    groups.extend(more)
                group = groups[gi]
                gi += 1
                await self._set_state("preparing")
                await self._play_group(group)
                if self.state == "failed":
                    break
                if self.stop_event.is_set():
                    break
                # Intermission — только между вопросами: после
                # последнего playable-группы «следующий вопрос»
                # не существует, финал идёт сразу. При block_source
                # наличие следующего блока неизвестно до выборки —
                # интермиссия всегда (poll сам управляет таймингом).
                has_next = any(
                    any(q.usable for q in g.questions)
                    for g in groups[gi:])
                if not has_next and self.block_source is not None:
                    has_next = True
                if has_next:
                    await self._intermission()
            if self.state != "failed":
                await self._set_state("finished")
            await self._finalize(
                cancelled=self.stop_reason in {"owner_cancel",
                                              "safety_abort",
                                              "runtime_failure"}
                or self.state == "cancelled")
        except asyncio.CancelledError:
            # P0.5: гарантированный cleanup при отмене задачи —
            # shield, чтобы повторная отмена не оборвала barrier;
            # refs остаются до подтверждённого снятия обязательств.
            self._emit("engine_cancelled")
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._cleanup_all()), timeout=10)
            except Exception:
                logger.exception("v2 cancel cleanup failed")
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
            # Остановить reconcile ДО restore — иначе periodic pass
            # может re-apply denies поверх подтверждённого restore.
            _prt = self._perms_reconcile_task
            if _prt is not None:
                self._perms_reconcile_task = None
                _prt.cancel()
                try:
                    await _prt
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.exception("v2 perms reconcile cancel failed")
            # Session permissions restore — после финала/отмены/
            # падения. Pending-обязательство остаётся в ledger для
            # watchdog/emergency (restore_session_permissions сам
            # решает, confirmed или нет).
            try:
                if self.channel_control is not None:
                    _restore_perms = getattr(
                        self.channel_control,
                        "restore_session_permissions", None)
                    if _restore_perms is not None:
                        await _restore_perms()
            except Exception:
                logger.exception("v2 session perms restore failed")
            self.stop_event.set()

    async def _preflight(self) -> None:
        """Preflight → announcement. Fail closed: исключения —
        PreflightFailed/V2Error, сессия не стартует."""
        usable = [q for q in self.plan.questions if q.usable]
        if not usable and self.block_source is None:
            raise c.PreflightFailed("empty_playable_plan")
        # Gateway/revision pin: сессия обязана существовать и быть
        # привязана к ревизии (pin immutable — RevisionConflict наружу).
        session = await self.store.get_session(self.session_id)
        if session is None:
            raise c.PreflightFailed(f"session_not_found:{self.session_id}")
        # Session pins (multi-pack immutable mapping): каждый
        # (pack_id -> revision_id) pin'ится один раз; конфликт —
        # RevisionConflict наружу (fail closed). P0.6: pins собираются
        # из трёх источников — revision_pins engine'а, engine-level
        # (pack_id, revision_id) и per-question question_pins
        # (иммутабельная привязка раунда; без pin start_round_playback
        # отклоняет раунд).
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
        for qp in usable:
            if qp.pack_id is not None and qp.revision_id is not None:
                # Явный per-question pin имеет приоритет над
                # engine-level fallback для того же pack.
                pins[int(qp.pack_id)] = int(qp.revision_id)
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
        # P1 durable anti-repeat: V2 question_key, уже доведённый до
        # 'done' в ЭТОЙ сессии (restart/replay), не потребляем
        # повторно — вопрос не считается сыгранным дважды.
        try:
            rows_pb = await self.v2store.playback_for_session(
                self.session_id)
        except Exception:
            rows_pb = []
        done_keys = {str(r.get("question_key")) for r in (rows_pb or [])
                     if str(r.get("phase_state")) == "done"}
        if done_keys:
            for qp in self.plan.questions:
                if qp.usable and \
                        qp.question.question_key in done_keys:
                    qp.skipped_reason = "already_played"
                    self.skipped.append({
                        "question_key": qp.question.question_key,
                        "reason": "already_played"})
                    self._emit("question_skipped",
                               question_key=qp.question.question_key,
                               reason="already_played")
        await self._set_state("announcement")

    async def _fetch_block(self) -> list[QuestionGroup]:
        """V3 incremental block source → следующие группы.

        Ошибки источника — fail closed как у preflight: сессия
        падает в ``failed`` (``_play_group`` не маскирует
        системные сбои под «плохой вопрос»)."""
        src = self.block_source
        if src is None:
            return []
        try:
            groups = await src.next_groups()
        except Exception:
            logger.exception("v2 block_source.next_groups failed "
                             "session=%s", self.session_id)
            raise
        return list(groups or [])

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
        cleanup barrier для одной группы.

        §6.11/§12.5 — один активный вопрос на чат: группа обязана
        содержать ровно один usable QuestionPlan. Попытка запустить
        несколько QuestionIR одновременно — нарушение инварианта,
        fail closed (safety abort), а не «параллельные раунды»."""
        usable = [q for q in group.questions if q.usable]
        if not usable:
            return
        if len(usable) > 1:
            self._emit("parallel_questions_forbidden",
                       questions=[q.question.question_key
                                  for q in usable])
            logger.error("v2 parallel questions forbidden session=%s",
                         self.session_id)
            if not self.stop_reason:
                self.stop_reason = "safety_abort"
            await self._set_state("failed")
            raise c.V2Error("parallel_questions_forbidden")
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
            rev = self._revision_for(qp)
            pack = self._pack_for(qp)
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
                # P0.6: единый round-start API Agent 06 — сериализован
                # с repin (FOR UPDATE на session), проверяет pin
                # (session,pack)==revision и отсутствие unresolved
                # publish intents. Store без метода — legacy path.
                starter = getattr(self.v2store, "start_round_playback",
                                  None)
                if starter is not None:
                    await starter(
                        session_id=self.session_id,
                        round_id=qp.round_id, pack_id=pack,
                        revision_id=rev,
                        question_key=qp.question.question_key,
                        phase_kind="question")
                await self.v2store.save_playback(
                    session_id=self.session_id, round_id=qp.round_id,
                    revision_id=rev,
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
                        revision_id=rev,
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
                ok = await self._cleanup_partial(prepared)
                if not ok:
                    await self._set_state("failed")
                    if not self.stop_reason:
                        self.stop_reason = "safety_abort"
                    raise c.V2Error("cleanup_failed_slowmode")
                await self._abort_unpublished(prepared, cleanup=False)
                return
            self._slowmode_original = orig
            self._slowmode_saved = True
            try:
                await self.store.update_session(
                    self.session_id, slowmode_original=orig)
            except Exception:
                logger.exception("v2 slowmode_original persist failed")

        # AutoMod propagation settle (экспериментальное, owner-
        # approved): gate уже активирован в prepare, но правило
        # должно успеть распространиться по клиентам до появления
        # вопроса. Пауза идёт ДО publish → answer window (открывается
        # на receipt) не сокращается. Не proxy-доказательство
        # активации — фиксированная задержка по согласованию.
        settle_ms = int(getattr(self.config, "gate_settle_ms", 0) or 0)
        if settle_ms > 0 and any(rq.gate is not None for rq in prepared):
            await asyncio.sleep(min(settle_ms, 10_000) / 1000.0)
            if self.stop_event.is_set():
                raise c.PlaybackCancelled("stopped during gate settle")

        # ---- publish + sequential playback: renderer ->
        # PublishReceipt ПО ШАГАМ (generation fence + durable
        # quiz_v2_publish_events protocol Agent 06).
        #
        # Sequential playback: шаги вопроса публикуются в исходном
        # порядке; перед следующим шагом движок ждёт фактическую
        # длительность предыдущего (prepared-media duration Agent 02
        # > декларативная item.duration_ms). Группа — один вопрос
        # (§12.5), поэтому round-robin вырождается в честную
        # последовательность. Между шагами — interruptible wait
        # (stop/pause/hints). Окно ответов открывается на последнем
        # обязательном шаге (§12.4).
        try:
            step_map: dict[int, tuple] = {}
            pub_q_map: dict[int, c.QuestionIR] = {}
            open_idx_map: dict[int, int] = {}
            for rq in prepared:
                qp = rq.plan
                pub_q = qp.public_question or qp.question
                qphase = pub_q.phase(c.PhaseKind.QUESTION)
                if qphase is None:
                    raise c.UnsupportedScenario(
                        c.R_MISSING_PHASE,
                        f"{qp.question.question_key}:question")
                # Single-message: весь QUESTION-контент — один план,
                # один шаг, одно Discord-сообщение. pub_q уже
                # очищен от отложенных hints (public_question).
                qitems = tuple(qphase.items)
                if not qitems:
                    raise c.UnsupportedScenario(
                        c.R_EMPTY_PHASE,
                        f"{qp.question.question_key}:question")
                steps = (qitems,)
                step_map[id(rq)] = steps
                pub_q_map[id(rq)] = pub_q
                # Окно ответов открывается сразу после подтверждения
                # единственной публикации вопроса (§12.4).
                open_idx_map[id(rq)] = 0
            max_steps = max(len(s) for s in step_map.values())
            for step_index in range(max_steps):
                if self.stop_event.is_set():
                    raise c.PlaybackCancelled("stopped during publish")
                round_wait_ms = 0
                for rq in prepared:
                    steps = step_map[id(rq)]
                    if step_index >= len(steps):
                        continue
                    qp = rq.plan
                    pub_q = pub_q_map[id(rq)]
                    step_items = steps[step_index]
                    plan = c.build_render_plan(
                        pub_q, c.PhaseKind.QUESTION,
                        step_index=step_index, merged=True,
                        published_at_ms=int(self._wall() * 1000),
                        deadline_ms=(int(rq.deadline_wall * 1000)
                                     if rq.deadline_wall else None),
                        idempotency_key=idempotency_key(
                            self.session_id, qp.seq,
                            qp.question.question_key, "question",
                            qp.generation, step_index))
                    receipt = await self._publish_step(
                        rq, plan, "question", step_index, step_items)
                    rq.receipt = receipt
                    if rq.message_id is None and receipt.message_ids:
                        rq.message_id = int(receipt.message_ids[0])
                    # t0-якорь: подтверждение ПЕРВОГО шага —
                    # anti-stale fencing и база hint offsets.
                    # accept = t0 по умолчанию (speed-ответы во время
                    # playback не теряются, P0.2); require_full_
                    # playback переопределяет accept=open ниже.
                    if not rq.published:
                        t_wall, t_mono = self._wall(), self._mono()
                        rq.publish_wall, rq.publish_mono = t_wall, t_mono
                        rq.accept_wall, rq.accept_mono = \
                            t_wall, t_mono
                        rq.published = True
                    # §12.4/§5: окно ответов открывается на
                    # подтверждении последнего обязательного шага —
                    # deadline = open + window_ms, DB round
                    # 'question_open' в той же точке. Шаги после
                    # open_idx (необязательные) публикуются уже внутри
                    # окна.
                    if not rq.db_open and \
                            step_index == open_idx_map[id(rq)]:
                        await self._open_answer_window(rq, receipt)
                    # Sequential playback: ждём длительность шага
                    # только если за ним есть следующий шаг этого
                    # вопроса (у последнего своя длительность уже
                    # входит в формулу окна — ждать её перед открытием
                    # окна не нужно).
                    if step_index < len(steps) - 1:
                        round_wait_ms = max(
                            round_wait_ms,
                            self._step_duration_ms(step_items, qp))
                # Sequential playback: ждём длительность только что
                # опубликованного раунда шагов (interruptible).
                if round_wait_ms > 0:
                    await self._wait_playback(round_wait_ms, prepared)
        except Exception as e:
            # Publish failed для вопроса — вопрос не потребляется;
            # cleanup открытого обязателен (fail closed при его сбое).
            self._publish_fail_streak += 1
            self._emit("publish_failed", error=str(e)[:300],
                       streak=self._publish_fail_streak,
                       questions=[r.plan.question.question_key
                                  for r in prepared])
            # Observability: publish-сбои в Railway logs с
            # session/question/generation/event-key — без ответов
            # и медиа-контента.
            logger.warning(
                "v2 publish failed session=%s streak=%d exc=%s "
                "questions=%s generations=%s error=%s",
                self.session_id, self._publish_fail_streak,
                type(e).__name__,
                [r.plan.question.question_key for r in prepared],
                [r.plan.generation for r in prepared],
                str(e)[:300])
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
            # Circuit breaker: системный publish-сбой — безопасная
            # остановка сессии (owner уведомлён, cleanup+abort уже
            # подтверждены выше: gate/slowmode сняты). Blind retry
            # запрещён протоколом — ambiguous publish не доказывает,
            # что send не произошёл.
            if self._publish_fail_streak >= PUBLISH_FAIL_BREAKER:
                await self._set_state("failed")
                if not self.stop_reason:
                    self.stop_reason = "safety_abort"
                self.error = self.error or \
                    f"publish_circuit_breaker:{type(e).__name__}"
                self._emit("publish_circuit_breaker",
                           streak=self._publish_fail_streak,
                           error=str(e)[:300])
                if self.renderer is not None:
                    try:
                        await self.renderer.render(RenderRequest(
                            kind="notice",
                            text="⚠️ Публикация вопросов repeatedly "
                                 "failed — игра остановлена. "
                                 "Организатор может перезапустить."))
                    except Exception:
                        logger.exception("v2 breaker notice failed")
            return

        # Успешная публикация группы — streak сброшен.
        self._publish_fail_streak = 0
        # Окна ответов открыты на последнем обязательном шаге каждого
        # вопроса (_open_answer_window): open/deadline/accept выставлены
        # в publish-цикле по фактическим receipt'ам.
        await self._set_state("question_open")
        self.rounds_done += len(prepared)
        self._emit("group_open",
                   questions=[r.plan.question.question_key
                              for r in prepared],
                   window_ms=max(r.plan.window_ms for r in prepared))

        # ---- answer window: события, подсказки, дедлайны, control
        outcome = await self._answer_window(prepared)
        if outcome == "annulled":
            self.current = []
            return
        # stopped/failed-drain: всё равно идём в close — cleanup
        # barrier обязателен (gate/slowmode не должны остаться
        # висеть), _close_group сам зафиксирует failed-состояние.
        if outcome == "stopped" or self.stop_event.is_set():
            pass

        # ---- close + reveal + cleanup barrier
        await self._close_group(prepared)
        self.current = []

    # ------------------------------------------------- publish protocol

    def _revision_for(self, qp: QuestionPlan) -> int:
        """P0.6: revision вопроса из question_pins; fallback —
        engine-level revision_id (single-pack совместимость)."""
        if qp.revision_id is not None:
            return int(qp.revision_id)
        return int(self.revision_id or 0)

    def _pack_for(self, qp: QuestionPlan) -> int:
        if qp.pack_id is not None:
            return int(qp.pack_id)
        return int(self.pack_id or 0)

    def _step_duration_ms(self, items: tuple[c.ContentItem, ...],
                          qp: QuestionPlan) -> int:
        """Длительность шага для playback-ожидания: max эффективной
        длительности обязательных элементов (actual prepared-media
        duration приоритетнее декларативной)."""
        by_key = {a.asset_key: a for a in qp.assets}
        best = 0
        for it in items:
            if not it.wait_for_finish:
                continue
            best = max(best, _asset_duration_ms(it, by_key))
        return best

    async def _wait_playback(self, duration_ms: int,
                             rqs: list[RuntimeQuestion]) -> None:
        """Interruptible sequential-playback wait: stop →
        PlaybackCancelled; pause → часы playback приостанавливаются
        (discord-контент продолжает играть, но следующие шаги и
        hints ждут). Во время ожидания стреляют due hints."""
        if duration_ms <= 0:
            return
        end = self._mono() + duration_ms / 1000.0
        paused_at: float | None = None
        while True:
            if self.stop_event.is_set():
                raise c.PlaybackCancelled("stopped during playback")
            if self.skip_event.is_set():
                # Skip во время playback: остаток шагов публикуется
                # быстро (обязательные элементы не теряются), окно
                # ответов завершится немедленно в _answer_window.
                return
            if not self.pause_event.is_set():
                if paused_at is None:
                    paused_at = self._mono()
                await asyncio.sleep(0.1)
                continue
            if paused_at is not None:
                end += self._mono() - paused_at
                paused_at = None
            remaining = end - self._mono()
            if remaining <= 0:
                return
            await asyncio.sleep(min(0.1, remaining))
            await self._fire_due_hints(rqs)

    async def _open_answer_window(self, rq: RuntimeQuestion,
                                  receipt: c.PublishReceipt) -> None:
        """Открытие окна ответов — на подтверждении ПОСЛЕДНЕГО
        обязательного QUESTION-шага (§12.4, §5, §6.5):

        ``open_*`` = момент receipt (якорь дедлайна и скоринга),
        ``deadline_*`` = open + window_ms, ``accept_*`` для
        ``require_full_playback`` = open. DB round → 'question_open'
        с точным deadline_at в той же точке; playback → 'published'.
        """
        qp = rq.plan
        rq.db_open = True
        t_wall, t_mono = self._wall(), self._mono()
        rq.open_wall, rq.open_mono = t_wall, t_mono
        rq.deadline_wall = t_wall + qp.window_ms / 1000.0
        rq.deadline_mono = t_mono + qp.window_ms / 1000.0
        if qp.require_full_playback:
            rq.accept_wall, rq.accept_mono = \
                rq.open_wall, rq.open_mono
        rule_id = None
        if rq.gate is not None:
            rule_id = rq.gate.meta.get("rule_id")
        await self.store.update_round(
            qp.round_id, state="question_open",
            opened_at=datetime.fromtimestamp(t_wall, tz=UTC),
            deadline_at=datetime.fromtimestamp(rq.deadline_wall, tz=UTC),
            question_message_id=rq.message_id,
            automod_generation=qp.generation,
            automod_rule_id=(int(rule_id) if rule_id is not None else None))
        await self.v2store.save_playback(
            session_id=self.session_id, round_id=qp.round_id,
            revision_id=self._revision_for(qp),
            question_key=qp.question.question_key,
            phase_index=0, phase_kind="question",
            phase_state="published",
            published_message_id=rq.message_id,
            deadline_at=datetime.fromtimestamp(rq.deadline_wall, tz=UTC),
            idempotency_key=(receipt.idempotency_key or ""))

    def _render_context(self, qp: QuestionPlan,
                        plan: c.RenderPlan,
                        deadline_ts: float | None = None
                        ) -> RenderContext:
        """Публичный RenderContext для шага (Agent 03 boundary)."""
        q = qp.question
        return RenderContext(
            question_number=qp.seq, total_questions=self.question_total,
            theme_name=q.theme_name or "", round_name=q.round_name or "",
            generation=qp.generation,
            idempotency_key=plan.idempotency_key,
            deadline_ts=deadline_ts,
            extra={
                "session_id": self.session_id,
                "round_id": qp.round_id,
                "question_key": qp.question.question_key,
                "channel_id": self.channel_id,
                "is_reveal": plan.phase is not c.PhaseKind.QUESTION,
            })

    @staticmethod
    def _media_for_items(items: tuple[c.ContentItem, ...],
                         qp: QuestionPlan) -> tuple[AssetRef, ...]:
        """P0.3: renderer получает ТОЛЬКО assets, реально
        используемые items текущего шага — не весь manifest вопроса
        (будущие шаги/answer-фазы attachments не утекают)."""
        keys = {it.asset_key for it in items if it.asset_key}
        if not keys:
            return ()
        return tuple(a for a in qp.assets if a.asset_key in keys)

    def _request_for(self, kind: str, plan: c.RenderPlan,
                     qp: QuestionPlan,
                     items: tuple[c.ContentItem, ...] = (),
                     **kw: Any) -> RenderRequest:
        return RenderRequest(
            kind=kind, plan=plan,
            context=self._render_context(qp, plan),
            media=self._media_for_items(items or plan.items, qp),
            idempotency_key=plan.idempotency_key, **kw)

    async def _publish_step(self, rq: RuntimeQuestion,
                            plan: c.RenderPlan, phase_kind: str,
                            step_index: int,
                            items: tuple[c.ContentItem, ...],
                            kind: str = "phase",
                            publish_after_ms: int | None = None
                            ) -> c.PublishReceipt:
        """Durable publish protocol Agent 06 (P0.7):

        intent → claim → render/publish → per-message receipts →
        confirm. ``should_send=False`` — шаг уже разрешён (published/
        partial/cancelled): receipt восстанавливается из event msgs,
        blind retry запрещён; неразрешённый исход — PublishFailed
        (fail closed, recovery через reconcile/unresolved_publishes).
        """
        qp = rq.plan
        rev = self._revision_for(qp)
        key = plan.idempotency_key
        record_intent = getattr(self.v2store, "record_publish_intent",
                                None)
        if record_intent is None:
            # Legacy store (FakeStore/PG до Agent-06 merge): publish +
            # journal first-receipt-wins.
            receipt = await self._render_step(plan, qp, items, kind,
                                              publish_after_ms)
            self._verify_receipt(receipt, qp, phase_kind, step_index)
            await self._record_publish(rq, phase_kind, step_index,
                                       plan, receipt)
            return receipt

        # Agent 09: QUESTION-phase delivery binds to the question
        # reservation (seq = QuestionPlan.seq). Hints/answer/
        # explanation phases do not move reservation state.
        sel_item = None
        if self.selection is not None and phase_kind == "question":
            sel_item = self.selection.reservation_for_seq(qp.seq)
            if sel_item is None:
                # Selection enabled but this question has no
                # reservation — fail closed BEFORE any Discord send.
                raise c.PublishFailed("selection_item_missing")
        # Explicit lifecycle + publication-identity validation
        # BEFORE any send: only 'reserved' arms; 'publishing' replay
        # allowed solely for THIS publish_ref; released/uncertain/
        # conflicting identities fail closed.
        sel_state = None
        if sel_item is not None:
            row = await self.selection.store \
                .reservation_for_update_check(
                    session_id=self.selection.session_id,
                    seq=int(sel_item.seq))
            st = str((row or {}).get("state") or "")
            ref = str((row or {}).get("publish_ref") or "")
            if st == "reserved":
                sel_state = "arm"
            elif st == "publishing" and ref == key:
                sel_state = "replay"
            else:
                raise c.PublishFailed(
                    f"selection_state_blocked:{st or 'missing'}")

        claim = getattr(self.v2store, "mark_publish_sending", None)
        # Transaction A: durable publish intent + CAS claim +
        # reservation arm — ONE commit. Discord send stays outside.
        pool = await get_pool()
        async with pool.acquire() as conn, conn.transaction():
            res = await record_intent(
                session_id=self.session_id, round_id=qp.round_id,
                idempotency_key=key,
                question_key=qp.question.question_key,
                phase_kind=phase_kind, phase_index=0,
                generation=qp.generation, step_seq=step_index,
                channel_id=self.channel_id, revision_id=rev,
                message_ordinals=[0],
                payload={"phase": plan.phase.value,
                         "step_index": step_index,
                         "steps_total": plan.steps_total},
                _tx_conn=conn)
            event = (res or {}).get("event") or {}
            should_send = bool((res or {}).get("should_send", True))
            if should_send:
                if claim is not None:
                    claimed = await claim(
                        key, generation=qp.generation, _tx_conn=conn)
                    if claimed is None:
                        raise c.PublishFailed("publish_claim_lost")
                if sel_state == "arm":
                    await self.selection.intent_tx(
                        conn, sel_item, publish_ref=key)
        if not should_send:
            existing = self._receipt_from_event(event, qp, phase_kind,
                                                step_index)
            if existing is None:
                raise c.PublishFailed(
                    f"publish_unresolved:{event.get('state', '?')}")
            if sel_item is not None:
                # Replay path: durable event already resolved —
                # confirm is idempotent; a crash between publish
                # confirm and selection confirm self-heals here.
                await self._selection_confirm(sel_item, key)
            await self._record_publish(rq, phase_kind, step_index,
                                       plan, existing)
            return existing

        try:
            receipt = await self._render_step(plan, qp, items, kind,
                                              publish_after_ms)
        except Exception as e:
            fail = getattr(self.v2store, "record_publish_failure", None)
            if fail is not None and sel_item is not None:
                # Tx: ambiguous failure + reservation->uncertain
                # atomically; fallback to sequential on legacy store.
                try:
                    pool = await get_pool()
                    async with pool.acquire() as conn, \
                            conn.transaction():
                        await fail(key, f"{type(e).__name__}:{e}"[:400],
                                   ambiguous=True,
                                   generation=qp.generation,
                                   _tx_conn=conn)
                        await self.selection.uncertain_tx(
                            conn, sel_item,
                            reason=f"send_error:{type(e).__name__}")
                except Exception:
                    pass
            else:
                if fail is not None:
                    await fail(key, f"{type(e).__name__}:{e}"[:400],
                               ambiguous=True,
                               generation=qp.generation)
                if sel_item is not None:
                    await self._selection_uncertain(
                        sel_item, f"send_error:{type(e).__name__}")
            raise
        self._verify_receipt(receipt, qp, phase_kind, step_index)
        # Per-message receipts: ordinal = index в receipt.messages.
        # Число сообщений неизвестно до publish — intent объявляет
        # ordinal 0; для multi-message шага ordinal'ы досоздаются
        # повторным идемпотентным intent с полным списком (контракт
        # Agent 06: identity/digest валидируются, msg-строки
        # добавляются только отсутствующие).
        rec = getattr(self.v2store, "record_publish_receipts", None)
        confirmed = False
        try:
            if rec is not None and receipt.messages:
                msgs = [{"ordinal": i,
                         "message_id": int(m.message_id),
                         "channel_id": receipt.channel_id}
                        for i, m in enumerate(receipt.messages)]
                # Transaction B: ordinal backfill + durable receipts
                # + selection confirm (history row) — ONE commit.
                # A confirm failure rolls receipts back too: no
                # journal without history, no history without
                # journal.
                pool = await get_pool()
                async with pool.acquire() as conn, conn.transaction():
                    if len(msgs) > 1 and record_intent is not None:
                        await record_intent(
                            session_id=self.session_id,
                            round_id=qp.round_id,
                            idempotency_key=key,
                            question_key=qp.question.question_key,
                            phase_kind=phase_kind, phase_index=0,
                            generation=qp.generation,
                            step_seq=step_index,
                            channel_id=self.channel_id,
                            revision_id=rev,
                            message_ordinals=list(range(len(msgs))),
                            payload={"phase": plan.phase.value,
                                     "step_index": step_index,
                                     "steps_total":
                                     plan.steps_total},
                            _tx_conn=conn)
                    out = await rec(key, msgs,
                                    generation=qp.generation,
                                    _tx_conn=conn)
                    # Подтверждение: event обязан дойти до 'published'
                    # (все per-message receipts зафиксированы
                    # транзакционно). Иное состояние — не подтверждённая
                    # публикация, blind retry запрещён.
                    ev_state = str(((out or {}).get("event") or {})
                                   .get("state") or "")
                    confirmed = ev_state == "published"
                    if confirmed and sel_item is not None:
                        await self.selection.confirm_tx(
                            conn, sel_item, publish_ref=key)
            else:
                raise AttributeError("no_batch_receipt")
        except Exception:
            single = getattr(self.v2store, "record_publish_receipt",
                             None)
            if (single is not None and receipt.message_ids
                    and sel_item is None):
                try:
                    await single(key, channel_id=receipt.channel_id,
                                 message_id=int(receipt.message_ids[0]),
                                 ordinal=0, generation=qp.generation)
                    confirmed = True
                except Exception:
                    confirmed = False
        if rec is not None and not confirmed:
            # PublishReceipt получен, но durable confirmation не
            # достигнута — исход неизвестен: фиксируем ambiguous
            # failure (state 'unknown' → только reconcile, не retry).
            fail = getattr(self.v2store, "record_publish_failure", None)
            done = False
            if fail is not None and sel_item is not None:
                try:
                    pool = await get_pool()
                    async with pool.acquire() as conn, \
                            conn.transaction():
                        await fail(key, "receipt_unconfirmed",
                                   ambiguous=True,
                                   generation=qp.generation,
                                   _tx_conn=conn)
                        await self.selection.uncertain_tx(
                            conn, sel_item,
                            reason="receipt_unconfirmed")
                    done = True
                except Exception:
                    pass
            if not done:
                if fail is not None:
                    try:
                        await fail(key, "receipt_unconfirmed",
                                   ambiguous=True,
                                   generation=qp.generation)
                    except Exception:
                        pass
                if sel_item is not None:
                    await self._selection_uncertain(
                        sel_item, "receipt_unconfirmed")
            raise c.PublishFailed("publish_receipt_unconfirmed")
        if sel_item is not None:
            if confirmed:
                await self._selection_confirm(sel_item, key)
            elif rec is None:
                # Legacy store без batch-receipt: receipt получен,
                # durable confirmation отсутствует — ambiguous.
                await self._selection_uncertain(
                    sel_item, "receipt_unconfirmed_legacy")
        await self._record_publish(rq, phase_kind, step_index, plan,
                                   receipt)
        return receipt

    async def _selection_confirm(self, item: Any, publish_ref: str
                                 ) -> None:
        """Agent 09 confirm — idempotent; failures leave the
        reservation 'publishing' (fail-closed, evidence-resolvable)
        rather than failing an already-sent publish."""
        try:
            await self.selection.confirm(item, publish_ref=publish_ref)
        except Exception:
            logger.exception(
                "qt2 selection confirm failed session=%s seq=%s",
                self.session_id, getattr(item, "seq", "?"))

    async def _selection_uncertain(self, item: Any, reason: str
                                   ) -> None:
        try:
            await self.selection.mark_uncertain(item, reason=reason)
        except Exception:
            logger.exception(
                "qt2 selection mark_uncertain failed session=%s",
                self.session_id)

    @staticmethod
    def _receipt_from_event(event: dict[str, Any], qp: QuestionPlan,
                            phase_kind: str,
                            step_index: int
                            ) -> c.PublishReceipt | None:
        """Восстановить PublishReceipt из подтверждённого event.

        Только state 'published' (все сообщения шага подтверждены
        per-message receipts). 'partial' — шаг опубликован НЕ
        полностью: обязательный контент потерян, повторная отправка
        запрещена контрактом §5.1 → None → PublishFailed → safe
        abort. 'unknown'/'sending' — исход не доказан → None."""
        state = str((event or {}).get("state") or "")
        if state != "published":
            return None
        msgs = (event or {}).get("messages") or []
        messages = tuple(
            c.PublishMessage(message_id=int(m.get("message_id") or 0),
                             content_kind=str(m.get("content_kind")
                                              or "text"),
                             detail=str(m.get("detail") or ""))
            for m in msgs
            if int(m.get("message_id") or 0) > 0)
        if not messages:
            return None
        return c.PublishReceipt(
            question_key=qp.question.question_key,
            phase=c.PhaseKind(phase_kind)
            if phase_kind in {p.value for p in c.PhaseKind} else
            c.PhaseKind.QUESTION,
            step_index=int(step_index),
            channel_id=int(event.get("channel_id") or 0),
            messages=messages,
            published_at_ms=int(event.get("updated_ms") or 0),
            idempotency_key=str(event.get("idempotency_key") or ""),
            generation=int(event.get("generation") or 0))

    async def _render_step(self, plan: c.RenderPlan,
                           qp: QuestionPlan,
                           items: tuple[c.ContentItem, ...],
                           kind: str = "phase",
                           publish_after_ms: int | None = None
                           ) -> c.PublishReceipt:
        assert self.renderer is not None
        res = await self.renderer.render(self._request_for(
            kind, plan, qp, items,
            publish_after_ms=publish_after_ms))
        # Agent 03 StepPublication оборачивает receipt — принимаем
        # обе формы (adapter может вернуть любой PublishReceipt).
        receipt = getattr(res, "receipt", res)
        if not isinstance(receipt, c.PublishReceipt):
            raise c.PublishFailed(
                f"bad_receipt:{type(res).__name__}")
        return receipt

    async def _record_publish(self, rq: RuntimeQuestion,
                              phase_kind: str, step_index: int,
                              plan: c.RenderPlan,
                              receipt: c.PublishReceipt) -> None:
        """Durable per-step журнал ``quiz_v2_publish_journal``
        (first-receipt-wins): restart-recovery не дублирует
        сообщения. Сбой записи — PublishFailed (fail closed)."""
        await self.v2store.record_publish(
            session_id=self.session_id, round_id=rq.plan.round_id,
            revision_id=self._revision_for(rq.plan),
            question_key=rq.key, phase_kind=phase_kind,
            step_index=step_index,
            idempotency_key=plan.idempotency_key,
            message_ids=receipt.message_ids)

    def _verify_receipt(self, receipt: Any, qp: QuestionPlan,
                        phase: str, step_index: int = 0
                        ) -> c.PublishReceipt:
        """Строгий receipt fencing (P0.7): session/round контекст,
        generation, idempotency_key, phase/step, канал и ВСЕ
        message_ids. Пустые id и zero generation невалидны."""
        if not isinstance(receipt, c.PublishReceipt):
            raise c.PublishFailed(
                f"bad_receipt:{type(receipt).__name__}")
        expected_key = idempotency_key(
            self.session_id, qp.seq, qp.question.question_key,
            phase, qp.generation, step_index)
        if receipt.idempotency_key != expected_key:
            raise c.PublishFailed(
                f"idempotency_mismatch:{receipt.idempotency_key}!="
                f"{expected_key}")
        if receipt.question_key != qp.question.question_key:
            raise c.PublishFailed(
                f"question_mismatch:{receipt.question_key}")
        if receipt.step_index != step_index:
            raise c.PublishFailed(
                f"step_mismatch:{receipt.step_index}!={step_index}")
        if int(receipt.generation or 0) != int(qp.generation):
            raise c.PublishFailed(
                f"generation_mismatch:{receipt.generation}!="
                f"{qp.generation}")
        if int(receipt.channel_id or 0) != int(self.channel_id):
            raise c.PublishFailed(
                f"channel_mismatch:{receipt.channel_id}!="
                f"{self.channel_id}")
        if not receipt.messages:
            raise c.PublishFailed("empty_receipt")
        if any(int(m.message_id or 0) <= 0 for m in receipt.messages):
            raise c.PublishFailed("empty_message_id")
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
        # могут быть в буфере — обрабатываем до закрытия. Drain по
        # captured received_at: опоздавшая ОБРАБОТКА не теряет
        # ответ, полученный до дедлайна (P0.8).
        self._drain_answers()
        # Дедлайн группы наступил — дожидаемся in-flight. Timeout
        # drain НЕ означает завершение: остаток отменяется, сессия
        # уходит в safety abort (fail closed, P0.5).
        if not await self._drain_inflight():
            self._emit("inflight_drain_failed")
            self.error = self.error or "inflight_drain_timeout"
            if not self.stop_reason:
                self.stop_reason = "safety_abort"
            if self.state != "failed":
                await self._set_state("failed")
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
                revision_id=self._revision_for(rq.plan),
                question_key=rq.plan.question.question_key,
                phase_index=0, phase_kind="question",
                phase_state="failed", last_error=f"annulled:{reason}")
        ok = await self._cleanup_rqs(rqs)
        if not ok:
            await self._set_state("failed")
            if not self.stop_reason:
                self.stop_reason = "safety_abort"
        self.current = []

    async def _drain_inflight(self, timeout: float = 15.0) -> bool:
        """Дождаться завершения in-flight settle-задач.

        True — все завершены подтверждённо; False — по таймауту
        остались незавершённые (они отменяются, но это НЕ считается
        завершением — вызывающий обязан fail closed)."""
        if not self._inflight:
            return True
        done, pending = await asyncio.wait(
            set(self._inflight), timeout=timeout)
        if pending:
            for t in pending:
                t.cancel()
            _, still = await asyncio.wait(pending, timeout=2.0)
            self._inflight.difference_update(done)
            self._inflight.difference_update(still)
            logger.error("v2 drain incomplete session=%s pending=%d",
                         self.session_id, len(still))
            return False
        self._inflight.difference_update(done)
        return True

    async def _fire_due_hints(self, rqs: list[RuntimeQuestion]) -> None:
        """Запланированные подсказки (§12.4): сервер публикует их
        внутри answer window — не раньше open (последний обязательный
        шаг) и не позже deadline. Offset ``publish_after_ms`` — от
        publish receipt первого шага; если offset попадает в
        playback, подсказка сдвигается к открытию окна."""
        if self.renderer is None:
            return
        now = self._mono()
        for rq in rqs:
            if not rq.published or not rq.db_open or rq.closed:
                continue
            # P0.1: hint никогда не публикуется после закрытия окна
            # (deadline) — опоздавшая подсказка не раскрывает лишнего.
            if rq.deadline_mono and now >= rq.deadline_mono:
                continue
            pub_mono = rq.publish_mono
            open_mono = rq.open_mono or pub_mono
            for hint in rq.plan.hints:
                if hint.index in rq.hints_fired:
                    continue
                # Не раньше окна ответов: max(t0+offset, open).
                fire_at = max(pub_mono + hint.publish_after_ms / 1000.0,
                              open_mono)
                if now < fire_at:
                    continue
                rq.hints_fired.add(hint.index)
                plan = c.RenderPlan(
                    question_key=rq.key, phase=c.PhaseKind.QUESTION,
                    phase_index=0, step_index=hint.index,
                    steps_total=len(rq.plan.hints),
                    items=(hint.item,),
                    idempotency_key=idempotency_key(
                        self.session_id, rq.plan.seq, rq.key,
                        "hint", rq.plan.generation, hint.index))
                try:
                    await self._publish_step(
                        rq, plan, "hint", hint.index, (hint.item,),
                        kind="hint",
                        publish_after_ms=hint.publish_after_ms)
                    self._emit("hint_published", question_key=rq.key,
                               index=hint.index)
                except Exception as e:
                    logger.exception("v2 hint publish failed q=%s i=%s",
                                     rq.key, hint.index)
                    self._emit("hint_failed", question_key=rq.key,
                               index=hint.index, error=str(e)[:200])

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
                # Managed task set: подтверждённый drain через
                # asyncio.wait, не счётчик (P0.5).
                task = asyncio.ensure_future(
                    self._settle_answer(rq, sub))
                self._inflight.add(task)
                task.add_done_callback(self._inflight.discard)
            except Exception:
                logger.exception("v2 answer dispatch failed")

    def _match_round(self, sub: AnswerSubmission
                     ) -> RuntimeQuestion | None:
        """Найти открытый раунд, которому адресован ответ.

        Допустимы только source in {automod, admin} (как V1: обычные
        сообщения не являются ответами — правильные блокирует AutoMod,
        admins идут silent-путём). Fencing по CAPTURED received_at
        (P0.8): ответ, полученный до дедлайна, не теряется из-за
        поздней обработки; stale-события до публикации и после
        дедлайна отбрасываются. ``require_full_playback`` вопросы
        принимают ответы только после open (конец обязательных
        этапов); по умолчанию приём с момента первой публикации —
        скорость важнее (P0.2)."""
        if sub.source not in ANSWER_SOURCES:
            return None
        saw_too_early = False
        for rq in self.current:
            if not rq.published or not rq.db_open or rq.closed:
                continue
            rm, rw = sub.received_mono, sub.received_wall
            # Stale: получено до подтверждённой публикации t0.
            if rm and rm < rq.publish_mono:
                continue
            if rw and rw < rq.publish_wall:
                continue
            # Late по полученному времени — не засчитываем.
            # deadline_* = 0 до открытия окна (§12.4: окно открывается
            # на последнем обязательном шаге) — late-check только
            # после установки дедлайна.
            if rq.deadline_mono and rm and rm > rq.deadline_mono:
                continue
            if rq.deadline_wall and rw and rw > rq.deadline_wall:
                continue
            matched = match_answer_spec(rq.plan.question.answer,
                                        sub.content)
            if matched is None:
                continue
            # Strict playback: ответ до конца обязательных этапов.
            too_early = False
            if rm and rm < rq.accept_mono:
                too_early = True
            if rw and rw < rq.accept_wall:
                too_early = True
            if too_early:
                saw_too_early = True
                continue
            return rq
        if saw_too_early:
            self._emit("answer_too_early", user_id=sub.user_id)
        return None

    async def _confirm_blocked(self, rq: RuntimeQuestion,
                               sub: AnswerSubmission,
                               matched: str) -> bool:
        """P0.4 strict gate: automod-ответ засчитывается ТОЛЬКО после
        подтверждённого block event. Проверяем идентичность handle
        (round/generation/session из gate meta) и результат
        ``confirm_blocked``: исключение или False — НЕ засчитываем
        (fail closed, без ok=True по умолчанию)."""
        if self.gate is None or rq.gate is None:
            return False
        handle = rq.gate
        meta = getattr(handle, "meta", None) or {}
        # Identity checks: handle обязан принадлежать этому раунду
        # и generation (stale handle от прошлого раунда отвергаем).
        if str(getattr(handle, "round_id", "")) != rq.plan.round_id:
            self._emit("gate_identity_mismatch", question_key=rq.key)
            return False
        gen = meta.get("generation")
        if gen is not None and int(gen) != int(rq.plan.generation):
            self._emit("gate_generation_mismatch", question_key=rq.key)
            return False
        sess = meta.get("session_id")
        if sess is not None and str(sess) != str(self.session_id):
            self._emit("gate_session_mismatch", question_key=rq.key)
            return False
        try:
            ok = await self.gate.confirm_blocked(
                handle, user_id=sub.user_id, content=sub.content,
                matched=matched)
        except Exception:
            logger.exception("v2 confirm_blocked failed q=%s u=%s",
                             rq.key, sub.user_id)
            return False
        if not ok:
            self._emit("answer_gate_rejected", user_id=sub.user_id,
                       question_key=rq.key)
        return bool(ok)

    async def _settle_answer(self, rq: RuntimeQuestion,
                             sub: AnswerSubmission) -> None:
        """Финальное начисление: fencing по captured received_at →
        coverage → score → record_answer → restriction.
        Запускается как managed task (drain barrier перед close)."""
        try:
            if rq.closed:
                return
            # P0.8: своевременность — по received_at, не по времени
            # обработки. Опоздавшая обработка легитимного ответа не
            # теряет его; stale (до t0) и late (после deadline)
            # ответы отсекаются здесь повторно.
            rm = sub.received_mono or self._mono()
            rw = sub.received_wall or self._wall()
            if rq.deadline_mono and \
                    (rm > rq.deadline_mono or rw > rq.deadline_wall):
                return
            if rm < rq.publish_mono or rw < rq.publish_wall:
                return
            if rm < rq.accept_mono or rw < rq.accept_wall:
                return
            matched = match_answer_spec(rq.plan.question.answer,
                                        sub.content)
            if matched is None:
                return
            if sub.source == "automod" and \
                    not await self._confirm_blocked(rq, sub, matched):
                return
            if rq.closed:
                return
            # Скоринг по фактическому окну ответа: elapsed от конца
            # playback (open); ответ раньше open -> 0 -> max_score
            # (скорость вознаграждается, P0.2).
            elapsed_ms = max(0, int((rm - rq.answer_open_mono) * 1000))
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
                received_at=rw)
            if row is None:
                self._emit("answer_duplicate", user_id=sub.user_id,
                           question_key=rq.key)
                return
            self._emit("answer_accepted", user_id=sub.user_id,
                       question_key=rq.key, score=score,
                       source=sub.source)
            # Per-user overwrite до конца вопроса — только обычные
            # игроки (automod source); admin — silent, без ограничений.
            # Cleanup уже прошёл -> restrict не нужен и не должен
            # блокировать завершение (late settle после barrier).
            if sub.source == "automod" and rq.gate is not None and \
                    self.gate is not None and not rq.closed:
                release_at = datetime.fromtimestamp(
                    rq.deadline_wall, tz=UTC)
                ok = await self._restrict_with_retry(rq, sub.user_id,
                                                     release_at)
                if not ok and not rq.closed:
                    # P0.4/P0.5: ограничение не подтверждено даже
                    # после retry — safety abort (fail closed).
                    self._gate_breach = True
                    self._emit("restrict_failed",
                               user_id=sub.user_id, question_key=rq.key)
                    if not self.stop_reason:
                        self.stop_reason = "safety_abort"
                    self.stop_event.set()
                    self.pause_event.set()
                    self._wake.set()
            # Публичное компактное уведомление без пинга; admin —
            # скрытное начисление, без уведомлений.
            if sub.source != "admin":
                self.notifications.append(
                    f"{em('sparkle')} <@{sub.user_id}> угадал! "
                    f"**+{score} очков**")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("v2 settle_answer failed")

    async def _restrict_with_retry(self, rq: RuntimeQuestion,
                                   user_id: int,
                                   release_at: datetime) -> bool:
        """restrict_user с одной повторной попыткой. True —
        подтверждено; False — ограничение НЕ подтверждено
        (нарушение containment, engine уходит в safety abort)."""
        assert self.gate is not None and rq.gate is not None
        for attempt in range(2):
            try:
                ok = await self.gate.restrict_user(
                    rq.gate, user_id=user_id, release_at=release_at)
            except Exception:
                logger.exception("v2 restrict_user attempt=%d u=%s",
                                 attempt, user_id)
                ok = False
            if ok:
                return True
        return False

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
        # processing у дедлайна, ещё легитимны (received_at <
        # deadline). Timeout — НЕ завершение: fail closed (P0.5).
        self._drain_answers()
        drained = await self._drain_inflight()
        if not drained:
            self._emit("inflight_drain_failed", stage="close")
            self.error = self.error or "inflight_drain_timeout"
            if not self.stop_reason:
                self.stop_reason = "safety_abort"
            await self._set_state("failed")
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
            # Reveal: ANSWER+EXPLANATION — одно сообщение (single-
            # message модель); ответы уже собраны для scorer-строк.
            answers = await self.store.answers_for_round(rq.plan.round_id)
            await self._reveal(rq, answers)
            await self.store.update_round(
                rq.plan.round_id, state="result",
                result_message_id=rq.message_id)
            await self.v2store.save_playback(
                session_id=self.session_id, round_id=rq.plan.round_id,
                revision_id=self._revision_for(rq.plan),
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
        self.cleanup_ok = ok and drained
        if not ok or not drained or self.state == "failed":
            # P0.5: неподтверждённый cleanup/drain — durable recovery
            # obligation, refs сохраняем, intermission/next question
            # запрещены (run() прервётся по state==failed).
            if not ok:
                self._unresolved_cleanup = list(rqs)
                self._durable_obligations.append(
                    f"cleanup:{self.session_id}")
            if self.state != "failed":
                await self._set_state("failed")
            if not self.stop_reason:
                self.stop_reason = "safety_abort"
            self.error = self.error or "cleanup_barrier_failed"
            return
        await self._set_state("result")
        # Промежуточный рейтинг по leaderboard_every — но не перед
        # финальным: последний вопрос закрывается сразу рейтингом.
        every = int(self.config.leaderboard_every or 5)
        if every > 0 and (self.rounds_done % every) == 0 \
                and self.rounds_done < self.question_total:
            await self._publish_leaderboard("Промежуточный рейтинг")

    async def _reveal(self, rq: RuntimeQuestion,
                      answers: list[dict[str, Any]] | None = None
                      ) -> None:
        """Единое reveal-сообщение: правильный ответ (ANSWER-фаза,
        обязательна post-close — при отсутствии answer-фазы
        ``build_render_plan`` строит reveal-only план) + items
        EXPLANATION-фазы + scorer-строки + пометка перерыва — всё в
        ОДНОМ сообщении. ``single_message`` план → classic embed +
        native attachments (inline playback). Best-effort: сбой
        reveal не блокирует cleanup barrier, фиксируется в
        playback.last_error."""
        if self.renderer is None:
            return
        q = rq.plan.question
        ans = q.phase(c.PhaseKind.ANSWER)
        expl = q.phase(c.PhaseKind.EXPLANATION)
        extra_items = tuple((ans.items if ans is not None else ())
                            + (expl.items if expl is not None else ()))
        # Scorer-строки и перерыв — часть reveal-карточки, не
        # отдельные сообщения. Перерыв не анонсируется после
        # последнего вопроса (нет следующего — не вводим в
        # заблуждение).
        tail_items: list[c.ContentItem] = []
        if answers is not None:
            scored = sorted(
                (a for a in answers
                 if a.get("user_id") is not None),
                key=lambda a: int(a.get("score") or 0), reverse=True)
            if scored:
                lines = [f"{i + 1}. <@{int(a['user_id'])}> — "
                         f"{int(a.get('score') or 0)}"
                         for i, a in enumerate(scored[:10])]
                tail_items.append(c.ContentItem(
                    kind=c.ItemKind.TEXT,
                    value="**Результат:**\n" + "\n".join(lines)))
            else:
                tail_items.append(c.ContentItem(
                    kind=c.ItemKind.TEXT, value="**Результат:** "
                    "ответов не было."))
            pause_s = int(getattr(self.config, "pause_seconds", 0) or 0)
            if pause_s > 0 and self.rounds_done < self.question_total:
                tail_items.append(c.ContentItem(
                    kind=c.ItemKind.TEXT,
                    value=f"-# ⏸ Перерыв {pause_s} сек."))
        items = extra_items + tuple(tail_items)
        try:
            plan = c.build_render_plan(
                q, c.PhaseKind.ANSWER, merged=True,
                published_at_ms=int(self._wall() * 1000),
                idempotency_key=idempotency_key(
                    self.session_id, rq.plan.seq, rq.key,
                    "answer", rq.plan.generation, 0))
            if plan.items != items:
                plan = replace(plan, items=items)
            await self._publish_step(
                rq, plan, "answer", 0, plan.items)
        except c.UnsupportedScenario as e:
            logger.info("v2 reveal unsupported q=%s: %s", rq.key, e)
            try:
                await self.v2store.save_playback(
                    session_id=self.session_id,
                    round_id=rq.plan.round_id,
                    revision_id=self._revision_for(rq.plan),
                    question_key=rq.key, phase_index=0,
                    phase_kind="answer", phase_state="failed",
                    last_error=f"reveal:{type(e).__name__}")
            except Exception:
                pass
        except Exception as e:
            logger.exception("v2 reveal failed q=%s", rq.key)
            try:
                await self.v2store.save_playback(
                    session_id=self.session_id,
                    round_id=rq.plan.round_id,
                    revision_id=self._revision_for(rq.plan),
                    question_key=rq.key, phase_index=0,
                    phase_kind="answer", phase_state="failed",
                    last_error=f"reveal:{type(e).__name__}")
            except Exception:
                pass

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
                        revision_id=self._revision_for(rq.plan),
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
                        revision_id=self._revision_for(rq.plan),
                        question_key=rq.key, phase_index=0,
                        phase_kind="question", phase_state="failed",
                        last_error="unpublished")
                except Exception:
                    pass
        if cleanup:
            await self._cleanup_rqs(rqs)
        self.current = []

    async def _cleanup_all(self, publish_result: bool = False
                           ) -> bool:
        """Глобальный cleanup при stop/cancel/fail — все текущие.

        True — обязательства подтверждённо сняты. False — cleanup не
        подтверждён: runtime references СОХРАНЯЮТСЯ
        (``_unresolved_cleanup``) до подтверждённого восстановления,
        durable obligation фиксируется (P0.5)."""
        rqs = list(self.current)
        if not rqs:
            return True
        ok = await self._cleanup_rqs(rqs)
        if ok:
            self.current = []
        else:
            self._unresolved_cleanup = list(rqs)
            self._durable_obligations.append(
                f"global_cleanup:{self.session_id}")
            self._emit("cleanup_unconfirmed",
                       questions=[r.key for r in rqs])
        return ok

    # ------------------------------------------------------- misc loop

    async def _intermission(self) -> None:
        """15с (10–15) свободного общения — только после подтверждённого
        cleanup. Прерывается pause/stop."""
        await self._set_state("intermission")
        # «Чат открыт» не публикуется отдельным сообщением — перерыв
        # уже анонсирован в reveal-карточке предыдущего вопроса
        # (single-message модель: минимум сообщений на вопрос).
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
                text=f"{em('trophy')} **{title}**\n" + "\n".join(lines),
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
        # Agent 09: release still-'reserved' plan rows + reconcile
        # report. publishing/uncertain stay blocked for evidence-
        # based resolve_uncertain — never timeout-released.
        if self.selection is not None:
            try:
                await self.selection.finalize(
                    reason=("cancelled" if cancelled else
                            (self.stop_reason or "finished")))
            except Exception:
                logger.exception("qt2 selection finalize failed "
                                 "session=%s", self.session_id)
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
        try:
            rows = await self.store.session_scores(self.session_id)
        except Exception:
            logger.exception("v2 session_scores failed")
            rows = []
        prize = int(session.get("prize_pool") or 0)
        # P1: финальный рейтинг публикуется ДАЖЕ при нуле правильных
        # ответов — игроки видят результат сессии.
        if self.renderer is not None:
            if rows:
                lines = [f"{i + 1}. <@{int(r['user_id'])}> — "
                         f"{int(r['total_score'])}"
                         for i, r in enumerate(rows[:10])]
            else:
                lines = ["Пока никто не ответил."]
            try:
                await self.renderer.render(RenderRequest(
                    kind="leaderboard",
                    text=f"{em('trophy')} **Quiz Time — финальный "
                         f"рейтинг**\n"
                         + "\n".join(lines)
                         + (f"\nПризовой фонд: `{prize}`"
                            if prize > 0 else ""),
                    info={"prize": prize, "rows": len(rows)}))
            except Exception:
                logger.exception("v2 final leaderboard failed")
        # P1: failed stats/reward persistence ЗАПРЕЩАЕТ финализацию —
        # finalize_session_state не вызываем, recovery доведёт
        # идемпотентно (grant_key / stats_applied).
        persist_error: str | None = None
        if prize > 0 and rows:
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
                try:
                    await self.store.record_reward(
                        grant_key=f"quiz:{self.session_id}:{uid}",
                        session_id=self.session_id,
                        guild_id=self.guild_id, user_id=uid,
                        amount=amount, rank=i + 1)
                except Exception as e:
                    persist_error = f"reward:{type(e).__name__}:{e}"
                    break
        if persist_error is None and rows:
            try:
                await self.store.apply_session_stats(
                    self.session_id, self.guild_id, rows)
            except Exception as e:
                persist_error = f"stats:{type(e).__name__}:{e}"
        if persist_error is not None:
            self.error = f"persist_failed:{persist_error}"[:400]
            logger.error("v2 finalize persist failed session=%s: %s",
                         self.session_id, persist_error)
            return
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

    # 1c) P0.7: unresolved publish intents — шаги без подтверждённого
    # исхода (intent/sending/unknown). Recovery обязан их учитывать:
    # только reconcile/cancel, никакого blind retry.
    try:
        unres_fn = getattr(v2store, "unresolved_publishes", None)
        if unres_fn is not None:
            unres = await unres_fn(session_id=session_id, limit=500)
            report["unresolved_publishes"] = [
                {"idempotency_key": str(u.get("idempotency_key") or ""),
                 "state": str(u.get("state") or ""),
                 "round_id": str(u.get("round_id") or "")}
                for u in (unres or [])]
    except Exception:
        logger.exception("v2 recovery unresolved publishes failed %s",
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
