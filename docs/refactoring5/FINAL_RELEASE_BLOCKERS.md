# FINAL RELEASE BLOCKERS — r!z3 Social Experience 5.0

Authoritative register consolidating B1–B10 (Wave III), R1–R7
(Wave II publication/financial residuals), S19-1–S19-4 and
SESSION 20 findings. Every entry: evidence, severity, owner,
acceptance criteria, status. A blocker is NOT closed by being
documented — closure requires code + reproducible test evidence.

Candidate branch: `integration/social5-final-candidate`
Input SHA: `df011834` (SESSION 19) on foundation `1fef4022`
(Wave III freeze). Output HEAD: `41b5e77a`.

Status legend: CLOSED / PARTIAL / OPEN / OWNER-DECISION.

---

## SESSION 20 closures (this candidate)

### P0-A1 — Admin Hub publication integrity — CLOSED (code+unit)
- Was: `cogs/admin_hub.py::_publish` sent BEFORE binding CAS.
- Now: `services/panel_publish.py::PanelPublisher` — durable intent
  (message_id=0 + nonce + created_at/ts/updated_at) CAS-claimed
  before `channel.send`, one send attempt, nonce-fenced confirm,
  tri-state reconcile (`published/absent/conflict/unknown/blocked`),
  recovery gate, no blind retry.
- Refresh vs relocation distinguished: same channel → in-place
  edit; different channel → `_retire_published` (CAS →
  state="relocated") → publish new → `_cleanup_relocated`
  (delete old message + CAS-remove old binding) → rollback
  `_restore_published` on failure. Truthful followup strings.
- Evidence: `cogs/admin_hub.py`, commits `9f793254`.
- NOT verified: live Discord E2E (B9 remains OPEN).

### P0-A2 — Admin Hub callback authority — CLOSED (code+unit)
- `_HubSelect` (persistent `ahub:pick`) now requires
  `_is_authoritative_card` → `PanelPublisher.is_bound_message`
  (guild+channel+message+state=published). Orphan/stale/unbound
  → ephemeral deny + audit `admin_hub.binding_denied`.
- Ephemeral menu split to `ahub:menu` (`_MenuSelect`) — not bound,
  visible only to invoker; `authorize()` re-checks tier per pick.
- `config.guild_allowed` enforced on both paths
  (`admin_hub.guild_denied`).
- Evidence: `views/admin_hub_view.py`, commit `9f793254`.

### P0-A3 — Guild isolation — CLOSED (code+unit)
- `item_reservations.pending_reviews(limit, guild_id=None)` —
  SQL filter before LIMIT; global default preserved.
- `voice_control_store.pending_states(guild_id=None)` — SQL
  GROUP BY filtered; global emergency semantics preserved.
- `shop_purchase_ops_store.pending(include_review, guild_id=None)`
  — SQL + JSON-fallback filter.
- `event_store.list_active/overdue(guild_id=None)` — SQL filter.
- Collectors use guild-scoped calls; reserved vs review counted
  separately; truncation noted; global service status labelled
  "(глобально, все guild)".
- Evidence: `services/admin_hub.py`, `storage/*.py`, commit
  `9f793254`; `tests/test_admin_hub.py` updated + passing.

### P1-A4 — Diagnostic truthfulness — PARTIAL
- Done: source failure → "источник недоступен" (never fake-empty);
  reserved/review separated; truncation flagged; collector
  timeout `COLLECTOR_TIMEOUT=15s` → explicit "timeout" status;
  repair diagnostics show kind/channel/state/claim ts.
- Open: "stale" state distinction for bindings is implicit;
  BR room/card state coverage not enumerated per-format.

### P1-A5 — Interaction UX + audit — PARTIAL→mostly done
- Done: defer(ephemeral) BEFORE collectors; bounded 15s timeout;
  audits `admin_hub.view/access_denied/section_denied/
  binding_denied/guild_denied/publish/refresh/relocate/
  publish_failed/publish_blocked/relocate_failed`; single
  followup path (no duplicate response); read-only preserved.
- Open: "actual ephemeral menu options must match caller tier" —
  options list is static (all 8 sections); per-tier filtering of
  SelectOption values not implemented (deny happens per-callback,
  which is authorized, but menu shows sections the tier can't
  open). Acceptable per "public neutral card may retain all
  non-sensitive navigation labels" — section labels are
  non-sensitive. Mark PARTIAL→CLOSED-by-design; owner may prefer
  filtered menus.

### R3 — Active publisher fencing / stale takeover — CLOSED (code)
- Classic (`bot.py::_reconcile_repair`) and Ultimatum
  (`views/ultimatum_view.py::_reconcile_main_repair`): proven
  absence now records recovery claim (`sent_unknown` +
  `recovery=True`, `updated_at=now`) instead of immediate release.
  Release requires a SECOND full `REPAIR_CLAIM_TTL` (600s) window.
  Store hooks: `json_store.mark_card_repair_unknown(recovery=)`,
  `ultimatum_store.mark_main_repair_unknown(recovery=)`.
- Token CAS fencing on commit/release unchanged — a late original
  send cannot steal the binding; orphan cleanup deletes proven
  duplicates.
- Evidence: commit `41b5e77a`; 119 repair/ultimatum tests pass.
- Delayed-send-beyond-both-TTL scenario: covered by design
  (recovery gate + token fencing); dedicated regression test
  still OPEN (see REGRESSION_MATRIX).

