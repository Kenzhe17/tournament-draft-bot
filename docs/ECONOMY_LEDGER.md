# Economy Ledger 1.0 — architecture & rollout

Status: DRAFT (PR pending review). Production untouched.

## Goal

Append-only journal of EVERY coin movement so that any balance can be
reconstructed, audited and reconciled. No balance reset, no fabricated
history, no automatic sanctions.

## Schema (additive, `CREATE TABLE IF NOT EXISTS`)

`economy_ledger` — see `storage/economy_ledger.py::_DDL`.

| column | meaning |
|---|---|
| entry_id | BIGSERIAL PK |
| operation_id | TEXT UNIQUE — stable idempotency key |
| tx_id | groups multi-leg operations (transfer, deposit/withdraw) |
| guild_id, user_id | owner of the affected account |
| account | `wallet` (user_balance.balance) or `bank` (user_bank.bank_balance) |
| currency | `coins` (only currency today) |
| amount | SIGNED actual delta applied (post cap/decay) |
| balance_before / balance_after | observed balances inside the tx |
| op_type | closed taxonomy (below) |
| source | module that performed the mutation |
| entity_id | business key (session_id, match_id, op_id …) |
| actor_id, reason, metadata | audit context, no secrets |
| created_at | server timestamp |

Indexes: (guild_id,user_id,account,created_at), (op_type,created_at),
partial (tx_id). Retention: unlimited for 1.0; partitioning/archival is
a Phase-2 decision documented here, not implemented.

Invariant enforced in `record()`: `balance_after - balance_before ==
amount`, else the transaction aborts. On `operation_id` conflict the
existing row is verified to describe the identical movement; divergent
reuse raises (id-collision = integrity violation, tx aborts).

Append-only enforcement: `ensure_schema()` installs a DB trigger
(`economy_ledger_no_mutation`) rejecting UPDATE/DELETE on the table
for the runtime role. It runs at pool init (`storage/db.py`) — a
startup migration, not per-write DDL. Only a privileged role altering
the trigger could mutate history — that is an admin action.

Account lifecycle journaling: `_ensure_row` writes a `mint` entry
(0→100) on first account creation AND on recreation after `reset`
(unique op_id per creation: `mint:{g}:{u}:wallet:{seq}`). `reset_user`
journals the burn-to-zero (`reset`). Reconciliation therefore covers
new/reset/recreated accounts without fabricated history.

## Operation taxonomy

`mint` (admin grant, daily, rewards, prizes, opening), `burn` (fees,
resets), `wager`, `payout`, `refund`, `transfer`, `deposit`,
`withdraw`, `adjust`, `decay`, `grant` (match rewards), `fee`,
`opening` (cutover snapshot), `reset`.

Mint vs burn is a property of `op_type`+`source`, not of the sign —
reports aggregate `SUM(amount)` per type for mint/burn visibility.

## Integration points (this PR)

Ledger rows are written INSIDE the same PG transaction as the balance
mutation — no commit without both.

| path | file | legs |
|---|---|---|
| wallet credit/debit/reset/transfer/decay/admin | `storage/user_balance_store.py` | wallet |
| bank safe | `storage/user_bank_store.py` (rewritten: tx + FOR UPDATE + ledger; fixes read-modify-write race) | bank |
| minigame debit | `services/game_sessions.py::start_paid_session` | wallet `wager` |
| minigame settle/refund/technical refund | `services/game_sessions.py::_credit_once` | wallet `payout`/`refund` |

Stable operation ids: `adminadj:{op_id}`, `matchgrant:{match_id}:{user}`,
`decay:{g}:{u}:{day}`, `mgdebit:{session}`, `mgsettle:{session}`,
`mint:{g}:{u}:wallet:{seq}`, `opening:{g}:{u}:{acct}`.
`transfer_balance` accepts a business `operation_id` in `ledger=` and
derives per-leg ids (`{op}:fee`, `{op}:out`, `{op}:in`, `{op}:burn`)
sharing one `tx_id` — retryable callers must supply it; uuid-based
`transfer:{uuid}`/`op:{uuid}` ids are for non-retryable one-shots only.

Transfer legs: sender gets an explicit `fee` leg (when fee>0) plus a
`transfer` out-leg; receiver gets a `transfer` in-leg with actual
credited amount. Cap-related burn (`requested - credited`) is recorded
in leg metadata (`cap_burn`); a full burn also writes an explicit
`burn` row (amount=0 marker) on the sender so `SUM(amount)` per tx_id
shows conservation. Lock ordering is deterministic — both account rows
are locked in sorted (guild_id, user_id) order, so reciprocal
transfers cannot deadlock.

