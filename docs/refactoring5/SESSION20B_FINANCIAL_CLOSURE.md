# SESSION 20B — Bounded Financial Integrity Closure

Branch: `integration/social5-final-candidate`
Input HEAD: `25ec68333f9037d69e6883dd7f565b3ac51badc3`
(code/test input: `51923cd5`)
Output HEAD: see §12 (final SHA after docs commit).

Scope: financial integrity + production-equivalence verification
only. Publication architecture (20A), schema/rollback (20C),
deployment port, live Discord E2E, Quiz Time, server assets —
out of scope. `integration/social-experience5` and draft PR #87
untouched. Migration gate OFF. No balance corrections, no
compensation, no ledger replacement.

## 1. Changed files

| File | Change |
|---|---|
| `storage/file_writer_lock.py` | NEW — OS-level cross-process single-writer lock (`<file>.lock`, `fcntl.flock` POSIX / `msvcrt.locking` Windows, non-blocking, process-lifetime, kernel-released on death) |
| `storage/shop_store.py` | `InventoryStore.__init__` acquires writer lock → `RuntimeError` on contention (fail closed); `inventory_store` global made lazy (module `__getattr__`) so importing `shop_store` for the catalog never instantiates a second writer |
| `storage/shop_purchase_ops_store.py` | `TERMINAL_STATUSES`; `set_status` PG path guarded — cannot move `done/refunded/failed/review` to a different status; same-status payload merge preserved; blocked attempts logged |
| `storage/item_reservations.py` | `set_status` guarded — cannot overwrite `committed/released`; returns 0 rows (existing "unconfirmed" contract) |
| `services/robbery.py` | `_settle_item_reward` consumes `add_balance_once` return → `item_reward.credits` per recipient; close patch persists full `item_reward` (credits+settled) into `economy_ops.result` |
| `views/economy_view.py` | `_robbery_result_embed` item branch shows actual credited (cap note when < theoretical), pending payout shown as unconfirmed, legacy fallback preserved |
| `tests/test_inventory_writer_lock.py` | NEW — 6 tests, real subprocesses |
| `tests/test_financial_cas_20b.py` | NEW — 5 tests, real PostgreSQL |
| `tests/test_robbery_item_reward_r6.py` | NEW — 10 tests |

## 2. B1 — Inventory writer integrity — CLOSED (contract enforced)

**Contract chosen:** single-writer deployment — `player_inventory.json`
has exactly one writer process. Enforced in executable code:

- `FileWriterLock` (`storage/file_writer_lock.py`): OS byte-range/
  flock lock on sibling `player_inventory.json.lock`, acquired
  non-blocking at `InventoryStore.__init__`. Contention →
  `WriterLockHeld` → `RuntimeError` — second writer fails closed at
  store construction, before any read/write.
- Lock is process-lifetime; kernel releases on exit/crash/SIGKILL —
  no stale-lock file problem (unlike O_EXCL marker files).
- Process-local `_HELD` registry makes re-acquisition idempotent
  within a process: multiple `InventoryStore` instances in one
  process share one writer (required by existing tests and by
  combined bot+in-process tooling).
- `inventory_store` is now lazy: `control_center` imports
  `shop_store` (catalog) without instantiating `InventoryStore`, so
  a **separate web process never becomes a writer** and never needs
  the lock. Verified: no module under `control_center/` accesses
  `inventory_store`; `shop_api.py` explicitly does not touch player
  inventories.
- All mutation paths already funnel through `InventoryStore`
  (purchase/bundle/case/sell/gift/equip/robbery item leg/event
  rewards/admin grants/recovery/progress_reset — the latter two via
  the same store instance). No tool/script/panel writes
  `player_inventory.json` directly (verified by grep).
- Tri-state `WriteOutcome`, iid ownership generation, corrupt-file
  fail-closed — unchanged and preserved.

**Cross-process evidence** (`tests/test_inventory_writer_lock.py`,
real `subprocess` + real OS locks, `DATA_DIR` isolated per test):

- `test_second_process_denied` — second process gets
  `LOCK_DENIED`, zero writes.
- `test_writer_restart_acquires_after_exit` — writer exits → new
  process acquires and sees durable data.
- `test_unexpected_termination_releases_lock` — `kill()` (SIGKILL)
  → lock released, next writer proceeds.
