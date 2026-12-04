# ECONOMY CENTER RECONCILIATION PLAN — SESSION 20

Status: PLAN ONLY. `econ/control-center` and
`econ/phase2-integration` are NOT merged. No second economy
ledger may be created. Financial mutations remain authoritative
in existing services (`shop_purchase_service` durable ops,
`economy_ledger`, `user_balance_store`, `user_bank_store`,
`item_reservations`).

## Branches under review

| Branch | HEAD | Known content |
|---|---|---|
| `econ/control-center` | `b164211e` | Contains PR #97 merge lineage + competing financial store changes, Control Center economy sections |
| `econ/phase2-integration` | `b5256f5e` | Phase-2 econ integration, same lineage |
| `fix/payout-cap-conservation` | `43de99bc` | Payout cap conservation fix (PR #97 family) |

## Reconciliation questions (must be answered before any merge)

1. **Ledger authority** — which store is authoritative for
   balances/operations on the candidate? (Current: PG
   `shop_operations` + `economy_ledger` + balance stores.)
   Does econ/control-center introduce a parallel ledger? If yes
   → reject or gate behind feature flag OFF.
2. **Read-only reports** — which CC economy endpoints are
   read-only and safe to port (balances summary, operation
   lists, reservation states)? These can integrate without
   touching mutation paths.
3. **Alerts/monitoring** — reconciliation drift alerts,
   pending-op aging, reservation review queues: port as
   read-only diagnostics feeding Admin Hub `collect_economy`
   (which is already read-only by contract).
4. **Investigation cases** — manual-review workflows for
   `status='review'` ops/reservations: must route through
   existing admin_action_requests / Control Center action
   handlers, not new mutation endpoints.
5. **Financial mutations** — ANY new mutation endpoint on
   econ/control-center requires owner approval + parity with
   durable-op semantics (idempotency, CAS, audit, no JSON
   fallback for durable recovery — R6/B1 constraints).
6. **Schema changes** — new tables/columns must be additive,
   rollback-safe (R7/B6), and covered by fresh-init + upgrade
   tests.
7. **Conflict ownership** — `user_balance_store.py` /
   `user_bank_store.py` diverged: candidate has Economy 3.0 +
   wave2 closure; econ branches have PR #97 rev2–rev4. ONE
   owner must decide the merged semantics BEFORE porting —
   this is the same work item as the PR #97 port in
   PRODUCTION_RECONCILIATION_MATRIX.md §2.

## Safe selective integration strategy (proposed order)

1. Port PR #100 (HighLow view fix) — independent, low risk.
2. Port PR #97 rev-by-rev onto candidate economy stores with
   `test_bank_rob_atomic_pg.py` as gate (see matrix §2).
3. Extract READ-ONLY econ-center reports → Control Center
   existing read endpoints; wire summaries into Admin Hub
   `collect_economy` (read-only contract preserved).
4. Evaluation-only: alerts/investigation-case READ surfaces.
5. NO mutation endpoints, NO schema changes, NO ledger
   replacement without separate owner approval.

## Security tests required before any econ-center merge

- Reservation concurrency (`item_reservations` CAS/exclusion).
- Escrow actual-credited-amount display (R6).
- Partial settlement + restart recovery.
- No JSON fallback for durable financial recovery.
- Web RBAC + CSRF on any ported CC endpoint.
- Hidden-feature non-reactivation (B3) unaffected.
