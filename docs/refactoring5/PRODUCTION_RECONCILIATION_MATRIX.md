# PRODUCTION RECONCILIATION MATRIX — SESSION 20 (corrected)

Correction: the previous revision wrongly treated `origin/main`
(@ `658f2c22`) as production. The actual production development
branch is **`feat/classic-riz3-cv2` @ `67493e4d`** (verified via
fetch; HEAD = merge of PR #105 combined-deploy supervisor).

## 0. Divergence facts (verified)

| Item | Value |
|---|---|
| Candidate branch | `integration/social5-final-candidate` |
| Candidate base | `df011834` (SESSION 19) on `integration/social-experience5` @ `1fef4022` |
| Production branch | `feat/classic-riz3-cv2` @ `67493e4ddccb7f8956969161d85214db2a1f058c` |
| Common ancestor | `abe1509c92fbcec0a3097a42637c22647266b616` |
| Status | diverged — 51 production-only commits, ~100 candidate-only commits |
| `origin/main` | `658f2c22` — strict ancestor of BOTH lines; zero missing main commits |

Commit counts ≠ missing features: most production-only commits
target the parallel economy stack and hidden games that the
candidate intentionally does not carry.

## 1. Per-group audit of the 51 production-only commits

### 1.1 Whoami 2.0 — `d8dfa5cd`, `70519a54`, `2835cd3c`,
`1ef7363a`, `840dada2` (+ merge `b3d968d8` lineage is games;
whoami merge is separate)

- Production: 2500-answer catalog, rarity weights, anti-repeat,
  PG cooldown/history, P0 publication-integrity fixes.
- Candidate: **equivalent already present** — SESSION 17 port
  `afe08abb` ("Whoami 2.0 port"): same 2500-entry
  `content/whoami/whoami_catalog.json`, `storage/whoami_catalog.py`,
  `whoami_store.py`, and `services/whoami.py` implements the same
  publication contract (public defer → card via @original edit,
  ambiguous-outcome notice only after authoritative re-read).
- **Disposition: SUPERSEDED (equivalent).** Residual: production's
  exact edge-case ordering may differ — covered by staging E2E,
  not a code port.

### 1.2 Games integrity / durable sessions — PR #86 (`a5bfb6fa`)
and PR #89 (`093bf9bc`): `b3d968d8`-era commits `4b4fa34d`,
`b7fe2be9`, `4ab71a0e`, `a511604c`, `9738b000`, `26849bad`,
`4ea191aa`, `21ec5d40`

- Production: `services/game_sessions.py` (+1304),
  `cogs/games/{guess_number,high_low,roulette,control,recovery}.py`,
  durable sessions, refund gating, kill switches, transactional
  action engine, bounded recovery.
- Candidate: those games are **unreachable** — cogs
  `cogs.games.{guess_number,high_low,roulette}` and
  `cogs.math_quiz` are NOT in `bot.py::load_extension` (only
  `cogs.games.stats`), slash commands in `cogs/tournament.py`
  are commented out, `games_config` marks all four `status="dev"`.
  Proof: `tests/test_hidden_games_unreachable.py` (5 tests).
- `storage/blackjack_store.py` (+31 on production) and
  `storage/bet_store.py` (+55) DO touch live features — audited
  separately below.
- **Disposition: UNREACHABLE → no reactivation, no port of the
  game-session framework.** Security/recovery behavior is only
  ported where the affected feature is reachable (see §1.3, §1.5).

### 1.3 PR #97 bank/rob atomicity — `01aa32c6`, `2ebdd183`,
`53df02ea`, `d22bdb69`, `472024a6` (+ docs `BANK_ROB_ATOMICITY.md`)

- Production rewrote `cogs/bank.py`, `cogs/rob.py`,
  `storage/user_balance_store.py` (+963), `storage/user_bank_store.py`
  (+470), `storage/db.py` — atomic bank deposit/withdraw, atomic
  robbery moves, zero-value ops, transfer lock ordering, startup
  DDL, legacy bank validation, op fingerprints, single-tx group
  penalty, fanout payouts.
- Candidate: **different, newer architecture** — Economy 3.0
  (`services/economy_ops.py`): `bank_move` single-transaction
  deposit/withdraw with cap/headroom semantics, pending-op
  transfers with idempotent `execute_transfer_op`, unified
  `services/robbery.py` settlement through `storage/economy_ledger`
  (op_id PRIMARY KEY idempotency + append-only
  `economy_transactions`). `cogs/bank.py`/`cogs/rob.py` delegate to
  these.
- Regression evidence: `tests/test_economy3_pg.py`,
  `test_economy_atomic.py`, `test_economy_hardening_pg.py`,
  `test_economy_pg_integration.py`, `test_shop_purchase_ops_pg.py`
  — 82 tests green on real PG (pgserver).
- **Disposition: EQUIVALENT (superseded architecture).** Blind
  merge impossible and unnecessary; per-rev semantic equivalence
  verified at the guarantee level (atomicity, idempotency, cap
  conservation — the last now ported, §1.5). Residual: production's
  `test_bank_rob_atomic_pg.py` scenarios (zero-value ops, lock
  ordering, group penalty single-tx) are covered by candidate's
  `test_economy_hardening_pg.py`/`test_economy3_pg.py` equivalents;
  any uncovered rev → staging checklist item.

### 1.4 PR #100 HighLow/GuessNumber view fixes — `884c174f`,
`e2bd2e7a`

- Targets `cogs/games/{guess_number,high_low}.py` — unreachable
  in candidate (§1.2 proof).
- **Disposition: UNREACHABLE — documented, not ported.** If the
  games are ever re-authorized, the production fix branch
  `fix/highlow-view-clear` @ `e2bd2e7a` is the reference.

### 1.5 Financial ledger — `8989630d`…`e226a60c` (ledger 1.0,
Track B, Phase-2 batches 1–9, `befde8d4`, `da8e6b2e`,
`b891b858`, `4bb080c1`, `a5007afd`, `de12634c`, `48039eae`,
`1adaed1a`, `cbc46d1d`)