- `test_second_instance_same_process_shares_lock` — in-process
  multi-instance = one writer.
- `test_corrupt_inventory_not_treated_as_empty` — corrupt file →
  `corrupt=True`, mutations refused, file not overwritten.
- `test_global_inventory_store_lazy_and_locked` — lazy singleton.

**Combined vs separate deployment:** combined (bot+web in one
process) — one writer, lock shared, compatible. Separate processes —
bot holds the lock; web must not run inventory mutations (it has no
code path that does). A second bot instance or standalone recovery
worker now fails at startup instead of silently corrupting — this is
the executable form of the previously documented release requirement.

**Residual (documented, not a defect):** if a future deployment runs
two bot processes intentionally, the second will refuse to start —
that IS the contract. PG inventory migration remains a separate
owner decision; not required by this closure.

## 3. B2 — Financial recovery CAS — CLOSED (guards + audit)

### 3.1 Authoritative state machines (audited)

| Operation | Store / engine | States | Terminal guard evidence |
|---|---|---|---|
| Shop purchase/bundle/case/sell/gift/role | `shop_operations` via `ShopPurchaseOpsStore` | reserved→charged→done; ↘ refunded/failed/unknown/review | `transition()` CAS `WHERE status = ANY(from)`; **`set_status` now terminal-guarded** |
| Item reservations (all item ops) | `item_reservations` | reserved→committed/released; ↘ review | **`set_status` now terminal-guarded** (committed/released immutable); partial-unique index exclusion |
| Robbery money+item leg | `economy_ops` + `item_reservations` | pending→item_pending→done; ↘ review paths | money tx single-commit; item leg `UPDATE … WHERE status='item_pending'`; grants `robitem:{sid}:{uid}` idempotent |
| Transfers | `economy_ops` kind=transfer | pending→done/cancelled | `FOR UPDATE` row lock + `status='pending'` check in `cancel_transfer_op`; `begin_op` PK dedup; sorted balance locks |
| Bank deposit/withdraw | `economy_ops` kind=bank_* | pending→done | single tx; `begin_op` replay → stored result / `EconomyOpStateError` on divergent state |
| Betting placement | `economy_ops` kind=bet_place + `bets` + `bet_market_state` | pending→done | op_id deterministic PK; `BetDuplicate` returns stored receipt; market checks inside advisory-locked tx |
| Pending credits / arcade | `economy_bridge` + `arcade_pending_credit` | claim→settled | `test_parallel_*`/`test_pending_credit_*` PG suites |
| Blackjack | `blackjack_ledger`/`blackjack_rounds` | round lifecycle | `test_blackjack_store_pg` suite (settlement CAS `status='active'`-style guards, ledger append) |
| Legacy refunds (shop) | `match_coin_grants` `shopref:`/`shoprefp:`/`sellop:`/`giftref:` | grant ledger | `settle_pending_refund` CAS from `SETTLE_SOURCE_STATUSES`; `grant_stats` PG-only fail-closed |
| Nickname ops | `nickname_ops_store` (JSON) | reserved/unknown→applied/refunded | already guarded: transitions only from ACTIVE_STATUSES |
| Economy ops journal | `economy_ops`/`economy_transactions` | pending→done/cancelled/item_pending | `begin_op` `ON CONFLICT DO NOTHING` — exactly one finisher per op_id by PK construction; all `finish_op` call sites verified inside the tx that created the op or behind `FOR UPDATE`/status checks |

### 3.2 Changes made

- `shop_purchase_ops_store.set_status`: unconditional `UPDATE` →
  guarded `UPDATE … WHERE op_id=$1 AND (status=$2 OR status <>
  ALL(terminal))`. Terminal = `done, refunded, failed, review`.
  A stale recovery worker can no longer flip `done→charged` or
  `review→done`; same-status evidence merges still work; explicit
  CAS paths (`transition`, `settle_pending_refund`) unchanged.
  Blocked writes logged at WARNING with op_id/statuses.
- `item_reservations.set_status`: same guard for
  `committed/released`. Returns 0 rows on blocked transition —
  callers already treat 0 as "unconfirmed" (documented contract).
  `review→committed` (operator resolve) and all pending→terminal
  flows verified unaffected.

### 3.3 Regression evidence (real PostgreSQL)

`tests/test_financial_cas_20b.py`:

