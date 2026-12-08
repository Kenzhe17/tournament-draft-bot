# API Contract

- Base: `/api/...`; auth via `cc_session` cookie (Discord OAuth).
- `GET /api/me` → `{id,username,avatar,guild_id,role,permissions[]}`.
- Mutations require header `X-CC-Request: 1` (CSRF) + session.
- Economy Center: `/api/economy-center/{overview,explorer,player/{id},
  analytics,integrity,alerts,monitor/runs,monitor/run,rules,cases,
  cases/{id}[/status|/notes|/export]}` — owner-only, snowflakes as strings.
- Pagination: explorer uses opaque `next_cursor`; lists use limit/offset.
- Errors: `{detail}` JSON; 401 unauth, 403 forbidden, 422 validation,
  503 econ schema unavailable.
- CSV export: `GET /explorer.csv` → text/csv, audited, formula-safe.
- Frontend must never call SQL; all data via `api.ts`.
