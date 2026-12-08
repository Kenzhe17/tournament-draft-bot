# Bank & Robbery Atomicity Hotfix — Scope and Known Gaps

PR #97 (`fix/bank-rob-atomic`). Production baseline `093bf9bc69`.

## What is atomic now

All **coin-moving** paths run as a single PostgreSQL transaction with
deterministic lock ordering (sorted `(guild_id, user_id)`) and
business-level idempotency via `balance_ops` / `bank_ops` (`op_id`
replay returns the stored result; divergent reuse fails closed):

- `/bank deposit`, `/bank withdraw` — wallet↔bank in one tx, 5% fee
  preserved, MAX_BALANCE conservation (bank debited = actual credited),
  non-positive amounts rejected at command AND storage level.
- `/rob`, `/robgroup` — steal, penalty, collect, distribute legs:
  `move_balance` / `distribute_balance` / `collect_balance` /
  `collect_penalty`. Actual paid/credited amounts are reported;
  cap-related differences are surfaced in embeds.
- Legacy `transfer_balance` uses the same sorted lock ordering.
- `bank_ops`/`balance_ops` DDL runs once in `init_db()` — never inside
  a financial transaction.

## Known remaining gap — item theft is NOT atomic

`cogs/rob.py` item-steal branch:

1. `inventory_store.remove_item(...)` — JSON-file inventory store.
2. `user_balance_store.add_balance(..., sale_price)` — PostgreSQL
   wallet credit (30% of item price, pet bonuses applied).

These are two different storage systems and two different transactions.
A crash between them loses the item without payout (or, theoretically,
duplicates if retried). Pet protection/energy paths are likewise
outside the financial tx by design (rules preserved).

**Not fixed here** — requires either migrating inventory to PG or a
compensating-outbox design; tracked in the Economy Ledger Phase-2
coverage matrix (`docs/ECONOMY_LEDGER_PHASE2.md` on the ledger branch).

## Operational notes

- Zero-value outcomes (victim/group with no coins) return
  `paid=0, credited=0` without exceptions.
- `op_id`s are deterministic per interaction
  (`rob:{interaction.id}:coins`, `bankdep:…`, etc.); UUID fallback only
  for non-retryable one-shots.
- Rollback plan: revert merge commit; `bank_ops`/`balance_ops` tables
  are additive and safe to leave in place.
