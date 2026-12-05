"""Smart Answers — P0 shadow compiler.

Compiles an immutable ``AcceptedAnswerSet`` per question from the
L0 ``AnswerSpec`` + deterministic L2 equivalents. SHADOW-ONLY: the
output is persisted as a compiled artifact; AutoMod and the Answer
Engine keep consuming ``AnswerSpec`` until the P2 flag-gated cutover.

Guarantees (owner amendments):
- B: compile failure NEVER affects gameplay/admission — callers wrap
  in try/except; missing artifact under legacy mode is fine.
- C: artifact keyed by (revision_id, question_key, fingerprint) —
  append-only, changed compiler -> new fingerprint -> new row.
- D: coverage measured in actual regex count/lengths.
- E: ``matching_mode="whole_message"`` is the smart default;
  legacy phrase-matching differences are reported by the shadow
  diff, not silently merged.
- F: identical canonicals across questions allowed; equivalent
  aliases dedupe; collisions checked vs wrong answers are NOT
  possible in V2 IR (wrong_answers are dropped at import) —
  documented limitation; class guards + numeric round-trip
  validation cover the rest.
- G: numeric classes never get word-expanded unless the candidate
  parses back to the SAME integer; identifiers/versions/ordinals
  get no typo or equivalence expansion.
"""
from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from services.quiz_time.v2 import automod as V2A
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.smart import equivalents as EQ
from services.quiz_time.v2.smart import normalize as N
from services.quiz_time.v2.smart import spec as S

MAX_ALIAS_TEXT = 200          # sanity bound per accepted string
MAX_ACCEPTED_TOTAL = 200      # per-question accepted cap (budget
                              # guard; real limit is regex budget)

_NEGATION_RE = EQ._NEGATION_RE


@dataclass(frozen=True)
class CompileIssue:
    question_key: str
    code: str
    detail: str = ""


@dataclass
class CompileReport:
    """Per-revision shadow summary — counts only, no answer content
    (amendment H: details live in artifacts, not logs)."""

    revision_id: int = 0
    questions_total: int = 0
    compiled: int = 0
    playable_legacy: int = 0
    coverage_full: int = 0
    coverage_uncoverable: int = 0
    coverage_budget_overflow: int = 0
    accepted_total: int = 0
    rejected_total: int = 0
    widening_candidates: int = 0   # L2 aliases beyond L0 count
    elapsed_ms: float = 0.0
    issues: list[CompileIssue] = field(default_factory=list)
    fingerprints: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision_id": self.revision_id,
            "questions_total": self.questions_total,
            "compiled": self.compiled,
            "playable_legacy": self.playable_legacy,
            "coverage_full": self.coverage_full,
            "coverage_uncoverable": self.coverage_uncoverable,
            "coverage_budget_overflow": self.coverage_budget_overflow,
            "accepted_total": self.accepted_total,
            "rejected_total": self.rejected_total,
            "widening_candidates": self.widening_candidates,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "issues": [{"question_key": i.question_key, "code": i.code,
                        "detail": i.detail[:200]} for i in self.issues],
            "fingerprints": dict(self.fingerprints),
        }


# ------------------------------------------------------------ class guards

