# QUIZ TIME COMPATIBILITY — SESSION 20

Status: COMPATIBILITY MATRIX ONLY. No Quiz Time code imported.

## Source revisions (verified via ls-remote)

| Ref | SHA | Notes |
|---|---|---|
| `feat/quiz-time-1.0` | `16d92fa64aef0568cf5ccad730a8e78f91bb50a3` | Same SHA as `staging/quiz-time-e2e` |
| `integration/quiz-time-v2` | `75c7718fcfcd7607333514e210a73d15f2eb6929` | v2 integration line |

Relationship to candidate: NOT merged; no shared commits
verified this session — treat as independent code line.

## Preserved contracts (must survive any future integration)

- Durable publication protocol for Quiz Time cards (same
  contract family as `services/panel_publish.py` — intent,
  nonce/receipt, reconcile, no blind retry).
- Answer handling ownership: exactly one consumer per channel
  answers Quiz Time prompts.
- Recovery semantics: unknown send/commit → reconcile, never
  duplicate authoritative cards.
- Rewards: no double rewards vs spontaneous events sharing
  `#общение`.

## Shared-channel coexistence contract (#общение)

Required for SESSION 21 (recorded, not implemented):

- One incompatible event consumer per channel at a time —
  Quiz Time OR spontaneous event, never both active.
- Event ownership registry keyed (guild, channel) with
  exclusive claim; second consumer gets truthful "channel busy".
- Correct answer ownership: answer callbacks verify the active
  event id + message binding before scoring.
- No double rewards: reward issuance idempotent per
  (event_id, user_id).
- AutoMod isolation: event slowmode/mode changes restored on
  finish/cancel; normal chat unaffected outside events.
- Slowmode ownership: only the owning event may change
  channel slowmode; restore prior value on release.

## SESSION 21 requirements (owner decisions pending)

- Quiz Time integration scope: full merge vs side-by-side —
  OWNER DECISION (open).
- Spontaneous events sharing #общение: ownership contract above
  must be implemented and tested before both run live.
- Layout/routing/permissions/assets: SESSION 21 scope; no live
  server mutation now.
