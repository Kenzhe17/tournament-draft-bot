# PRODUCTION RECONCILIATION MATRIX — SESSION 20

Scope: every production-side change since the integration fork
that must be preserved, plus competing branches that must NOT be
merged without owner approval.

## 1. Production main containment

| Item | Value |
|---|---|
| Production branch | `origin/main` |
| HEAD | `658f2c22968eed3877d4c48d8403c1e3cc13bf2e` (2026-11-13, PR #3 chromium idle-race) |
| Integration foundation | `1fef4022af0486acd5b8426fbfc3f818c61888db` |
| merge-base | `658f2c22` = main HEAD |

**Result: `main` is a strict ancestor of the integration branch —
zero missing main-line commits.** Recent main fixes (perf/RAM,
Chromium lifecycle, VAC penalty ladder, BRAZIL/KAZAKHSTAN vote)
are all contained.

## 2. Post-fork production PRs (NOT in integration, NOT in main)

| PR | Merge SHA | Branch | Purpose | Affected files | In integration? | Status |
|---|---|---|---|---|---|---|
| #97 | `01aa32c6` (+`2ebdd183`,`53df02ea`,`d22bdb69`,`472024a6`) | fix/bank-rob-atomic | Financial atomicity: atomic bank deposit/withdraw, atomic robbery moves, zero-value ops, transfer lock ordering, startup DDL, legacy bank validation, op fingerprints, single-tx group penalty, fanout payouts | `cogs/bank.py`, `cogs/rob.py`, `storage/db.py`, `storage/user_balance_store.py` (+550), `storage/user_bank_store.py` (+307), `tests/test_bank_rob_atomic_pg.py` (+612), `tests/test_rob_pet_bonuses.py`, `tests/test_v2_hotfix.py`, `docs/BANK_ROB_ATOMICITY.md` | NO | **OPEN — release blocker** |
| #100 | `884c174f` (+`e2bd2e7a`, merge `a0aaf317`) | fix/highlow-view-clear | P0: HighLowView.clear() AttributeError + post-debit card protection; guess_number view lifecycle | `cogs/games/guess_number.py`, `cogs/games/high_low.py`, `tests/test_game_sessions.py` (+207) | NO | **OPEN — release blocker** |

### Porting strategy (recommended, NOT executed)

- Integration economy diverged: `6a19c0da` Economy 3.0 (atomic
  bank/transfers, unified robbery), `18e595b4` integrity
  hardening, `ca31e51e` financial invariant closure. Blind
  cherry-pick WILL conflict.
- Required: dedicated port session diffing PR #97 rev2–rev4
  semantics against `storage/user_bank_store.py` /
  `user_balance_store.py` / `cogs/rob.py` on the candidate;
  port `tests/test_bank_rob_atomic_pg.py` as the acceptance
  suite. Equivalent-behavior proof per rev, not line merge.
- PR #100 is small and self-contained — port `e2bd2e7a` +
  `tests/test_game_sessions.py` additions first (low risk).
- Regression evidence required: `test_bank_rob_atomic_pg.py`
  green on candidate + existing economy suites.

## 3. Other production-adjacent branches

| Branch | HEAD | Purpose | Disposition |
|---|---|---|---|
| `econ/control-center` | `b164211e` | Competing financial store + CC changes | DO NOT MERGE — see ECONOMY_CENTER_RECONCILIATION_PLAN.md |
| `econ/phase2-integration` | `b5256f5e` | Econ phase 2 | Same — owner decision |
| `fix/payout-cap-conservation` | `43de99bc` | Payout cap conservation | Contains PR#97 lineage — fold into port analysis |
| `fix/games-post-release-hardening` | `21ec5d40` | Games hardening | Audit for overlap with #100 port |
| `feat/combined-deploy` | `3ccfc477` | Combined deploy | Contains #97/#100 merges — reference only |
| `audit/release-integration` | `71e05a27` | Release audit | Reference only |
| `integration/classic-full-production` | `ddd7ba9f` | Classic prod integration | Reference only |

## 4. Ledger guarantees

Existing economy ledger authority (`storage/economy_ledger.py`,
`shop_purchase_ops_store`, `item_reservations`) is preserved;
no second ledger introduced by SESSION 20 changes. PR #97 port
must extend, not replace, these stores.

## 5. Recent production reliability fixes

All `origin/main` commits ≤ `658f2c22` verified contained
(§1). No additional production reliability branch HEAD was
found newer than main except the PR #97/#100 line above.
