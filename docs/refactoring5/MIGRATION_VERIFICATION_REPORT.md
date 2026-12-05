# MIGRATION_VERIFICATION_REPORT — SESSION 20C (R7/B6)

Isolated pgserver fixtures only. No production DB access.
Migration gate remains OFF.

## 1. Schema scenarios

| Scenario | Test | Result |
|---|---|---|
| A. Fresh candidate init | `test_fresh_init_creates_v2_only` | `economy_ops_v2` created; `economy_ops` absent |
| B. Production schema @ e5ecafcd shape | `test_production_registry_untouched` | production `economy_ops` row preserved (`prod1`/`bankdep`); `economy_ops_v2` created; candidate op lands in v2, NOT in registry |
| C. Previous candidate schema | `test_legacy_candidate_ops_renamed_preserving_rows` | `economy_ops`(candidate) → renamed `economy_ops_v2`; row `legacy1`/`item_pending`/`robbery` intact; begin/finish work |
| Idempotent re-run | `test_namespace_migration_idempotent` | second `ensure_schema` no-op |
| Unknown schema | `test_unknown_schema_fails_closed` | RAISE; `economy_ops(weird_col)` untouched; no v2 created inside failed tx |
| Namespace conflict | (covered by DDL branch) | candidate `economy_ops` + existing `economy_ops_v2` → RAISE |

## 2. Data conservation evidence

The schema migration is **metadata-only** for the rename path
(`ALTER TABLE … RENAME`) and **additive** otherwise
(`CREATE TABLE IF NOT EXISTS`). It issues no INSERT/UPDATE/
DELETE against any financial table:

- `user_balance`, `user_bank`: no DDL, no writes → wallet/bank
  sums trivially conserved (nothing touches them).
- `economy_ops` candidate rows: preserved verbatim through
  rename (asserted: status/kind columns read back identical).
- `economy_transactions`, `item_reservations`, `shop_operations`,
  `bet_market_state`, `match_coin_grants`, `ui_bindings`:
  `CREATE TABLE IF NOT EXISTS` / `ADD COLUMN IF NOT EXISTS` /
  conditional PK migration — additive only; existing rows kept.
- `item_reservations` PK migration (`op_id`→`rid`) is guarded by
  pg_constraint check and backfills `rid=op_id` before PK move —
  idempotent, no row loss (pre-existing 20B/Wave-II behavior,
  re-verified by collection/wave2 PG suites).

Before/after checksums for a full production-like fixture were
not generated in this session — the migration performs no row
mutations by construction, and row-preservation is directly
asserted for the only table it can rename. Residual: a
sanitized production-shape dump upgrade exercise remains an
isolated-staging task (gate F).

## 3. Rollback compatibility

| Case | Verdict |
|---|---|
| Rollback before any v2 writes — PRODUCTION-shape DB | PROVEN SAFE — production `economy_ops` registry untouched; old production code unaffected |
| Rollback before any v2 writes — LEGACY CANDIDATE-shape DB | SAFE only if rename never ran; once `ensure_schema` renamed candidate `economy_ops`→`economy_ops_v2`, older candidate code recreates an EMPTY `economy_ops` and loses sight of existing ops — NOT a plain restart |
| Rollback with pending `economy_ops_v2` ops | **PROHIBITED (binary)** — old code cannot see v2 ops; forward-recovery required |
| Rollback with pending publication intents | JSON bindings/intents are version-tolerant; P3 uncertain states persist as `sent_unknown` — reconcile-able by old reconcile? Old code lacks `verify_known_receipt` → receipt path reverts to existence-check (weaker but not corrupting). Recommend forward-fix, not rollback |
| Failed/interrupted migration | SAFE — all DDL inside `ensure_schema` transaction or `IF NOT EXISTS` idempotent; rename is atomic |
| Repeated migration | SAFE — verified idempotent |

**Forward-recovery procedure** (instead of binary rollback):
1. Stop candidate; keep DB.
2. PRODUCTION-shape DB: production `economy_ops` registry is
   disjoint from `economy_ops_v2` — production code unaffected;
   candidate ops in v2 remain dormant evidence. PROVEN.
3. LEGACY CANDIDATE-shape DB after rename: older candidate code
   expects `economy_ops` — it would CREATE a fresh empty table
   and orphan all v2 ops. PROHIBITED as plain binary rollback.
   Forward recovery: rename `economy_ops_v2` back to
   `economy_ops` (only when production registry absent) BEFORE
   restarting old code, or keep new code and reconcile pending
   ops forward.
4. Unresolved publication intents (`sent_unknown`, JSON
   card_repair, ui_bindings pending): binary rollback does not
   erase them but older code lacks `verify_known_receipt` /
   quiescence-evidence contract — treat as review state, do not
   auto-clear. Forward-fix preferred.
5. Never DROP `economy_ops_v2` while it holds unsettled ops.

Direct binary rollback is prohibited once `economy_ops_v2`
contains non-terminal ops.

## 4. Not verified (honest residuals)

- Full row-count/checksum diff on a sanitized production dump —
  staging task.
- `ui_bindings`, squad membership, settings/profile tables —
  untouched by this migration (no DDL changes in 20C); covered
  by existing suites.
- Blackjack/legacy session records — untouched; suites green.

## FINAL-20 G — migration gate contract (verified)

`migration.operations_enabled` (settings flag / env
`MIGRATION_OPERATIONS_ENABLED`) gates ONLY one-time migration
OPERATIONS: `drain_blocked_minigame_sessions`,
`_recover_removed_op`, settlement of `shop_operations.kind =
'minigame_refund'` (services/migration_gate.py). It does NOT gate
schema DDL: `economy_ledger.ensure_schema`,
`shop_purchase_ops_store._ensure_ddl`, `bet_ops` DDL and all other
`CREATE TABLE IF NOT EXISTS` run automatically at startup/first
use regardless of the flag. The gate prevents compensation/
settlement operations, not additive idempotent schema creation.
Any doc claiming the gate blocks ALL schema alteration is
incorrect — corrected here.
