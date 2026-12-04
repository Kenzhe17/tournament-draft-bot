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

## Railway deployment plan (NOT deployed — awaiting owner approval)

Railway currently runs: `core` (bot+ledger), `Postgres`, `Redis`.
The Control Center is a **separate service** (`SERVICE_ROLE=panel`):

1. New Railway service from the same repo/image.
   - `SERVICE_ROLE=panel`
   - `DATABASE_URL` → `${{Postgres.DATABASE_URL}}` reference (same DB —
     read-only report queries + `economy_cases`/alerts/monitor tables).
   - `REDIS_URL` → `${{Redis.REDIS_URL}}` if sessions/rate-limit need it.
2. Discord OAuth (Control Center login):
   - `CONTROL_CENTER_DISCORD_CLIENT_ID` / `_CLIENT_SECRET` — dedicated
     Discord app or reuse bot credentials per existing `control_center/`
     auth module requirements.
   - `CONTROL_CENTER_GUILD_ID=1196165488565289012` (explicit guild scope;
     `_gid` fails closed without it).
   - Owner allowlist: session `role=="owner"` enforced per request by
     `econ_owner`; additionally restrict via Discord guild owner role.
3. `CONTROL_CENTER_SESSION_SECRET` — new random ≥32-char secret
   (stateless HMAC sessions; `exp` claim enforced; no revocation list —
   rotate secret to force global logout).
4. `ECONOMY_MONITOR_INTERVAL_SECONDS=300` — **exactly one** panel service
   instance runs the scheduler; the advisory lock
   (`pg_try_advisory_xact_lock(726451, guild)`) makes extra replicas
   safe anyway (they skip with `skipped_locked`).
   `ECONOMY_MONITOR_INTERVAL_SECONDS=0` disables the loop.
5. Healthcheck: `GET /api/health` (existing) — add Railway healthcheck
   path; panel serves on the port from `PORT` env.
6. Public HTTPS URL: Railway-generated `*.up.railway.app` domain;
   set Discord OAuth redirect URI to `https://<domain>/api/auth/callback`.
7. `ECONOMY_BRIDGE_WRITES_ENABLED` stays `false`; no ledger writes are
   issued by this service (report layer is SELECT-only; case/alert/
   monitor tables are the only writes).
8. Startup is fail-closed: lifespan runs full `economy_cases.ensure_schema`
   before serving; on failure `app.state.econ_schema_ok=False` → all
   `/api/economy-center/*` return 503.

## Combined deployment — SERVICE_ROLE=combined (core service)

When a dedicated Railway service cannot be provisioned, the panel runs
inside `core` via `combined.py` — a lightweight supervisor that spawns
two independent child processes:

- `bot`: `python bot.py` — exactly one Discord instance.
- `panel`: `uvicorn control_center.main:app --host 0.0.0.0 --port
  ${CONTROL_CENTER_PORT:-${PORT:-8080}}`.

### Supervisor guarantees (`combined.py`)

- Independent supervision: panel crash/restart never affects the bot
  (and vice versa); no duplicate Discord gateway connections.
- Bounded exponential backoff per child: 2s → 4s → … → 60s cap;
  counter resets after 60s of stable uptime.
- SIGTERM/SIGINT forwarded to both children; 20s grace then SIGKILL
  (clean Railway rolling deploys).
- Panel is NOT spawned when `control_center.config.missing_required()`
  is non-empty — missing panel config can never block bot startup.
- Child logs are prefixed `[bot]` / `[panel]` in Railway logs.
- Per-child PG pool caps: `COMBINED_PG_POOL_MAX_BOT` (default 7) and
  `COMBINED_PG_POOL_MAX_PANEL` (default 3) → combined ceiling 10,
  same as the previous bot-only `PG_POOL_MAX=10`.

### Resource measurements (core container, 2026-12-04)

- cgroup memory limit: ~954 MiB; current ~151 MiB; peak ~173 MiB
  → ~780 MiB headroom. Panel (uvicorn + static React) ≈ 80–150 MiB.
- vCPU: 2. Panel request load is minimal (owner-only, low traffic).
- Verdict: combined mode fits; monitor `railway metrics --service core`
  after enabling and revert to `SERVICE_ROLE` unset if RSS peak
  approaches the limit.

### Enablement steps (owner-approved only)

1. Merge the combined-mode PR; wait for `core` deploy.
2. Set `core` variables (no secrets in chat — owner sets secrets):
   - `SERVICE_ROLE=combined`
   - `CONTROL_CENTER_DISCORD_CLIENT_ID`,
     `CONTROL_CENTER_DISCORD_CLIENT_SECRET` (OAuth app)
   - `CONTROL_CENTER_SESSION_SECRET` (≥32 chars, new random)
   - `CONTROL_CENTER_GUILD_ID=1196165488565289012`
   - `CONTROL_CENTER_OWNER_IDS=<discord user id(s)>`
   - `CONTROL_CENTER_PUBLIC_URL=https://<domain>`
   - `CONTROL_CENTER_COOKIE_SECURE=true` (HTTPS domain)
   - `ECONOMY_MONITOR_INTERVAL_SECONDS=300`
   - `ECONOMY_BRIDGE_WRITES_ENABLED=false` (unchanged)
   - optional pool caps: `COMBINED_PG_POOL_MAX_BOT/PANEL`
3. Ensure the existing service domain targets ONLY the panel port:
   `railway domain` on `core` → target port = `CONTROL_CENTER_PORT`
   (default 8080). The economy bridge (`ECONOMY_BRIDGE_PORT=8765`)
   must remain unreachable publicly — it binds inside the container
   only; Railway exposes just the domain port.
4. Discord OAuth redirect: `https://<domain>/auth/callback`.
5. Verify: `GET https://<domain>/api/health/ready` → 200; owner OAuth
   login; all seven Economy Center tabs; `[bot]`/`[panel]` log prefixes.

### Rollback

- Immediate: set `SERVICE_ROLE` back to empty/`bot` on `core` and
  redeploy — supervisor exits, bot runs standalone exactly as before.
- Code rollback: revert the combined-mode commit; `bot.py`/`panel`
  modes are untouched by it.
- No data migration involved; economy_cases tables are additive and
  harmless to the bot.

### Limitations

- One container = shared fate for host-level failures (OOM kill takes
  both children; supervisor restarts them).
- Panel deploys ride the bot release cadence (same image/SHA).
- Railway healthcheck, if configured, sees only the panel port —
  bot health is via Discord gateway logs, not HTTP.
