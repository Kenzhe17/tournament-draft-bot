# SCHEMA_COMPATIBILITY_MATRIX — SESSION 20C

Namespace authority after P0 resolution. Candidate code never
creates or mutates production `economy_ops`.

## 1. Table classification

| Table | Owner | Role | Candidate writes? |
|---|---|---|---|
| `user_balance` | shared | authoritative wallet cash | yes (all engines, single authority) |
| `user_bank` | shared | authoritative bank | yes |
| `economy_ledger` (prod) | production | historical financial journal | **no** — read-only history |
| `economy_cutover_epochs` | production | cutover boundary markers | no |
| `economy_ops` | production | idempotency registry (op_id, kind, fingerprint, result) | **no** — preserved untouched |
| `economy_ops_v2` | candidate | financial op state machine (guild/actor/payload/status/result) | yes |
| `economy_transactions` | candidate | append-only coin-movement journal | yes |
| `balance_ops` / `bank_ops` | production | legacy op records | no |
| `game_sessions` | production | hidden-game durable sessions | no (games unreachable) |
| `match_coin_grants` | shared | durable grant idempotency keys | yes |
| `shop_operations` | candidate | shop purchase state machine | yes |
| `item_reservations` | candidate | cosmetic reservation CAS | yes |
| `bet_market_state` | candidate | durable market closure | yes |
| `bets`, `bet_settlements`, `match_odds` | shared | betting records | yes |
| `ui_bindings` / `bot_settings` | shared | panel bindings, settings | yes |
| `blackjack*` stores | candidate | blackjack sessions/settlement | yes |
| `ult2_tournaments.repair_state` | candidate | ultimatum repair intent | yes |
| `tournaments` JSON (`card_repair`) | candidate | classic repair intent | yes (JSON store) |

## 2. Collision resolution (P0)

`economy_ops` bare name = production registry ONLY.
`economy_ops_v2` = candidate state machine ONLY.

`ensure_schema` classification (transactional, idempotent):

| Existing `economy_ops` shape | Detected by | Action |
|---|---|---|
| absent | relkind NULL | create `economy_ops_v2` only |
| candidate (status, no fingerprint) | information_schema | `RENAME TO economy_ops_v2` (rows preserved) |
| production (fingerprint) | information_schema | untouched; `economy_ops_v2` created alongside |
| non-table relkind | pg_class.relkind | RAISE — fail closed |
| unknown columns | neither marker | RAISE — fail closed |
| candidate + v2 both exist | to_regclass | RAISE — namespace conflict |

## 3. Coexistence guarantees

- No double accounting: production registry records idempotency
  fingerprints for ITS ops; candidate v2 records state machine
  for ITS ops. Disjoint op_id namespaces by engine; no shared
  sequence or FK.
- No concurrent active engines on the same operation: candidate
  services only call `economy_ops_v2`; nothing in candidate code
  path writes production `economy_ops`, `economy_ledger`,
  `balance_ops`, `bank_ops`, `game_sessions`.
- Historical journals readable: production tables are never
  ALTERed/DROPped by candidate DDL (verified: namespace migration
  touches only `economy_ops` rename case, which requires
  candidate-shape signature — production shape is a no-op branch).
- Operation identity mapping: none invented — production op_ids
  (fingerprint registry) and candidate op_ids (state machine)
  are different identifier spaces; reconciliation reports
  "unknown" rather than equivalence where mapping is unsafe.

## 4. Cutover boundary contract

- Boundary = deployment cutover, not schema merge. Before
  cutover: production engines own all writes. After cutover:
  candidate engines own all writes. `economy_cutover_epochs`
  (production) marks epochs; candidate does not write it.
- During isolated verification: candidate `ensure_schema` may
  RENAME a candidate-shaped legacy `economy_ops` → `economy_ops_v2`.
  This is safe ONLY because candidate-shape detection requires
  `status` column AND absence of `fingerprint` — a production
  registry can never match.
- No historical rewrite: rename preserves all rows/columns
  (PostgreSQL RENAME is metadata-only).

## 5. Unsupported / ambiguous reporting

- `economy_ops` unknown shape → hard error at ensure_schema
  (fail closed), surfaced as operation failure — never silently
  treated as empty.
- Corrupt/unreadable inventory JSON → `inventory_store.corrupt`,
  callers fail closed (20B).
- Ambiguous PG write outcomes → `unknown`/review states, never
  auto-compensation (F3, B2).
