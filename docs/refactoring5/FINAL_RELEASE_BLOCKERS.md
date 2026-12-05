# FINAL RELEASE BLOCKERS — r!z3 Social Experience 5.0

Authoritative register consolidating B1–B10 (Wave III), R1–R7
(Wave II publication/financial residuals), S19-1–S19-4 and
SESSION 20 findings. Every entry: evidence, severity, owner,
acceptance criteria, status. A blocker is NOT closed by being
documented — closure requires code + reproducible test evidence.

Candidate branch: `integration/social5-final-candidate`
Input SHA: `df011834` (SESSION 19) on foundation `1fef4022`
(Wave III freeze). Code HEAD after SESSION 20A targeted
closure: `51923cd5` (on top of `8fd556cf` / `2cadf80b`).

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

### R3 — Active publisher fencing / stale takeover — CLOSED (code, strengthened)
- TTL-release REMOVED entirely (targeted closure): a second
  timeout window is not proof the earlier Discord request
  terminated. PanelPublisher.reconcile_intent, Classic
  `bot.py::_reconcile_repair`, Ultimatum
  `views/ultimatum_view.py::_reconcile_main_repair` and
  `ultimatum_store.begin_main_repair` (SQL stale-claim takeover
  clause dropped) now retain unknown/recovery state until
  POSITIVE evidence (found message → commit) or authorized
  operator reconciliation (`operator_clear_intent` /
  `release_card_repair` / `release_main_repair`).
- `PanelPublisher.confirm_publish`: new binding requires exact
  intent ownership (missing/foreign intent → failed/orphan, no
  adoption); `known_message_id` persisted as CAS receipt under
  the matching intent BEFORE binding; reconcile checks the
  receipt directly (crash after receipt → commit without resend);
  `mark_intent_unknown` never recreates an intent after
  ownership moved to a published binding.
- `reconcile_intent`: FULL bounded scan (no early exit),
  multiple nonce matches → `ambiguous`, scan exhaustion /
  parse failure / Forbidden / timeout → `unknown`, exact nonce
  marker (word-boundary, not substring), bot+guild+channel+kind
  proof, immutable intent ts preserved.
- `message_repair.find_replacement_message`: scan-limit
  exhaustion checked BEFORE accepting `found`; SESSION 20A:
  marker-aware identity (R1), parse failure → ambiguous.
- SESSION 20A additions:
  - P0.2: `reconcile_intent` — parse failure ANYWHERE in scan →
    `unknown` even with a readable match; presumed-orphan delete
    revalidates the authoritative binding snapshot first.
  - P0.3: `operator_clear_intent` fenced — exact expected nonce
    (+optional version/state), fresh `pending` denied (publisher
    quiescence, no timeout-only force-clear), identity
    revalidated after every CAS conflict, published bindings
    untouched, actor/reason/evidence/outcome audited.
  - P0.4: Admin Hub relocation carries durable `relocation_id`;
    `_restore_published` refuses when another authoritative
    binding exists (`published_exists` → ambiguous commit
    survives); `_cleanup_relocated` removes only records owned
    by this relocation; foreign fresh relocation → conflict.
- Evidence: commits `e01b254e`, `51923cd5`;
  `tests/test_panel_publish.py` (23), `tests/test_message_repair.py`
  (12), `tests/test_admin_hub_relocation.py` (6), squad PG suite
  (real PG via pgserver) all green.

### R2 — Complete reconciliation — CLOSED (code+tests)
- `services/message_repair.py::find_replacement_message`:
  fail-closed ordering FIXED — `scanned >= scan_limit` →
  "ambiguous" is evaluated before accepting a match, so a
  boundary match is never reported "found" on an incomplete
  scan; >1 match → ambiguous; HTTP/parse failure → ambiguous.
- `PanelPublisher.reconcile_intent`: snowflake `after` from
  immutable `created_at/ts`, SCAN_LIMIT=500, timeout=30s,
  complete-scan semantics (multi-match → ambiguous,
  exhaustion/parse-fail → unknown), exact nonce marker,
  bot+guild+channel proof, durable receipt shortcut.
