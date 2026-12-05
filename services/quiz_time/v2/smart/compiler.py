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


def _numeric_roundtrip_ok(cand_text: str, canonical: str) -> bool:
    """Candidate word-form must parse back to the same integer as a
    numeric canonical (or vice versa)."""
    cn = N.normalize(canonical)
    nn = EQ._word_to_int(cn.surface)
    cand_n = EQ._word_to_int(N.normalize(cand_text).surface)
    digits_c = _digits_of(cn.surface.replace(" ", ""))
    digits_a = _digits_of(N.normalize(cand_text).surface)
    if digits_c and digits_c.lstrip("+-").isdigit():
        try:
            base = int(digits_c)
        except ValueError:
            return False
        # candidate must equal base numerically: either same digits
        # or a word form parsing to base.
        if digits_a == digits_c:
            return True
        return cand_n == base
    if nn is not None:
        # canonical is words; candidate digits must equal it.
        return digits_a.isdigit() and int(digits_a) == nn or \
            cand_n == nn
    return False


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


# ------------------------------------------------------------ main compile

def compile_answer_spec(spec: C.AnswerSpec, *, question_key: str,
                        revision_id: int = 0,
                        answer_kind_hint: str | None = None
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
        # dedupe: same key OR same compact (separator-only variants
        # are the same accepted string — amendment F).
        if nf.key in seen_keys or (nf.compact and nf.compact in seen_compact):
            return
        # digit/negation guard for GENERATED variants vs their L0
        # base (L0 entries pass base_norm=None — they ARE the base).
        if base_norm is not None:
            reason = _candidate_allowed(t, cls, base_norm)
            if reason:
                rejected.append(S.RejectedVariant(t[:120], reason, prov))
                return
        seen_keys.add(nf.key)
        if nf.compact:
            seen_compact.add(nf.compact)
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

    # ---- coverage: reuse the REAL AutoMod compiler over accepted
    # texts — pattern count/lengths are measured, not estimated.
    accepted_texts = [a.text for a in accepted]
    synth = C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                         aliases=tuple(accepted_texts),
                         case_sensitive=spec.case_sensitive)
    cov = V2A.build_answer_coverage(synth)
    covered_texts = set((cov.by_answer or {}).keys())
    uncovered = tuple(t for t in accepted_texts
                      if t not in covered_texts
                      and not any(N.same_answer(t, k)
                                  for k in covered_texts))
    overflow: tuple[str, ...] = ()
    if cov.rejected:
        status = "uncoverable"
        overflow = tuple(r.key for r in cov.rejected
                         if "budget" in r.reason or "too_many" in r.reason)
        if overflow:
            status = "budget_overflow"
    elif uncovered:
        status = "partial_budget" if cov.patterns else "uncoverable"
    else:
        status = "full"
    verdict = S.CoverageVerdict(
        status=status,
        accepted_alias_count=len(accepted),
        covered_alias_count=len(accepted_texts) - len(uncovered),
        regex_count=len(cov.patterns),
        regex_budget=V2A.MAX_REGEX_PATTERNS,
        pattern_lengths=tuple(len(p) for p in cov.patterns),
        uncovered=uncovered,
        overflow_candidates=overflow)

    widening = sum(1 for a in accepted
                   if a.provenance.layer != "L0")
    accepted_keys = [a.norm.key for a in accepted]
    prov_rules = [a.provenance.rule for a in accepted if a.provenance.rule]
    pattern_digest = hashlib.sha256(
        "\x1f".join(sorted(cov.patterns)).encode("utf-8")).hexdigest()
    fingerprint = S.compute_fingerprint(
        question_key=question_key, canonical=canonical,
        accepted_keys=accepted_keys, pattern_digest=pattern_digest,
        provenance_rules=prov_rules)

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
                                  else str(q.answer.kind)))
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
