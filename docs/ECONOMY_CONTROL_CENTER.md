# Economy Control Center 1.0 — Architecture & Contract

Owner-only, read-only economy monitoring on top of the deployed
Economy Ledger (production `addbc8bf0b`, guild cutover
`epoch:fdb3da731e874215a3f5cd401206cd94`).

## Components

| Layer | File | Role |
|---|---|---|
| Storage | `storage/economy_cases.py` | cases, append-only case events, dedup alerts, monitor runs, rule overrides |
| Reports | `services/economy_reports.py` | read-only query layer: overview, explorer, player, analytics, integrity, abuse rules, monitor pass |
| API | `control_center/routers/economy_api.py` | `/api/economy-center/*` — owner-only, guild-scoped, audited |
| Scheduler | `control_center/main.py` lifespan | `ECONOMY_MONITOR_INTERVAL_SECONDS` (default 300, 0=off) — sequential read-only passes |
| UI | `panel/src/pages/EconomyCenter.tsx` | tabs: Overview / Explorer / Player / Analytics / Integrity / Alerts / Cases |

## Security contract

- **Owner-only**: `econ_owner` dependency requires `role == "owner"`
  (BOT_OWNER_ID / CONTROL_CENTER_OWNER_IDS). Denials are audit-logged.
- **Guild isolation**: every query uses `user.guild_id` from the
  session; there is no guild_id parameter on any endpoint.
- **Read-only finance**: no endpoint mutates balances, ledger rows,
  epochs, or runs snapshots. GET requests never write ledger data.
- **Audit**: every endpoint writes `admin_audit_log`
  (`economy_cc.*`); exports log `economy_cc.export`; denials log
  `economy_cc.denied` with result="denied".
- **Synthetic exclusion**: all report queries filter
  `_REPORT_EXCLUDED_GUILDS` (999999999).
- **CSRF**: mutations require `verify_csrf` (X-CC-Request header).

## Monetary semantics

- `opening` entries (amount=0) never count as emission.
- Internal moves (`transfer`/`deposit`/`withdraw`) are bucketed
  separately and excluded from supply metrics.
- Emission = `mint`+`grant`; destruction = `burn`+`decay`+`fee`;
  `adjust`/`reset` are reported as ambiguous — never merged into
  mint/burn.
- Obligations (`arcade_pending_credit`, `arcade_escrow`) reported
  separately from circulating coins.
- Pre-cutover history is never shown as zero activity: accounts
  without a trusted baseline are flagged `coverage_gap` /
  `deferred_accounts` (derived read-only from reconciliation).

## Investigation cases

`economy_cases` (mutable status) + `economy_case_events`
(append-only, UPDATE/DELETE/TRUNCATE forbidden by trigger).
Evidence stores ledger REFERENCES (entry_id/tx_id/operation_id) or
`evidence_class="external"` operator notes — historical exploit
evidence stays separate from post-cutover ledger evidence. Statuses:
new → reviewing → resolved | dismissed. Export = case + events +
referenced ledger rows (read-only fetch).

## Alerts & monitor

`economy_alerts` dedup on `fingerprint = sha1(rule|guild|subject|day)`;
repeat detections increment `occurrences`/`last_seen` instead of
duplicating. All alerts are `kind="anomaly"` — never auto-ban/fine.
`economy_monitor_runs` records each pass (status + reconciliation
counts) → powers "last successful reconciliation" and stale-report
detection. Rule thresholds: `DEFAULT_RULES` in
`services/economy_reports.py`, per-guild overrides in
`economy_monitor_config` (PUT `/rules/{rule_id}`, audited).

## API surface (`/api/economy-center`)

```
GET  /overview                     GET  /player/{user_id}
GET  /explorer  GET /explorer.csv  GET  /analytics?days=
GET  /integrity                    GET  /monitor/runs
POST /monitor/run                  GET  /alerts  POST /alerts/{fp}/status
GET  /rules  PUT /rules/{rule_id}  GET/POST /cases
GET  /cases/{id}  POST /cases/{id}/status|/notes
GET  /cases/{id}/export
```

## Tests

`tests/test_economy_center_pg.py` — 9 real-PG tests (pgserver):
semantics exclusion, cursor pagination, filters, CSV, player
categories + pre-cutover flag, concentration, deferred derivation
(no snapshot side-effects), alert dedup, case lifecycle +
append-only enforcement, guild isolation, status validation.
