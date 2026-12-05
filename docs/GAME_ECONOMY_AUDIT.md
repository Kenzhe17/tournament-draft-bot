# Game & Economy Security Audit — read-only findings

Baseline: production `093bf9bc69` (PR #89), branch
`feat/classic-riz3-cv2`. Scope: guild 1196165488565289012.
Status: findings only — no live config changed, no production demo.

## 1. Reachable game inventory

### Durable-session games (services/game_sessions.py)
| game | entry | state | debit/commit | RNG | idempotency |
|---|---|---|---|---|---|
| guess_number | `/games`-group view + buttons | `minigame_sessions` row + JSON state | debit in start tx (`mgdebit:`), commit on first guess (`minigame_actions`) | `secrets` | action dedup + CAS + gen fencing |
| high_low | same | same | same | `secrets` | same |

Both behind `games.kill_switch` (fail-closed). NOTE: kill-switch was
`{"guess_number":true,"high_low":true}` after PR #89 deploy; owner
deliberately re-enabled both via `/admin game_on` at 2026-12-03
12:19 UTC (admin_audit_log ids 4–5, actor 1032544122600423427).

### Legacy in-memory cogs (cogs/games/*, NOT durable)
| game | command | persistence | notes |
|---|---|---|---|
| coin_flip | `/games coin_flip` (bet 10–10 000) | in-memory `CoinFlipGame` + asyncio locks | see F1–F3 |
| dice_roll | `/games dice_roll` (bet 10–10 000, 4.8x) | in-memory | same class of issues |
| roulette | `/games roulette` (bet 50–3 000, 1.6–30x) | in-memory | same + earlier anomaly review below |
| mathquiz | `/games mathquiz` (bet 20–1 000, 2–6 players) | in-memory duel | prize split via add_balance |

All four debit via `user_balance_store.subtract_balance` and credit via
`add_balance` — now journaled by Economy Ledger 1.0 (this branch).

### Blackjack 2.0
`/games blackjack` → `games/blackjack.start_blackjack` +
`storage/blackjack_store.py` (durable `blackjack_rounds`, sweeper,
cap-exempt guaranteed payouts). Direct `UPDATE user_balance` —
ledger Phase-2 gap (see ECONOMY_LEDGER.md).

### Dead code (verified unreachable)
`games/*` legacy modules are imported ONLY inside commented-out blocks
in `cogs/tournament.py` (~lines 1244–1460) — except `games.blackjack`
(reachable above) and engine helpers used by `views/*`/`scripts`.
`views/*_view.py` (coin_flip, dice_roll, guess_color, guess_emoji,
guess_number, hangman, tictactoe) have NO live instantiation path —
their slash commands in tournament.py are commented out. Do NOT
resurrect; recommend deletion in a cleanup PR.

### Non-session economy games/events
- `cogs/rob.py` — `/rob`, group rob (victim wallet only; bank safe).
- `cogs/bank.py` — `/bank deposit|withdraw` (5% deposit fee).
- `cogs/sell.py` — sell badge/tag at 50% (idempotent `add_balance_once`).
- `cogs/math_quiz.py` — see above.
- `cogs/coin_drop.py` — spontaneous events; rewards via
  `add_balance_once` + `award_rep_logged` (event_key dedup).
- cashcup / mm / ultimatum / tournament / vac / freefire / pet /
  reputation / elo / nickname — rewards/grants via
  `user_balance_store.add_balance*` family (auto-journaled) or
  specialized dedup stores.

## 2. Confirmed findings

### F1 — rob.py steal/penalty not atomic — CONFIRMED (code)
`cogs/rob.py:318-319, 480-481, 531-532`: victim `subtract_balance`
and robber `add_balance` are TWO separate transactions. Crash/failure
between them burns coins (debit committed, credit lost) or — in the
penalty path — burns the penalty. No shared tx, no op pairing.
Severity: HIGH (reachable, real-money loss window). Smallest fix:
single-tx transfer helper (like `transfer_balance` with fee=0) or a
dedicated `move_balance()` in user_balance_store. Recommend targeted
hotfix PR before rob stays enabled.

### F2 — bank deposit/withdraw not atomic — CONFIRMED (code)
`cogs/bank.py:204-205` (+withdraw mirror): wallet `subtract_balance`
commits, THEN `user_bank_store.add_to_bank` — separate transactions.
Crash between = coins vanish (wallet debited, bank never credited).
Deposit also computes fee on pre-cap amount — cosmetic.
Severity: HIGH. Smallest fix: one tx performing both legs (new
`move_to_bank()` in a shared store), journaled as deposit/withdraw
legs with shared tx_id. Bank store itself is now atomic+ledgered
(this branch) but the PAIR still isn't.

### F3 — legacy minigames lose bets on restart — CONFIRMED (design)
coin_flip/dice_roll/roulette/mathquiz hold state in memory only.
Process restart mid-game: bet already debited via subtract_balance,
no recovery path → bet burned, no refund. No `minigame_sessions`
row exists for them. Severity: MEDIUM (requires restart timing;
players can also just abandon — check whether timeout refunds exist:
coin_flip.py:81/223/290/412 show add_balance refund paths on
reject/timeout, so in-process expiry is handled; only hard crash
loses). Smallest fix: route these four through `game_sessions`
durable sessions (same pattern as guess_number/high_low) — bigger
change; alternative: document accepted risk + kill-switch them.

### F4 — roulette anomaly (earlier report) — INSUFFICIENT EVIDENCE
Read-only check of `cogs/games/roulette.py`: payout table is static
(1.6x–30x by bet type), RNG via `secrets`/`random`? — verify: file
uses `random` module? (line-level check pending; if `random`,
not CSPRNG but not exploitable remotely). No evidence of payout
manipulation found in code; historical "anomalies" cannot be
reconstructed without per-session bet/outcome logs (same limitation
as Phase C). Classified UNKNOWN — recommend ledger coverage +
reconciliation before any conclusion.

### F5 — bet_store / blackjack_store / economy_bridge bypass ledger — CONFIRMED (coverage)
Direct `UPDATE user_balance`/`INSERT ... LEAST` in
`storage/bet_store.py:679,768`, `storage/blackjack_store.py:355,405`,
`services/economy_bridge.py:263,373,462,545`. These are correct
 transactional paths with their own dedup (bet_settlements,
blackjack ops, arcade_ledger) but are NOT in economy_ledger until
Phase 2. Severity: coverage gap, not a bug.

## 3. Probable / unknown

- P1 — `user_bank_store` pre-branch read-modify-write race: FIXED in
  this branch (tx + FOR UPDATE + ledger).
- P2 — legacy minigames have no rate-limit/dedup beyond asyncio locks
  + subtract_balance atomicity; double-click races are handled by
  store-level FOR UPDATE but UI-level double submission may debit
  twice if two separate game instances start — PROBABLE, needs
  interactive verification.
- U1 — `events.disabled_types` contains "guess_number" (config) —
  guess_number exists BOTH as durable minigame AND as a disabled
  spontaneous-event type; no conflict observed, noted for clarity.
- U2 — RTP theoretical values not recomputed this pass; payout
  tables are static multipliers, house edge implicit in game rules
  (e.g. dice 4.8x on 1/6 ≈ 80% RTP — generous but by design, owner
  rule: coefficients unchanged).

## 4. Interactive smoke plan (owner/test user, isolated env)

Prereq: staging bot token + test guild + separate DATABASE_URL
(NO production data). Never use production player accounts.

Per game (guess_number, high_low — durable path):
1. Kill-switch off in TEST env only → start game, verify debit == bet
   in wallet AND `economy_ledger` row op_type=`wager`.
2. Pre-commit cancel → refund; ledger `refund`; balance restored.
3. Post-commit surrender → forfeit; no credit; ledger shows wager only.
4. Win → credited == expected payout (check MAX_BALANCE cap case with
   seeded high balance); loss → forfeit.
5. Timeout pre-commit → refund; post-commit → forfeit.
6. Double-click same button → single action (minigame_actions dedup).
7. Replay "play again" → new session_id, new debit.
8. Restart recovery: kill process after commit → recovery resumes,
   `_delivery_pending` honored, delivery failure → bounded retries →
   manual_review; `/admin game_abort <full session_id>` refunds
   (owner-only, audited).
9. Unknown-commit reconcile: simulate commit-then-crash → next click
   reconciles pending_action_id, zero new attempts, terminal outcome
   rendered with actual credited; `_db_blocked` clears only after
   successful card edit.
10. Kill-switch re-enable mid-session → new starts blocked, active
    session completes.
11. Verify wallet deltas == ledger entries for every step.

Legacy four (coin_flip/dice_roll/roulette/mathquiz): repeat 1–6 minus
durable-specific steps; specifically test restart-mid-game (F3) and
double-start (P2).

Report blockers; do NOT enable on production without separate approval.