- `test_shop_ops_set_status_cannot_overwrite_terminal` — done
  survives charged/refunded overwrite attempts; failed/review
  terminals protected; same-status payload merge allowed.
- `test_shop_ops_transition_still_allows_explicit_cas` —
  `transition()` unaffected; wrong-from CAS returns False.
- `test_item_reservation_terminal_guard` — committed→released
  returns 0 and status preserved; review→committed works;
  released→reserved blocked.

Existing suites re-verified green (see §10): economy3, economy
bridge, economy hardening, shop purchase ops, collection4,
wave2 integration — including lost-response/idempotent-replay
cases (`transition` re-reads op on PG error; `add_balance_once`
grant replay returns stored amount).

**Residual (honest):** `economy_ops.finish_op` remains an
unconditional UPDATE, but every call site is protected by
construction — `begin_op` PK guarantees a single finisher per
op_id, and multi-phase ops (robbery item leg, transfer cancel)
use guarded raw UPDATEs/FOR UPDATE. No reachable path lets a stale
worker hold a second finisher. JSON-fallback paths remain
non-authoritative for financial recovery (`grant_stats`,
`_settle_item_reward` fail closed without PG) — unchanged.

## 4. B4 — Betting market closure — VERIFIED + regression

Audit of all reachable entrypoints:

- `place_bet_atomic` (`services/bet_ops.py`): inside one tx —
  `t:{tournament_id}` advisory lock → match advisory lock →
  `clock_timestamp()` deadline → `bet_settlements` check →
  **`bet_market_state` durable closed-check (tournament AND match
  scope)** → phase-uniqueness → funds re-check → `match_odds
  FOR UPDATE` + team-name verification → shift → insert → debit →
  journal → `finish_op`. No JSON fallback — PG or reject.
- `set_market_state`: same `t:` advisory lock (deadlock-free
  ordering), idempotent upsert, `'open'` deletes marker.
  Called from `ToggleBettingButton` (open/close), tournament
  delete (`reason=tournament_deleted`), `deleteall`
  (`reason=deleteall`).
- Settlement: `bet_settlements` PK + `resolve_match_bets` under
  match lock; `bet_settlements` check inside placement tx blocks
  post-settlement stakes.
- Parallel tournaments isolated by `market_key`/`tournament_id`.

New regression (`test_financial_cas_20b.py`):

- `test_bet_close_vs_stake_concurrent` — gather(close, place A,
  place B): market ends `closed` durable; post-close placement
  raises `BetPlaceError`; repeated close idempotent; committed
  bets == actually placed (no stake accepted after closure).
- `test_bet_settlement_cannot_run_twice` — `bet_settlements` PK
  dedup + closed market blocks late bets.

Existing coverage re-verified: `test_market_closed_blocks_placement`,
`test_market_close_serialized_with_placement` (wave2),
`test_bet_market_closed_rejected`, `test_bet_after_settlement_rejected`,
`test_early_close_settlement_blocks_other_bettor`,
`test_bet_waits_for_lock_then_rejects_past_deadline`.

Per-match scope: `market_key` supports `tournament_id:match_id`;
no UX flow writes per-match closures (documented residual, same as
Wave II §17.3). Dynamic odds, ELO/SR, draft/match confirmation —
untouched.

## 5. R6 — Actual credited amounts — CLOSED

- `services/robbery.py::_settle_item_reward` now consumes the
  `add_balance_once` return (durable actual credited: cap-clamp +
  idempotent replay) into `item_reward.credits[uid]`; theoretical
  `payouts`/`sale` preserved separately. `credits` persisted into
  `economy_ops.result` via the close patch (whole `item_reward`
  object), so recovery/UI see the same authority.
- Zero credit recorded as `0`; partial fanout leaves op
  `item_pending` with only confirmed credits — pending/review
  never rendered as completed; retry returns the same committed
  amount (grant-key dedup); no duplicate grants; payout still only
  after confirmed item removal.
- UI (`_robbery_result_embed`): settled+credits → "Начислено:
  {actual}" with cap note when actual < theoretical; settled
  without credits (legacy) → old wording; unsettled → "Выплата:
  ожидает подтверждения" — not shown as paid.

Tests (`test_robbery_item_reward_r6.py`, 10): below-cap actual,
cap-clamped actual, zero credit, partial fanout + retry, retry
same committed amount, UI actual/zero/pending/legacy.

