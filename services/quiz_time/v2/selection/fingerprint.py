"""Versioned question content fingerprint — ``qt2-fp/2`` (Agent 09).

Spec: ``docs/quiz-time-v2/selection/FINGERPRINT.md``.

``qt2-fp/2`` separates CONTENT/REVISION integrity from ANTI-REPEAT
identity:

- The hash covers the question's PRESENTED content — all phases
  (question/answer/explanation) items in canonical order, media
  content digests, durations/placement/wait flags — and NOTHING
  else. ``AnswerSpec`` (aliases, composite parts, choices, numeric
  rules, case sensitivity) is EXCLUDED: a harmless alias
  addition/removal/reorder or Smart Answers recompilation must not
  reset question history. Two questions differing ONLY in answer
  aliases are the same anti-repeat identity — players see the same
  question.
- Materially different question content (text, media, order,
  explanation) still produces a different fingerprint.
- Text normalization is NFKC + whitespace collapse, CASE-SENSITIVE
  (``qt2-fp/1`` casefolded; v2 does not merge questions that differ
  only by letter case — conservative direction: false-split over
  false-merge).
- Media without a content sha256 falls back to a SOURCE-BOUND
  digest ``(asset_key, question_key)`` — cannot collide between
  unrelated packs because question_key embeds package_key.
- ``parallel_group`` labels are canonicalized BY STRUCTURE within
  each phase (first-appearance order), so renaming a group label in
  a reimport does not change the fingerprint.

No filenames as identity, no fuzzy/AI dedupe. Conservative by
design: false-split acceptable, false-merge is not.
"""
from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

from services.quiz_time.v2 import contracts as C

FINGERPRINT_VERSION = "qt2-fp/2"


def fingerprint_version() -> str:
    """Active fingerprint spec version (recorded alongside every
    fingerprint in reservations/history/registry)."""
    return FINGERPRINT_VERSION


def normalize_text(s: str) -> str:
    """``qt2-fp/2`` text normalization: NFKC + whitespace collapse.
    Case is PRESERVED — distinct casing is distinct content
    (conservative: never merge on case alone)."""
    return " ".join(
        unicodedata.normalize("NFKC", str(s or "")).split())


