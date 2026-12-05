"""Smart Answers — ``AcceptedAnswerSet`` v1 contract.

Implements docs/quiz-time-v2/smart-answers/ACCEPTANCE_CONTRACT.md.
Frozen immutable artifacts; the compiler fingerprint covers spec
version + normalization version + class policy + accepted keys +
provenance rule ids + compiled pattern digest (amendment C).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal

from services.quiz_time.v2.smart import normalize as N

ACCEPTANCE_SPEC_VERSION = "acceptance/1"
CLASS_POLICY_VERSION = "class-policy/1"

Layer = Literal["L0", "L2", "L3", "L4", "L5"]


@dataclass(frozen=True)
class AliasProvenance:
    """Where an accepted/rejected variant came from."""

    layer: str            # L0|L2|L3|L4|L5
    source: str           # "siq" | "numeric_expand" | "translit_table"
                          # | "organizer:<id>" | "typo_gen:<policy>"
                          # | "ai_suggest:<model>:<ver>"
    rule: str = ""        # generator rule id, e.g. "num_word_ru"
    approved_by: str | None = None
    rejected_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"layer": self.layer, "source": self.source,
                "rule": self.rule, "approved_by": self.approved_by,
                "rejected_reason": self.rejected_reason}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AliasProvenance:
        return cls(layer=str(d.get("layer") or ""),
                   source=str(d.get("source") or ""),
                   rule=str(d.get("rule") or ""),
                   approved_by=(str(d["approved_by"])
                                if d.get("approved_by") else None),
                   rejected_reason=(str(d["rejected_reason"])
                                    if d.get("rejected_reason") else None))


@dataclass(frozen=True)
class AcceptedAlias:
    text: str                    # accepted string as typed/displayed
    norm: N.NormalizedForm
    provenance: AliasProvenance
    answer_class: str
    display: bool = False        # reveal-safe? L0/L3-approved only

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "norm": {
                "norm_version": self.norm.norm_version,
                "surface": self.norm.surface,
                "key": self.norm.key,
                "compact": self.norm.compact,
                "tokens": list(self.norm.tokens),
                "script": self.norm.script.value,
                "punct_class": self.norm.punct_class,
            },
            "provenance": self.provenance.to_dict(),
            "answer_class": self.answer_class,
            "display": self.display,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AcceptedAlias:
        nd = d.get("norm") or {}
        return cls(
            text=str(d.get("text") or ""),
            norm=N.NormalizedForm(
                norm_version=str(nd.get("norm_version") or N.NORM_VERSION),
                surface=str(nd.get("surface") or ""),
                key=str(nd.get("key") or ""),
                compact=str(nd.get("compact") or ""),
                tokens=tuple(str(t) for t in (nd.get("tokens") or ())),
                script=N.Script(str(nd.get("script") or "empty")),
                punct_class=str(nd.get("punct_class") or "free_text")),
            provenance=AliasProvenance.from_dict(d.get("provenance") or {}),
            answer_class=str(d.get("answer_class") or "free_text"),
            display=bool(d.get("display")))


@dataclass(frozen=True)
class RejectedVariant:
    candidate: str
    reason: str
    provenance: AliasProvenance

    def to_dict(self) -> dict[str, Any]:
        return {"candidate": self.candidate, "reason": self.reason,
                "provenance": self.provenance.to_dict()}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RejectedVariant:
        return cls(candidate=str(d.get("candidate") or ""),
                   reason=str(d.get("reason") or ""),
                   provenance=AliasProvenance.from_dict(
                       d.get("provenance") or {}))


@dataclass(frozen=True)
class CoverageVerdict:
    """Amendment D: budget measured in ACTUAL regex patterns and
    their lengths — never equated with alias count."""

    status: str                    # full|partial_budget|uncoverable|
                                   # budget_overflow
    accepted_alias_count: int
    covered_alias_count: int
    regex_count: int
    regex_budget: int              # 10
    pattern_lengths: tuple[int, ...]
    uncovered: tuple[str, ...]     # accepted texts with no pattern
    overflow_candidates: tuple[str, ...]  # dropped for budget
    # P0.5: immutable reproduction data — actual patterns and the
    # pattern->alias mapping, so the artifact stands alone without
    # depending on future compiler behavior.
    patterns: tuple[str, ...] = ()
    by_alias: dict[str, tuple[str, ...]] = field(default_factory=dict)
    matching_mode: str = "whole_message"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "accepted_alias_count": self.accepted_alias_count,
            "covered_alias_count": self.covered_alias_count,
            "regex_count": self.regex_count,
            "regex_budget": self.regex_budget,
            "pattern_lengths": list(self.pattern_lengths),
            "uncovered": list(self.uncovered),
            "overflow_candidates": list(self.overflow_candidates),
            "patterns": list(self.patterns),
            "by_alias": {k: list(v) for k, v in self.by_alias.items()},
            "matching_mode": self.matching_mode,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CoverageVerdict:
        return cls(
            status=str(d.get("status") or "uncoverable"),
            accepted_alias_count=int(d.get("accepted_alias_count") or 0),
            covered_alias_count=int(d.get("covered_alias_count") or 0),
            regex_count=int(d.get("regex_count") or 0),
            regex_budget=int(d.get("regex_budget") or 10),
            pattern_lengths=tuple(int(x) for x in
                                  (d.get("pattern_lengths") or ())),
            uncovered=tuple(str(x) for x in (d.get("uncovered") or ())),
            overflow_candidates=tuple(str(x) for x in
                                      (d.get("overflow_candidates") or ())),
            patterns=tuple(str(x) for x in (d.get("patterns") or ())),
            by_alias={str(k): tuple(str(p) for p in v)
                      for k, v in (d.get("by_alias") or {}).items()},
            matching_mode=str(d.get("matching_mode") or "whole_message"))


@dataclass(frozen=True)
class AcceptedAnswerSet:
    spec_version: str
    question_key: str
    revision_id: int
    canonical: str
    answer_kind: str               # aliases|composite|numeric|choice
    accepted: tuple[AcceptedAlias, ...]
    rejected: tuple[RejectedVariant, ...]
    display_aliases: tuple[str, ...]
    answer_class: str
    negation_sensitive: bool
    coverage: CoverageVerdict
    compiler_fingerprint: str
    matching_mode: str = "whole_message"   # amendment E default
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec_version": self.spec_version,
            "question_key": self.question_key,
            "revision_id": self.revision_id,
            "canonical": self.canonical,
            "answer_kind": self.answer_kind,
            "accepted": [a.to_dict() for a in self.accepted],
            "rejected": [r.to_dict() for r in self.rejected],
            "display_aliases": list(self.display_aliases),
            "answer_class": self.answer_class,
            "negation_sensitive": self.negation_sensitive,
            "coverage": self.coverage.to_dict(),
            "compiler_fingerprint": self.compiler_fingerprint,
            "matching_mode": self.matching_mode,
            "extra": dict(self.extra),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AcceptedAnswerSet:
        return cls(
            spec_version=str(d.get("spec_version") or ACCEPTANCE_SPEC_VERSION),
            question_key=str(d.get("question_key") or ""),
            revision_id=int(d.get("revision_id") or 0),
            canonical=str(d.get("canonical") or ""),
            answer_kind=str(d.get("answer_kind") or "aliases"),
            accepted=tuple(AcceptedAlias.from_dict(a)
                           for a in (d.get("accepted") or ())),
            rejected=tuple(RejectedVariant.from_dict(r)
                           for r in (d.get("rejected") or ())),
            display_aliases=tuple(str(x) for x in
                                  (d.get("display_aliases") or ())),
            answer_class=str(d.get("answer_class") or "free_text"),
            negation_sensitive=bool(d.get("negation_sensitive")),
            coverage=CoverageVerdict.from_dict(d.get("coverage") or {}),
            compiler_fingerprint=str(d.get("compiler_fingerprint") or ""),
            matching_mode=str(d.get("matching_mode") or "whole_message"),
            extra=dict(d.get("extra") or {}))


def compute_fingerprint(*, question_key: str, canonical: str,
                        accepted_keys: list[str],
                        pattern_digest: str,
                        provenance_rules: list[str],
                        matching_mode: str = "whole_message",
                        answer_kind: str = "aliases",
                        case_sensitive: bool = False,
                        by_alias: dict[str, list[str]] | None = None
                        ) -> str:
    """Amendment C + P0.5: covers spec/norm/class-policy versions,
    matching mode, AnswerKind, case sensitivity, accepted keys,
    provenance rule ids, compiled pattern digest AND the
    pattern->alias mapping — the fingerprint identifies the exact
    compiled acceptance behavior, not just its inputs."""
    payload = {
        "spec": ACCEPTANCE_SPEC_VERSION,
        "norm": N.NORM_VERSION,
        "class_policy": CLASS_POLICY_VERSION,
        "question_key": question_key,
        "canonical": canonical,
        "accepted_keys": sorted(accepted_keys),
        "pattern_digest": pattern_digest,
        "provenance_rules": sorted(set(provenance_rules)),
        "matching_mode": matching_mode,
        "answer_kind": answer_kind,
        "case_sensitive": bool(case_sensitive),
        "by_alias": {k: sorted(v) for k, v in
                     sorted((by_alias or {}).items())},
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