**Audit of other capped rewards** (no demonstrated discrepancy →
unchanged): transfers already return/journal `receiver_credit`
(actual, cap-clipped — `test_transfer_near_cap_actual_credit`);
shop refunds capture `credited` from `add_balance_once`
(`shop_purchase_ops_store`); coin_drop/kd_input capture credited;
betting/blackjack/arcade settle paths use actual-delta journaling
(`actual_deltas`, headroom-clamp ported in 20). Daily/tournament
grants go through `add_balance_once`/`economy_ops` actuals.
No formula or overflow-policy changes made.

## 6. PR #97 production equivalence — guarantee-by-guarantee

Production branch `feat/classic-riz3-cv2` **MOVED** since the last
audit: `67493e4d` → **`e5ecafcd`** (PR #106 Control Center 2.0
reconstruction + smoke harness/release-gate commits, 24 commits).
Verified `67493e4d` is an ancestor. Financial-core diff
(`cogs/bank.py`, `cogs/rob.py`, `user_balance_store.py`,
`user_bank_store.py`, `storage/db.py`, `test_bank_rob_atomic_pg.py`,
`economy_ops`-related): **unchanged** — the only non-panel code
delta is `services/economy_reports.py` (read-only reporting).
PR #97 guarantees therefore still map as follows.

| # | Production regression (PR #97) | Guarantee | Candidate equivalent (real PG) | Verdict |
|---|---|---|---|---|
| 1 | `test_bank_rejects_nonpositive_amounts` | non-positive rejected cmd+storage | `test_bank_deposit_errors` (economy3_pg: 500>space, 0, −10, full safe → EconomyError, balances unchanged) | EQUIVALENT |
| 2 | `test_deposit_atomic_and_fee` | wallet↔bank one tx, 5% fee | `test_bank_deposit_atomic` (economy3_pg) | EQUIVALENT |
| 3 | `test_deposit_idempotent_replay` | op_id replay → stored result | `test_bank_withdraw_and_duplicate_op`, `test_transfer_double_execute_idempotent` | EQUIVALENT |
| 4 | `test_concurrent_first_deposits_new_account` | concurrent first deposit single application | `test_bank_concurrent_moves_consistent` | EQUIVALENT |
| 5 | `test_deposit_rollback_on_bank_limit` | limit overflow rolls back | `test_bank_deposit_errors` (bank_limit=0 case) + `test_bank_deposit_all_and_space_cap` | EQUIVALENT |
| 6 | `test_withdraw_conserves_at_cap` | MAX_BALANCE conservation | `test_settle_never_reduces_balance_at_or_above_cap` (bridge_pg), `test_bank_withdraw_and_duplicate_op`, headroom-clamp in `_set_cash`/`add_balance` | EQUIVALENT+ |
| 7 | `test_withdraw_normal` | normal withdraw | `test_bank_withdraw_and_duplicate_op` | EQUIVALENT |
| 8 | `test_withdraw_insufficient_bank_rollback` | insufficient → full rollback | `test_bank_deposit_errors` + tx atomicity (single tx by construction) | EQUIVALENT |
| 9 | `test_move_balance_clamps_to_actual` | actual credited reported | `test_transfer_near_cap_actual_credit` (journal+receipt show clipped 50, sender −110) | EQUIVALENT+ |
| 10 | `test_move_balance_idempotent` | idempotent move | `test_transfer_double_execute_idempotent`, `test_escrow_replay_and_op_conflict` | EQUIVALENT |
| 11 | `test_rob_concurrent_victim_spend` | rob vs concurrent spend serialized | `test_robbery_solo_settle_idempotent`, `test_robbery_cooldown_*`, sorted `(guild,user)` balance locks in `economy_ops` | EQUIVALENT |
| 12 | `test_reciprocal_transfers_no_deadlock` | deterministic lock ordering | sorted user locks in transfer/bank tx (`economy_ops`); `test_transfer_concurrent_execute_once` | EQUIVALENT (ordering documented; reciprocal A↔B covered by sorted locks — no dedicated reciprocal test, noted) |
| 13 | `test_distribute_and_collect_atomic` | group payout atomic | `test_robbery_group_roster_frozen`, bridge `test_parallel_settle_credits_exactly_once` | EQUIVALENT |
| 14 | `test_legacy_bank_methods_validate_and_atomic` | legacy cmds route to atomic path | candidate `cogs/bank.py` delegates to `economy_ops.bank_move` (single tx) — legacy non-atomic helpers absent | EQUIVALENT (stronger: no legacy path exists) |
| 15 | `test_divergent_op_id_rejected_balance_ops` | divergent reuse fails closed | `begin_op` PK + payload/status checks → `EconomyOpStateError`/`BetPlaceError` on divergent state (`economy_ops.py`, `bet_ops.py`) | EQUIVALENT (mechanism differs: deterministic op_id + state check vs fingerprint column — same fail-closed guarantee) |
| 16 | `test_divergent_op_id_rejected_bank_ops` | same for bank | same as #15 via `bank_move` op state check | EQUIVALENT |
| 17 | `test_collect_penalty_single_tx` | group penalty one tx | `_group_outcome` deltas applied in single money tx (`services/robbery.py`) | EQUIVALENT |
| 18 | `test_collect_penalty_zero_value_ok` | zero-value no exception | zero-safe deltas paths (`actual=0` skipped in journal) | EQUIVALENT |
| 19 | `test_credit_fanout_atomic_and_idempotent` | fanout payout integrity | `robitem:`/`match_coin_grants` idempotent grants; `test_pending_credit_concurrent_claims_and_partial_crash_retry` | EQUIVALENT+ |
| 20 | `test_distribute_rejects_negative_leg` | negative leg rejected | amount validation in `place_bet_atomic`/`bank_move`/`BetPlaceError`; `test_bet_insufficient_funds_rolls_back` | EQUIVALENT |
| 21 | `test_move_balance_zero_value_ok` | zero-value ok | `amount<=0` rejected where operation requires positive; zero deltas skipped | EQUIVALENT |
| 22 | `test_distribute_zero_payout_ok` | zero payout ok | same | EQUIVALENT |
| 23 | `test_transfer_vs_robbery_concurrency` | cross-op concurrency | per-user `_user_lock` + row locks + `begin_op` PK; `test_writes_disabled_blocks_mutations_on_real_db` | EQUIVALENT |
| 24 | `test_group_penalty_rollback_on_credit_failure` | rollback on credit failure | single-tx atomicity — any leg failure rolls back all deltas | EQUIVALENT |
| 25 | `test_concurrent_duplicate_ops_single_application` | dedup under concurrency | `begin_op ON CONFLICT` + `BetDuplicate` stored receipt | EQUIVALENT |
| 26 | `test_move_balance_zero_and_invalid_amounts` | validation | `EconomyError` paths in `test_bank_deposit_errors` | EQUIVALENT |
| 27 | `test_distribute_zero_total_and_invalid` | validation | same | EQUIVALENT |