- Status: CLOSED for panel + tournament repair surfaces;
  tournament-card attempt identity closed by R1 (SESSION 20A).

---

## OPEN blockers (release-blocking unless noted)

### R1 — Unique publication identity (tournament cards) — CLOSED (code+tests, SESSION 20A)
- Classic (`bot.py::_repair_main_card`) and Ultimatum
  (`views/ultimatum_view.py::_repair_main_card_ult`) repair now
  generate a unique attempt `token` (uuid4 hex) that is BOTH the
  durable intent identity AND a marker rendered in the sent card
  as muted line `-# rz3 repair · <token>`
  (`services/message_repair.py::append_repair_marker`). The
  marker is stored in the intent (`card_repair.marker` /
  `repair_state.marker`) and `payload_sig` is computed over the
  marked payload — hash remains secondary integrity evidence.
- `find_replacement_message(expected_marker=...)`: match requires
  marker AND hash; hash-without-marker is NOT adopted (no
  auto-adoption of identical content); marker-without-hash →
  ambiguous; parse failure / scan exhaustion / multi-match →
  ambiguous; legacy hash-only intents keep hash-only matching
  (conservative — they cannot prove attempt identity, so they
  resolve only via known_message_id receipt or operator review).
- BR (`cogs/br.py`) has NO repair/publication-intent path — it
  edits `tournament.message_id` directly; nothing to port.
  Documented, not a defect of this closure.
- Evidence: `tests/test_message_repair.py` (+6 marker cases),
  commit `51923cd5`.

