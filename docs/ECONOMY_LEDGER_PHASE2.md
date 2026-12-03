# Economy Ledger — Phase 2 coverage matrix & plan

Status: PLAN (no cutover, no instrumentation yet). Foundation = PR #95
must be reviewed/stabilized first. Every Phase-2 PR is separate,
draft-only, and extends `economy_ledger` coverage — the bot is NOT
fully ledger-covered until ALL rows below are instrumented AND the
opening snapshot has been re-run per the rollout doc.

Legend: ✅ journaled in Ledger 1.0 · ⬜ direct SQL / store path —
Phase 2 · 🔧 atomicity hotfix (Track A, PR #97 — journal legs land
with whichever PR merges second; rebase required).

## Mutation-path matrix

| # | Path | Entry points | Mutation site (file:line) | Tx context | Ledger op_type(s) | Batch |
|---|------|--------------|---------------------------|------------|-------------------|-------|
| 1 | Wallet store (add/sub/deduct/set/reset/transfer/decay/admin/mint) | all callers | `storage/user_balance_store.py` | single tx + FOR UPDATE | mint/burn/adjust/transfer/fee/decay/reset/adjust | ✅ 1.0 |
| 2 | Bank store (set/add/subtract) | `cogs/bank.py` | `storage/user_bank_store.py` | single tx + FOR UPDATE | adjust (needs deposit/withdraw semantics) | ✅ 1.0 (op_type refine in 2.x) |
| 3 | Bank deposit/withdraw legs | `/bank deposit`, `/bank withdraw` | `cogs/bank.py:204-205,259-260` | TWO txs today → single-tx helpers in PR #97 | deposit/withdraw | 🔧 A → 2.1 |
| 4 | Robbery steal/penalty/group | `/rob`, `/robgroup` | `cogs/rob.py:318-319,480-481,531-532,1156-1203` | pair of store calls → atomic move/distribute/collect in PR #97 | transfer (+penalty=transfer) | 🔧 A → 2.1 |
| 5 | Minigame wager/payout/refund (guess_number, high_low) | game flows | `services/game_sessions.py:274,465` + `_credit_once` | session row → balance row | wager/payout/refund | ✅ 1.0 |
| 6 | Blackjack debit/credit/settlement | `/games blackjack` | `storage/blackjack_store.py:332,355,363,405` | direct `UPDATE user_balance` inside round tx | wager/payout/refund | 2.2 |
| 7 | Bet settlements (sportsbook-style bets) | bet flows | `storage/bet_store.py:682,768` | direct SQL in settlement tx | wager/payout/refund | 2.3 |
| 8 | Economy Bridge / arcade escrow | arcade events | `services/economy_bridge.py:361,373,435,462,531,545` | escrow + pending-credit tables, own `arcade_ledger` | escrow/payout (map to transfer/payout) | 2.4 |
| 9 | Shop purchase / sell / rep | `/shop`, `/sell`, rep ops | `services/shop_purchase_service.py:112,156-157,982,987,1127`; `storage/shop_purchase_ops_store.py:381,425,472,476,506,557,582`; `cogs/sell.py:29,106-112` | purchase-ops dedup tables + direct balance SQL | purchase(burn)/sale(mint) | 2.5 |
| 10 | Tournament / BR / event rewards | tournament finalize, BR, spontaneous events | `cogs/tournament.py:2204-2975` (multiple), `services/event_rewards.py:263,335`, `storage/drop_reward_store.py`, `storage/case_store.py:205-394` | reward grant paths, some via `add_balance_once` (✅ grant) — audit each site | grant/mint | 2.6 |
| 11 | Daily rewards / decay / admin adjust | `/daily`, decay in store, `/admin` finance | decay ✅ (`decay:` op_id); daily + admin via `admin_adjust`/`add_balance` callers | mixed | mint/adjust/decay | 2.7 (verify each caller passes stable op_id) |
| 12 | Legacy in-memory minigames (coin_flip, dice_roll, roulette, mathquiz) | `/games` group | `cogs/games/{coin_flip,dice_roll,roulette,math_quiz}.py` | in-memory only — restart burns bet (audit F3) | n/a until durable or removed | 2.8 (decision: instrument or retire) |
| 13 | Misc coin paths | coin_drop, mm_pool, cashcup, ultimatum, pet | `cogs/coin_drop.py:81,3012`, `cogs/math_quiz.py`, `storage/minigame_store.py:97,156,249`, `storage/economy.py:41-70`, `storage/nickname_ops_store.py`, `services/nickname_service.py` | per-path audit needed | TBD per path | 2.9 |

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