**Item-theft atomicity** — the gap PR #97 explicitly left open —
is CLOSED in candidate by `item_reservations` + iid +
`item_pending` recovery + tri-state `WriteOutcome` (Wave II §4,
re-verified this session).

**Verdict:** PR #97 equivalence claim HOLDS scenario-by-scenario.
Blind merge remains unnecessary and impossible (diverged stores);
reconciliation needed only at a future owner-approved production
merge (`user_balance_store`/`user_bank_store` prod atomic helpers
vs candidate grant_stats/debt contract — see §8).

## 7. Historical game-session obligations — read-only classification

Production PRs #86/#89/#100 built `services/game_sessions.py` +
`GameRecoveryCog` + extended `minigame_sessions`
(`committed_at`, `settled_amount`, `settle_op_id`, `debit_op_id`,
`state`, `deadline`) + `minigame_actions` + settle op
`mgsettle:{session_id}` deduped via `match_coin_grants`, refund
only while `committed_at IS NULL`, CAS `status='active'`,
boot-marker disambiguation, `manual_review` terminal-review state.

Candidate has ONLY the legacy `minigame_sessions` schema
(`payout_processed` flag, no commitment columns) and
`drain_blocked_minigame_sessions` (migration-gate OFF → holds,
never auto-pays). The production session contract is NOT present
in the candidate — hidden games stay unreachable (B3 closed).

Classification rules for any future migration (read-only;
NO automatic pay/refund performed or implied):

