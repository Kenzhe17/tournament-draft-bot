"""Versioned question content fingerprint — ``qt2-fp/1`` (Agent 09).

Spec: ``docs/quiz-time-v2/selection/FINGERPRINT.md``.

Content-addressed identity for history/dedup: the same actual
question reimported under another pack/revision yields the same
fingerprint; different questions yield different ones. Answers are
part of the hash (answer-only equality is NOT identity — two
questions sharing a correct answer but differing in question
content still differ). No filenames: media is identified by
content sha256 from ``AssetManifestEntry`` when available.

Conservative by design: false-split is acceptable, false-merge is
not. No fuzzy/AI dedupe.
"""
from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Any, Iterable, Mapping

from services.quiz_time.v2 import contracts as C

FINGERPRINT_VERSION = "qt2-fp/1"


def fingerprint_version() -> str:
    """Active fingerprint spec version (recorded alongside every
    fingerprint in reservations/history/registry)."""
    return FINGERPRINT_VERSION


def normalize_text(s: str) -> str:
    """Conservative text normalization (see FINGERPRINT.md):
    NFKC + casefold + whitespace collapse. Punctuation preserved —
    typos never merge."""
    return " ".join(
        unicodedata.normalize("NFKC", str(s or "")).casefold().split())


def _norm_items(items: Iterable[C.ContentItem],
                assets: Mapping[str, C.AssetManifestEntry]
                ) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in items:
        rec: dict[str, Any] = {"k": it.kind.value}
        if it.kind is C.ItemKind.TEXT or it.kind is C.ItemKind.HTML:
            # HTML is never executed but IS shown content/diagnostics;
            # its text value participates like text (conservative).
            rec["t"] = normalize_text(it.value)
        else:
            entry = assets.get(it.asset_key or "")
            digest = (entry.sha256 or "") if entry is not None else ""
            if digest:
                # Content-addressed: same bytes -> same identity even
                # if asset_key/archive path differs across revisions.
                rec["d"] = digest
            else:
                # Fallback: source-bound key (documented false-split
                # risk across reimports, never false-merge).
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


def _canon(value: Any) -> Any:
    """Canonical JSON-able form: sorted dict keys, tuples -> lists."""
    if isinstance(value, dict):
        return {str(k): _canon(v) for k, v in sorted(
            value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    return value


def _answer_block(spec: C.AnswerSpec) -> dict[str, Any]:
    block: dict[str, Any] = {"k": spec.kind.value}
    if spec.aliases:
        block["a"] = [normalize_text(x) for x in spec.aliases]
    if spec.composite:
        block["c"] = [normalize_text(x) for x in spec.composite]
    if spec.case_sensitive:
        block["cs"] = True
    if spec.choices:
        block["ch"] = [
            {"i": normalize_text(ch.id), "t": normalize_text(ch.text),
             "ok": bool(ch.correct)}
            for ch in spec.choices]
    if spec.numeric is not None:
        n = spec.numeric
        block["n"] = {
            "min": n.minimum, "max": n.maximum, "step": n.step,
            "tol": n.tolerance, "unit": normalize_text(n.unit)}
    return block


def fingerprint_question(
    question: C.QuestionIR,
    assets: Mapping[str, C.AssetManifestEntry] | None = None,
) -> str:
    """Compute ``qt2-fp/1`` fingerprint for a QuestionIR.

    ``assets`` — manifest entries of the pinned revision
    (asset_key -> AssetManifestEntry) used for media content
    digests. Without it every media item degrades to the
    source-bound fallback (documented false-split, never
    false-merge).
    """
    amap = dict(assets or {})
    phases = []
    for phase in sorted(question.phases, key=lambda p: p.sort_key()):
        phases.append({
            "k": phase.kind.value,
            "items": _norm_items(phase.items, amap),
        })
    payload = {
        "v": FINGERPRINT_VERSION,
        "q": phases,
        "answer": _answer_block(question.answer),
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
