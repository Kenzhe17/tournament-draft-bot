# Quiz Time V2 — Agent 00 / Agent 09 Handoff Contract

Final integration handoff for selection & question history.
Agent 09 owns `services/quiz_time/v2/selection/`,
`storage/quiz_time_v2_selection_store.py`, its tests, and
`docs/quiz-time-v2/selection/*`. Agent 00 owns runtime wiring and
all shared files. Agent 08 owns Control Center consumption.

**Status: NO-GO for production.** Isolated implementation only;
no wiring, no migration activation, no merge, no deploy.

## Verified publication contract (against REAL V2 schemas)

All evidence verification is built against
`quiz_v2_publish_events`, `quiz_v2_publish_event_msgs`,
`quiz_v2_publish_journal`, `quiz_v2_session_revisions`,
`quiz_v2_revisions`, `quiz_packs`. PG tests drive the real
`QuizTimeV2Store` protocol — no mock schemas.

### Ordering Agent 00 must implement

1. `v2store.record_publish_intent(...)` — durable publish event
   (`idempotency_key`, `question_key`, `phase_kind='question'`,
   `step_seq`, `revision_id`, `message_ordinals`, `round_id`).
2. `sel_store.record_publish_intent_tx(conn, reservation_id=…,
   fencing_token=…, publish_ref=<same idempotency_key>)` — CAS
   `reserved → publishing`; publish_ref MUST resolve to that
   event row in the same transaction. Terminal event → reject.
3. `v2store.mark_publish_sending` → `claim_publish_message` →
   Discord send → `record_message_receipt(s)` /
   `record_publish_receipts` / `record_message_failure`.
   `published` transitions write `quiz_v2_publish_journal`
   atomically.
4. `sel_store.confirm_publication_tx(conn, …,
   publication_ref=<idempotency_key>)` in the same tx as the
   receipt/journal writes.
5. Ambiguous send outcome → `sel_store.mark_uncertain_tx`.

### Evidence rules (hard requirements — never bypass)

- `publication_ref`/`evidence.idempotency_key` MUST be a real
  `quiz_v2_publish_events.idempotency_key`. Arbitrary
  `published_at`, bare dicts, or non-empty strings are rejected.
- Exact association verified: `session_id`, `question_key`,
  `revision_id`, `phase_kind='question'`, optional
  `round_id`/`step_seq`/`phase_index`/`generation`, plus
  `quiz_v2_session_revisions` pin == reservation revision.
- Repost (new ikey for same question): confirm/resolve with
  `evidence={"idempotency_key": new_ikey,
  "alternate_delivery": true}`. Default binding stays
  `res.publish_ref`.
- `published_at` is taken ONLY from durable rows (journal
  `published_at` → max published msg `updated_at` → event
  `updated_at`). Caller values are never trusted as proof.

### never_published semantics (do NOT reinterpret)

`resolve_uncertain(outcome="never_published")` releases ONLY when
ALL hold:

- Event `state='cancelled'` (protocol-terminal), OR
  `state='failed'` AND (session terminal OR round cancelled) —
  `failed` on a live session is retryable and NOT proof.
- No `quiz_v2_publish_journal` row; `event.message_id IS NULL`.
- Every `quiz_v2_publish_event_msgs` row is `failed`/`cancelled`;
  ANY `published` msg (including `late` receipt after cancel) =
  proven exposure → reject; `intent`/`sending`/`unknown` → reject.
- Event states `partial`/`published`/`unknown` → reject
  (partial counts as exposure).

Unknown outcomes stay `uncertain`/`publishing` and block
reselection. Never release on timeout or terminal session alone.

### Idempotency / history identity

- History `UNIQUE(session_id, pack_id, revision_id, question_key,
  publication_seq)`; `publication_seq` is per-delivery.
- Same actual Discord delivery (same `idempotency_key`) can NEVER
  create a second history row regardless of `publication_seq` —
  dedupe is by `publication_ref` = ikey.
- Conflicting `publication_ref` on retry → error; original
  timestamp never rewritten.
- `published` reservation confirm is idempotent replay preserving
  original publication identity/timestamp.

## Joint-integration test obligations (Agent 00 + 09)

- Atomic composition of steps 1–4 above in ONE transaction
  against real publish_events/_msgs/_journal tables.
- Recovery after every crash boundary (see TEST_MATRIX §coverage).
- Cancellation and late-receipt handling.
- Safe release of never-published reservations.

## Fingerprint activation

`qt2-fp/2` activates only with runtime wiring (first real
reserve/confirm). No dual-write, no shadow mode. `qt2-fp/1` is
read-only audit. Cross-version backfill is a separate Agent 00
decision. Remaining identity ambiguities documented in
FINGERPRINT.md §ambiguities.

## Explicit non-goals (unchanged)

No runtime wiring by Agent 09, no migration activation, no engine/
renderer/AutoMod/Smart Answers/asset-prep changes, no Agent 08 UI,
no merge, no deploy, no Railway changes. Production NO-GO.
