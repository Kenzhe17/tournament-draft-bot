"""Quiz Time 2.0 — типизированный versioned IR (.siq -> Discord renderer).

Контракт зафиксирован в ``docs/QUIZ_TIME_V2_CONTRACT.md``. IR хранит
исходную структуру пакета (package/round/theme/question), упорядоченные
фазы QUESTION/ANSWER/EXPLANATION, content items с placement/waitForFinish/
parallel groups, семантику ответов (aliases/composite/choice/numeric) и
неизвестные поля без выдумывания семантики.

Граница публичности: ``RenderPlan`` строится только из отображаемых
фаз и НИКОГДА не содержит ``AnswerSpec``, правильных ответов или будущих
скрытых подсказок. Всё серверное (ответы, showman-комментарии к
нераскрытым фазам) живёт в ``QuestionIR`` и не попадает в RenderPlan.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

SCHEMA_VERSION = "quiz-time-v2.ir/1"

# Фазы вопроса в порядке воспроизведения. ANSWER/EXPLANATION — серверные:
# публикуются после дедлайна/закрытия раунда, не входят в вопросное окно.
# (PHASE_ORDER определяется после enum PhaseKind ниже.)


# ---------------------------------------------------------------- errors

class V2Error(Exception):
    """Базовая typed failure Quiz Time V2."""


class UnsupportedScenario(V2Error):
    """Сценарий/вопрос не выразим в Discord-рендерере. ``reason`` —
    стабильный машинный код для compat_reasons (без silent truncation)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class AssetNotReady(V2Error):
    """Media asset отсутствует/не прошёл проверку к моменту publish."""


class PreflightFailed(V2Error):
    """Preflight-проверки Discord/AutoMed/лимитов не пройдены."""


class PublishFailed(V2Error):
    """Публикация сообщения не подтверждена Discord."""


class PlaybackCancelled(V2Error):
    """Playback отменён (cancel/stop/restart) — cleanup обязателен."""


class RevisionConflict(V2Error):
    """Попытка изменить immutable revision или переписать pin сессии."""


# ------------------------------------------------------------------ enums

class PhaseKind(str, Enum):
    QUESTION = "question"
    ANSWER = "answer"
    EXPLANATION = "explanation"


class Placement(str, Enum):
    SCREEN = "screen"        # показывается "на экране" — основное сообщение
    REPLIC = "replic"        # реплика ведущего — отдельное компактное сообщение
    BACKGROUND = "background"  # фоновый контент; бот НЕ синхронизирует
                                # пользовательское воспроизведение AV


class ItemKind(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    HTML = "html"            # только как неисполняемый контекст/диагностика;
                             # HTML/JS из пакета никогда не исполняется


class AnswerKind(str, Enum):
    ALIASES = "aliases"          # список равноправных строк-ответов
    COMPOSITE = "composite"      # ответ собирается из упорядоченных частей
    CHOICE = "choice"            # выбор из options; обычно unsupported
                                 # для free-text игрового окна
    NUMERIC = "numeric"          # явные числовые правила (numberSet и т.п.)


class CompatStatus(str, Enum):
    SUPPORTED = "supported"
    PARTIAL = "partial"          # часть вопросов/фаз playable, остальное
                                 # excluded с причинами — не silent
    UNSUPPORTED = "unsupported"  # пакет/вопрос не выразим вообще


# ------------------------------------------- final playable scope (ratified)
#
# Quiz Time V2 — СУЖЕНИЕ scope существующего проекта, не новая
# разработка. Playable admission: только open free-text aliases
# (точные числа — обычные текстовые строки). IR сохраняет
# NumericRule/Choice/composite-правила для diagnostics, backward
# compatibility и immutable revision history — но они НЕ являются
# playable. Канонические reason codes — контракт §12; новые коды
# добавляет только Agent 00.

PLAYABLE_ANSWER_KINDS = frozenset(
    {AnswerKind.ALIASES, AnswerKind.COMPOSITE})

R_UNSUPPORTED_QTYPE = "unsupported_qtype"
R_UNSUPPORTED_ANSWER_KIND = "unsupported_answer_kind"
R_UNSUPPORTED_MEDIA_KIND = "unsupported_media_kind"  # html/interactive
R_UNSUPPORTED_MECHANIC = "unsupported_mechanic"      # ставки/secret/etc
R_INVALID_QUESTION = "invalid_question"
R_ANSWER_KIND_NOT_PLAYABLE = "answer_kind_not_playable"
R_MISSING_PHASE = "missing_phase"
R_EMPTY_PHASE = "empty_phase"
R_EMPTY_ANSWER = "empty_answer"
R_ASSET_NOT_READY = "asset_not_ready"
R_UNSUPPORTED_PLAYBACK = "unsupported_playback"  # не влезает в одно
# сообщение / sequential media без корректной композиции
R_WINDOW_EXCEEDED = "window_exceeded"
R_STEP_OUT_OF_RANGE = "step_out_of_range"


class AssetStatus(str, Enum):
    PENDING = "pending"
    STORED = "stored"
    MISSING = "missing"
    REJECTED = "rejected"        # не прошёл sandbox/лимиты/политику


PHASE_ORDER = (PhaseKind.QUESTION, PhaseKind.ANSWER, PhaseKind.EXPLANATION)

_PHASE_RANK = {p: i for i, p in enumerate(PHASE_ORDER)}


# ----------------------------------------------------------------- helpers

def _enum(cls: type[Enum], value: Any, default: Enum) -> Enum:
    try:
        return cls(str(value))
    except (ValueError, TypeError):
        return default


def _str_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(v) for v in value if str(v) != "")