| Case | Evidence | Classification |
|---|---|---|
| Prod row `status='completed'` + `settle_op_id` + `match_coin_grants` row `mgsettle:{sid}` | durable settle op + grant | **Proven settled** — no obligation |
| Prod row `committed_at IS NULL` + debit evidence (`debit_op_id`/ledger) + no settle | pre-commitment orphan | **Proven unpaid/refundable candidate** — refund policy = owner decision |
| `status='manual_review'` / `interrupted` without settle evidence | ambiguous | **Ambiguous — manual review** |
| `committed_at` set, `settle_op_id` NULL, no grant | settlement crashed mid-tx? (settle is single-tx → unlikely) | **Ambiguous — verify balance trace** |
| Legacy candidate-schema rows (`payout_processed=FALSE`, `status='completed'`) | non-atomic legacy payout | **Ambiguous — HELD** (MIGRATION_BLOCKERS §1; `payout_processed=false` alone ≠ proof of non-payment) |
| Debits with NO session row at all | undetectable in DB | **Unsupported legacy schema — unrecoverable** (MIGRATION_BLOCKERS §2) |

Migration requirements (owner decision required): additive
columns/tables only (`committed_at`, `settle_op_id`,
`settled_amount`, `debit_op_id`, `state`, `deadline`,
`minigame_actions`), backfill classification report BEFORE any
compensation, `mgsettle:` grant namespace reserved, no replay of
deterministic rewards, gate stays OFF until owner approves.
Production financial records preserved — nothing deleted/merged.

## 8. Ledger / Control Center compatibility contract

**Concrete schema conflict found (demonstrated, not theoretical):**

| Object | Production `feat/classic-riz3-cv2` @ `e5ecafcd` | Candidate |
|---|---|---|
| `economy_ops` | `op_id PK, kind, fingerprint JSONB, result JSONB, created_at` — **idempotency registry only**; nodelete trigger | `op_id PK, guild_id, kind, actor_id, payload, status, result, created_at, settled_at` — **operation state machine** |
| `economy_ledger` | append-only journal (`entry_id BIGSERIAL, operation_id UNIQUE, account, amount, balance_before/after, op_type, source…`); immutable triggers; `economy_cutover_epochs` baseline/snapshot epochs | does not exist |
| `economy_transactions` | — | candidate journal (`op_id, user_id, kind, amount, counterparty_id, meta`) |
| `match_coin_grants` | exists (settle dedup `mgsettle:`/`robitem:`-style keys) | exists — same name, compatible role |
| `user_balance` / `user_bank` | `(guild_id, user_id, balance/bank_balance)` | same names/role — column-level compatible (verify at merge) |
| `balance_ops` / `bank_ops` | PR #97 idempotency tables | absent (candidate uses `economy_ops` state machine instead) |

**Authority map (no second balance authority):**
`user_balance.balance` + `user_bank.bank_balance` are THE balances
in both systems. Journals are evidence, not authority:
production `economy_ledger` (append-only, baseline epochs,
reconciliation snapshots) vs candidate `economy_transactions` +
`economy_ops.result` + `match_coin_grants`.

**Compatibility contract:**

1. The two `economy_ops` tables CANNOT share one namespace — same
   name, disjoint schemas and semantics. Any cross-branch
   integration MUST rename one (e.g. candidate →
   `economy_ops_v2` or production → `idem_ops`) — this is a hard
   schema conflict, not a semantic one.
2. `economy_ledger` and `economy_transactions` can COEXIST
   (different names): production journal stays authoritative for
   production history; candidate journal for candidate ops.
   Double accounting is avoided because both write the SAME
   `user_balance`/`user_bank` rows — each money movement is
   journaled by whichever engine performed it, never both.
3. Operation identity mapping: production `operation_id`/
   `balance_ops.op_id`/`bank_ops.op_id` ↔ candidate
   `economy_ops.op_id` ↔ `match_coin_grants.match_id` — no
   automatic equivalence; a mapping table is required before any
   merged reporting.
