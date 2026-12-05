# Control Center 2.0 — Architecture

## Topology (unchanged)
- `core` Railway service, `SERVICE_ROLE=combined`: `combined.py` supervises
  `bot.py` + `uvicorn control_center.main:app` (port 8080, public domain).
- React 18 + TS + Vite panel served from `panel/dist` by the same FastAPI app.
- PostgreSQL (shared with bot), Redis optional, Discord OAuth2 sessions
  (stateless HMAC, `exp` claim), RBAC via `control_center/rbac.py`,
  CSRF via `X-CC-Request` header / same-origin, audit via `admin_audit_log`.

## Layers
- `panel/src/api.ts` — typed API client (only HTTP surface; no direct SQL).
- `panel/src/components/` — shared UI kit (foundation-owned).
- `panel/src/pages/` — domain pages (session-owned).
- `panel/src/nav.ts` — navigation registry: groups, permission gates, deep links.
- `control_center/routers/` — FastAPI routers; `economy_api.py` owner-only.
- `services/economy_reports.py`, `storage/economy_cases.py` — read-only econ layer.

## Invariants
- Discord snowflakes are `string` end-to-end (never parseInt/Number).
- Owner-only sections gated client-side AND server-side (`econ_owner`).
- No financial mutations from panel; admin_adjust is the only journaled write path.
- Economy Center requires `CONTROL_CENTER_GUILD_ID` + `econ_schema_ok`.