## Explicitly NOT covered in 1.0 (documented gaps)

Direct `UPDATE user_balance` paths bypassing the store — Phase 2:
- `services/economy_bridge.py` (arcade escrow; has own `arcade_ledger`)
- `storage/blackjack_store.py` (debit/credit)
- `storage/bet_store.py` (bet settlements)
- `services/shop_purchase_service.py`, `storage/shop_purchase_ops_store.py`
  (verify whether they route through the store or direct SQL)
- `cogs/bank.py` deposit/withdraw are TWO separate transactions
  (wallet leg and bank leg cannot share one tx today) — legs are
  journaled individually; atomic pairing is a follow-up hotfix.
- `cogs/rob.py` steal/penalty pairs are two separate store calls —
  same limitation, journaled per leg.

Until Phase 2 lands, `reconciliation()` discrepancies on uncovered
paths are EXPECTED — the report distinguishes "uninstrumented write"
from corruption only after full coverage. Do not claim universal
ledger coverage before then.

## Cutover / rollback

1. Deploy additive migration — `ensure_schema()` runs at pool init
   (`storage/db.py::get_pool`): table + indexes + append-only trigger.
   Failure fails pool init — the bot must not run unjournaled.
   `record()`/`reserve_op()` keep a `to_regclass` catalog check as a
   self-heal for exotic pools that bypassed `get_pool` — in normal
   execution the table exists and the check is one cheap catalog
   read, never DDL. Self-heal LIMITATION: if the ledger tables are
   missing AND a concurrent first-writer races the heal, one tx may
   fail and must be retried by the caller; snapshot retries
   internally, hot paths surface the error (fail closed, no silent
   unjournaled write).
2. Run `snapshot_opening_balances(conn)` once per guild. The function
   OWNS its transaction: pass a connection outside any tx — it opens
   `conn.transaction(isolation="repeatable_read")` itself, so wallet,
   bank and the already-opened set are read from ONE committed
   snapshot. The whole tx is retried (bounded, 3 attempts) on
   serialization failures, deadlocks and baseline-epoch races.
   Opening entries and the epoch row commit atomically.
   - BASELINE: the first successful run per scope writes the single
     `is_baseline` epoch row — the immutable cutover watermark
     (partial unique index enforces one per guild/global scope).
     Every run also writes a run-audit epoch row
     (`is_baseline=false`); later runs tag openings with the
     ORIGINAL baseline epoch — a later snapshot can never mint a new
     watermark or conceal missing operations.
   - Accounts that already have an `opening` entry are SKIPPED —
     re-running after balance changes creates no conflict and no
     duplicate history; accounts created after the first snapshot
     get their opening entry on the next run.
   Historical movements before the watermark are UNKNOWN and are
   never fabricated.
3. `reconciliation()` returns per-account buckets:
   - `discrepancies` — journal reconstruction != current balance
     (uninstrumented write OR corruption — investigate);
   - `coverage_gaps` — balance rows with no opening AND no mint
     baseline (pre-ledger accounts / Phase-2 paths — EXPECTED, not
     proof of tampering);
   - `sequence_breaks` — before/after chain violations inside the
     journal (integrity bug);
   - `ledger_only` — journaled accounts with no balance row and
     non-zero expected balance (expected==0 = clean reset).
   Accounts without `opening` reconcile from their `mint` baseline
   (`SUM(amount)` must equal current).
4. Rollback: old code simply stops writing ledger rows; table is
   inert and append-only. Ledger data is preserved (never dropped by
   application code). Old code is NOT ledger-covered — say so.

## Reports (owner-only, read-only)

`economy_ledger.op_history`, `.reconciliation`, `.coverage` —
service functions; expose via admin command in Phase 2. No automatic
sanctions or clawbacks are derived from the ledger.

## Tests

`tests/test_economy_ledger_pg.py` (real PG, distinct connections):
actual-delta journaling, cap-aware amounts, admin idempotency,
transfer legs/tx_id/conservation + explicit fee leg, ledger-failure
rollback of every leg, divergent op_id rejection, opening snapshot
idempotency/retry-after-change/concurrent-writes, new-account and
reset/recreated-account reconciliation, append-only UPDATE/DELETE
guard, concurrent first bank deposits, reciprocal transfers,
decay-vs-credit race, uninstrumented-write detection, bank
atomicity, concurrent debits.
