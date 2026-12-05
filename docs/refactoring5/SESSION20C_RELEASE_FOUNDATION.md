# SESSION 20C — Final Release Foundation & Compatibility

## 1. Frozen inputs / outputs

- Input HEAD: `6ce696d8419bdda58d573ac90b9c06aace14bcc1`
  (code `692786e3`), verified before start.
- Output code HEAD: `96a4f554`; final HEAD recorded in §10
  (docs commits on top).
- Frozen `integration/social-experience5` @ `1fef4022` — untouched.
- Draft PR #87 — untouched. Production `feat/classic-riz3-cv2`
  @ `e5ecafcd` — untouched, read-only.
- Migration gate: **OFF**. No production merge/deploy/DB writes.

## 2. P0 — economy_ops schema collision: CLOSED

Resolution implemented (candidate-only namespace strategy):

- Candidate financial state machine renamed to **`economy_ops_v2`**.
  Production `economy_ops` (idempotency registry:
  op_id/kind/fingerprint/result) is never created, read, or
  modified by candidate code.
- `storage/economy_ledger.py`:
  - `OPS_DDL` → `economy_ops_v2` (op_id PK, guild_id, kind,
    actor_id, payload, status, result, created_at, settled_at).
  - New `OPS_NAMESPACE_MIGRATION_DDL` — idempotent,
    transactional schema classification inside `ensure_schema`:
    - no `economy_ops` → create `economy_ops_v2`;
    - candidate-shaped (`status`, no `fingerprint`) →
      `ALTER TABLE … RENAME TO economy_ops_v2`, rows preserved;
    - production-shaped (`fingerprint`) → left untouched,
      `economy_ops_v2` created alongside;
    - `economy_ops` non-table relkind, unknown column signature,
      or candidate+v2 coexistence conflict → **RAISE, fail closed**.
  - `begin_op`/`get_op`/`finish_op`/`record_tx` target `economy_ops_v2`.
- All raw SQL updated: `services/robbery.py` (4 sites),
  `services/economy_ops.py` (`create_transfer_op`,
  `execute_transfer_op` `SELECT … FOR UPDATE`).
- Tests bulk-updated; new `tests/test_economy_ops_namespace_pg.py`
  (5 real-PG tests): fresh init, legacy candidate rename with row
  preservation, production registry coexistence, unknown-schema
  fail-closed, idempotent re-run.

Reference inventory (complete): DDL + namespace migration +
begin/get/finish/record_tx in `storage/economy_ledger.py`;
raw SQL in `services/robbery.py`, `services/economy_ops.py`;
callers `services/economy_ops.py`, `services/bet_ops.py`,
`services/robbery.py`, `storage/daily_bonus.py`, `cogs/*` via
service layer; tests updated. `services/economy_ops` module name
unchanged (Python namespace, not table). No FKs/indexes reference
the table name outside `economy_ledger.py`.

## 3. Financial residuals F1–F4: CLOSED

- **F1 — exact operation fingerprint.** `bank_move` duplicate path
  now calls `_verify_bank_op_identity`: guild, actor, kind
  (`bank_{direction}`), direction, requested amount, bank_limit
  all compared against stored payload; any divergence →
  `EconomyOpStateError` (fail closed, no second financial effect).
  `execute_transfer_op` already verified guild/actor/kind/status
  and payload consistency — audited, unchanged. Evidence:
  `tests/test_financial_f_20c.py` — same-params idempotent
  (`EconomyOpDuplicate`, balances unchanged), 4 divergent-param
  cases, cross-actor/cross-guild replay — all fail closed.
- **F2 — reservation transition outcome.** `_complete_item_leg`
  now consumes `item_reservations.set_status` affected-row count.
  `removed=True` + 0 rows (terminal guard rejected, e.g. released/
  foreign reservation) → `item_review`, op stays `item_pending`,
  **no escrow payout**. Evidence: `test_item_leg_released_reservation_not_paid`
  (real PG, stale-worker scenario).
- **F3 — financial JSON fallback.** `shop_purchase_ops_store.
  set_status` no longer mutates `shop_purchase_ops.json` after a
  PG exception. It re-reads authoritative state and returns `bool`:
  True = confirmed (incl. lost-response committed), False =
  unconfirmed → caller must treat as reviewable. JSON mode
  (`_use_db=False`) unchanged. `create` already refuses JSON for
  REP ops; `transition`/`merge_payload` already verify-after-failure.
  Evidence: `test_set_status_pg_failure_no_json_mutation`,
  `test_set_status_json_mode_still_works`.
- **F4 — actual credit reporting.** 20B implementation verified:
  `item_reward.credits` reconstructable from durable grant records
  (`match_coin_grants` keys `robitem:{sid}:{uid}`); failed close-CAS
  leaves op `item_pending` (not shown completed); theoretical vs
  actual separated; cap notes reflect real reason. No formula
  changes. Covered by `test_robbery_item_reward_r6.py` (unchanged,
  green).

## 4. R7/B6 — schema upgrade & rollback: PARTIAL → see MIGRATION_VERIFICATION_REPORT.md

- Scenario A (fresh init): `test_fresh_init_creates_v2_only`.
- Scenario B (production schema @ e5ecafcd shape):
  `test_production_registry_untouched` — production `economy_ops`
  preserved byte-for-byte, `economy_ops_v2` created alongside.
- Scenario C (previous candidate schema):
  `test_legacy_candidate_ops_renamed_preserving_rows` — rename,
  row/status/kind preserved, begin/finish work.
