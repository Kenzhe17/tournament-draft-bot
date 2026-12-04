# Economy Ledger — Phase 2 coverage matrix & plan

Status: IMPLEMENTED on `econ/phase2-integration` (draft-only, no
production merge). Batches 1-9 instrumented; foundation corrections
(supplemental-opening concealment block, centralized bank ensure +
zero-baseline, economy_ops immutability guard) landed. Cutover still
gated — see below.

Legend: ✅ journaled in Ledger 1.0 · ⬜ direct SQL / store path —
Phase 2 · 🔧 atomicity hotfix (Track A, PR #97 — journal legs land
with whichever PR merges second; rebase required).

## Mutation-path matrix

| # | Path | Entry points | Mutation site (file:line) | Tx context | Ledger op_type(s) | Batch |
|---|------|--------------|---------------------------|------------|-------------------|-------|
| 1 | Wallet store (add/sub/deduct/set/reset/transfer/decay/admin/mint) | all callers | `storage/user_balance_store.py` | single tx + FOR UPDATE | mint/burn/adjust/transfer/fee/decay/reset/adjust | ✅ 1.0 |
| 2 | Bank store (set/add/subtract) | `cogs/bank.py` | `storage/user_bank_store.py` | single tx + FOR UPDATE | adjust (needs deposit/withdraw semantics) | ✅ 1.0 (op_type refine in 2.x) |
| 3 | Bank deposit/withdraw legs | `/bank deposit`, `/bank withdraw` | `storage/user_bank_store.py` deposit_to_bank/withdraw_from_bank | single tx, wallet→bank lock order, bank_ops idempotency | deposit/withdraw/fee + bankopen opening | ✅ 2.1 |
| 4 | Robbery steal/penalty/group | `/rob`, `/robgroup` | `cogs/rob.py` → `move_balance`/`distribute_balance`/`collect_balance`/`collect_penalty`/`credit_fanout` | single tx, deterministic lock order, balance_ops idempotency, stable `rob:*`/`robgroup:*` op_ids | transfer/payout/burn markers | ✅ 2.1 |
| 5 | Minigame wager/payout/refund (guess_number, high_low) | game flows | `services/game_sessions.py:274,465` + `_credit_once` | session row → balance row | wager/payout/refund | ✅ 1.0 |
| 6 | Blackjack debit/credit/settlement | `/games blackjack` | `storage/blackjack_store.py` `_debit_in_tx`/`_credit_in_tx`/`_settle_in_tx`/refund | inside round tx; blackjack_ledger gates once-only; econ legs `bj:{round}:stake|payout|refund` | wager/payout/refund | ✅ 2.2 |
| 7 | Bet settlements (sportsbook-style bets) | bet flows | `storage/bet_store.py` settlement loop | settlement tx + bet_settlements dedup; econ op `betsettle:{key}:{user}:{i}` | payout (cap-clamped actual, nominal in metadata) | ✅ 2.3 |
| 8 | Economy Bridge / arcade escrow | arcade events | `services/economy_bridge.py` escrow/settle/refund/claim_pending | advisory-lock tx + arcade_escrow state machine; econ ops `arcade:{op}:hold|payout|refund`, `arcade:claim:{op}:{row}:{amt}` | wager/payout/refund; overflow nominal until claim | ✅ 2.4 |
| 9 | Shop purchase / sell / rep | `/shop`, `/sell`, rep ops | `shop_purchase_ops_store.charge` debit; refunds via `add_balance_once` | shop_operations status machine; econ op `shopcharge:{op_id}`; refunds `matchgrant:`-style stable keys | adjust (purchase) / grant (refunds) | ✅ 2.5 |
| 10 | Tournament / BR / event rewards | tournament finalize, BR, spontaneous events | `cogs/tournament.py`, `services/event_rewards.py`, `drop_reward_store`, `case_store` | all route through journaled store methods; idempotent grants via `add_balance_once` (`matchgrant:`/event keys) | grant/mint/adjust | ✅ 2.6 |
| 11 | Daily rewards / decay / admin adjust | `/daily`, decay in store, `/admin` finance | decay `_apply_decay`; `admin_adjust` (`adminadj:{op_id}` + actor/reason); daily via `add_balance` | journaled in store layer; admin ops carry stable op_id + actor | decay/adjust/grant | ✅ 2.7 |
| 12 | Legacy in-memory minigames (coin_flip, dice_roll, roulette, mathquiz) | `/games` group cogs — REACHABLE, gated by `feature.minigames_enabled` | `cogs/games/{coin_flip,dice_roll,roulette,math_quiz}.py` direct `add_balance`/`subtract_balance` | ** journaling ✅ / lifecycle ❌ ** — every balance mutation journals via store layer (op_type `adjust`, fresh uuid op_ids — no business idempotency); game state is in-memory only, restart loses in-flight games and already-debited bets are not refunded (pre-existing behavior). `views/{coin_flip,dice_roll,guess_color}_view.py` + `storage/minigame_store.py` create/join/payout confirmed DEAD CODE (views not imported; `add_balance` rejects negative bets anyway) — only `get_available_games` catalog read is live | adjust (store-level) | ⚠️ 2.8 documented — journaling covered, durable lifecycle is a known gap |
| 13 | Misc coin paths | coin_drop, mm_pool, cashcup, ultimatum, pet | all callers → journaled store methods (`add_balance`/`subtract_balance`/`add_balance_once`/`transfer_balance`); nickname refunds `nickref:{op}`; pet feed via subtract/add_balance | store-layer journaling covers all | adjust/grant/transfer | ✅ 2.9 |