def _dict_tuple(value: Any) -> tuple[dict[str, Any], ...]:
    if not value:
        return ()
    return tuple(dict(v) for v in value if isinstance(v, dict))


def _opt_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _extra_from(d: dict[str, Any], known: frozenset[str]) -> dict[str, Any]:
    """Неизвестные поля входного dict сохраняются в ``extra`` —
    контракт запрещает silent drop семантики пакета."""
    extra = dict(d.get("extra") or {})
    for k, v in d.items():
        if k != "extra" and k not in known:
            extra.setdefault(k, v)
    return extra


_KNOWN_SRCREF = frozenset({
    "kind", "raw", "ref_id", "spec", "resolved", "unresolved", "extra"})
_KNOWN_CONTENT_ITEM = frozenset({
    "kind", "value", "asset_key", "duration_ms", "duration", "placement",
    "wait_for_finish", "waitForFinish", "parallel_group", "options",
    "extra"})
_KNOWN_PHASE = frozenset({
    "kind", "items", "duration_ms", "duration", "options", "extra"})
_KNOWN_NUMERIC = frozenset({
    "minimum", "maximum", "step", "tolerance", "unit", "extra"})
_KNOWN_CHOICE = frozenset({
    "id", "text", "label", "correct", "asset_key", "extra"})
_KNOWN_ANSWER = frozenset({
    "kind", "aliases", "composite", "choices", "numeric",
    "case_sensitive", "extra"})
_KNOWN_QUESTION = frozenset({
    "question_key", "ordinal", "fingerprint", "source_format",
    "question_type", "round_name", "theme_name", "phases", "answer",
    "cost", "authors", "sources", "comments", "showman_comments",
    "media_asset_keys", "status", "exclude_reason", "diagnostics",
    "scenario_atoms", "extra"})
_KNOWN_THEME = frozenset({"theme_key", "name", "questions", "extra"})
_KNOWN_ROUND = frozenset({"round_key", "name", "themes", "extra"})
_KNOWN_PACKAGE = frozenset({
    "package_key", "name", "siq_version", "language", "difficulty",
    "publisher", "restriction", "date", "authors", "sources",
    "comments", "tags", "logo_asset_key", "rounds", "warnings",
    "source_digest", "extra"})
_KNOWN_ASSET = frozenset({
    "key", "kind", "source_ref", "archive_path", "storage_path",
    "prepared_path", "mime", "size", "sha256", "status", "extra"})
_KNOWN_COMPAT_ISSUE = frozenset({
    "code", "severity", "detail", "question_key", "extra"})
_KNOWN_COMPAT = frozenset({"status", "issues", "extra"})


# ------------------------------------------------------------------- IR

@dataclass(frozen=True)
class SourceRef:
    """Автор/источник с сохранением linked-ref семантики SI (@id#spec)."""

    kind: str = ""                # "author" | "source" | ""
    raw: str = ""                 # исходная строка как в пакете
    ref_id: str = ""              # id из @id для linked entries
    spec: str = ""                # спецификация после '#'
    resolved: dict[str, Any] = field(default_factory=dict)
    unresolved: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SourceRef:
        return cls(
            kind=str(d.get("kind") or ""),
            raw=str(d.get("raw") or ""),
            ref_id=str(d.get("ref_id") or ""),
            spec=str(d.get("spec") or ""),
            resolved=dict(d.get("resolved") or {}),
            unresolved=bool(d.get("unresolved")),
            extra=_extra_from(d, _KNOWN_SRCREF),
        )


