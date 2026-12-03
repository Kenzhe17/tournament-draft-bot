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
`opening:{g}:{u}:{acct}`. Non-retryable one-shot callers get
`op:{uuid}` — they are never re-executed, so no fake idempotency.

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

1. Deploy additive migration (table created lazily on first write —
   `record()` runs `CREATE TABLE IF NOT EXISTS` inside the caller's
   tx, so no separate migration step is required; a dedicated
   migration may still be added for explicitness).
2. Run `snapshot_opening_balances(conn)` once per guild inside one
   transaction → `opening` entries at a consistent watermark.
   Historical movements before the watermark are UNKNOWN and are
   never fabricated.
3. Reconciliation valid only for post-snapshot deltas:
   `opening.balance_after + SUM(non-opening amount) == current`.
4. Rollback: old code simply stops writing ledger rows; table is
   inert. Ledger data is preserved (append-only, never dropped by
   application code). Old code is NOT ledger-covered — say so.

## Reports (owner-only, read-only)

`economy_ledger.op_history`, `.reconciliation`, `.coverage` —
service functions; expose via admin command in Phase 2. No automatic
sanctions or clawbacks are derived from the ledger.

## Tests

`tests/test_economy_ledger_pg.py` (real PG, distinct connections):
actual-delta journaling, cap-aware amounts, admin idempotency,
transfer legs/tx_id/conservation, ledger-failure rollback, divergent
op_id rejection, opening snapshot idempotency, reconciliation clean +
uninstrumented-write detection, bank atomicity, concurrent debits.
