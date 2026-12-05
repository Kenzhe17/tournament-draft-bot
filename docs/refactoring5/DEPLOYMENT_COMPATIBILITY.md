# DEPLOYMENT_COMPATIBILITY — SESSION 20C (§7)

## 1. Topology (verified from repo config)

- Single Dockerfile, two roles via `SERVICE_ROLE`:
  - `bot` (default) → `python bot.py`
  - `panel` → `uvicorn control_center.main:app :$PORT`
    (API + built React panel)
- `docker-compose.yml`: single `tournament-bot` service,
  `restart: unless-stopped`, `./data` → `/app/data` volume.
- `nixpacks.toml`: `cmd = "python bot.py"`.
- `fly.toml`: bot process.
- Production combined supervisor (`SERVICE_ROLE=combined`,
  PR #105) exists ONLY on production branch — candidate does
  not have it (reconciliation matrix §1.7, PORT-NEEDED).

## 2. Process ownership / startup

- Bot process: owns Discord connection, recovery workers
  (robbery pending sweep, shop ops recovery, repair reconcile),
  all financial mutations.
- Panel process: read-mostly API + CSRF session auth; financial
  mutations only via `economy.finance`-gated endpoints that call
  the same storage services.
- No `SERVICE_ROLE=combined` in candidate → bot and panel are
  separate processes/services in candidate deployments.

## 3. FileWriterLock (B1) deployment semantics

- Lock file: `DATA_DIR/player_inventory.json.lock` — OS-level
  (flock/msvcrt), kernel-released on process death.
- **Combined/same-volume deployment**: second writer process
  fails closed — enforced.
- **Separate volumes**: two hosts each with own `/app/data`
  have INDEPENDENT lock files → lock does NOT protect across
  volumes. Constraint: exactly one inventory authority — the
  canonical `DATA_DIR` must be a single shared filesystem
  (shared volume or single host). Documented, not code-
  enforceable across machines.
- Multiple `InventoryStore` instances in ONE process share the
  OS lock (same file description semantics per-process) —
  in-process stale-snapshot safety relies on the store's own
  load-mutate-save under `_save_lock`; second INSTANCE in same
  process is permitted by OS lock (same process) — mutation
  authority is the store singleton `inventory_store`; CC/web
  code paths verified not to instantiate writers (20B).
- Web/migration tools must not open `player_inventory.json`
  for write — they don't (read-only consumers).

## 4. Database lifecycle

- `storage/db.py` pool per process; `DATABASE_URL` env.
- `ensure_schema` DDL is lazy, transactional, idempotent —
  safe on concurrent bot+panel startup (IF NOT EXISTS +
  classification DO-block; rename path atomic).
- Unknown `economy_ops` shape → fail closed at first financial
  op — surfaces loudly, not silently.

## 5. Health / signals / restart

- Docker `restart: unless-stopped`; signal handling standard
  (SIGTERM → discord.py graceful).
- Recovery workers are bot-process-owned; panel restart does
  not affect them. Panel-only restart safe.
- Bot restart with pending ops: all durable state in PG/JSON —
  recovery sweeps resume (item_pending, shop ops, repair
  intents, bet_market_state).

## 6. Verified vs unverified

Verified (repo + tests): role split, volume path, lock
semantics, DDL idempotency, recovery ownership.

Unverified: actual Railway deployed SHA/topology (no read-only
Railway access in session), `SERVICE_ROLE=combined` behavior
(production-only code), multi-volume deployment (prohibited by
contract above), live health-check endpoints under load.
