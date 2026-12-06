# Quiz Library — Editing & Collections Contract (DESIGN ONLY, v0.1)

Status: **proposal, not implemented**. Quiz Library (Agent 08) stays
strictly read-only until this contract is approved by Agent 00 and the
shared write-path owner. Nothing in this document activates writes.

Scope owners (proposed):
- Library UI/API surface: Agent 08 (`services/quiz_library.py`,
  `control_center/routers/quiz_library.py`, `panel/`).
- Immutable revision machinery: existing
  `storage/quiz_time_v2_store.py::create_revision` /
  `services/quiz_time/v2/recovery.py::reimport_revision` (Agent 00).
- Selection/history algorithms & storage: Agent 09 — **do not
  duplicate**; this doc only references their contracts.

## 1. Core invariant

Every edit produces a **new immutable revision** via
`reimport_revision` (or a successor API). Revisions are never mutated;
pinned sessions keep their revision. Edits are expressed as deltas on
top of a source revision and materialize as a new `quiz_v2_revisions`
row with `source_format`/`parser_version` extended (e.g.
`siq-importer/1+prepared/2+library-edit/1`).

## 2. Proposed write endpoints (NOT ACTIVE)

All under `/api/quiz-library`, perm `quiz.library` + write scope
(proposed perm `quiz.library.edit`, organizer+ only). Every mutation
returns the **new revision id**; clients re-fetch read views pinned to
it. All writes are guild-scoped and 404 on cross-guild, same as reads.

| Endpoint | Purpose | Notes |
|---|---|---|
| `POST /packs/{id}/edits/canonical` | Replace canonical answer text/aliases of one question | Body: `{revision_id, question_key, answer:{kind,aliases,composite,numeric,choices}, reason}` |
| `POST /packs/{id}/edits/aliases` | Add/remove L0-style aliases (organizer-approved) | Provenance layer `L3` `organizer:<id>` per ACCEPTANCE_CONTRACT |
| `POST /packs/{id}/edits/exclude` | Exclude/include question with reason code | Sets IR `status`/`exclude_reason`; admission re-run |
| `POST /packs/{id}/edits/tags` | Add/remove pack or question tags | Tags are pack metadata; question tags → new IR field (contract TBD with Agent 00) |
| `POST /packs/{id}/collections` | Create thematic collection from question_keys | Collection = ordered key list + name; storage TBD (Agent 09?) |
| `POST /packs/{id}/preview-selection` | Dry-run "game preview": resolve selection → playable count, media totals, admission verdicts | Read-only computation, no session created |

All edit endpoints share one request envelope:

```json
{
  "base_revision_id": 12,
  "edits": [ {"op": "set_canonical", "question_key": "pkg#3",
              "answer": {...}, "reason": "typo fix"} ],
  "idempotency_key": "client-uuid"
}
```

Batch edits are atomic: one revision or none.

## 3. Answer editing semantics

- Canonical answer edits go through the **same**
  `C.AnswerSpec` contract; validation reuses
  `preflight`/`automod.build_answer_coverage` — an edit that makes a
  question uncoverable is rejected with the coverage verdict.
- Alias add/remove must carry provenance: accepted aliases added by an
  organizer are `L3`/`organizer:<panel_user_id>` and may be marked
  `display=true` (organizer opt-in, per compiler amendment 3).
- Smart Answers artifacts are **append-only**: an edit creates a new
  revision → new `(revision_id, question_key, fingerprint)` rows on
  next shadow compile. Old artifacts stay for pinned revisions.
- The acceptance-test verdict endpoint stays read-only and continues
  to use production `session.match_answer_spec` for the legacy leg.

## 4. Collections & selection

- Collections are **references** (`pack_id`, `revision_id`,
  `question_key[]`) — never copies of content. Pinned revision makes
  them stable.
- Question selection for a future game builder consumes Agent 09's
  selection/history contracts; Library only supplies filtered key
  lists (`GET /packs/{id}/questions` already returns `question_key`).
- "Preview selection for game" = resolve keys → per-question
  admission + media inventory + estimated Discord payload size;
  explicitly **not** a session and not a pin.

## 5. Security requirements for the write phase

- Same `_viewer`+edit perm, guild scoping, `no-store` on all responses.
- Optimistic concurrency: `base_revision_id` must equal pack's latest
  revision or request fails 409 (prevents lost-update across editors).
- Audit: every edit revision records `created_by` (panel user id) and
  the edit reason; no secrets/answers in logs beyond existing policy.
- Rate-limit edit submissions per guild (proposal: 30/min).

## 6. Open questions for Agent 00 / Agent 09

1. Where do collections live — new table or Agent 09 storage?
2. Question-level tags: extend `QuestionIR` or sidecar table?
3. Does `reimport_revision` accept a mutation hook, or do we add
   `create_edited_revision(base_rev, ops)` in recovery.py?
4. Edit perm name and whether moderators get read-only `quiz.library`
   (current) vs editors.
5. Smart Answers L3/L4/L5 pipeline timing relative to editing UI.