### R4 — Authoritative state (Classic update path) — CLOSED (code)
- `bot.py::update_tournament_message`: BOTH authoritative reads
  now fail closed — initial `_tstore.get` exception → return
  False (was: continue with caller's stale object); inner
  re-read inside the edit lock exception → return False (was:
  `_fresh_ok=False` fallthrough). Channel-occupancy, tournament
  identity and message_id revalidation unchanged.
- Residual: BR/Ultimatum update paths audited in earlier waves;
  full channel-reuse/delayed-callback sweep remains a staging
  checklist item (B9).

### R5 — Durable JSON outcomes — CLOSED (code, strengthened SESSION 20A)
- `_repair_persist_resync` is TRI-STATE:
  `committed` / `not_committed` / `unknown`. Reread failure →
  `unknown`, NEVER treated as a failed write.
- SESSION 20A P0.1: `begin_card_repair` returns the token ONLY
  on proven durable commit — `unknown` preserves the in-memory
  uncertain claim (blocks duplicate claims, reconcile-able) but
  authorizes ZERO Discord sends; `commit_card_repair` /
  `release_card_repair` return True only on `committed` —
  `unknown` keeps the memory mutation and reports False so
  callers re-read authoritative state instead of trusting a
  confirmed outcome. Applies to single-file and sharded modes.
- Evidence: `tests/test_wave3_publication_integrity.py`
  (+5 claim tri-state cases incl. restart-after-ambiguous).

### R6 — Actual credited amount — CLOSED (SESSION 20B)
- Production `43de99bc` cap-conservation defect found in
  candidate and PORTED: `bet_store` settlement, `economy_bridge`
  arcade settle, `user_balance_store` JSON path now use
  headroom-clamp — over-cap balances never reduced, overflow
  stays claimable (`arcade_pending_credit`). Regression:
  `test_settle_never_reduces_balance_at_or_above_cap` (CI PG).
- Economy 3.0 ops already return actual credited amounts
  (`receiver_credit = receiver_new - receiver_balance` in
  `economy_ops.execute_transfer_op`).
- SESSION 20B: `robbery._settle_item_reward` consumes
  `add_balance_once` actual credited into `item_reward.credits`
  (cap-clamp/zero/partial-fanout truthful); persisted in
  `economy_ops.result`; result UI shows actual credited, pending
  payout shown as unconfirmed. Tests:
  `test_robbery_item_reward_r6.py` (10). Other capped rewards
  audited — no demonstrated discrepancy.

### R7 / B6 — Schema & rollback compatibility — OPEN
- item_reservations PK changes, economy op schemas, durable
  grants, repair_state, card_repair, ui_bindings, pending
  intents: forward+rollback compat NOT fully verified; fresh
  init and upgrade-from-pre-refactor tests incomplete.

### B1 — JSON inventory single-writer — CLOSED (SESSION 20B)
- Executable contract: `storage/file_writer_lock.py` OS-level
  lock on `player_inventory.json.lock` acquired at
  `InventoryStore.__init__`; second writer PROCESS fails closed
  (`RuntimeError`); kernel-released on exit/crash; process-local
  registry shares lock across in-process instances.
- `inventory_store` lazy — web Control Center process never
  becomes a writer (verified: no CC code path touches it).
- Evidence: `test_inventory_writer_lock.py` — 6 real-subprocess
  tests (denied second writer, restart, SIGKILL release, corrupt
  fail-closed). Full audit in SESSION20B_FINANCIAL_CLOSURE.md §2.

### B2 — Recovery CAS (non-item) — CLOSED (SESSION 20B)
- State machines audited for every reachable financial op
  (shop ops, item_reservations, robbery legs, transfers, bank,
  betting, pending credits, blackjack, legacy refunds, nickname).
- `shop_purchase_ops_store.set_status` + `item_reservations
  .set_status` terminal-guarded: stale workers cannot overwrite
  done/refunded/failed/review or committed/released; explicit
  CAS `transition()` unchanged.
- Evidence: `test_financial_cas_20b.py` (real PG) + re-run of
  economy/shop/collection/wave2 PG suites. Residual documented:
  `economy_ops.finish_op` unconditional UPDATE is safe by
  construction (single finisher per op_id via begin_op PK).
  Full audit: SESSION20B_FINANCIAL_CLOSURE.md §3.

### B3 — Legacy mini-games reachability — CLOSED (structural proof)
- `tests/test_hidden_games_unreachable.py` (5 tests): hidden
  cogs (`cogs.games.guess_number/high_low/roulette`,
  `cogs.math_quiz`) absent from `load_extension`; only
  `cogs.games.stats` loads from the games package; all four
  `games_config` entries `status != "ready"`; no live command
  decorators for hidden names in `tournament.py`/`bot.py`; no
  live imports of hidden modules from loaded code.
- Outstanding financial obligations preserved (no financial
  code touched); games NOT reactivated.
- Earlier note: hidden games must stay unreachable via
  slash/legacy buttons/admin toggles/CC/old sessions/recovery/
  direct calls — sweep evidence now structural, not spot-check.

### B4 — Betting market closure — CLOSED (SESSION 20B)
- Durable `bet_market_state` verified end-to-end: placement
  checks closed marker inside advisory-locked tx (tournament +
  match scope); close serialized vs placement; idempotent
  repeated close; settlement dedup via `bet_settlements` PK;
  restart cannot reopen (PG-durable); delete/deleteall write
  durable close. Evidence: `test_financial_cas_20b.py`
  concurrent close-vs-stake + settlement dedup + existing
  wave2/economy_hardening market tests. Per-match close writers
  remain a documented no-UX residual (schema supports).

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

## Production reconciliation (CORRECTED, targeted closure)

- Production development branch is **`feat/classic-riz3-cv2` @
  `e5ecafcd`** (PR #106 Control Center 2.0 on top of `67493e4d`,
  financial core unchanged since PR #97 verification), NOT
  `origin/main`. Diverged:
  51 production-only / ~100 candidate-only commits, common
  ancestor `abe1509c`. `origin/main` @ `658f2c22` remains a
  strict ancestor of the candidate.
- Full per-group audit in PRODUCTION_RECONCILIATION_MATRIX.md:
  - Whoami 2.0 — SUPERSEDED (SESSION-17 port `afe08abb`).
  - PR #86/#89/#100 game integrity — UNREACHABLE in candidate
    (hidden games; structural proof added). Not reactivated.
  - PR #97 bank/rob atomicity — EQUIVALENT via Economy 3.0,
    proven guarantee-by-guarantee in SESSION20B §6 (production
    branch moved to `e5ecafcd` — financial core unchanged).
  - Ledger 1.0/Phase-2 + econ Control Center — DIVERGENT/
    owner decision; SESSION20B §8 documents the compatibility
    contract incl. the HARD `economy_ops` name/schema collision
    (prod idempotency registry vs candidate state machine) that
    must be resolved before any combined deployment.
  - Hidden-game obligations — SESSION20B §7 read-only
    classification (proven settled / refundable-candidate /
    ambiguous / unsupported-legacy); no compensation performed.
  - `43de99bc` cap conservation — REAL candidate bug, PORTED +
    regression test.
  - Combined deploy supervisor — ops port pending (owner/
    deploy decision; no deploy performed).
- Quiz Time branches unchanged — NOT imported (owner decision).

---

## Gate summary (SESSION 20 candidate)

| Gate | Status |
|---|---|
| Development GO | YES for candidate scope (suite green — exact count in FINAL_INTEGRATION_REPORT) |
| Integration GO | NO — R7/B6, B7/B8/B10 open; staging E2E pending (B1/B2/B4/R6 closed in 20B) |
| Server Makeover readiness | PARTIAL — panel contracts ready; see SESSION21_HANDOFF |
| Staging GO | NO — pending Discord E2E (B9) |
| Migration GO | NO — gate OFF, R7/B6 open |
| Production GO | NO — multiple high-impact blockers OPEN |

---

## SESSION 20C update (HEAD 96a4f554+)

Closed this session:
- **P0 economy_ops collision** — candidate state machine renamed
  `economy_ops_v2`; production registry untouched; schema
  classification fail-closed on unknown. Evidence:
  `test_economy_ops_namespace_pg.py` (5).
- **F1** bank_move divergent-op-id fail-closed;
  **F2** reservation CAS row-count consumed (no escrow on
  rejected transition); **F3** no JSON fallback after ambiguous
  PG write; **F4** verified. Evidence: `test_financial_f_20c.py` (9).
- **P1** operator_clear_intent requires positive quiescence
  evidence for pending (no timeout-only force-clear).
- **P2** known_message_id receipts verified (author/guild/
  channel/marker/hash) in Classic + Ultimatum reconcile.
- **P3** ambiguous JSON commit/release restores sent_unknown
  intent — no false durable authority.
- **B8** bet_ops DDL flags keyed by DATABASE_URL — per-cluster
  correctness; order-sensitivity root cause fixed.

Still open (owner/staging):
- R7/B6 full sanitized-dump upgrade exercise (isolated staging).
- B9 live Discord E2E.
- Ledger unification direction, Control Center 2.0 port,
  combined-deploy supervisor — owner decisions.
- Historical game-session compensation — classification only.
- Quiz Time integration — separate checkpoint.

---

## FINAL-20 acceptance corrections (input f275d1c0)

Closed:
- **A** `shop_purchase_ops_store.set_status` returns True ONLY on
  committed transition (RETURNING row or strict-PG verified
  lost-response); guard-reject/missing op → False; PG-down
  verification no longer trusts JSON fallback. Caller audit:
  38 call sites ignore the bool (services/shop_purchase_service.py,
  storage/minigame_store.py, services/nickname_service.py et al.)
  — guard-reject now surfaces False where callers may proceed;
  tracked as residual hardening: callers predominantly re-read
  op state before financial effects, but bool consumption is
  not yet universal.
- **B** `commit_card_repair` unknown-outcome reverts in-memory
  `message_id` — unconfirmed binding cannot satisfy
  `_reconcile_cas_outcome`; receipt pointer preserved in
  sent_unknown intent.
- **C** `operator_clear_intent`: pending requires
  quiescence_evidence; unknown/sent_unknown additionally
  require delivery_reconciled_evidence — offline maintenance
  only, no public force-clear.
- **D** schema classification validates FULL column signature
  (partial/hybrid/malformed → fail closed), validates existing
  `economy_ops_v2`, `ALTER … IF EXISTS` for concurrent init,
  DDL cache re-verifies table existence after rollback.
- **E** `_complete_item_leg`: reservation identity
  (guild/victim/item) verified before mutation; released/
  foreign/unknown reservations → review, no removal, no escrow;
  final `done` UPDATE confirmed by RETURNING + actual-state
  re-read.
- **F** MIGRATION_VERIFICATION_REPORT/ROLLBACK_PLAN corrected —
  production vs legacy-candidate rollback distinguished;
  binary rollback prohibited with unsettled v2 ops.
- **G** migration gate contract documented: gate covers
  one-time migration OPERATIONS only, not ensure_schema DDL.

Evidence: +11 net tests (namespace 10, financial_f 14,
wave3 19, panel_publish/squad updated). Full suite:
**2950 passed, 8 skipped** (827s) — same environment-gated
skips. CI on exact final SHA recorded in report.

## SESSION 20 — Final Financial Consumer Contract (input e7cd0288)

Closed:
- Caller-side contract of `shop_purchase_ops_store.set_status`
  completed. New `set_status_verified(op_id, status, payload)`
  returns the requested status ONLY on confirmed commit;
  otherwise the strict-PG actual status (terminal-guard reject,
  concurrent terminal state) or None when PG is unavailable —
  JSON is never authority. `get_status_strict` added (PG-only).
- False-success paths eliminated:
  - purchase done (was PurchaseResult(True)+done journal on
    unchecked set_status) → success result + journal only on
    confirmed "done"; otherwise truthful "проверяется" pending
    outcome, grants/charge preserved, no refund/reroll.
  - case done → same gating; unconfirmed → {"type":"pending"}.
  - recovery done/failed/unknown marks return the confirmed
    actual status (or "charged" retry) instead of claimed
    terminal states; `_recover_purchase_op`,
    `_recover_case_op_inner`, `_recover_removed_op`,
    `_recover_sell_precheck` all consume verified results.
  - `recover_pending` resolved-counter increments only on
    confirmed terminal outcomes (reserved→failed, unknown→
    refunded CAS, charged-dispatch outcomes).
- All 27 `purchase_ops_store.set_status` call sites audited;
  services/shop_purchase_service.py (18), nickname_service.py
  (7), minigame_store.py (4 — migration-gated kinds) now use
  `set_status_verified`. collection_service:316 is
  `item_reservations.set_status` (separate store, already
  CAS-verified by callers).
- Evidence: tests/test_financial_consumer_20.py — 10 real-PG
  regressions (verified contract, terminal-guard, PG-down+stale
  JSON, lost-response commit, recovery false-success prevention,
  sweep counter truthfulness). Full suite: **2960 passed,
  8 skipped** (837s) — same environment-gated skips.

Result contract for SESSION 21 (stable):
- `set_status_verified → str | None`: requested status =
  confirmed success; other str = authoritative actual status;
  None = unconfirmed (PG unavailable/missing op) — treat as
  pending/review, never as success.
- Recovery/sweep functions return actual confirmed status
  strings ("done"/"refunded"/"failed"/"review"/"charged"/
  "reserved"/"unknown"/"missing") — UI may display them directly
  for Cases 2.0 history; only terminal strings are final.
- PurchaseResult/case-dict "pending" outcomes are durable-safe:
  operation continues via recover_pending; no user action needed.

Retained release gates (unchanged, NOT implemented here):
- Full economy_ops/economy_ops_v2 schema validation (data types,
  PK, constraints).
- Sanitized production-dump migration + rollback verification.
- Offline-only operator reconciliation.
- Control Center 2.0 compatibility.
- Combined deployment compatibility.
- Legacy financial obligations.
- Live Discord E2E.
