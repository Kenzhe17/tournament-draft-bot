# Quiz Library Integration — Smart Answers editor spec

For Agent 08 (`feat/qt2-08-library-readonly` → future editor branch).
Coordination base: `coord/qt2-08-sync` @ `3a5a4cf7` (merge of
`fb30f3e5`). Library code unaffected by smart-answers until P4.

## 1. What the library displays (read path, P4)

Per question, from `quiz_v2_revisions.acceptance` (JSONB) — NEW
section "Ответы / Smart Answers":

| Row | Content | Source field |
|---|---|---|
| Canonical | display answer, immutable badge | `canonical` |
| Original aliases | SIQ-provided, `provenance.layer=L0`, lock icon | `accepted[layer=L0]` |
| Generated variants | L2/L4 with rule id + class badge | `accepted[layer∈{L2,L4}]` |
| Approved variants | L3/L5 with approver + timestamp | `accepted[layer∈{L3,L5}, approved_by]` |
| Rejected candidates | collapsed list, reason code + provenance | `rejected[]` |
| Coverage status | `full`/`partial_budget`/`uncoverable`/`budget_overflow` + pattern count `n/10` | `coverage` |
| Fingerprint | short sha + spec/policy versions | `compiler_fingerprint`, `spec_version` |

Composition entries (`key=av:…`, `kind=video`, `prepared_path`,
`extra.qt2_comp`) remain displayed as today — acceptance section is
orthogonal, placed under the answer block.

## 2. Editor interactions (write path — NEW revision only)

All edits produce a **new immutable revision** via existing
`reimport_revision`/prepare pipeline; historical revisions and
running sessions are never mutated (same guarantee as assets).

- **Approve/reject candidate**: organizer toggles a generated or
  AI-suggested alias → writes `organizer_aliases[]` override into
  the draft revision input; compile re-runs; rejected ones land in
  `rejected[]` with `reason="organizer_rejected"`.
- **Add manual alias**: free text → validated through norm/1 +
  class policy + collision checks BEFORE save; collisions show the
  conflicting question/alias.
- **Class override**: dropdown per question (rare; default =
  compiler-assigned).
- **Interactive answer testing** (the key UX): input box → runs the
  REAL compiled spec through `engine.match_answer_spec` +
  `content_matches_any` against the question's patterns → shows
  verdict `accepted/rejected` + which alias matched + whether
  AutoMod would have hidden it. This is the "before/after
  compatibility verdict" — must use production code paths, not a
  reimplementation.
- **Coverage drill-down**: for `uncoverable`/`budget_overflow`,
  list exact `uncovered`/`overflow_candidates` texts with reasons;
  offer "reduce set" wizard (uncheck aliases → recompile).

## 3. API/data contract (proposed)

```
GET  /api/qt2/revisions/{rev}/questions/{qkey}/acceptance
     → AcceptedAnswerSet JSON (read-only)
POST /api/qt2/revisions/{rev}/questions/{qkey}/aliases
     {action: approve|reject|add|remove, text, class_override?}
     → validates → returns NEW revision_id (never mutates rev)
POST /api/qt2/revisions/{rev}/questions/{qkey}/test
     {message: "..."} → {accepted, matched_alias, automod_hidden,
                        engine_verdict, norm_key}
```

Validation endpoint reuses `smart/compiler.py` — single source of
truth; the UI never reimplements matching.

## 4. Compatibility verdict display

For each candidate alias the editor shows a 2×2:

| | engine accepts | engine rejects |
|---|---|---|
| **AutoMod hides** | ✅ consistent | ⚠️ over-block (wrong answers hidden — investigate) |
| **AutoMod misses** | ❌ leak (answer visible AND scored via admin only — actually FAIL-CLOSED: question should be excluded) | ✅ consistent |

In practice the compiler guarantees engine-accepts ⊆ AutoMod-hides
(fail-closed admission), so the dangerous cell is "engine accepts ∧
AutoMod misses" → surfaces as `uncoverable`, already excluded.

## 5. Non-goals for library

- No editing of L0 SIQ source (immutable by design).
- No per-session override — revisions only.
- No AI suggestion button in MVP (L5 ships P3+; UI hook reserved:
  `suggestions[]` field on the spec, empty until then).