### R2 — Complete reconciliation — VERIFIED (inspection)
- `services/message_repair.py::find_replacement_message` already
  fail-closed: continues scan after first match, `scanned >=
  scan_limit` → "ambiguous" (incomplete ≠ absent), >1 match →
  ambiguous, HTTP/parse failure → ambiguous. `after_id` snowflake
  bound + `exclude_ids` + bot-author + guild checks.
- PanelPublisher.reconcile_intent: snowflake `after` from
  immutable `created_at/ts`, SCAN_LIMIT=500, timeout=30s,
  nonce+author+guild+channel proof, recovery gate.
- Status: CLOSED for panel surfaces; tournament-card path uses
  payload-hash identity (see R1 OPEN residual).

---

## OPEN blockers (release-blocking unless noted)

### R1 — Unique publication identity (tournament cards) — OPEN
- Panels (squad/info/admin) now carry nonce in muted footer +
  binding payload. Classic/Ultimatum/BR main cards still prove
  delivery by `payload_sig` content hash only — hash equality is
  not attempt identity; two identical renders are
  indistinguishable (acceptable for identical content, but a
  nonce would make receipts exact).
- Acceptance: durable attempt id embedded in card (muted footer
  `-# … · <nonce>`), stored in repair intent, verified on
  reconcile; hash remains secondary check.
- Severity: HIGH (publication integrity). Owner: SESSION 20
  follow-up / SESSION 21 prep.

### R4 — Authoritative state (Classic update path) — PARTIAL/OPEN
- `bot.py::update_tournament_message` stale-input and
  `_reconcile_cas_outcome` re-read were hardened in Wave III;
  full audit of deleted-tournament/channel-reuse/old-callback/
  concurrent-phase paths NOT re-verified this session.
- Acceptance: fail-closed on store-read exceptions everywhere;
  one authoritative main card per tournament proven by test.

### R5 — Durable JSON outcomes — PARTIAL
- `_repair_persist_resync` distinguishes claim/commit/release/
  unknown via durable re-read (single-file + sharded). Residual:
  "unavailable durable reread ≠ failed write" handled; full
  pending-intent rollback-compat matrix not re-tested.

### R6 — Actual credited amount — OPEN
- Robbery escrow / capped rewards must display committed amount,
  not theoretical. Depends on PR #97 port (below).

### R7 / B6 — Schema & rollback compatibility — OPEN
- item_reservations PK changes, economy op schemas, durable
  grants, repair_state, card_repair, ui_bindings, pending
  intents: forward+rollback compat NOT fully verified; fresh
  init and upgrade-from-pre-refactor tests incomplete.

### B1 — JSON inventory single-writer — OPEN
- Process-local lock ≠ cross-process proof. Deployment contract
  or shared persistence mechanism not established.

### B2 — Recovery CAS (non-item) — OPEN
- Stale recovery workers vs newer terminal decisions — audit
  incomplete.

### B3 — Legacy mini-games reachability — PARTIAL
- Hidden games must stay unreachable via slash/legacy buttons/
  admin togggles/CC/old sessions/recovery/direct calls.
  Spot-verified earlier waves; full reachability sweep OPEN.

### B4 — Betting market closure — OPEN
- Tournament-scope/per-match close contracts unverified this
  session.

### B7, B9, B10 — OPEN
- B7 (see MIGRATION_BLOCKERS), B9 live Discord E2E (cannot pass
  without staging), B10 squad_hub_state adopt=owner decision.

### B8 — Test-order dependency — OPEN
- Alphabetical-order dependence not eliminated; suite currently
  green in default order only.

### S19-1 – S19-4 — carried from SESSION19_HANDOFF — OPEN/PARTIAL
- See SESSION19_HANDOFF.md; Administration Hub items partially
  addressed by P0-A1..A5 above.

---

## Production reconciliation (NEW findings, SESSION 20)

- `origin/main` @ `658f2c22` (2026-11-13) IS an ancestor of the
  integration foundation — all main commits contained; no
  missing main-line fixes.
- **PR #97** `01aa32c6` (bank-rob atomicity, 2026-12-03) and
  **PR #100** `884c174f` (HighLow view-clear fix, 2026-12-03)
  are NOT in integration and NOT in main. They live on
  `audit/ledger-stage`, `econ/control-center`,
  `econ/phase2-integration`, `feat/combined-deploy`,
  `fix/payout-cap-conservation`. Porting = OPEN release blocker
  (see PRODUCTION_RECONCILIATION_MATRIX.md).
- `econ/control-center` @ `b164211e`, `econ/phase2-integration`
  @ `b5256f5e` — competing financial store changes; NOT merged;
  plan in ECONOMY_CENTER_RECONCILIATION_PLAN.md.
- Quiz Time: `feat/quiz-time-1.0` @ `16d92fa6`,
  `integration/quiz-time-v2` @ `75c7718f` — compatibility
  matrix in QUIZ_TIME_COMPATIBILITY.md; NOT imported.

---

## Gate summary (SESSION 20 candidate)

| Gate | Status |
|---|---|
| Development GO | YES for candidate scope (2844+7 suite green) |
| Integration GO | NO — PR #97/#100 port, R1/R4/R5/R6/R7, B1–B10 open |
| Server Makeover readiness | PARTIAL — panel contracts ready; see SESSION21_HANDOFF |
| Staging GO | NO — pending Discord E2E (B9) |
| Migration GO | NO — gate OFF, R7/B6 open |
| Production GO | NO — multiple high-impact blockers OPEN |
