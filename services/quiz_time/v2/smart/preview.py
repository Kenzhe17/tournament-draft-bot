"""Smart Answers — stable READ-ONLY acceptance preview (Agent 08).

Builds the organizer-facing preview payload from a persisted
``quiz_v2_acceptance_artifacts`` row (or an in-memory
``AcceptedAnswerSet``). This is a CONTRACT surface: Quiz Library
may display it but MUST NOT treat experimental aliases as active
gameplay behavior — smart acceptance is shadow-only until the P2
cutover flag exists.

Schema version: ``preview/1``. Fields are additive-only; consumers
must ignore unknown keys.
"""
from __future__ import annotations

PREVIEW_SCHEMA_VERSION = "preview/1"

# Provenance layers that are generated (never organizer-approved).
_GENERATED_LAYERS = {"L2", "L4", "L5"}


def alias_preview(alias: dict) -> dict:
    """One accepted alias -> display-safe preview entry."""
    prov = alias.get("provenance") or {}
    return {
        "text": alias.get("text"),
        "layer": prov.get("layer"),
        "source": prov.get("source"),
        "rule": prov.get("rule") or None,
        "approved_by": prov.get("approved_by"),
        "generated": prov.get("layer") in _GENERATED_LAYERS,
        "answer_class": alias.get("answer_class"),
        "display": bool(alias.get("display")),
    }


def acceptance_preview(artifact: dict) -> dict:
    """Full preview payload from an artifact dict (store row's
    ``artifact`` JSON or ``AcceptedAnswerSet.to_dict()``)."""
    cov = artifact.get("coverage") or {}
    accepted = artifact.get("accepted") or []
    rejected = artifact.get("rejected") or []
    return {
        "schema": PREVIEW_SCHEMA_VERSION,
        "shadow_only": True,          # NEVER active in gameplay yet
        "question_key": artifact.get("question_key"),
        "revision_id": artifact.get("revision_id"),
        "canonical": artifact.get("canonical"),
        "answer_kind": artifact.get("answer_kind"),
        "answer_class": artifact.get("answer_class"),
        "negation_sensitive": bool(artifact.get("negation_sensitive")),
        "matching_mode": artifact.get("matching_mode"),
        "compiler_fingerprint": artifact.get("compiler_fingerprint"),
        "spec_version": artifact.get("spec_version"),
        # L0 originals vs generated — keep provenance visible
        "original_aliases": [
            alias_preview(a) for a in accepted
            if (a.get("provenance") or {}).get("layer") == "L0"],
        "generated_aliases": [
            alias_preview(a) for a in accepted
            if (a.get("provenance") or {}).get("layer") != "L0"],
        "rejected_candidates": [
            {"candidate": r.get("candidate"),
             "reason": r.get("reason"),
             "layer": (r.get("provenance") or {}).get("layer")}
            for r in rejected],
        "display_aliases": list(artifact.get("display_aliases") or ()),
        "coverage": {
            "status": cov.get("status"),
            "accepted_alias_count": cov.get("accepted_alias_count"),
            "covered_alias_count": cov.get("covered_alias_count"),
            "regex_count": cov.get("regex_count"),
            "regex_budget": cov.get("regex_budget"),
            "pattern_lengths": list(cov.get("pattern_lengths") or ()),
            "uncovered": list(cov.get("uncovered") or ()),
            "overflow_candidates":
                list(cov.get("overflow_candidates") or ()),
            # actual compiled patterns — organizer/debug only,
            # never render to players
            "patterns": list(cov.get("patterns") or ()),
        },
        "extra": artifact.get("extra") or {},
    }


def preview_from_store_row(row: dict) -> dict:
    """Convenience: store row -> preview (artifact JSON inside)."""
    art = row.get("artifact")
    if isinstance(art, str):
        import json
        art = json.loads(art)
    return acceptance_preview(art or {})
