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

### R6 — Actual credited amount — PARTIAL
- Production `43de99bc` cap-conservation defect found in
  candidate and PORTED: `bet_store` settlement, `economy_bridge`
  arcade settle, `user_balance_store` JSON path now use
  headroom-clamp — over-cap balances never reduced, overflow
  stays claimable (`arcade_pending_credit`). Regression:
  `test_settle_never_reduces_balance_at_or_above_cap` (CI PG).
- Economy 3.0 ops already return actual credited amounts
  (`receiver_credit = receiver_new - receiver_balance` in
  `economy_ops.execute_transfer_op`).
- Open residual: display audit for robbery escrow UI strings —
  verify committed-vs-theoretical wording in staging.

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

## Production reconciliation (CORRECTED, targeted closure)

- Production development branch is **`feat/classic-riz3-cv2` @
  `67493e4d`** (merge PR #105), NOT `origin/main`. Diverged:
  51 production-only / ~100 candidate-only commits, common
  ancestor `abe1509c`. `origin/main` @ `658f2c22` remains a
  strict ancestor of the candidate.
- Full per-group audit in PRODUCTION_RECONCILIATION_MATRIX.md:
  - Whoami 2.0 — SUPERSEDED (SESSION-17 port `afe08abb`).
  - PR #86/#89/#100 game integrity — UNREACHABLE in candidate
    (hidden games; structural proof added). Not reactivated.
  - PR #97 bank/rob atomicity — EQUIVALENT via Economy 3.0
    (82 economy PG tests green); blind merge impossible and
    unnecessary.
  - Ledger 1.0/Phase-2 + econ Control Center — DIVERGENT/
    owner decision; candidate ledger authoritative; Control
    Center NOT merged (plan doc preserved).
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
| Integration GO | NO — R6 residual, R7/B6, B1/B2/B4/B7/B8/B10 open; staging E2E pending |
| Server Makeover readiness | PARTIAL — panel contracts ready; see SESSION21_HANDOFF |
| Staging GO | NO — pending Discord E2E (B9) |
| Migration GO | NO — gate OFF, R7/B6 open |
| Production GO | NO — multiple high-impact blockers OPEN |