- Idempotent re-run: `test_namespace_migration_idempotent`.
- Unknown schema: `test_unknown_schema_fails_closed`.
- Rollback: binary rollback **prohibited** once `economy_ops_v2`
  writes exist — old code reads/writes `economy_ops` (candidate
  shape) which no longer receives writes; forward-recovery =
  rename `economy_ops_v2` → `economy_ops` only when production
  registry absent, or restore procedure in ROLLBACK_PLAN.md.
  Pre-write rollback is safe (DDL is additive/rename-only within
  tx). Full before/after checksum matrix: see
  MIGRATION_VERIFICATION_REPORT.md — balance tables untouched by
  schema migration (no DDL on user_balance/user_bank).

## 5. Bounded publication residuals P1–P3: CLOSED

- **P1 — operator quiescence.** `operator_clear_intent` now requires
  `quiescence_evidence` (positive proof: restart/no publisher task/
  send-ack) for ANY `pending` intent — nonce/version/state fencing
  unchanged; timeout-only force-clear removed. Fresh pending without
  evidence → `denied`. Audit log records quiescence evidence.
  Tests: `test_operator_clear_intent_stale_pending_allowed`
  (denied→evidence→cleared), `…_active_publisher_denied`.
- **P2 — known-message identity.** New `message_repair.
  verify_known_receipt`: bot author + guild + channel + attempt
  marker (token) and/or payload hash required; legacy intents
  verified by hash; unverifiable → `ambiguous` (never release,
  never blind commit). Wired into Classic (`bot.py`
  `_reconcile_repair`) and Ultimatum (`views/ultimatum_view.py`
  `_reconcile_main_repair`) receipt paths — previously
  existence-only `fetch_message`. Tests: 6 new in
  `test_message_repair.py`.
- **P3 — unknown JSON durability.** `commit_card_repair` /
  `release_card_repair` resync=="unknown" now restore a conservative
  in-memory `sent_unknown` intent (with `known_message_id` receipt
  pointer for commit) instead of leaving mutated/cleared memory:
  - no new sends authorized from uncertain released state
    (`begin_card_repair` blocked by live intent);
  - ordinary `save()` persists the uncertain state, not a false
    committed/released authority;
  - in-memory-only re-read cannot masquerade as durable.
  Tests: 3 new fault-injection tests in
  `test_wave3_publication_integrity.py`.

## 6. B8 — test-order independence: CLOSED (targeted)

Root cause: `services/bet_ops.py` used process-global
`_MARKET_STATE_DONE`/`_PHASE_INDEX_DONE` flags — a table/index
created on one pgserver cluster suppressed DDL on a different
cluster in the same pytest process. Both flags now keyed by
`DATABASE_URL` (same pattern as `economy_ledger._ddl_ready_url`);
without URL, idempotent DDL always runs. Verified: wave2 +
financial_cas + economy_hardening + economy3 PG files in one
process, 57 passed. Other store-level `_ready` flags are
per-instance (not process-global) — audited, no same defect.

## 7. §3 ledger compatibility — contract (no merge)

Compatibility adapter contract documented in
SCHEMA_COMPATIBILITY_MATRIX.md §4: explicit cutover boundary,
single balance authority (`user_balance`/`user_bank`), journals
coexist (`economy_ledger` production history,
`economy_transactions` candidate journal, `economy_ops` production
registry, `economy_ops_v2` candidate state machine,
`shop_operations`, `item_reservations`, `match_coin_grants`,
`bet_market_state`). No double accounting: each engine writes only
its own tables; operation identity namespaces disjoint by design.
Unmappable identities → reported unknown, never equivalenced.
Final unification = owner decision.

## 8. §6 Control Center — see CONTROL_CENTER_COMPATIBILITY.md

Candidate `control_center/` preserved unchanged (auth/RBAC/CSRF,
owner/admin/grant separation, read-mostly routers). Production
CC 2.0 (25 commits @ e5ecafcd) NOT merged; selective port is an
owner decision. No hidden-feature reactivation; Discord Admin Hub
remains compact read-only.

## 9. §7 Railway/deployment — see DEPLOYMENT_COMPATIBILITY.md

Single-image two-role topology (`SERVICE_ROLE=bot|panel`),
shared `./data` volume. FileWriterLock protects the shared lock
file in combined mode; separate deployment requires shared volume
— documented constraint. No deploy performed; Railway state
unverified (read-only inspection unavailable).

## 10. Evidence index

New tests: `test_economy_ops_namespace_pg.py` (5),
`test_financial_f_20c.py` (9), +6 `test_message_repair.py`,
+3 `test_wave3_publication_integrity.py`, updated
`test_panel_publish.py`. Affected PG suites re-run green. Full suite: **2939 passed,
8 skipped** (833s) — same environment-gated skips as 20B
baseline; +23 tests vs 2916 (namespace 5, F-residuals 9,
receipt 6, P3 3). Skips: pgserver-dependent suites where
fixture env absent + pre-existing environment gates (unchanged
set).

CI: run 47506033850 on `8a6f38d9` —
https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/47506033850
— **4/4 success** (python-and-postgres, panel-build,
docker-build, docker-smoke). Final docs-only commit `969f6d24`
re-dispatched for exact-final-SHA verification.

## 11. Remaining owner decisions / unverified

- Ledger unification direction (production `economy_ledger` vs
  candidate `economy_transactions`) — owner decision.
- Control Center 2.0 selective port — owner decision.
- `economy_ops_v2` rename approved for candidate verification;
  production migration NOT authorized.
- Live Discord E2E (B9) — isolated staging only.
- Quiz Time — separate project; coexistence contract maintained,
  not integrated.
- Combined-deploy supervisor port (`SERVICE_ROLE=combined`) —
  operational decision.
- Historical game-session compensation — classification preserved,
  no payouts.
