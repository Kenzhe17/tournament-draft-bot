# Smart Answers — Acceptance Preview API (`preview/1`)

Stable **read-only** contract for Quiz Library (Agent 08). Implemented
in `services/quiz_time/v2/smart/preview.py`.

## Status

**SHADOW ONLY.** Smart acceptance is not active in gameplay. The
preview shows what the shadow compiler *would* accept — it must be
labeled experimental in the UI and must not be presented as live
scoring behavior. `shadow_only: true` is always emitted.

## Payload

```json
{
  "schema": "preview/1",
  "shadow_only": true,
  "question_key": "pack#12",
  "revision_id": 6,
  "canonical": "Москва",
  "answer_kind": "aliases",
  "answer_class": "free_text",
  "negation_sensitive": false,
  "matching_mode": "whole_message",
  "compiler_fingerprint": "<sha256>",
  "spec_version": "acceptance/1",
  "original_aliases":  [ {alias_preview}, ... ],
  "generated_aliases": [ {alias_preview}, ... ],
  "rejected_candidates":[ {"candidate","reason","layer"} ],
  "display_aliases": ["Москва"],
  "coverage": {
    "status": "full|partial_budget|uncoverable|budget_overflow",
    "accepted_alias_count": 3,
    "covered_alias_count": 3,
    "regex_count": 1,
    "regex_budget": 10,
    "pattern_lengths": [189],
    "uncovered": [],
    "overflow_candidates": [],
    "patterns": ["(?i)\\A…"]
  },
  "extra": {"compile_ms": 0.4, "l0_alias_count": 2,
            "widening_candidates": 1}
}
```

`alias_preview` fields: `text`, `layer` (`L0` original / `L2`
deterministic / `L4`,`L5` reserved), `source`, `rule`,
`approved_by`, `generated` (bool — true for non-L0),
`answer_class`, `display`.

## Rules for consumers

- `patterns` are compiled AutoMod regexes — organizer/debug view
  only, **never render to players** (answer secrecy).
- `uncovered`/`overflow_candidates` are accepted aliases that could
  not be hidden inside the Discord budget — surface them as
  coverage warnings, not as errors.
- Rejected candidates carry `reason` (`wrong_answer_collision`,
  `negation_token_dropped`, `digit_change`, `automod_uncoverable`,
  …) for organizer review.
- Unknown keys must be ignored (additive-only evolution).
- Pinned data: previews come from `quiz_v2_acceptance_artifacts`
  rows keyed `(revision_id, question_key, compiler_fingerprint)` —
  historical sessions keep their pinned artifact; new compiles
  append new fingerprints, never overwrite.

## Entry points

- `preview.acceptance_preview(artifact_dict)` — from
  `AcceptedAnswerSet.to_dict()`.
- `preview.preview_from_store_row(row)` — from a
  `quiz_v2_acceptance_artifacts` row.
