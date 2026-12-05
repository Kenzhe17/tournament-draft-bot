"""Quiz Time V2 — integration preflight & compat classifier (Agent 07).

Единая точка классификации «играбельности» ревизии ДО старта сессии:
``/quiz packs``, ``/quiz preview``, ``/quiz approve`` и ``/quiz start``
(V2-режим) используют ``preflight_package`` — тот же набор проверок,
что engine применяет в ``session.build_session_plan`` (Agent 04), но
без запуска игры и без Discord.

§12 canonical admission gate (``admission_report``/``classify_admission``)
— финальный арбитр playable-допуска поверх трёх уровней:
structural / prepared-technical / runtime readiness. Использует
канонические reason codes ``contracts.R_*`` и
``contracts.PLAYABLE_ANSWER_KINDS``. Статусы вопросов:
``supported`` | ``unsupported`` | ``invalid`` | ``pending`` |
``playable`` | ``runtime_blocked``. Дефект вопроса не смешивается
с временной невозможностью запуска (pending/runtime_blocked).

Классификация по каждому вопросу (legacy API):
- ``playable`` — все обязательные условия выполнены;
- ``excluded`` — с причиной ``skipped_reason``.

Никаких молчаливых преобразований: вопрос либо playable, либо
исключён с причиной. Engine (04) остаётся исполнителем плана —
preflight лишь заранее показывает результат admission gate.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from services.quiz_time.v2 import contracts as C

# §6.6: default maximum window 180с, owner-configurable.
DEFAULT_MAX_WINDOW_MS = 180_000
# §6.6: playback_duration + 10с буфер после обязательных медиа.
BUFFER_AFTER_MEDIA_MS = 10_000
DEFAULT_QUESTION_MS = 30_000


@dataclass(frozen=True)
class QuestionGate:
    """Результат классификации одного вопроса."""

    question_key: str
    playable: bool
    reason: str = ""


@dataclass(frozen=True)
class PreflightReport:
    """Сводный отчёт по пакету/ревизии."""

    package_key: str
    revision_id: int | None
    status: str                     # playable | partial | blocked
    questions_total: int
    questions_playable: int
    excluded: tuple[QuestionGate, ...] = ()
    issues: tuple[C.CompatIssue, ...] = ()
    max_window_ms: int = DEFAULT_MAX_WINDOW_MS

    @property
    def playable(self) -> bool:
        return self.questions_playable > 0

    def excluded_reasons(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for g in self.excluded:
            out[g.reason] = out.get(g.reason, 0) + 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_key": self.package_key,
            "revision_id": self.revision_id,
            "status": self.status,
            "questions_total": self.questions_total,
            "questions_playable": self.questions_playable,
            "excluded": [
                {"question_key": g.question_key, "reason": g.reason}
                for g in self.excluded],
            "issues": [
                {"code": i.code, "severity": i.severity,
                 "detail": i.detail, "question_key": i.question_key}
                for i in self.issues],
            "excluded_reasons": self.excluded_reasons(),
            "max_window_ms": self.max_window_ms,
        }


def _asset_map(
    asset_manifest: Iterable[C.AssetManifestEntry]
        | Mapping[str, C.AssetManifestEntry] | None,
) -> dict[str, C.AssetManifestEntry]:
    if asset_manifest is None:
        return {}
    if isinstance(asset_manifest, Mapping):
        return dict(asset_manifest)
    return {e.key: e for e in asset_manifest}


def _iter_questions(ir: Any) -> Iterable[C.QuestionIR]:
    """PackageIR (объект) или dict IR из store — оба варианта."""
    if isinstance(ir, C.PackageIR):
        return list(ir.iter_questions())
    if isinstance(ir, Mapping):
        pkg = C.ir_package_from_dict(ir)
        return list(pkg.iter_questions())
    return []


def _collect_issues(questions: Iterable[C.QuestionIR]
                    ) -> tuple[C.CompatIssue, ...]:
    out: list[C.CompatIssue] = []
    for q in questions:
        for d in getattr(q, "diagnostics", ()) or ():
            if isinstance(d, C.CompatIssue):
                out.append(d)
            elif d:
                out.append(C.CompatIssue(
                    code="diagnostic", severity="info",
                    detail=str(d), question_key=q.question_key))
    return tuple(out)


def _fallback_playback_ms(question: C.QuestionIR) -> int:
    """Консервативная оценка playback QUESTION-фазы без session-модуля:
    сумма max(duration_ms) по sequential step'ам (parallel_group —
    один шаг), только wait_for_finish элементы."""
    phase = question.phase(C.PhaseKind.QUESTION)
    if phase is None:
        return 0
    steps: dict[str, int] = {}
    order: list[str] = []
    for item in phase.items:
        if not item.wait_for_finish:
            continue
        g = item.parallel_group or f"__item_{id(item)}"
        if g not in steps:
            steps[g] = 0
            order.append(g)
        steps[g] = max(steps[g], int(item.duration_ms or 0))
    return sum(steps[g] for g in order)


def _playback_ms(question: C.QuestionIR) -> int:
    """ playback_ms через engine (Agent 04) когда модуль доступен —
    единая формула §6.5/§6.6; иначе локальная оценка."""
    try:
        from services.quiz_time.v2 import session as _sess
        return int(_sess.playback_ms_for(question))
    except Exception:  # модуль 04 ещё не влит / любой сбой  # noqa: BLE001
        return _fallback_playback_ms(question)


def _window_ms(playback_ms: int, *, question_ms: int,
               media_buffer_ms: int) -> int:
    """§6.6: max(configured, playback + buffer), cap — снаружи."""
    return max(int(question_ms), int(playback_ms) + int(media_buffer_ms))


def _classify_question_fallback(
    q: C.QuestionIR,
    assets: Mapping[str, C.AssetManifestEntry],
    *,
    question_ms: int,
    media_buffer_ms: int,
    max_window_ms: int,
) -> QuestionGate:
    """Структурная классификация без session-модуля (pre-merge).

    Зеркалит порядок проверок ``session._plan_question`` — коды
    причин совпадают, чтобы отчёт preflight совпадал с
    ``SessionPlan.skipped_reason`` после merge."""
    key = q.question_key
    if getattr(q, "status", "active") != "active":
        return QuestionGate(key, False, f"question_{q.status}")
    if q.phase(C.PhaseKind.QUESTION) is None:
        return QuestionGate(key, False, "missing_question_phase")
    spec = q.answer
    if spec is not None and spec.kind == C.AnswerKind.CHOICE:
        return QuestionGate(key, False, "unsupported:choice")
    if spec is None:
        return QuestionGate(key, False, "empty_answer")
    if spec.kind == C.AnswerKind.NUMERIC:
        if spec.numeric is None:
            return QuestionGate(key, False, "empty_answer")
    elif not (spec.aliases or spec.composite):
        return QuestionGate(key, False, "empty_answer")
    phase = q.phase(C.PhaseKind.QUESTION)
    required: list[str] = list(getattr(q, "media_asset_keys", ()) or ())
    required.extend(it.asset_key for it in (phase.items if phase else ())
                    if it.asset_key)
    for k in dict.fromkeys(required):
        entry = assets.get(k)
        if entry is None or entry.status != C.AssetStatus.STORED:
            return QuestionGate(key, False, f"asset_not_ready:{k}")
    has_content = any(
        it.kind == C.ItemKind.TEXT and str(it.value or "").strip()
        or it.asset_key for it in (phase.items if phase else ()))
    if not has_content:
        return QuestionGate(key, False, "empty_question_content")
    window = _window_ms(
        _playback_ms(q), question_ms=question_ms,
        media_buffer_ms=media_buffer_ms)
    if window > int(max_window_ms):
        return QuestionGate(key, False, f"window_exceeded:{window}")
    return QuestionGate(key, True)


def classify_question(
    q: C.QuestionIR,
    assets: Mapping[str, C.AssetManifestEntry] | None = None,
    *,
    question_ms: int = DEFAULT_QUESTION_MS,
    media_buffer_ms: int = BUFFER_AFTER_MEDIA_MS,
    max_window_ms: int = DEFAULT_MAX_WINDOW_MS,
) -> QuestionGate:
    """Классифицировать один QuestionIR.

    Если доступен ``session.build_session_plan`` (Agent 04) —
    используется он (единый источник истины). Иначе — локальный
    fallback с теми же кодами причин."""
    amap = dict(assets or {})
    try:
        from services.quiz_time.v2 import session as _sess
        from services.quiz_time.v2.session import V2SessionConfig
        cfg = V2SessionConfig(question_ms=int(question_ms),
                              media_buffer_ms=int(media_buffer_ms),
                              max_window_ms=int(max_window_ms))
        plan = _sess.build_session_plan(
            [q], config=cfg, assets=amap)
        qp = plan.questions[0] if plan.questions else None
        if qp is None:
            return QuestionGate(q.question_key, False, "not_in_plan")
        if qp.usable:
            return QuestionGate(q.question_key, True)
        return QuestionGate(
            q.question_key, False, qp.skipped_reason or "unknown")
    except ImportError:
        return _classify_question_fallback(
            q, amap, question_ms=question_ms,
            media_buffer_ms=media_buffer_ms, max_window_ms=max_window_ms)


def preflight_package(
    ir: Any,
    asset_manifest: Iterable[C.AssetManifestEntry]
        | Mapping[str, C.AssetManifestEntry] | None = None,
    *,
    revision_id: int | None = None,
    question_ms: int = DEFAULT_QUESTION_MS,
    pause_seconds: int = 15,
    media_buffer_ms: int = BUFFER_AFTER_MEDIA_MS,
    max_window_ms: int = DEFAULT_MAX_WINDOW_MS,
    config: Any = None,
) -> PreflightReport:
    """Классифицировать весь пакет/IR ревизии.

    ``ir`` — ``PackageIR`` или store-JSONB dict. ``config``
    опционально пробрасывается в ``build_session_plan`` (Agent 04);
    без него — per-question классификация с default V2SessionConfig.
    Parallel question groups не поддерживаются (§12.5).
    """
    questions = list(_iter_questions(ir))
    assets = _asset_map(asset_manifest)
    package_key = ""
    if isinstance(ir, C.PackageIR):
        package_key = ir.package_key
    elif isinstance(ir, Mapping):
        package_key = str(ir.get("package_key") or "")

    if config is not None:
        # Полный путь через engine: один SessionPlan на пакет —
        # точно тот же результат, что будет в игре.
        try:
            from services.quiz_time.v2 import session as _sess
            plan = _sess.build_session_plan(
                questions, config=config, assets=assets)
            excluded = tuple(
                QuestionGate(qp.question.question_key, False,
                             qp.skipped_reason or "unknown")
                for qp in plan.questions if not qp.usable)
            playable = sum(1 for qp in plan.questions if qp.usable)
            status = ("playable" if playable == len(questions)
                      else "partial" if playable else "blocked")
            return PreflightReport(
                package_key=package_key, revision_id=revision_id,
                status=status, questions_total=len(questions),
                questions_playable=playable, excluded=excluded,
                issues=_collect_issues(questions),
                max_window_ms=int(getattr(config, "max_window_ms",
                                          max_window_ms)))
        except ImportError:
            pass  # fallback ниже

    excluded: list[QuestionGate] = []
    playable = 0
    for q in questions:
        gate = classify_question(
            q, assets, question_ms=question_ms,
            media_buffer_ms=media_buffer_ms, max_window_ms=max_window_ms)
        if gate.playable:
            playable += 1
        else:
            excluded.append(gate)
    status = ("playable" if playable == len(questions)
              else "partial" if playable else "blocked")
    return PreflightReport(
        package_key=package_key, revision_id=revision_id, status=status,
        questions_total=len(questions), questions_playable=playable,
        excluded=tuple(excluded), issues=_collect_issues(questions),
        max_window_ms=int(max_window_ms))


# ============================================================ §12 gate
#
# Canonical admission gate: Supported / Unsupported / Invalid /
# Pending / Playable / Runtime Blocked. Три уровня — structural
# (IR выразим), prepared technical (media sandbox/limits), runtime
# readiness (engine plan + window + coverage). Канонические reason
# codes — contracts.R_*; PLAYABLE_ANSWER_KINDS — contracts.


class AdmissionStatus:
    """Итоговые статусы вопроса/пакета (§12 + TZ Agent 07)."""

    SUPPORTED = "supported"             # structural+technical ok, runtime не оценён
    UNSUPPORTED = "unsupported"         # детерминированное исключение
    INVALID = "invalid"                 # дефект вопроса (не playable никогда)
    PENDING = "pending"                 # временная невозможность (assets не готовы)
    PLAYABLE = "playable"               # все уровни пройдены
    RUNTIME_BLOCKED = "runtime_blocked"  # runtime-уровень fail (gate/coverage)


@dataclass(frozen=True)
class LevelResult:
    """Результат одного уровня совместимости (§12.2)."""

    name: str                        # structural | technical | runtime
    ok: bool | None                  # None — уровень не оценивался
    reason: str = ""
    stage: str = ""


@dataclass(frozen=True)
class QuestionAdmission:
    """Полный admission-вердикт одного вопроса."""

    question_key: str
    ordinal: int
    status: str                      # AdmissionStatus.*
    primary_reason: str = ""         # канонический R_* код
    primary_stage: str = ""          # structural|media|timeline|coverage|runtime
    structural: LevelResult = field(
        default_factory=lambda: LevelResult("structural", None))
    technical: LevelResult = field(
        default_factory=lambda: LevelResult("technical", None))
    runtime: LevelResult = field(
        default_factory=lambda: LevelResult("runtime", None))
    answer_kind: str = ""
    media_kinds: tuple[str, ...] = ()
    mechanism: str = ""
    playback_ms: int = 0
    window_ms: int = 0
    ux_class: str = ""                # native_playable|composed_playable|…
    playable: bool = False
    engine_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_key": self.question_key,
            "ordinal": self.ordinal,
            "status": self.status,
            "primary_reason": self.primary_reason,
            "primary_stage": self.primary_stage,
            "structural_ok": self.structural.ok,
            "structural_reason": self.structural.reason,
            "technical_ok": self.technical.ok,
            "technical_reason": self.technical.reason,
            "runtime_ok": self.runtime.ok,
            "runtime_reason": self.runtime.reason,
            "answer_kind": self.answer_kind,
            "media_kinds": list(self.media_kinds),
            "mechanism": self.mechanism,
            "playback_ms": self.playback_ms,
            "window_ms": self.window_ms,
            "ux_class": self.ux_class,
            "playable": self.playable,
            "engine_reason": self.engine_reason,
        }


@dataclass(frozen=True)
class AdmissionReport:
    """Сводный admission-отчёт пакета/ревизии."""

    package_key: str
    revision_id: int | None
    status: str                      # playable|partial|blocked|pending
    questions: tuple[QuestionAdmission, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def questions_total(self) -> int:
        return len(self.questions)

    @property
    def playable_count(self) -> int:
        return self.counts.get(AdmissionStatus.PLAYABLE, 0)

    def reason_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for q in self.questions:
            if q.primary_reason:
                out[q.primary_reason] = out.get(q.primary_reason, 0) + 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_key": self.package_key,
            "revision_id": self.revision_id,
            "status": self.status,
            "questions_total": self.questions_total,
            "counts": dict(self.counts),
            "reason_counts": self.reason_counts(),
            "questions": [q.to_dict() for q in self.questions],
        }


def _map_importer_reason(q: C.QuestionIR) -> tuple[str, str]:
    """status/exclude_reason/diagnostics импортёра -> (canonical code,
    invalid|unsupported)."""
    status = getattr(q, "status", "active")
    reason = getattr(q, "exclude_reason", None) or ""
    diag = " ".join(getattr(q, "diagnostics", ()) or ())
    blob = f"{reason} {diag}".lower()
    if status == "excluded":
        if "no_question_phase" in blob or "missing_phase" in blob:
            return C.R_MISSING_PHASE, "invalid"
        if "empty" in blob:
            return C.R_EMPTY_ANSWER, "invalid"
        return C.R_INVALID_QUESTION, "invalid"
    if status == "unsupported":
        if "question_type" in blob or "mechanic" in blob \
                or "scenario" in blob or "script" in blob \
                or "group_atoms" in blob:
            return C.R_UNSUPPORTED_MECHANIC, "unsupported"
        if "media" in blob and ("html" in blob or "interactive" in blob):
            return C.R_UNSUPPORTED_MEDIA_KIND, "unsupported"
        if "answer" in blob:
            kind = getattr(getattr(q, "answer", None), "kind", None)
            if kind in (C.AnswerKind.CHOICE, C.AnswerKind.NUMERIC):
                return C.R_ANSWER_KIND_NOT_PLAYABLE, "unsupported"
            return C.R_UNSUPPORTED_ANSWER_KIND, "unsupported"
        return C.R_UNSUPPORTED_QTYPE, "unsupported"
    return "", ""


def _phase_has_required_items(phase: C.Phase | None) -> bool:
    """Есть ли обязательные (не publish_after_ms-hint) items в фазе."""
    if phase is None:
        return False
    for it in phase.items:
        if _hint_offset_ms(it) is not None:
            continue
        return True
    return False


def _hint_offset_ms(item: Any) -> int | None:
    try:
        from services.quiz_time.v2 import session as _sess
        return _sess._hint_offset_ms(item)
    except Exception:  # noqa: BLE001
        opts = getattr(item, "options", None) or {}
        ext = getattr(item, "extra", None) or {}
        off = opts.get("publish_after_ms", ext.get("publish_after_ms"))
        try:
            v = int(off) if off is not None else None
        except (TypeError, ValueError):
            v = None
        return v if v is not None and v > 0 else None


# Single-message лимиты Discord (embed+attachments): QUESTION и
# ANSWER — РАЗНЫЕ сообщения, лимиты применяются к каждой фазе
# отдельно. Резерв под header/footer/reveal-tail (scorer-строки,
# «Ответ:», перерыв) — ~700 символов в reveal-сообщении.
_SINGLE_MSG_MAX_ATTACH = 10
_SINGLE_MSG_TEXT_BUDGET = 3400
_SINGLE_MSG_REVEAL_TAIL = 700


def _ux_playback_eval(q: C.QuestionIR) -> tuple[str, str]:
    """Оценка фактического UX single-message модели.

    Возвращает (ux_class, violation):
    - ``native_playable`` — весь контент фазы влезает в одно
      сообщение без композиции (native audio/video/image players);
    - ``composed_playable`` — есть однородные ``__seq`` группы:
      AssetPipeline компонует их в один файл (порядок/тайминг
      сохраняются внутри композиции);
    - ``unsupported_playback`` — вопрос не выразим одним сообщением
      без потери смысла (превышение лимитов).
    Смешанные __seq группы (image+audio и т.п.) НЕ компонуются —
    все элементы показываются одновременно в одном сообщении
    (native_playable: одновременный показ не теряет содержимого).
    """
    has_composed = False
    for ph in (C.PhaseKind.QUESTION, C.PhaseKind.ANSWER):
        phase = q.phase(ph)
        if phase is None:
            continue
        text_len = 0
        attach_est = 0
        seq_groups: dict[str, tuple[set[C.ItemKind], int]] = {}
        for it in phase.items:
            if it.kind is C.ItemKind.TEXT:
                text_len += len(str(it.value or ""))
            elif it.asset_key:
                attach_est += 1
                g = it.parallel_group or ""
                if g.startswith("__seq"):
                    kinds, n = seq_groups.get(g, (set(), 0))
                    kinds.add(it.kind)
                    seq_groups[g] = (kinds, n + 1)
        for kinds, n in seq_groups.values():
            if len(kinds) == 1 and n >= 2:
                has_composed = True
                attach_est -= (n - 1)  # seq -> один composed attach
        budget = (_SINGLE_MSG_TEXT_BUDGET
                  + (_SINGLE_MSG_REVEAL_TAIL
                     if ph is C.PhaseKind.ANSWER else 0))
        if attach_est > _SINGLE_MSG_MAX_ATTACH \
                or text_len > budget:
            return ("composed_playable" if has_composed
                    else "native_playable"), C.R_UNSUPPORTED_PLAYBACK
    return ("composed_playable" if has_composed
            else "native_playable"), ""


def _composition_requirements(
        q: C.QuestionIR) -> list[tuple[str, str]]:
    """(phase_kind, parallel_group) композиции, обязательных для
    вопроса — зеркало ``AssetPipeline._prepare_compositions``:

    - ``__au*`` — одиночное аудио -> cover-MP4;
    - ``__seq*`` — последовательные media -> единый файл
      (без композиции порядок теряется -> unsupported);
    - custom group ровно 1 image + 1 audio -> av-MP4.
    Прочие группы native-совместимы и композиции не требуют.
    """
    req: list[tuple[str, str]] = []
    for phase in q.phases:
        groups: dict[str, list[C.ContentItem]] = {}
        for it in phase.items:
            if (it.parallel_group and it.asset_key
                    and it.kind in (C.ItemKind.IMAGE, C.ItemKind.AUDIO,
                                    C.ItemKind.VIDEO)):
                groups.setdefault(it.parallel_group, []).append(it)
        for g, items in groups.items():
            if g.startswith(("__au", "__seq")):
                req.append((phase.kind.value, g))
                continue
            media = [i for i in items
                     if i.kind in (C.ItemKind.IMAGE, C.ItemKind.AUDIO,
                                   C.ItemKind.VIDEO)]
            kinds = sorted(i.kind for i in media)
            if kinds == sorted([C.ItemKind.IMAGE, C.ItemKind.AUDIO]):
                req.append((phase.kind.value, g))
    return req


def _comp_file_integrity(entry: C.AssetManifestEntry,
                         prepared_dir: Any) -> bool:
    """Файл композиции реально существует и соответствует manifest.

    Manifest-запись сама по себе не доказательство: LRU мог удалить
    prepared-файл или запись могла указывать на corrupt/missing
    blob. Проверяем flat-name контракт AssetStore.prepared_path +
    size + sha256 (когда заявлены)."""
    import hashlib
    from pathlib import Path

    rel = str(getattr(entry, "prepared_path", "") or "")
    if not rel:
        return False
    if ("/" in rel or "\\" in rel or rel.startswith(".")
            or ".tmp-" in rel):
        return False
    p = Path(prepared_dir) / rel
    try:
        if not p.is_file():
            return False
        size = int(getattr(entry, "size", 0) or 0)
        if size and p.stat().st_size != size:
            return False
        sha = str(getattr(entry, "sha256", "") or "").lower()
        if sha:
            h = hashlib.sha256()
            with p.open("rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() != sha:
                return False
    except (OSError, ValueError):
        return False
    return True


def _missing_compositions(
        q: C.QuestionIR,
        assets: Mapping[str, C.AssetManifestEntry],
        prepared_dir: Any = None,
) -> list[str]:
    """Обязательные композиции без свежей manifest-записи.

    Запись валидна только при ``extra.qt2_comp.policy ==
    COMPOSITION_POLICY_VERSION`` — устаревшие/чужие политики не
    засчитываются (owner mandate: versioned composition policy).
    При переданном ``prepared_dir`` файл композиции обязан
    существовать и совпадать по size/sha256 — голый manifest
    entry недостаточен (owner mandate: fail closed)."""
    req = _composition_requirements(q)
    if not req:
        return []
    try:
        from services.quiz_time.v2 import assets as _A
        policy = _A.COMPOSITION_POLICY_VERSION
    except Exception:  # noqa: BLE001 — fail closed: нет константы —
        policy = -1     # ни одна запись не совпадёт -> unsupported
    have: dict[tuple[str, str, str], C.AssetManifestEntry] = {}
    for e in assets.values():
        extra = getattr(e, "extra", None) or {}
        comp = extra.get("qt2_comp") if isinstance(extra, dict) else None
        if not isinstance(comp, dict):
            continue
        if comp.get("policy") != policy:
            continue
        have[(str(comp.get("question_key") or ""),
              str(comp.get("phase") or ""),
              str(comp.get("group") or ""))] = e
    missing: list[str] = []
    for ph, g in req:
        key = (q.question_key, ph, g)
        entry = have.get(key)
        if entry is None:
            missing.append(f"{ph}:{g}")
            continue
        if prepared_dir is not None \
                and not _comp_file_integrity(entry, prepared_dir):
            missing.append(f"{ph}:{g}")
    return missing


def _question_media_kinds(q: C.QuestionIR) -> tuple[str, ...]:
    kinds = {C.ItemKind.TEXT.value}
    for p in q.phases:
        for it in p.items:
            if it.kind is not None:
                kinds.add(it.kind.value)
    return tuple(sorted(kinds))


def _question_mechanism(q: C.QuestionIR) -> str:
    extra = getattr(q, "extra", {}) or {}
    at = str(extra.get("answer_type") or "").strip().lower()
    qt = str(getattr(q, "question_type", "") or "").strip().lower()
    if at:
        return f"answer_type:{at}"
    return qt or "simple"


def classify_admission(
    q: C.QuestionIR,
    assets: Mapping[str, C.AssetManifestEntry] | None = None,
    *,
    question_ms: int = DEFAULT_QUESTION_MS,
    media_buffer_ms: int = BUFFER_AFTER_MEDIA_MS,
    max_window_ms: int = DEFAULT_MAX_WINDOW_MS,
    config: Any = None,
    prepared_dir: Any = None,
) -> QuestionAdmission:
    """Canonical admission gate для одного QuestionIR (§12).

    Три уровня: structural → technical (media) → runtime (engine
    plan + window). Playable answer kinds ограничены
    ``PLAYABLE_ANSWER_KINDS``; механики — simple/text (default
    mappings). Дефект вопроса (INVALID) не смешивается с временной
    невозможностью (PENDING) и runtime-блокировкой."""
    key = q.question_key
    ordinal = int(getattr(q, "ordinal", 0) or 0)
    spec = q.answer
    answer_kind = spec.kind.value if spec is not None else ""
    media_kinds = _question_media_kinds(q)
    mechanism = _question_mechanism(q)

    structural_reason = ""
    structural_invalid = False

    # --- уровень 1: structural -------------------------------------
    mapped_code, mapped_kind = _map_importer_reason(q)
    if mapped_code:
        structural_reason = mapped_code
        structural_invalid = mapped_kind == "invalid"
    else:
        qphase = q.phase(C.PhaseKind.QUESTION)
        aphase = q.phase(C.PhaseKind.ANSWER)
        if qphase is None:
            structural_reason = C.R_MISSING_PHASE
            structural_invalid = True
        elif not _phase_has_required_items(qphase):
            structural_reason = C.R_EMPTY_PHASE
            structural_invalid = True
        elif aphase is None:
            # §12.4: ANSWER-фаза обязательна (reveal-only допустим,
            # но фаза должна существовать).
            structural_reason = C.R_MISSING_PHASE
            structural_invalid = True
        elif spec is None:
            structural_reason = C.R_EMPTY_ANSWER
            structural_invalid = True
        elif spec.kind not in C.PLAYABLE_ANSWER_KINDS:
            structural_reason = C.R_ANSWER_KIND_NOT_PLAYABLE
        elif spec.kind == C.AnswerKind.COMPOSITE:
            if not spec.composite:
                structural_reason = C.R_EMPTY_ANSWER
                structural_invalid = True
        elif not tuple(a for a in spec.aliases if str(a).strip()):
            structural_reason = C.R_EMPTY_ANSWER
            structural_invalid = True
        if not structural_reason:
            for p in q.phases:
                for it in p.items:
                    if it.kind is C.ItemKind.HTML:
                        structural_reason = C.R_UNSUPPORTED_MEDIA_KIND
                        break
                if structural_reason:
                    break
        if not structural_reason:
            qt = str(getattr(q, "question_type", "") or "").strip().lower()
            if qt not in ("", "simple", "text"):
                structural_reason = C.R_UNSUPPORTED_MECHANIC

    structural = LevelResult(
        "structural", ok=(structural_reason == ""),
        reason=structural_reason, stage="structural")

    # Single-message UX: класс воспроизведения + проверка лимитов
    # одного Discord-сообщения (attachments/text). Не зависит от
    # asset-manifest — чисто структурная оценка IR.
    ux_class, ux_violation = _ux_playback_eval(q)

    # --- AutoMod answer coverage (canonical shared contract) --------
    # Playable answer specs must be FULLY hideable by Discord-safe
    # regex within rule budgets — otherwise engine-accepted variants
    # would stay visible (spoilers) or be unscorable. This check is
    # spec-level (no assets needed) and lives HERE so every consumer
    # of admission_report agrees: legacy start, flagged selection,
    # selection preview, Quiz Library compat, runtime preflight.
    coverage_reason = ""
    if structural.ok and spec is not None \
            and spec.kind in C.PLAYABLE_ANSWER_KINDS:
        try:
            from services.quiz_time.v2 import automod as _AM
            _AM.require_coverage(spec, question_key=key)
        except Exception as exc:  # noqa: BLE001 — fail closed
            coverage_reason = str(exc)[:200] or "automod_uncoverable"

    # --- уровень 2: prepared technical (media/assets) --------------
    tech_pending = False
    tech_reason = ""
    if not structural.ok:
        technical = LevelResult("technical", None,
                                "skipped:structural_fail", "media")
    elif assets is None:
        tech_pending = True
        tech_reason = "not_evaluated"
        technical = LevelResult("technical", None, tech_reason, "media")
    else:
        amap = dict(assets)
        required: list[str] = list(
            getattr(q, "media_asset_keys", ()) or ())
        qphase = q.phase(C.PhaseKind.QUESTION)
        required.extend(it.asset_key
                        for it in (qphase.items if qphase else ())
                        if it.asset_key)
        for k in dict.fromkeys(required):
            entry = amap.get(k)
            if entry is None:
                tech_pending = True
                tech_reason = f"{C.R_ASSET_NOT_READY}:{k}"
                break
            st = getattr(entry.status, "value", entry.status)
            if st == C.AssetStatus.PENDING.value:
                tech_pending = True
                tech_reason = f"{C.R_ASSET_NOT_READY}:{k}"
                break
            if st != C.AssetStatus.STORED.value:
                tech_reason = f"{C.R_ASSET_NOT_READY}:{k}"
                break
        if tech_pending:
            technical = LevelResult("technical", None, tech_reason, "media")
        elif tech_reason:
            technical = LevelResult("technical", False, tech_reason, "media")
        else:
            comp_missing = _missing_compositions(q, amap, prepared_dir)
            if comp_missing:
                tech_reason = (
                    f"{C.R_UNSUPPORTED_PLAYBACK}:composition_missing:"
                    f"{comp_missing[0]}")
                technical = LevelResult(
                    "technical", False, tech_reason, "media")
            else:
                technical = LevelResult("technical", True, "", "media")

    # --- timeline validation (window) -------------------------------
    playback = _playback_ms(q)
    window = _window_ms(playback, question_ms=question_ms,
                        media_buffer_ms=media_buffer_ms)
    window_exceeded = window > int(max_window_ms)

    # --- уровень 3: runtime readiness -------------------------------
    runtime = LevelResult("runtime", None)
    engine_reason = ""
    if structural.ok and technical.ok:
        try:
            from services.quiz_time.v2 import session as _sess
            cfg = config or _sess.V2SessionConfig(
                question_ms=int(question_ms),
                media_buffer_ms=int(media_buffer_ms),
                max_window_ms=int(max_window_ms))
            plan = _sess.build_session_plan(
                [q], config=cfg, assets=dict(assets or {}))
            qp = plan.questions[0] if plan.questions else None
            if qp is not None and qp.usable:
                runtime = LevelResult("runtime", True, "", "runtime")
            else:
                engine_reason = (
                    qp.skipped_reason if qp else "not_in_plan") or "unknown"
                if "window_exceeded" in engine_reason:
                    runtime = LevelResult("runtime", False,
                                          C.R_WINDOW_EXCEEDED, "timeline")
                else:
                    runtime = LevelResult("runtime", False,
                                          C.R_ASSET_NOT_READY, "runtime")
        except ImportError:
            runtime = LevelResult("runtime", None,
                                  "engine_unavailable", "runtime")
        except Exception as exc:  # engine failure — fail closed  # noqa: BLE001
            runtime = LevelResult("runtime", False, "engine_error",
                                  "runtime")
            engine_reason = f"engine_error:{exc}"

    # --- итоговый статус --------------------------------------------
    if not structural.ok:
        status = (AdmissionStatus.INVALID if structural_invalid
                  else AdmissionStatus.UNSUPPORTED)
        primary_reason = structural.reason
        primary_stage = "structural"
    elif ux_violation:
        status = AdmissionStatus.UNSUPPORTED
        primary_reason = ux_violation
        primary_stage = "playback"
    elif coverage_reason:
        status = AdmissionStatus.UNSUPPORTED
        primary_reason = coverage_reason
        primary_stage = "coverage"
    elif tech_pending:
        status = AdmissionStatus.PENDING
        primary_reason = tech_reason or C.R_ASSET_NOT_READY
        primary_stage = "media"
    elif not technical.ok:
        status = AdmissionStatus.UNSUPPORTED
        primary_reason = tech_reason or C.R_ASSET_NOT_READY
        primary_stage = "media"
    elif window_exceeded:
        status = AdmissionStatus.UNSUPPORTED
        primary_reason = C.R_WINDOW_EXCEEDED
        primary_stage = "timeline"
    elif runtime.ok is False:
        status = (AdmissionStatus.UNSUPPORTED
                  if runtime.reason == C.R_WINDOW_EXCEEDED
                  else AdmissionStatus.RUNTIME_BLOCKED)
        primary_reason = runtime.reason or C.R_ASSET_NOT_READY
        primary_stage = runtime.stage
    elif runtime.ok is True:
        status = AdmissionStatus.PLAYABLE
        primary_reason = ""
        primary_stage = ""
    else:
        status = AdmissionStatus.SUPPORTED
        primary_reason = ""
        primary_stage = ""

    return QuestionAdmission(
        question_key=key, ordinal=ordinal, status=status,
        primary_reason=primary_reason, primary_stage=primary_stage,
        structural=structural, technical=technical, runtime=runtime,
        answer_kind=answer_kind, media_kinds=media_kinds,
        mechanism=mechanism, playback_ms=int(playback),
        window_ms=int(window), ux_class=ux_class,
        playable=(status == AdmissionStatus.PLAYABLE),
        engine_reason=engine_reason)


def admission_report(
    ir: Any,
    asset_manifest: Iterable[C.AssetManifestEntry]
        | Mapping[str, C.AssetManifestEntry] | None = None,
    *,
    revision_id: int | None = None,
    question_ms: int = DEFAULT_QUESTION_MS,
    media_buffer_ms: int = BUFFER_AFTER_MEDIA_MS,
    max_window_ms: int = DEFAULT_MAX_WINDOW_MS,
    config: Any = None,
    prepared_dir: Any = None,
) -> AdmissionReport:
    """Canonical admission gate для всего пакета/IR ревизии.

    Каждый вопрос проходит ``classify_admission`` — реальный
    canonical pipeline (IR → asset status → engine session plan →
    window). Пакет: playable — все PLAYABLE; partial — есть
    playable; pending — только pending без definitive-отказов;
    blocked — иначе."""
    questions = list(_iter_questions(ir))
    assets = _asset_map(asset_manifest)
    package_key = ""
    if isinstance(ir, C.PackageIR):
        package_key = ir.package_key
    elif isinstance(ir, Mapping):
        package_key = str(ir.get("package_key") or "")

    verdicts = tuple(
        classify_admission(
            q, assets if asset_manifest is not None else None,
            question_ms=question_ms, media_buffer_ms=media_buffer_ms,
            max_window_ms=max_window_ms, config=config,
            prepared_dir=prepared_dir)
        for q in questions)
    counts: dict[str, int] = {}
    for v in verdicts:
        counts[v.status] = counts.get(v.status, 0) + 1
    playable = counts.get(AdmissionStatus.PLAYABLE, 0)
    pending = counts.get(AdmissionStatus.PENDING, 0)
    definitive_fail = sum(
        counts.get(s, 0) for s in (
            AdmissionStatus.UNSUPPORTED, AdmissionStatus.INVALID,
            AdmissionStatus.RUNTIME_BLOCKED))
    if playable == len(verdicts) and verdicts:
        status = "playable"
    elif playable:
        status = "partial"
    elif pending and not definitive_fail:
        status = "pending"
    else:
        status = "blocked"
    return AdmissionReport(
        package_key=package_key, revision_id=revision_id, status=status,
        questions=verdicts, counts=counts)