@dataclass(frozen=True)
class ContentItem:
    """Минимальный фрагмент воспроизведения (SI item / v4 atom).

    ``value`` — текст для ITEMKIND.TEXT либо исходная ссылка/имя актива
    для медиа. ``asset_key`` — ключ в AssetManifest, проставляется
    importer'ом после резолва; до этого None. Неизвестные атрибуты
    сохраняются в ``extra`` и НЕ интерпретируются.
    """

    kind: ItemKind = ItemKind.TEXT
    value: str = ""
    asset_key: str | None = None
    duration_ms: int | None = None
    placement: Placement = Placement.SCREEN
    wait_for_finish: bool = True
    parallel_group: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ContentItem:
        wff = d.get("wait_for_finish", d.get("waitForFinish", True))
        return cls(
            kind=_enum(ItemKind, d.get("kind"), ItemKind.TEXT),
            value=str(d.get("value") or ""),
            asset_key=(str(d["asset_key"]) if d.get("asset_key") else None),
            duration_ms=_opt_int(d.get("duration_ms", d.get("duration"))),
            placement=_enum(Placement, d.get("placement"), Placement.SCREEN),
            wait_for_finish=bool(wff),
            parallel_group=(str(d["parallel_group"])
                            if d.get("parallel_group") else None),
            options=dict(d.get("options") or {}),
            extra=_extra_from(d, _KNOWN_CONTENT_ITEM),
        )


@dataclass(frozen=True)
class Phase:
    """Упорядоченная фаза вопроса. ``index`` — позиция в QuestionIR.phases;
    фазы всегда отсортированы по PHASE_ORDER/исходному порядку пакета."""

    kind: PhaseKind
    items: tuple[ContentItem, ...] = ()
    duration_ms: int | None = None
    options: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def sort_key(self) -> int:
        return _PHASE_RANK.get(self.kind, len(PHASE_ORDER))

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Phase:
        return cls(
            kind=_enum(PhaseKind, d.get("kind"), PhaseKind.QUESTION),
            items=tuple(ContentItem.from_dict(i)
                        for i in (d.get("items") or [])),
            duration_ms=_opt_int(d.get("duration_ms", d.get("duration"))),
            options=dict(d.get("options") or {}),
            extra=_extra_from(d, _KNOWN_PHASE),
        )


@dataclass(frozen=True)
class NumericRule:
    """Явные числовые правила ответа (SI numberSet и аналоги)."""

    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    tolerance: float | None = None
    unit: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> NumericRule:
        def f(key: str) -> float | None:
            v = d.get(key)
            try:
                return float(v) if v is not None else None
            except (TypeError, ValueError):
                return None
        return cls(minimum=f("minimum"), maximum=f("maximum"),
                   step=f("step"), tolerance=f("tolerance"),
                   unit=str(d.get("unit") or ""),
                   extra=_extra_from(d, _KNOWN_NUMERIC))


@dataclass(frozen=True)
class Choice:
    """Полный контент одного варианта choice-вопроса.

    ``correct`` — серверная пометка правильного ответа: единственный
    источник истины для ANSWER-reveal (``answer_display_text`` читает
    именно её, а не позицию в списке). ``AnswerSpec`` — серверная
    структура: ни ``Choice``, ни флаг ``correct`` не попадают в
    QUESTION-RenderPlan (leak guard гарантирует структурно).
    """

    id: str = ""
    text: str = ""                # публичная метка варианта
    correct: bool = False
    asset_key: str | None = None  # вариант-картинка и т.п.
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Any) -> Choice:
        # Легаси-форма: голая строка = текст варианта без метки
        # правильности (correct=False — reveal не угадывает).
        if isinstance(d, str):
            return cls(text=d)
        if not isinstance(d, dict):
            return cls(text=str(d))
        return cls(
            id=str(d.get("id") or ""),
            text=str(d.get("text") or d.get("label") or ""),
            correct=bool(d.get("correct", False)),
            asset_key=(str(d["asset_key"]) if d.get("asset_key") else None),
            extra=_extra_from(d, _KNOWN_CHOICE),
        )