def _digits_of(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def _candidate_allowed(cand_text: str, cls: EQ.AnswerClass,
                       base_norm: N.NormalizedForm) -> str | None:
    """Class-gated validation of ONE generated candidate against its
    L0 base alias. Returns rejection reason or None."""
    cn = N.normalize(cand_text)
    if not cn.surface or not cn.key:
        return "empty_candidate"
    if len(cn.surface) > MAX_ALIAS_TEXT:
        return "candidate_too_long"
    # Numeric safety (amendment G): number/short_id/version/date/
    # negation classes — candidate must not introduce/change digits
    # unless it is a verified numeric-equal word form.
    strict_digit = cls.name in ("number", "short_id", "version",
                                "date") or cls.negation_sensitive
    if strict_digit:
        cand_digits = _digits_of(cn.surface)
        base_digits = _digits_of(base_norm.surface)
        if cand_digits != base_digits:
            # word forms carry no digits — allowed ONLY when the
            # candidate round-trips to the same integer (number class).
            if cls.name in ("number", "number_word") \
                    and not cand_digits \
                    and _numeric_roundtrip_ok(cand_text,
                                              base_norm.surface):
                pass
            else:
                return "digit_change"
    # Negation overlay: negation token presence must match base.
    if cls.negation_sensitive or base_norm.surface != cn.surface and \
            _NEGATION_RE.search(base_norm.surface):
        if bool(_NEGATION_RE.search(cn.surface)) != \
                bool(_NEGATION_RE.search(base_norm.surface)):
            return "negation_change"
        for tok in ("не", "no", "not", "without", "без", "never",
                    "никогда"):
            if re.search(rf"(?<!\w){re.escape(tok)}(?!\w)",
                         base_norm.surface) and \
                    not re.search(rf"(?<!\w){re.escape(tok)}(?!\w)",
                                  cn.surface):
                return "negation_token_dropped"
    return None


def _parse_numeric(text: str):
    """Exact numeric parse (P0.4): sign, decimal separator, word
    forms. Returns Decimal|int|None — never lossy digit-concat."""
    from decimal import Decimal, InvalidOperation
    s = N.normalize(text).surface
    if not s:
        return None
    if re.fullmatch(r"[+-]?\d+", s):
        try:
            return Decimal(s)
        except InvalidOperation:
            return None
    if re.fullmatch(r"[+-]?\d+[.,]\d+", s):
        try:
            return Decimal(s.replace(",", "."))
        except InvalidOperation:
            return None
    # thousands/space grouping is AMBIGUOUS (amendment G) — refuse.
    if re.fullmatch(r"[+-]?\d{1,3}([\s\u00a0]\d{3})+", s):
        return None
    w = EQ._word_to_int(s)
    return Decimal(w) if w is not None else None


def _numeric_roundtrip_ok(cand_text: str, canonical: str) -> bool:
    """Candidate must parse to the EXACT same numeric value as the
    base — sign, decimals and precision preserved. -42 != 42,
    4.2 != 42, 01 != 1 for identifiers (handled by class guards)."""
    a = _parse_numeric(cand_text)
    b = _parse_numeric(canonical)
    return a is not None and b is not None and a == b


def _class_for_alias(text: str, cls: EQ.AnswerClass,
                     answer_kind: str) -> EQ.AnswerClass:
    """Per-alias class refinement: inside a multi-alias spec each
    alias keeps the question class unless its own shape is stricter
    (e.g. numeric alias inside a text question -> number)."""
    n = N.normalize(text)
    own = EQ.classify(n, answer_kind=answer_kind)
    # stricter wins for zero-tolerance classes
    strict = {"number", "short_id", "version", "date"}
    if own.name in strict and cls.name not in strict:
        return EQ.AnswerClass(own.name, own.negation_sensitive or
                              cls.negation_sensitive)
    if cls.negation_sensitive and not own.negation_sensitive:
        return EQ.AnswerClass(cls.name, True)
    return cls


_FLEX_WRAPPED_RE = re.compile(r"^\(\?i\)\\b\(\?:(.*)\)\\b$", re.DOTALL)
_STRICT_LITERAL_RE = re.compile(r"^[+-]?[\d][\d.,]*$")


def _alias_coverage_parts(text: str, *, case_sensitive: bool,
                           answer_class: str
                           ) -> tuple[list[str], list[str]]:
    """(ready_patterns, bodies) for whole-message coverage (P0.2).

    - case_sensitive -> ``\\A\\s*lit\\s*\\z`` ready pattern (already WM).
    - strict numeric literal surface («42», «-42», «4.2», «01») ->
      sign/decimal-guarded anchored pattern: prefix class excludes
      ``+ - .`` and digits so «-42»/«142»/«4.2» can never match «42».
    - flex alias patterns ``(?i)\\b(?:BODY)\\b`` -> BODY re-wrapped by
      the planner's ``\\A[^\\w]*(?:…)…\\z``.
    - legacy guard shapes (``^``/``$`` numeric) -> kept ready.
    """
    surface = N.normalize(text).surface
    if not surface:
        return [], []
    pats, reason = V2A._candidate_patterns(
        text, case_sensitive=case_sensitive)
    if reason or not pats:
        return [], []
    # strict literal: pure numeric surface in a zero-tolerance class
    if (not case_sensitive
            and answer_class in ("number", "short_id", "version",
                                 "date")
            and _STRICT_LITERAL_RE.match(surface)):
        lit = re.escape(surface)
        pat = (f"(?i)\\A[^\\w.+\\-]*(?:{lit})[^\\w]*\\z")
        return ([pat] if len(pat) <= V2A.MAX_REGEX_LENGTH else []), []
    ready: list[str] = []
    bodies: list[str] = []
    for p in pats:
        if p.startswith("\\A"):
            ready.append(p)          # already whole-message literal
            continue
        m = _FLEX_WRAPPED_RE.match(p)
        if m:
            bodies.append(m.group(1))
            continue
        ready.append(p)              # guard-shaped: keep as-is
    return ready, bodies


# ------------------------------------------------------------ main compile

def compile_answer_spec(spec: C.AnswerSpec, *, question_key: str,
                        revision_id: int = 0,
                        answer_kind_hint: str | None = None,
                        wrong_answers: Iterable[str] = ()
                        ) -> S.AcceptedAnswerSet:
    """Compile one AnswerSpec -> AcceptedAnswerSet. Never raises for
    content problems — they land in ``rejected``/``coverage``; raises
    only on programmer error."""
    t0 = time.perf_counter()
    kind = answer_kind_hint or (
        spec.kind.value if hasattr(spec.kind, "value") else str(spec.kind))
    canonical = C.answer_display_text(spec) or ""
    neg_overlay = any(_NEGATION_RE.search(a or "")
                      for a in list(spec.aliases) + [canonical])

    accepted: list[S.AcceptedAlias] = []
    rejected: list[S.RejectedVariant] = []
    seen_keys: set[str] = set()
    # wrong-answer collision guards (P1): generated candidates that
    # normalize to a known WRONG answer are rejected — never silently
    # widen acceptance onto a distractor.
    wrong_keys: set[str] = set()
    wrong_compact: set[str] = set()
    for w in wrong_answers or ():
        wn = N.normalize(str(w or ""))
        if wn.key:
            wrong_keys.add(wn.key)
        if wn.compact:
            wrong_compact.add(wn.compact)
    # compact-key dedupe is CLASS-AWARE (P0.1): separator-insensitive
    # classes only. «4.2»/«42», «-42»/«42», «v1.2»/«v12», «01»/«1»
    # (identifiers), «C++»/«C» must NEVER merge — their compact forms
    # collide while semantics differ, and one normalized form is not
    # necessarily covered by the same Discord regex.
    _COMPACT_SAFE = {"free_text", "name_multi"}
    _SEP_RE = re.compile(r"[\s\-]+")
    # separator-only compact: strips whitespace/hyphens but KEEPS
    # other punctuation — «C++»->«c++» never equals «C»->«c», while
    # «санкт-петербург»/«санкт петербург»/«санктпетербург» merge.
    seen_compact: set[str] = set()
    l0_texts: list[str] = []

    def _prov(layer: str, source: str, rule: str = "",
              approved: str | None = None) -> S.AliasProvenance:
        return S.AliasProvenance(layer=layer, source=source, rule=rule,
                                 approved_by=approved)

    def _add(text: str, prov: S.AliasProvenance, cls: EQ.AnswerClass,
             display: bool,
             base_norm: N.NormalizedForm | None = None) -> None:
        t = str(text or "").strip()
        if not t or len(t) > MAX_ALIAS_TEXT:
            if t:
                rejected.append(S.RejectedVariant(
                    t[:120], "alias_too_long_or_empty", prov))
            return
        nf = N.normalize(t)
        if not nf.surface:
            rejected.append(S.RejectedVariant(t[:120],
                                              "normalizes_empty", prov))
            return
        # dedupe: exact key always; compact equality ONLY for
        # separator-insensitive classes sharing the same punct_class
        # (amendment F + P0.1). L0 entries were added first, so the
        # kept surface is always the highest-provenance one.
        dup = nf.key in seen_keys
        sep_c = _SEP_RE.sub("", nf.surface) if nf.punct_class in \
            _COMPACT_SAFE else ""
        if not dup and sep_c and sep_c in seen_compact:
            dup = True
        if dup:
            return
        # digit/negation guard for GENERATED variants vs their L0
        # base (L0 entries pass base_norm=None — they ARE the base).
        if base_norm is not None:
            reason = _candidate_allowed(t, cls, base_norm)
            if reason is None and (
                    nf.key in wrong_keys or
                    (nf.compact and nf.punct_class in _COMPACT_SAFE
                     and nf.compact in wrong_compact)):
                reason = "wrong_answer_collision"
            if reason:
                rejected.append(S.RejectedVariant(t[:120], reason, prov))
                return
        seen_keys.add(nf.key)
        if sep_c:
            seen_compact.add(sep_c)
        accepted.append(S.AcceptedAlias(
            text=nf.surface, norm=nf, provenance=prov,
            answer_class=cls.name, display=display))

    # ---- L0: original aliases (immutable source preservation)
    base_cls = EQ.classify(N.normalize(canonical),
                           answer_kind=answer_kind_hint or kind)
    q_cls = EQ.AnswerClass(
        base_cls.name, base_cls.negation_sensitive or neg_overlay)
    for a in spec.aliases:
        t = str(a or "").strip()
        if not t:
            continue
        l0_texts.append(t)
        _add(t, _prov("L0", "siq"), _class_for_alias(t, q_cls, kind),
             display=False)   # P0: canonical-only display (amend.
                              # 3); L0 aliases need organizer opt-in.
    if spec.kind == C.AnswerKind.COMPOSITE and spec.composite:
        joined = " ".join(str(p) for p in spec.composite).strip()
        if joined:
            _add(joined, _prov("L0", "siq", "composite_join"),
                 EQ.AnswerClass("multi_element", neg_overlay),
                 display=False)
    if spec.kind == C.AnswerKind.NUMERIC and spec.numeric is not None:
        # canonical numeric strings already arrive as aliases; add
        # word-form equivalents for enumerated values (L2).
        for v in V2A.numeric_rule_values(spec.numeric):
            if isinstance(v, float) and not v.is_integer():
                continue
            iv = int(v)
            for cand in EQ._int_to_words_variants(iv):
                _add(cand.text,
                     _prov("L2", "numeric_expand", cand.rule),
                     EQ.AnswerClass("number_word", neg_overlay),
                     display=False)
    if not accepted and not rejected:
        rejected.append(S.RejectedVariant(
            canonical or "<empty>", "empty_answer",
            _prov("L0", "siq")))

    # ---- L2: deterministic equivalents per accepted L0 string
    l0_snapshot = list(accepted)
    for base in l0_snapshot:
        if base.provenance.layer != "L0":
            continue
        # per-alias class: strictest of question class and the alias's
        # own shape (numeric alias inside a text question -> number).
        cls = _class_for_alias(base.text, q_cls, kind)
        for cand in EQ.generate_candidates(base.text, cls):
            _add(cand.text,
                 _prov("L2", "equivalents", cand.rule), cls,
                 display=False, base_norm=base.norm)

    # ---- coverage (P0.2/P0.4/P1): smart whole-message semantics.
    # Each accepted alias -> bodies (flex surfaces) or ready patterns
    # (case-sensitive literal, strict numeric literals, legacy guard
    # shapes that cannot be re-wrapped). Bodies are packed by the
    # deterministic planner into <=10 patterns <=260 chars.
    from services.quiz_time.v2.smart import planner as PL

    bodies_per_alias: dict[str, list[str]] = {}
    ready_per_alias: dict[str, list[str]] = {}
    for a in accepted:
        rdy, bod = _alias_coverage_parts(
            a.text, case_sensitive=spec.case_sensitive,
            answer_class=a.answer_class)
        if rdy:
            ready_per_alias[a.text] = rdy
        if bod:
            bodies_per_alias[a.text] = bod
        if not rdy and not bod:
            rejected.append(S.RejectedVariant(
                a.text[:120], "automod_uncoverable",
                _prov("L0" if a.provenance.layer == "L0" else "L2",
                      "coverage")))

    plan = PL.plan_bodies(bodies_per_alias,
                          case_sensitive=spec.case_sensitive)
    # ready patterns each need their own slot; merge into budget
    ready_flat = [p for pats in ready_per_alias.values() for p in pats]
    total_patterns = len(plan.patterns) + len(ready_flat)
    overflow_aliases = list(plan.uncovered)
    budget_overflow = total_patterns > V2A.MAX_REGEX_PATTERNS
    if budget_overflow:
        # deterministic: aliases covered by planned groups stay;
        # report ready-pattern aliases as overflow candidates.
        overflow_aliases = sorted(
            set(overflow_aliases) |
            set(ready_per_alias.keys()))

    all_patterns = [pp.pattern for pp in plan.patterns] + ready_flat
    pattern_lengths = tuple(len(p) for p in all_patterns)
    # alias -> covering patterns (planned group pattern + ready)
    alias_to_patterns: dict[str, list[str]] = {}
    for pp in plan.patterns:
        for k in pp.alias_keys:
            alias_to_patterns.setdefault(k, []).append(pp.pattern)
    for k, pats in ready_per_alias.items():
        alias_to_patterns.setdefault(k, []).extend(pats)

    accepted_texts = [a.text for a in accepted]
    uncovered = tuple(t for t in accepted_texts
                      if t not in alias_to_patterns)
    if cov_rejected := [r for r in rejected
                        if r.reason == "automod_uncoverable"]:
        uncovered = tuple(sorted(set(uncovered) |
                                 {r.candidate for r in cov_rejected}))
    if budget_overflow:
        status = "budget_overflow"
    elif uncovered:
        status = "partial_budget" if all_patterns else "uncoverable"
    elif not all_patterns:
        status = "uncoverable"
    else:
        status = "full"
    verdict = S.CoverageVerdict(
        status=status,
        accepted_alias_count=len(accepted),
        covered_alias_count=len(accepted_texts) - len(uncovered),
        regex_count=len(all_patterns),
        regex_budget=V2A.MAX_REGEX_PATTERNS,
        pattern_lengths=pattern_lengths,
        uncovered=uncovered,
        overflow_candidates=tuple(overflow_aliases),
        patterns=tuple(all_patterns),
        by_alias={k: tuple(v) for k, v in alias_to_patterns.items()},
        matching_mode="whole_message")

    widening = sum(1 for a in accepted
                   if a.provenance.layer != "L0")
    accepted_keys = [a.norm.key for a in accepted]
    prov_rules = [a.provenance.rule for a in accepted if a.provenance.rule]
    pattern_digest = hashlib.sha256(
        "\x1f".join(sorted(all_patterns)).encode("utf-8")).hexdigest()
    fingerprint = S.compute_fingerprint(
        question_key=question_key, canonical=canonical,
        accepted_keys=accepted_keys, pattern_digest=pattern_digest,
        provenance_rules=prov_rules,
        matching_mode="whole_message",
        answer_kind=kind,
        case_sensitive=bool(spec.case_sensitive),
        by_alias={k: list(v) for k, v in alias_to_patterns.items()})

    # display: canonical only (amendment 3)
    display = (canonical,) if canonical else ()

    elapsed = (time.perf_counter() - t0) * 1000.0
    return S.AcceptedAnswerSet(
        spec_version=S.ACCEPTANCE_SPEC_VERSION,
        question_key=question_key, revision_id=revision_id,
        canonical=canonical, answer_kind=kind,
        accepted=tuple(accepted), rejected=tuple(rejected),
        display_aliases=display,
        answer_class=q_cls.name,
        negation_sensitive=bool(q_cls.negation_sensitive),
        coverage=verdict, compiler_fingerprint=fingerprint,
        matching_mode="whole_message",
        extra={"compile_ms": round(elapsed, 3),
               "l0_alias_count": len(l0_texts),
               "widening_candidates": widening})


def compile_package(pkg: C.PackageIR, *, revision_id: int = 0
                    ) -> tuple[dict[str, S.AcceptedAnswerSet], CompileReport]:
    """Compile every question of a PackageIR. Per-question failures
    are isolated into ``report.issues`` — one bad question never
    aborts the revision shadow compile (amendment B)."""
    rep = CompileReport(revision_id=revision_id)
    artifacts: dict[str, S.AcceptedAnswerSet] = {}
    t0 = time.perf_counter()
    for q in pkg.iter_questions():
        rep.questions_total += 1
        try:
            art = compile_answer_spec(
                q.answer, question_key=q.question_key,
                revision_id=revision_id,
                answer_kind_hint=(q.answer.kind.value
                                  if hasattr(q.answer.kind, "value")
                                  else str(q.answer.kind)),
                wrong_answers=(q.extra or {}).get("wrong_answers") or ())
        except Exception as exc:  # noqa: BLE001 — shadow must not raise
            rep.issues.append(CompileIssue(
                q.question_key, "compile_exception",
                f"{type(exc).__name__}:{exc}"))
            continue
        artifacts[q.question_key] = art
        rep.compiled += 1
        rep.accepted_total += len(art.accepted)
        rep.rejected_total += len(art.rejected)
        rep.widening_candidates += int(
            art.extra.get("widening_candidates") or 0)
        rep.fingerprints[q.question_key] = art.compiler_fingerprint
        if art.coverage.status == "full":
            rep.coverage_full += 1
        elif art.coverage.status == "budget_overflow":
            rep.coverage_budget_overflow += 1
        else:
            rep.coverage_uncoverable += 1
        # legacy playable comparison: would the LEGACY spec compile?
        try:
            leg = V2A.build_answer_coverage(q.answer)
            if leg.patterns and not leg.rejected:
                rep.playable_legacy += 1
        except Exception:  # noqa: BLE001,S110 — shadow telemetry only
            pass
    rep.elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return artifacts, rep