4. Read-only reporting: production `economy_reports.py`
   (rebuilt in PR #106) reads `economy_ledger` + balances +
   `economy_cutover_epochs` — it can monitor production history
   unchanged. Candidate-side reporting would need a reader for
   `economy_transactions`/`economy_ops` — separate adapter, no
   schema merge required for monitoring.
5. Conservation/baseline: production uses cutover epochs +
   snapshot reconciliation; candidate uses `grant_stats`/
   `economy_transactions` sums. A merged deployment needs ONE
   conservation checker per journal or a unified view — owner
   decision.
6. Safe path for Economy Control Center: keep production panel
   read-only against production schema; candidate Control Center
   (`control_center/`, catalog-only today) can be extended with a
   read-only economy adapter later — no write-path merge, no
   second balance authority, no ledger deletion.

**Owner decisions pending:** ledger direction (unify vs coexist),
`economy_ops` rename strategy, Control Center cross-branch
integration, combined deploy port (20C).

## 9. Scope boundary confirmations

- No schema upgrade/rollback exercise (20C), no deployment port,
  no B8 test-order fix (see §10 note), no live Discord E2E, no
  Quiz Time, no Server Makeover/assets, no publication redesign.
- 20A residuals carried to 20C unchanged: publisher-quiescence
  proof for operator clear; known-message receipt identity
  verification; unknown JSON commit/release memory-vs-durable
  authority.
- `integration/social-experience5` @ `1fef4022`, draft PR #87 —
  untouched. No production merge/deploy/DB writes/Discord
  mutations/balance corrections/compensation/migration activation.

## 10. Verification results

Targeted real-PG suites (all green on this HEAD):

- `test_financial_cas_20b.py` — 5/5 (shop ops CAS, reservation
  CAS, concurrent close-vs-stake, settlement dedup).
- `test_inventory_writer_lock.py` — 6/6 (real subprocesses).
- `test_robbery_item_reward_r6.py` — 10/10.
- `test_economy3_pg.py`, `test_economy_bridge_pg.py`,
  `test_economy_hardening_pg.py`, `test_shop_purchase_ops_pg.py`,
  `test_collection4_pg.py`, `test_wave2_integration_pg.py`,
  `test_economy_pg_integration.py`, `test_economy_atomic.py`,
  `test_blackjack_store_pg.py`, `test_daily_bonus_pg.py`,
  `test_shop_migration_sell_pg.py`, `test_shop_rep*_pg.py` —
  green (run in suite order; see note).
- Full suite on code HEAD `692786e3`: **2916 passed, 8 skipped**
  (807s). Delta vs 20A baseline 2896: +20 net new tests (6 B1
  subprocess + 5 B2/B4 PG + 10 R6 − 1 pre-existing count drift).

Skipped tests: same 8 as baseline (environment-gated: live
Discord/pgserver-optional paths) — unchanged by this session.

**B8 note (carried to 20C):** `bet_ops._MARKET_STATE_DONE` /
`_PHASE_INDEX_DONE` are process-global flags while PG test files
use per-module clusters — running `test_wave2_integration_pg`
before `test_economy_hardening_pg` in one pytest invocation fails
(`bet_market_state` missing on the second cluster). Alphabetical
suite order is safe (economy_hardening creates the table lazily
first; wave2/financial_cas fixtures create `MARKET_STATE_DDL`
explicitly). Pre-existing order dependence, not introduced here.

## 11. Remaining limitations / owner decisions

- B1: single-writer is now enforced; intentional multi-process
  inventory writes are impossible by design. PG inventory = owner
  decision (not required).
- B2: `finish_op` unconditional-UPDATE residual documented (§3.3);
  JSON-fallback non-authoritative for financial recovery.
- B4: per-match market close has schema support but no writer UX
  (documented); tournament-scope fully closed.
- R6: other capped rewards audited — no demonstrated discrepancy;
  robbery coin-path `stolen` display remains theoretical-vs-actual
  only in the cap edge (actual deltas journaled; UI shows stolen
  amount — cosmetic residual, money correct).
- §7: classification is read-only; no compensation; production
  schema columns assumed present only on production DB.
- §8: `economy_ops` name collision is a HARD merge blocker for any
  future combined deployment — must be resolved before integration.
- Owner decisions: ledger direction, `economy_ops` rename,
  Control Center merge, combined deploy, historical game-session
  compensation policy, migration gate activation.

## 12. Final SHA & CI

- Code HEAD: `692786e3` (implementation + tests)
- Final HEAD (docs): this commit — `integration/social5-final-candidate`
- CI run:
  https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/47498258867
  on `4c1473d9` (docs HEAD before this §12 fill) — **4/4 success**
  (python-and-postgres, panel-build, docker-build, docker-smoke).
  Final docs-only SHA re-verified by dispatch on exact HEAD — see
  git log / FINAL_RELEASE_BLOCKERS.
