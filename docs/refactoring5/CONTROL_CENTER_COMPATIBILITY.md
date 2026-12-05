# CONTROL_CENTER_COMPATIBILITY — SESSION 20C (§6)

## 1. What exists

Candidate `control_center/` (unchanged this session):

- `main.py` — FastAPI app, mounts 9 routers:
  `auth`, `system_api`, `settings_api`, `shop_api`, `games_api`,
  `ops_api`, `players_api`, `admin_modules`, `blackjack_api`,
  `event_content_api`.
- `auth.py` + `security.py` — session auth, CSRF.
- `rbac.py` — panel role model: `owner` (BOT_OWNER_ID /
  CONTROL_CENTER_OWNER_IDS), `admin` (guild owner /
  Administrator / ADMIN_USER_IDS), grants via
  `admin_role_permissions` (PG). `require_perm(...)` per route —
  e.g. `economy.manage`, `economy.finance`. Owner/admin/grant
  separation preserved.
- React panel build (`panel/`) served by same service
  (`SERVICE_ROLE=panel`).

Production @ `e5ecafcd`: Control Center 2.0 — 25 commits in the
67493e4d→e5ecafcd interval (dashboard/nav, players, tournaments,
shop, games, event content, moderation, Discord settings, system
status, audit, Economy Center, Explorer, alerts, analytics,
investigation cases, integrity, player finance). NOT merged —
hard restriction honored.

## 2. Compatibility findings

- Candidate CC reads financial state through storage services
  (`user_balance`, `user_bank`, `shop_operations`, grants) —
  NOT through raw `economy_ops`/`economy_ledger` SQL (verified:
  no `economy_ops` references under `control_center/`). The
  v2 rename therefore does not break CC queries.
- Candidate `economy_ops_v2` is invisible to CC today — same as
  before (CC never queried the candidate state machine table
  directly; it uses service-layer reads).
- Hidden games stay unreachable: `games_api` exposes only
  candidate-reachable games; no Guess Number/High Low/Roulette/
  Math Duel reactivation.
- Economy mutation endpoints (`blackjack_api` recheck/resolve/
  resync/compensate) are gated `economy.finance` and go through
  financial services — no direct balance bypass.

## 3. Selective port assessment (owner decision required)

Production CC 2.0 cannot be merged wholesale:

- It depends on production financial services
  (`economy_ledger`/`economy_ops` registry, `economy_cutover_epochs`)
  whose schemas intentionally diverge from candidate
  (`economy_transactions`/`economy_ops_v2`). Routers assuming
  production journal semantics would report false integrity on
  candidate data.
- Candidate lacks Economy Center report/case stores
  (`services/economy_reports.py`, `storage/economy_cases.py` —
  production-only per reconciliation matrix §1.6).

Safe path (proposal, NOT implemented): port CC 2.0 UI + read-only
routers behind candidate data adapters that map
`economy_ops_v2`/`economy_transactions`/`shop_operations` into
the CC contract; keep all mutation endpoints blocked pending
owner approval of financial semantics. Economy Center merge
remains a separate owner decision (`econ/control-center`,
`econ/phase2-integration` branches untouched).

## 4. Authorization / hidden-feature check

- `require_perm` enforced per route; owner→`*`, admin set,
  granular grants — unchanged.
- Discord Admin Hub (`services/admin_hub.py`, kind
  `admin_hub`) remains compact read-only entry point.
- No new financial mutation semantics introduced in 20C.

## 5. Unverified

- Browser smoke test of panel build — CI `panel-build` job
  covers build; live UI smoke pending staging.
- Production CC 2.0 API contract diff line-by-line — scoped as
  owner-decision port, not audited exhaustively here.