## Phase-2 PR sequence (each = separate draft PR)

1. **2.1 Bank/rob atomic ops journaling** — depends on PR #97 merge
   order; rebase ledger onto whichever lands second. Journal
   deposit/withdraw/steal/penalty legs with business op_ids
   (`bankdep:`, `bankwd:`, `rob:{interaction}:*`). Real-PG tests:
   concurrent deposits, crash rollback, victim-spend race (already
   prototyped in `test_bank_rob_atomic_pg.py`).
2. **2.2 Blackjack** — route `_debit_in_tx`/credit through journaled
   store helpers or add `el.record` inside existing txs; stable op_ids
   per round (`bj:{round_id}:debit|settle`).
3. **2.3 Bet settlements** — same pattern; settlement_key already
   exists as dedup → reuse as operation_id.
4. **2.4 Economy bridge** — map escrow reserve/commit/refund/payout
   legs; reconcile with existing `arcade_ledger` (do not double-journal
   semantics — ledger is the coin journal, arcade_ledger stays the
   escrow state machine).
5. **2.5 Shop** — purchase (burn wallet) / sale proceeds (mint) /
   rep ops; purchase_ops op_id → ledger operation_id.
6. **2.6 Tournament/event rewards** — enumerate every grant site;
   routes through `add_balance_once` already journal `grant`; direct
   `add_balance` callers need stable op_ids (`tourney:{match}:{user}`).
7. **2.7 Daily/admin/decay audit** — verify callers pass stable ids;
   decay already deterministic.
8. **2.8 Legacy minigames decision** — instrument (requires durable
   sessions — large) or formally retire; until then documented gap.
9. **2.9 Remainder sweep** — coin_drop, mm, cashcup, pet, nickname,
   `storage/economy.py`, `minigame_store` legacy.

## Cutover gate (do NOT do early)

- All ⬜ rows instrumented and merged.
- Re-run `snapshot_opening_balances` per guild AFTER last
  instrumentation deploys (new accounts get openings; existing keep
  theirs — skip logic prevents duplicates).
- `reconciliation()` must show zero `discrepancies` and zero
  `sequence_breaks`; `coverage_gaps` must be empty for all accounts
  touched since cutover.
- Only then may docs claim ledger coverage for the enumerated paths.
  Universal coverage is claimed only when the matrix has no ⬜ rows.

## Known limitations (honest)

- JSON-fallback mode (no DATABASE_URL) is unjournaled — dev only.
- `op:{uuid}`/`transfer:{uuid}` ids are non-retryable by design;
  callers needing retry safety MUST pass business operation_ids.
- Cap-burn is metadata + marker row, not a balance leg (no account
  holds the burned coins — by definition).
- Historical (pre-cutover) transactions remain unknown — never
  fabricated.

## Final cutover & rollback plan (post-coverage)

Cutover is a per-guild, one-time, owner-approved operation — NEVER
automatic and NEVER before the coverage gate above is green.

1. **Pre-conditions**
   - All matrix rows ✅ (row 12 is journaled at store level; its
     durable game lifecycle remains a documented gap — in-memory
     sessions, restart burns in-flight bets, pre-existing behavior).
   - Integration SHA `b891b858+` deployed to a staging-equivalent
     environment; full suite + real-PG suite green on that SHA.
   - `reconciliation()` on production read replica shows only
     expected pre-instrumentation `coverage_gaps`.
2. **Cutover procedure (per guild or global)**
   - Deploy instrumentation build (journal writes ON, snapshot NOT
     yet run).
   - Run `snapshot_opening_balances(conn, guild_id=<gid>)` —
     REPEATABLE READ, bounded retry, baseline epoch + openings in
     one tx. Supplemental openings require BOTH a provable account
     origin (wallet `mint` 0->100 or bank zero-baseline `opening`
     0->0 as the earliest journaled entry) AND a journaled chain
     that reconstructs the current balance; verification follows
     baseline coverage across scopes (a global baseline makes every
     guild run supplemental). Untrusted accounts land in `deferred`
     — resolve them BEFORE proceeding (they indicate unjournaled
     account creation or uninstrumented writers).
   - Re-run `reconciliation()` — require zero `discrepancies`,
     zero `sequence_breaks`, empty `coverage_gaps` for touched
     accounts.
   - Repeat per guild; the partial unique index guarantees exactly
     one `is_baseline` epoch per scope.
3. **Rollback**
   - Instrumentation is additive: `economy_ledger`, `economy_ops`,
     `economy_cutover_epochs`, `balance_ops`, `bank_ops` are new
     tables; triggers only restrict writes to those tables.
   - Rollback = redeploy previous SHA. Ledger tables may remain
     (append-only, no impact on balance paths). Do NOT drop them —
     they are the audit trail.
   - If a journaled write path itself is buggy, disable the caller
     (feature flag / command permission) rather than rolling back
     balances — the ledger makes divergence detectable, not
     correctable retroactively.
4. **Ongoing invariants**
   - `economy_ledger`, `economy_cutover_epochs`: UPDATE/DELETE/
     TRUNCATE forbidden by trigger.
   - `economy_ops`: identity immutable; `result` NULL→value once.
   - Synthetic guild `999999999` excluded from all reports.
