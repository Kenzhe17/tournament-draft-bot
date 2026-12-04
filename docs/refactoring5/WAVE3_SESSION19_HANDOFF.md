# SESSION 19 HANDOFF — Administration (Wave III freeze)

**Prerequisite:** Wave III integration frozen on
`integration/social-experience5` — see
`docs/refactoring5/WAVE3_INTEGRATION_REPORT.md` for exact SHAs,
merge details, defect evidence and blocker register (B1–B10).

## What SESSION 19 owns

Administration surfaces only: control-center/ops modules, admin
actions, settings registry, moderation tooling. Do NOT reopen
S11/S13 feature code or Wave II finance contracts.

## Frozen contracts to preserve

- **Publication integrity** (§3.1–3.6 of Wave III report):
  repair intents are durable-before-send with immutable
  `created_at`/`updated_at`; reconciliation is fail-closed
  (bounded scan ≠ absence, multiple matches = ambiguous);
  CAS-false is never success — always re-read authoritative
  binding; orphan deletion requires proven ownership; Ultimatum
  main-card updates serialize per tournament id.
- **Squad Hub**: `ui_bindings` kind=`squad_hub`, nonce
  reconciliation, `_require_bound_card` orphan rejection,
  recovery TTL gate. Permanent membership ≠ tournament roster.
- **Competitive freeze**: draft algorithms, pick orders, SR/ELO,
  timers, rewards, BR Room 2.0, Ultimatum rules — unchanged;
  `test_draft_freeze.py` is the regression gate.
- **Finance**: item_reservations contract, robbery escrow
  (PG-only grant path — `_settle_item_reward` fails closed without
  `_use_db`), `bet_market_state`, FF rev monotonicity.
- **Migration gate OFF**; no production merge/deploy/Discord
  mutations/DB writes without explicit owner approval.

## Known residuals entering SESSION 19

- B8: `test_ultimatum_audit.py`/`test_ultimatum_pg.py` pair-order
  test-isolation quirk (alphabetical suite order unaffected).
- B9: live Discord/staging E2E pending (SESSION 21 staging).
- B10: Squad Hub legacy `squad_hub_state` adopt path — owner
  decision required for removal.
- Social-Aesthetic channel layout/assets: plan recorded in
  `SOCIAL_AESTHETIC_MASTER_PLAN.md`; implementation = SESSION 21.
