"""Quiz Time V2 — integration preflight & compat classifier (Agent 07).

Единая точка классификации «играбельности» ревизии ДО старта сессии:
``/quiz packs``, ``/quiz preview``, ``/quiz approve`` и ``/quiz start``
(V2-режим) используют ``preflight_package`` — тот же набор проверок,
что engine применяет в ``session.build_session_plan`` (Agent 04), но
без запуска игры и без Discord.

Классификация по каждому вопросу:
- ``playable`` — все обязательные условия выполнены;
- ``excluded`` — с стабильной причиной ``skipped_reason``
  (``question_inactive``, ``missing_question_phase``, ``empty_answer``,
  ``unsupported:choice``, ``asset_not_ready:<key>``,
  ``window_exceeded:<ms>``, ``empty_question_content``).

Никаких молчаливых преобразований: вопрос либо playable, либо
исключён с причиной. Engine (04) остаётся финальным арбитром —
preflight лишь заранее показывает тот же результат.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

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
        from services.quiz_time.v2 import session as _sess  # noqa: PLC0415
        return int(_sess.playback_ms_for(question))
    except Exception:  # модуль 04 ещё не влит / любой сбой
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
    required: list[str] = []
    for k in getattr(q, "media_asset_keys", ()) or ():
        required.append(k)
    for it in (phase.items if phase else ()):
        if it.asset_key:
            required.append(it.asset_key)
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
        from services.quiz_time.v2 import session as _sess  # noqa: PLC0415
        from services.quiz_time.v2.session import V2SessionConfig  # noqa: PLC0415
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
    groups: Any = None,
) -> PreflightReport:
    """Классифицировать весь пакет/IR ревизии.

    ``ir`` — ``PackageIR`` или store-JSONB dict. ``config``/``groups``
    опционально пробрасываются в ``build_session_plan`` (Agent 04);
    без них — per-question классификация с default V2SessionConfig.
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
            from services.quiz_time.v2 import session as _sess  # noqa: PLC0415
            plan = _sess.build_session_plan(
                questions, config=config, assets=assets, groups=groups)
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