def _choice_tuple(value: Any) -> tuple[Choice, ...]:
    if not value:
        return ()
    if isinstance(value, (str, dict)):
        value = [value]
    return tuple(Choice.from_dict(v) for v in value)


@dataclass(frozen=True)
class AnswerSpec:
    """Серверная семантика ответа. НИКОГДА не попадает в RenderPlan.

    ``aliases`` — равноправные строки; ``composite`` — упорядоченные части,
    ответ засчитывается только при полном совпадении всех частей;
    ``choices`` — typed ``Choice`` варианты (id/text/correct/asset_key);
    ``numeric`` — явные числовые правила. Неизвестные answer-параметры
    сохраняются в ``extra`` без интерпретации.
    """

    kind: AnswerKind = AnswerKind.ALIASES
    aliases: tuple[str, ...] = ()
    composite: tuple[str, ...] = ()
    choices: tuple[Choice, ...] = ()
    numeric: NumericRule | None = None
    case_sensitive: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AnswerSpec:
        num = d.get("numeric")
        return cls(
            kind=_enum(AnswerKind, d.get("kind"), AnswerKind.ALIASES),
            aliases=_str_tuple(d.get("aliases")),
            composite=_str_tuple(d.get("composite")),
            choices=_choice_tuple(d.get("choices")),
            numeric=NumericRule.from_dict(num) if isinstance(num, dict) else None,
            case_sensitive=bool(d.get("case_sensitive", False)),
            extra=_extra_from(d, _KNOWN_ANSWER),
        )