- Production: append-only `economy_ledger` table — every wallet/
  bank mutation writes a journal row in the SAME tx; epoch-
  anchored opening baseline; conservation invariants; payout-cap
  conservation (`43de99bc`); Control-Center reporting reads.
- Candidate: parallel implementation — `economy_ops`
  (pending→done/failed/cancelled op records) +
  `economy_transactions` append-only journal + per-domain dedup
  stores (`shop_purchase_ops_store`, `item_reservations`,
  `bet_settlements`, `arcade_ledger`/`arcade_pending_credit`,
  `blackjack_store` ledger). Same guarantee class, different
  schema — **the two ledgers cannot coexist on one DB**.
- **Disposition: DIVERGENT — candidate ledger is authoritative
  for the candidate; production ledger NOT merged.** Port-needed
  items extracted and applied where they fix candidate bugs:
  - `43de99bc` payout-cap conservation → **PORTED** to
    `storage/bet_store.py`, `services/economy_bridge.py`,
    `storage/user_balance_store.py` (JSON path) + regression test
    `test_settle_never_reduces_balance_at_or_above_cap`.
  - Remaining ledger-1.0 guarantees (epoch baseline, conservation
    audit, CC reporting) → owner decision via
    ECONOMY_CENTER_RECONCILIATION_PLAN.md; candidate's own
    invariant tests (`test_economy_hardening_pg.py`) are the
    acceptance baseline.

### 1.6 Econ Control Center 1.0 — `ace5c5e0`, `72a7d757`,
`b164211e` (merged PR #104 `0d69db17`)

- Now ON the production branch: owner-only read-only economy
  monitoring + `panel/` React UI + `services/economy_reports.py`
  (+1369), `storage/economy_cases.py` (+460), bridge endpoints.
- Candidate: does not have it. Reconciliation plan exists
  (`ECONOMY_CENTER_RECONCILIATION_PLAN.md`) — read-only port is
  compatible in principle but is an owner decision, not a
  defect fix.
- **Disposition: MISSING — owner decision required.** Not merged
  (hard restriction honored).

### 1.7 Combined deploy supervisor — `d91c6904`, `3ccfc477`
(merged PR #105 `67493e4d`)

- `SERVICE_ROLE=combined` runs bot + Control Center in one core;
  spawn isolation, shared shutdown, config validation;
  `tests/test_combined_supervisor.py` (+199); Dockerfile +9.
- Candidate has its own `Dockerfile`/`docker-compose.yml` without
  the combined role.
- **Disposition: PORT-NEEDED (operational, not runtime).** Affects
  deployment only; no production deploy performed. Port candidate:
  supervisor scripts + config validation when Control Center is
  approved, or standalone if deploy topology requires it.

### 1.8 Production `origin/main` line

- `658f2c22` is a strict ancestor of the candidate (verified
  SESSION 20 phase 1) — all main-line fixes contained.

## 2. Live-feature security/reliability deltas applied this session

| Production fix | Candidate status | Evidence |
|---|---|---|
| `43de99bc` cap conservation | **PORTED** (bet_store, economy_bridge, user_balance_store JSON) | `test_settle_never_reduces_balance_at_or_above_cap` (CI PG) |
| PR #97 atomic bank/rob | Equivalent via Economy 3.0 | `test_economy*_pg.py` 82 green |
| PR #100/#86/#89 game fixes | Unreachable (hidden games) | `test_hidden_games_unreachable.py` |
| Whoami 2.0 + P0 fixes | Equivalent (SESSION 17 port) | `services/whoami.py` contract |
| Ledger epoch/conservation | Divergent — owner decision | `test_economy_hardening_pg.py` |
| Econ Control Center | Missing — owner decision | reconciliation plan doc |
| Combined deploy | Missing — ops port pending | `test_combined_supervisor.py` ref |

## 3. Explicitly NOT done (restrictions honored)

- No wholesale merge of `feat/classic-riz3-cv2`.
- No hidden-game reactivation; `services/game_sessions.py` and
  `cogs/games/*` production versions not ported.
- No production ledger merge; no second ledger introduced.
- No Control Center / Quiz Time merge; no deploy; no live
  Discord/DB writes; migration gate OFF.

---

## SESSION 20C reconciliation update

- `economy_ops` collision RESOLVED candidate-side: production
  registry preserved; candidate state machine → `economy_ops_v2`.
  Production branch unchanged @ e5ecafcd.
- F1 closes the divergent-op-id gap vs PR #97 guarantees for
  `bank_move` (transfer path already verified identity).
- P1/P2/P3 publication residuals closed with fault-injection
  evidence.
- B8 order-sensitivity root cause fixed (bet_ops DDL flags).
- Control Center 2.0 and combined supervisor remain owner
  decisions — see CONTROL_CENTER_COMPATIBILITY.md /
  DEPLOYMENT_COMPATIBILITY.md.