def _canon(value: Any) -> Any:
    """Canonical JSON-able form: sorted dict keys, tuples -> lists."""
    if isinstance(value, dict):
        return {str(k): _canon(v) for k, v in sorted(
            value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    return value


def _pg_canonicalizer(items: Iterable[C.ContentItem]
                      ) -> dict[str, str]:
    """Map arbitrary parallel_group labels -> structural ids by
    first-appearance order within the phase. Two phases with the
    same grouping STRUCTURE but different label strings produce the
    same canonical ids."""
    mapping: dict[str, str] = {}
    for it in items:
        g = it.parallel_group
        if g and g not in mapping:
            mapping[g] = f"__pg{len(mapping)}"
    return mapping


def _norm_items(items: Iterable[C.ContentItem],
                assets: Mapping[str, C.AssetManifestEntry],
                question_key: str) -> list[dict[str, Any]]:
    item_list = list(items)
    pg_map = _pg_canonicalizer(item_list)
    out: list[dict[str, Any]] = []
    for it in item_list:
        rec: dict[str, Any] = {"k": it.kind.value}
        if it.kind is C.ItemKind.TEXT or it.kind is C.ItemKind.HTML:
            # HTML is never executed but IS presented content;
            # its text value participates like text (conservative).
            rec["t"] = normalize_text(it.value)
        else:
            entry = assets.get(it.asset_key or "")
            digest = (entry.sha256 or "") if entry is not None else ""
            if digest:
                # Content-addressed: same bytes -> same identity even
                # if asset_key/archive path differs across revisions
                # or packs.
                rec["d"] = digest
            else:
                # Source-bound fallback: asset_key + question_key
                # (which embeds package_key) — stable across
                # revisions of the same pack, cannot collide
                # between unrelated packs. Documented false-split
                # risk across reimports, never false-merge.
                rec["a"] = it.asset_key or ""
                rec["q"] = question_key
                rec["d"] = ""
        if it.duration_ms is not None:
            rec["ms"] = int(it.duration_ms)
        if it.placement is not C.Placement.SCREEN:
            rec["pl"] = it.placement.value
        if not it.wait_for_finish:
            rec["wff"] = False
        if it.parallel_group:
            rec["pg"] = pg_map[it.parallel_group]
        if it.options:
            rec["op"] = _canon(it.options)
        out.append(rec)
    return out


def fingerprint_question(
    question: C.QuestionIR,
    assets: Mapping[str, C.AssetManifestEntry] | None = None,
) -> str:
    """Compute ``qt2-fp/2`` anti-repeat fingerprint for a QuestionIR.

    ``assets`` — manifest entries of the PINNED REVISION
    (asset_key -> AssetManifestEntry) used for media content
    digests. Without it every media item degrades to the
    source-bound fallback.

    Anti-repeat identity = presented content only. AnswerSpec is
    deliberately excluded (see module docstring / FINGERPRINT.md).
    """
    amap = dict(assets or {})
    phases = []
    for phase in sorted(question.phases, key=lambda p: p.sort_key()):
        phases.append({
            "k": phase.kind.value,
            "items": _norm_items(phase.items, amap,
                                 question.question_key or ""),
        })
    payload = {
        "v": FINGERPRINT_VERSION,
        "q": phases,
    }
    blob = json.dumps(_canon(payload), ensure_ascii=False,
                      separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def fingerprint_question_v1(
    question: C.QuestionIR,
    assets: Mapping[str, C.AssetManifestEntry] | None = None,
) -> str:
    """Legacy ``qt2-fp/1`` fingerprint — kept for audit/backfill
    mapping only. v1 included normalized AnswerSpec and casefolded
    text; v2 supersedes it for all new writes. DO NOT use for new
    reservations/history."""
    amap = dict(assets or {})

    def norm_v1(s: str) -> str:
        return " ".join(
            unicodedata.normalize("NFKC", str(s or ""))
            .casefold().split())

    def items_v1(items: Iterable[C.ContentItem]) -> list[dict[str, Any]]:
        out = []
        for it in items:
            rec: dict[str, Any] = {"k": it.kind.value}
            if it.kind in (C.ItemKind.TEXT, C.ItemKind.HTML):
                rec["t"] = norm_v1(it.value)
            else:
                entry = amap.get(it.asset_key or "")
                digest = (entry.sha256 or "") if entry is not None else ""
                if digest:
                    rec["d"] = digest
                else:
                    rec["a"] = it.asset_key or ""
                    rec["d"] = ""
            if it.duration_ms is not None:
                rec["ms"] = int(it.duration_ms)
            if it.placement is not C.Placement.SCREEN:
                rec["pl"] = it.placement.value
            if not it.wait_for_finish:
                rec["wff"] = False
            if it.parallel_group:
                rec["pg"] = it.parallel_group
            if it.options:
                rec["op"] = _canon(it.options)
            out.append(rec)
        return out

    spec = question.answer
    phases = [{
        "k": p.kind.value,
        "items": items_v1(p.items),
    } for p in sorted(question.phases, key=lambda p: p.sort_key())]
    payload = {
        "v": "qt2-fp/1",
        "q": phases,
        "answer": {
            "k": spec.kind.value,
            "a": [norm_v1(x) for x in spec.aliases],
            "c": [norm_v1(x) for x in spec.composite],
            "cs": bool(spec.case_sensitive),
        },
    }
    blob = json.dumps(_canon(payload), ensure_ascii=False,
                      separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def source_identity(question: C.QuestionIR, *, pack_id: int | None,
                    revision_id: int | None) -> dict[str, Any]:
    """Diagnostic source identity — recorded alongside the content
    fingerprint, NEVER used for equality (see FINGERPRINT.md)."""
    key = question.question_key or ""
    package_key = key.split("#", 1)[0] if "#" in key else ""
    return {
        "package_key": package_key,
        "question_key": key,
        "ordinal": int(question.ordinal or 0),
        "round_name": question.round_name or "",
        "theme_name": question.theme_name or "",
        "pack_id": pack_id,
        "revision_id": revision_id,
    }