@dataclass(frozen=True)
class QuestionIR:
    """Один вопрос пакета. ``question_key`` — стабильная идентичность
    ``{package_key}#{ordinal}``; ``ordinal`` — исходный порядковый номер
    из пакета (не меняется при reimport/фильтрации).

    ``source_format`` = "siq4" | "siq5". Для siq4 исходные scenario/atom
    сохраняются в ``scenario_atoms`` (marker-атомы НЕ отбрасываются —
    это граница question/answer, а не удаляемый мусор). Для siq5
    params-структура сохраняется в ``extra["params"]``.
    """

    question_key: str
    ordinal: int
    fingerprint: str = ""
    source_format: str = "siq5"
    question_type: str = ""          # raw type attr, без нормализации
    round_name: str = ""
    theme_name: str = ""
    phases: tuple[Phase, ...] = ()
    answer: AnswerSpec = field(default_factory=AnswerSpec)
    cost: int | None = None          # SIQ cost — НЕ влияет на скоринг
    authors: tuple[SourceRef, ...] = ()
    sources: tuple[SourceRef, ...] = ()
    comments: str = ""
    showman_comments: str = ""
    media_asset_keys: tuple[str, ...] = ()
    status: str = "active"           # active | excluded | unsupported
    exclude_reason: str | None = None
    diagnostics: tuple[str, ...] = ()
    scenario_atoms: tuple[dict[str, Any], ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> QuestionIR:
        return cls(
            question_key=str(d.get("question_key") or ""),
            ordinal=int(d.get("ordinal") or 0),
            fingerprint=str(d.get("fingerprint") or ""),
            source_format=str(d.get("source_format") or "siq5"),
            question_type=str(d.get("question_type") or ""),
            round_name=str(d.get("round_name") or ""),
            theme_name=str(d.get("theme_name") or ""),
            phases=tuple(sorted(
                (Phase.from_dict(p) for p in (d.get("phases") or [])),
                key=lambda p: p.sort_key())),
            answer=AnswerSpec.from_dict(d.get("answer") or {}),
            cost=_opt_int(d.get("cost")),
            authors=tuple(SourceRef.from_dict(a)
                          for a in (d.get("authors") or [])),
            sources=tuple(SourceRef.from_dict(s)
                          for s in (d.get("sources") or [])),
            comments=str(d.get("comments") or ""),
            showman_comments=str(d.get("showman_comments") or ""),
            media_asset_keys=_str_tuple(d.get("media_asset_keys")),
            status=str(d.get("status") or "active"),
            exclude_reason=(str(d["exclude_reason"])
                            if d.get("exclude_reason") else None),
            diagnostics=_str_tuple(d.get("diagnostics")),
            scenario_atoms=_dict_tuple(d.get("scenario_atoms")),
            extra=_extra_from(d, _KNOWN_QUESTION),
        )

    def phase(self, kind: PhaseKind) -> Phase | None:
        for p in self.phases:
            if p.kind == kind:
                return p
        return None


@dataclass(frozen=True)
class ThemeIR:
    theme_key: str
    name: str = ""
    questions: tuple[QuestionIR, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ThemeIR:
        return cls(
            theme_key=str(d.get("theme_key") or ""),
            name=str(d.get("name") or ""),
            questions=tuple(QuestionIR.from_dict(q)
                            for q in (d.get("questions") or [])),
            extra=_extra_from(d, _KNOWN_THEME),
        )


@dataclass(frozen=True)
class RoundIR:
    round_key: str
    name: str = ""
    themes: tuple[ThemeIR, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RoundIR:
        return cls(
            round_key=str(d.get("round_key") or ""),
            name=str(d.get("name") or ""),
            themes=tuple(ThemeIR.from_dict(t)
                         for t in (d.get("themes") or [])),
            extra=_extra_from(d, _KNOWN_ROUND),
        )


@dataclass(frozen=True)
class PackageIR:
    """Корень IR: package -> rounds -> themes -> questions.

    ``package_key`` — стабильный id пакета (package @id, иначе
    ``sha256:{source_digest}``). ``source_digest`` — sha256 .siq архива.
    """

    package_key: str
    name: str = ""
    siq_version: int = 5
    language: str = ""
    difficulty: int | None = None
    publisher: str = ""
    restriction: str = ""
    date: str = ""
    authors: tuple[SourceRef, ...] = ()
    sources: tuple[SourceRef, ...] = ()
    comments: str = ""
    tags: tuple[str, ...] = ()
    logo_asset_key: str | None = None
    rounds: tuple[RoundIR, ...] = ()
    warnings: tuple[str, ...] = ()
    source_digest: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def iter_questions(self):
        for r in self.rounds:
            for t in r.themes:
                yield from t.questions

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PackageIR:
        return cls(
            package_key=str(d.get("package_key") or ""),
            name=str(d.get("name") or ""),
            siq_version=int(d.get("siq_version") or 5),
            language=str(d.get("language") or ""),
            difficulty=_opt_int(d.get("difficulty")),
            publisher=str(d.get("publisher") or ""),
            restriction=str(d.get("restriction") or ""),
            date=str(d.get("date") or ""),
            authors=tuple(SourceRef.from_dict(a)
                          for a in (d.get("authors") or [])),
            sources=tuple(SourceRef.from_dict(s)
                          for s in (d.get("sources") or [])),
            comments=str(d.get("comments") or ""),
            tags=_str_tuple(d.get("tags")),
            logo_asset_key=(str(d["logo_asset_key"])
                            if d.get("logo_asset_key") else None),
            rounds=tuple(RoundIR.from_dict(r)
                         for r in (d.get("rounds") or [])),
            warnings=_str_tuple(d.get("warnings")),
            source_digest=str(d.get("source_digest") or ""),
            extra=_extra_from(d, _KNOWN_PACKAGE),
        )


# ------------------------------------------------------------- assets/etc

@dataclass(frozen=True)
class AssetManifestEntry:
    """Один медиа-актив пакета. ``key`` — стабильный ключ ссылки из
    ContentItem.asset_key (``{question_key}/media/{n}`` или архивный путь).

    Единый path contract (Agents 01/02/06):
    - ``source_ref`` — ссылка как в исходном SIQ (путь внутри архива
      или external URL); пишет importer, иммутабельно.
    - ``archive_path`` — нормализованный путь внутри .siq архива;
      пишет importer после резолва ссылок.
    - ``storage_path`` — путь РАСПАКОВАННОГО ОРИГИНАЛА в media_dir
      пакета; пишет Media Engine (Agent 02). Оригиналы не удаляются
      автоматически и не трогаются активной игрой.
    - ``prepared_path`` — путь ПОДГОТОВЛЕННОГО ПРОИЗВОДНОГО файла
      ( transcoded/optimized для Discord ); пишет Agent 02. Может
      быть пустым — тогда используется ``storage_path``. Производные
      чистятся по LRU, оригинал — никогда.
    Наружу актив отдаётся только через контролируемый media-эндпоинт
    и только после reveal-фазы вопроса (см. контракт, раздел Assets)."""

    key: str
    kind: ItemKind = ItemKind.IMAGE
    source_ref: str = ""           # путь внутри .siq или external URL
    archive_path: str = ""
    storage_path: str = ""
    prepared_path: str = ""
    mime: str = ""
    size: int = 0
    sha256: str = ""
    status: AssetStatus = AssetStatus.PENDING
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AssetManifestEntry:
        return cls(
            key=str(d.get("key") or ""),
            kind=_enum(ItemKind, d.get("kind"), ItemKind.IMAGE),
            source_ref=str(d.get("source_ref") or ""),
            archive_path=str(d.get("archive_path") or ""),
            storage_path=str(d.get("storage_path") or ""),
            prepared_path=str(d.get("prepared_path") or ""),
            mime=str(d.get("mime") or ""),
            size=int(d.get("size") or 0),
            sha256=str(d.get("sha256") or ""),
            status=_enum(AssetStatus, d.get("status"), AssetStatus.PENDING),
            extra=_extra_from(d, _KNOWN_ASSET),
        )


@dataclass(frozen=True)
class CompatIssue:
    """Диагностика совместимости. ``code`` — стабильный машинный код
    (например ``unsupported_type:table``, ``external_media``,
    ``html_not_executable``); ``question_key`` пуст для package-level."""

    code: str
    severity: str = "info"        # info | warning | error
    detail: str = ""
    question_key: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CompatIssue:
        return cls(
            code=str(d.get("code") or ""),
            severity=str(d.get("severity") or "info"),
            detail=str(d.get("detail") or ""),
            question_key=str(d.get("question_key") or ""),
        )


@dataclass(frozen=True)
class CompatReport:
    """Итог классификации пакета/вопроса. ``status`` — CompatStatus;
    ``issues`` — полный список причин, без silent truncation."""

    status: CompatStatus = CompatStatus.UNSUPPORTED
    issues: tuple[CompatIssue, ...] = ()

    def codes(self) -> tuple[str, ...]:
        return tuple(i.code for i in self.issues)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CompatReport:
        return cls(
            status=_enum(CompatStatus, d.get("status"), CompatStatus.UNSUPPORTED),
            issues=tuple(CompatIssue.from_dict(i)
                         for i in (d.get("issues") or [])),
        )


@dataclass(frozen=True)
class AnswerReveal:
    """Каноническое раскрытие правильного ответа.

    Заполняется в ``RenderPlan.reveal`` ТОЛЬКО для PhaseKind.ANSWER —
    эта фаза публикуется после подтверждённого закрытия окна ответов.
    Для QUESTION/EXPLANATION ``reveal`` всегда None, и leak guard это
    проверяет (фазовая, а не substring-проверка: структурная изоляция
    важнее совпадения текста — легитимный вопрос не исключается из-за
    случайного вхождения alias).
    """

    kind: AnswerKind = AnswerKind.ALIASES
    display_text: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RenderPlan:
    """ПУБЛИЧНЫЙ план ОДНОГО разрешённого шага одной фазы вопроса.

    Строится ``build_render_plan`` и содержит только items текущего
    шага (``step_index`` из ``steps_total``): будущие шаги и фазы в
    план не попадают. ``reveal`` присутствует только у ANSWER-фазы
    (post-close). По построению здесь нет ``AnswerSpec`` для
    QUESTION/EXPLANATION, showman-контента будущих фаз и скрытых
    подсказок.
    """

    question_key: str
    phase: PhaseKind
    phase_index: int
    step_index: int = 0
    steps_total: int = 1
    items: tuple[ContentItem, ...] = ()
    duration_ms: int | None = None
    published_at_ms: int | None = None
    deadline_ms: int | None = None
    idempotency_key: str = ""
    reveal: AnswerReveal | None = None
    options: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> dict[str, Any]:
        """JSON-представление для сообщений/логов."""
        return asdict(self)


@dataclass(frozen=True)
class PublishMessage:
    """Одно сообщение Discord, опубликованное в рамках шага
    (их может быть несколько: текст + attachments, replic и т.п.)."""

    message_id: int
    content_kind: str = "text"      # text|image|audio|video|html|mixed
    detail: str = ""


@dataclass(frozen=True)
class PublishReceipt:
    """Подтверждение публикации шага (НЕ обязательно одно сообщение).

    Выдаётся renderer'ом только после успешной публикации ВСЕХ
    сообщений шага; до этого состояние — ``publishing`` без receipt.
    ``idempotency_key`` связывает receipt с RenderPlan и журналом
    ``quiz_v2_publish_journal`` (per-step durable record).
    """

    question_key: str
    phase: PhaseKind
    step_index: int
    channel_id: int
    messages: tuple[PublishMessage, ...] = ()
    published_at_ms: int = 0
    idempotency_key: str = ""
    generation: int = 0             # automod/playback generation fence

    @property
    def message_ids(self) -> tuple[int, ...]:
        return tuple(m.message_id for m in self.messages)


# ------------------------------------------------------- render plan API

_FORBIDDEN_PLAN_KEYS = {
    "answer", "answers", "right_answers", "right", "wrong_answers",
    "showman_comments", "scenario_atoms", "answer_spec",
}


def phase_steps(phase: Phase) -> tuple[tuple[ContentItem, ...], ...]:
    """Разбить items фазы на последовательные шаги показа.

    Items с общим ``parallel_group`` образуют один шаг (показываются
    одновременно); item без группы — отдельный шаг. Порядок шагов =
    порядок первого вхождения группы; порядок items внутри шага —
    порядок документа. Детерминированно, без догадок о семантике.
    """
    steps: list[list[ContentItem]] = []
    groups: dict[str, list[ContentItem]] = {}
    for item in phase.items:
        g = item.parallel_group
        if g is None:
            steps.append([item])
        elif g in groups:
            groups[g].append(item)
        else:
            groups[g] = [item]
            steps.append(groups[g])
    return tuple(tuple(s) for s in steps)


def answer_display_text(spec: AnswerSpec) -> str:
    """Канонический текст правильного ответа для ANSWER-фазы."""
    if spec.kind == AnswerKind.COMPOSITE and spec.composite:
        return " + ".join(spec.composite)
    if spec.kind == AnswerKind.NUMERIC and spec.numeric is not None:
        n = spec.numeric
        if n.minimum is not None and n.maximum is not None:
            rng = f"{n.minimum:g}–{n.maximum:g}"
            return f"{rng} {n.unit}".strip() if n.unit else rng
        if n.minimum is not None:
            return f"≥{n.minimum:g}"
        if n.maximum is not None:
            return f"≤{n.maximum:g}"
    if spec.kind is AnswerKind.CHOICE and spec.choices:
        correct = [c for c in spec.choices if c.correct]
        if correct:
            return ", ".join(c.text or c.id for c in correct)
        # Нет помеченного правильного варианта — НЕ угадываем
        # choices[0]: честный отказ лучше неверного раскрытия.
        return ""
    if spec.choices:
        correct = [c for c in spec.choices if c.correct]
        if correct:
            return ", ".join(c.text or c.id for c in correct)
    return spec.aliases[0] if spec.aliases else ""


def _assert_public_invariants(plan: RenderPlan,
                              phase: PhaseKind) -> None:
    """Фазовый leak guard (структурная изоляция, не substring).

    - Ключи ответа/ showman / scenario никогда не сериализуются ни в
      одну фазу (``plan_is_public``).
    - ``reveal`` существует только у ANSWER-фазы: для QUESTION и
      EXPLANATION обязан быть None — будущие раскрытия не утекают
      в вопросы, а EXPLANATION не дублирует ответ.
    Подстрока alias в тексте вопроса НЕ является утечкой: легитимный
    контент не исключается из-за совпадения текста.
    """
    if not plan_is_public(plan):
        raise V2Error("render_plan_private_keys")
    if phase is not PhaseKind.ANSWER and plan.reveal is not None:
        raise V2Error("render_plan_reveal_leak")


def build_render_plan(
    question: QuestionIR,
    phase: PhaseKind,
    *,
    step_index: int = 0,
    published_at_ms: int | None = None,
    deadline_ms: int | None = None,
    idempotency_key: str = "",
    merged: bool = False,
) -> RenderPlan:
    """Построить публичный RenderPlan одного шага фазы вопроса.

    План содержит только items шага ``step_index`` (0..steps_total-1)
    — не все будущие подсказки фазы. QUESTION — единственная фаза,
    доступная до дедлайна; ANSWER и EXPLANATION строятся только после
    подтверждённого закрытия окна (ответственность engine-адаптера).
    Обычный вопрос без отдельного answer-scenario: ANSWER-фаза
    ОБЯЗАТЕЛЬНА post-close и строится как reveal-only шаг
    (``items=()``, ``steps_total=1``) — отсутствие answer-медиа не
    отменяет раскрытие правильного ответа. Для QUESTION/EXPLANATION
    отсутствие фазы/шагов остаётся ``UnsupportedScenario``.
    Для ANSWER-фазы ``reveal`` обязан содержать правильный ответ —
    post-close публикация без него бессмысленна и запрещена.
    """
    target = question.phase(phase)
    reveal_only = False
    if target is None:
        if phase is not PhaseKind.ANSWER:
            raise UnsupportedScenario(
                "missing_phase", f"{question.question_key}:{phase.value}")
        steps: tuple[tuple[ContentItem, ...], ...] = ((),)
        reveal_only = True
    elif merged:
        # Single-message модель: ВСЕ items фазы — один шаг/одно
        # сообщение. Порядок документа сохраняется; последовательные
        # media уже скомпонованы AssetPipeline в synthetic __seq
        # группы (member-substitution на resolver-стороне).
        items = tuple(target.items)
        if not items:
            if phase is not PhaseKind.ANSWER:
                raise UnsupportedScenario(
                    "empty_phase",
                    f"{question.question_key}:{phase.value}")
            steps = ((),)
            reveal_only = True
        else:
            steps = (items,)
    else:
        steps = phase_steps(target)
        if not steps:
            if phase is not PhaseKind.ANSWER:
                raise UnsupportedScenario(
                    "empty_phase", f"{question.question_key}:{phase.value}")
            steps = ((),)
            reveal_only = True
    if step_index < 0 or step_index >= len(steps):
        raise UnsupportedScenario(
            "step_out_of_range",
            f"{question.question_key}:{phase.value}:{step_index}")
    reveal = None
    if phase is PhaseKind.ANSWER:
        display = answer_display_text(question.answer)
        if not display:
            raise UnsupportedScenario(
                "empty_answer_reveal", question.question_key)
        reveal = AnswerReveal(
            kind=question.answer.kind, display_text=display,
            extra={"answer_kind": question.answer.kind.value})
    idx = (next((p.sort_key() for p in question.phases
                 if p.kind == phase), _PHASE_RANK.get(phase, 0)))
    plan_extra: dict[str, Any] = {}
    if target is not None:
        plan_extra["phase_extra"] = dict(target.extra)
    if reveal_only:
        plan_extra["reveal_only"] = True
    if merged:
        plan_extra["single_message"] = True
    plan = RenderPlan(
        question_key=question.question_key,
        phase=phase,
        phase_index=idx,
        step_index=step_index,
        steps_total=len(steps),
        items=steps[step_index],
        duration_ms=(target.duration_ms if target is not None else None),
        published_at_ms=published_at_ms,
        deadline_ms=deadline_ms,
        idempotency_key=idempotency_key,
        reveal=reveal,
        options=(dict(target.options) if target is not None else {}),
        extra=plan_extra,
    )
    _assert_public_invariants(plan, phase)
    return plan


def plan_is_public(plan: RenderPlan) -> bool:
    """True, если сериализованный план не содержит запрещённых ключей."""
    forbidden: list[str] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                kl = str(k).lower()
                if kl in _FORBIDDEN_PLAN_KEYS:
                    forbidden.append(f"{path}.{k}")
                walk(v, f"{path}.{k}")
        elif isinstance(node, (list, tuple)):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")

    walk(plan.to_public_dict(), "plan")
    return not forbidden


# --------------------------------------------------------- serialization

def _src_tuple(refs: tuple[SourceRef, ...]) -> list[dict[str, Any]]:
    return [asdict(r) for r in refs]


def question_ir_to_dict(q: QuestionIR) -> dict[str, Any]:
    return asdict(q)


def question_ir_from_dict(d: dict[str, Any]) -> QuestionIR:
    return QuestionIR.from_dict(d)


def theme_ir_to_dict(t: ThemeIR) -> dict[str, Any]:
    return asdict(t)


def round_ir_to_dict(r: RoundIR) -> dict[str, Any]:
    return asdict(r)


def ir_package_to_dict(p: PackageIR) -> dict[str, Any]:
    return asdict(p)


def ir_package_from_dict(d: dict[str, Any]) -> PackageIR:
    return PackageIR.from_dict(d)


def render_plan_to_dict(p: RenderPlan) -> dict[str, Any]:
    return p.to_public_dict()
