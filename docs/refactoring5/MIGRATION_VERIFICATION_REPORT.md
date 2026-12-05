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
| Rollback before any v2 writes | SAFE — v2 tables may exist unused; old code ignores them; legacy `economy_ops` untouched in production-shape DBs |
| Rollback after candidate startup, no financial writes | SAFE — same as above |
| Rollback with pending `economy_ops_v2` ops | **PROHIBITED (binary)** — old code cannot see v2 ops; forward-recovery required |
| Rollback with pending publication intents | JSON bindings/intents are version-tolerant; P3 uncertain states persist as `sent_unknown` — reconcile-able by old reconcile? Old code lacks `verify_known_receipt` → receipt path reverts to existence-check (weaker but not corrupting). Recommend forward-fix, not rollback |
| Failed/interrupted migration | SAFE — all DDL inside `ensure_schema` transaction or `IF NOT EXISTS` idempotent; rename is atomic |
| Repeated migration | SAFE — verified idempotent |

**Forward-recovery procedure** (instead of binary rollback):
1. Stop candidate; keep DB.
2. If production `economy_ops` registry must be preserved AND
   candidate ops exist in `economy_ops_v2`: they are disjoint —
   old production code reads only `economy_ops`; candidate ops
   remain dormant evidence. No data movement needed.
3. If returning to previous CANDIDATE code (pre-v2): rename
   `economy_ops_v2` → `economy_ops` ONLY when production
   registry is absent; otherwise leave v2 dormant and accept
   that old candidate code cannot see those ops (they stay
   pending/review — manual reconciliation).
4. Never DROP `economy_ops_v2` while it holds unsettled ops.

Direct binary rollback is prohibited once `economy_ops_v2`
contains non-terminal ops.

## 4. Not verified (honest residuals)

- Full row-count/checksum diff on a sanitized production dump —
  staging task.
- `ui_bindings`, squad membership, settings/profile tables —
  untouched by this migration (no DDL changes in 20C); covered
  by existing suites.
- Blackjack/legacy session records — untouched; suites green.
