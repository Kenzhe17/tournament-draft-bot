# WAVE III INTEGRATION REPORT — Social Experience 5.0

Wave III integrates SESSION 11 (Competitive 5.0) and SESSION 13
(Squad Hub 3.0) onto the reviewed Wave II foundation, closes shared
publication-integrity defects, and freezes the foundation for
SESSION 19 Administration.

---

## 1. Frozen inputs (verified)

| Input | Ref | SHA | Status |
|---|---|---|---|
| Foundation | `integration/social-experience5` | `6417697353b9464c7b591b1b45414edc3397936a` | verified, CI 4/4, 2760+7 |
| Draft PR | #87 | tracks integration branch | updated at freeze |
| S11 Competitive | `feat/social5-11-competitive` | `b015e5d866600873f8ed75bf4c8846adf5d8c36c` | verified, no PR |
| S13 Squad Hub | `feat/social5-13-squad-hub` | `a7eddfd2948615f6a58bb7a2f6c320c25caeed8a` | verified, PR #103 |

Note: S13 input is `a7eddfd2` (integration residuals), NOT the
superseded `646314e3`. Both feature branches already contain
`64176973` as merge-base — no re-merge of foundation required.

## 2. Integration procedure

1. `integration/wave3-candidate` created from frozen foundation
   `64176973`.
2. Merge S11 `b015e5d8` → merge commit `a840e70e` — **clean**,
   zero conflicts (S11 branch already contained the foundation).
3. Merge S13 `a7eddfd2` → merge commit `3503509f` — **clean**,
   zero conflicts.
4. P0 shared-integrity fixes applied on top (see §4).
5. Joint regressions + full suite on the final SHA.
6. `integration/social-experience5` fast-forwarded to the verified
   candidate; PR #87 updated. No production merge/deploy.

Shared-file overlap resolved by construction: S11 touched
`bot.py`/`utils/embeds.py`/`views/*`/`ultimatum/*`;
S13 touched `services/squad_service.py`/`views/squad_*`/
`storage/team_store.py` — disjoint from Wave II finance files.
Wave II `ui_bindings_store.snapshot()` consumed by S13 as designed
(integrator-owned file untouched by S13).

## 3. Merge content summary

- S11 (+2254): compact competitive cards (Classic/BR/Ultimatum),
  single-message lifecycle + repair-intent protocol
  (`services/message_repair.py`, `card_repair` in json_store,
  `repair_state` in ult2_tournaments), `test_draft_freeze.py`,
  `test_competitive_ui.py`, `test_update_dedup.py` extensions.
- S13 (+2565): Squad Hub permanent card with CAS-bound
  `ui_bindings` kind=`squad_hub`, nonce reconciliation, tri-state
  fetch, orphan-callback authority, `TeamStore.guild_member_ids`,
  `tests/test_squad_hub_bindings_pg.py` (37 tests).

## 4. P0 — Shared publication integrity (defects found & fixed)

Audit covered: Information Hub (`services/info_panel.py` +
`ui_bindings_store.snapshot()` — Wave II CAS, verified), Squad Hub
(S13 hardened contract, verified), Classic main cards (`bot.py` +
`json_store` repair), Ultimatum Solo/Duo (`views/ultimatum_view.py`
+ `ultimatum/store.py`), BR main card (`views/br_view.py` — same
`update_tournament_message` path as Classic).

### §3.1 Durable publication identity — FIXED (partial gap closed)

Repair intents now carry immutable `created_at` (first claim
timestamp, preserved across re-claims via `rep.created_at`) and
separate `updated_at` (last transition) in BOTH stores:
- `storage/json_store.py::begin_card_repair` — `created_at`
  inherited from previous intent, `claimed_at`/`updated_at` = now.
- `ultimatum/store.py::begin_main_repair` — new `created_at`
  parameter; caller passes prior intent's `created_at`.
- `mark_card_repair_unknown` / `mark_main_repair_unknown` — set
  `updated_at`, never touch `created_at`/`claimed_at`.

Already present and verified: durable intent BEFORE Discord send
(`begin_*_repair` precedes `channel.send`), token/nonce fencing
(`commit`/`release`/`mark` all CAS on token), durable receipt =
committed `message_id` binding, lost-response recovery via
`known_message_id` + history reconcile, no debug text exposed
(nonce only in muted footer for Squad Hub; Classic/Ultimatum
payload_sig is a hash, not rendered).

### §3.2 Reconciliation — FIXED

`services/message_repair.py::find_replacement_message` rewritten:

- **Bounded scan ≠ absence**: scan that hits `scan_limit` now
  returns `"ambiguous"` (fail closed) instead of potentially
  `"absent"` — previously 25-message cap could truncate history
  and produce a false absence → blind retry → duplicate card.
- **Multiple matches = ambiguous**: >1 payload-hash match returns
  `"ambiguous"`; adoption requires EXACTLY ONE verified message.
- **Guild verification**: new `guild_id` parameter; messages from
  other guilds rejected (callers pass `guild.id` / `t.guild_id`).
- Bot-author check by `author.id` (was `author != bot_user`
  object compare — now id-based, robust to User/Member mismatch).
- `absent` now requires a COMPLETE scan with zero matches —
  proven non-delivery, safe retry.
- Forbidden/timeout/HTTPException/parse failure → `"ambiguous"`
  (unchanged, verified).
- Adoption still requires matching intent token + binding CAS —
  equal content alone never binds (hash is intent-scoped via
  `payload_sig` stored in the intent, not a global content match).

### §3.3 Active publication fencing — VERIFIED + hardened

- Classic: `begin_card_repair` refuses ANY new claim while a
  `card_repair` intent exists (fresh claimed → busy; stale →
  reconcile first). Delayed original publisher's commit fails CAS
  on token → orphan path now re-reads binding before deleting
  (§3.4). No second authoritative card possible.
- Squad Hub (S13 `a7eddfd2`): recovery TTL gate — proven-absent
  intent gets `recovery=True` + blocks send for `_HUB_INTENT_TTL`
  before republish; live published binding skips recovery window.
  Verified in `test_squad_hub_bindings_pg.py` residuals.
- Ultimatum: `begin_main_repair` SQL CAS allows takeover only of
  `claimed` intents older than 600s; `sent_unknown`/fresh block.
- Unresolvable delivery → intent retained (`sent_unknown` /
  `unknown`), operator review path = persisted intent visible via
  `get_card_repair`/`get_main_repair` (no auto-delete).

### §3.4 CAS correctness — FIXED

Both reconciliation branches previously returned `"committed"`
after `commit_*_repair` returned `False` — CAS false treated as
success. Fixed:

- `bot.py::_reconcile_cas_outcome` (new): re-reads authoritative
  binding via `_tstore.get`; distinguishes (a) our candidate id is
  now bound → committed; (b) binding points to another EXISTING
  message (fetch-verified) → committed (repair resolved
  externally); (c) tournament deleted → released; (d) anything
  else → ambiguous. Used by both adopt paths (known_message_id
  and history-scan).
- `bot.py::_repair_main_card` commit-false path: re-reads binding
  BEFORE deleting. If durable `message_id == repaired.id` (ambiguous
  write actually landed) → accept binding, keep message. Delete
  orphan ONLY when proven: tournament deleted, or binding points
  to a fetch-verified different message. Otherwise message is
  retained and intent marked `sent_unknown` with
  `known_message_id` for operator review.
- `views/ultimatum_view.py`: identical fixes —
  `_reconcile_cas_outcome_ult` + re-read-before-delete in
  `_repair_main_card_ult` (uses `get_tournament` re-read +
  `fetch_message` proof).

### §3.5 Classic JSON persistence — FIXED

`storage/json_store.py` repair transitions (`begin`/`commit`/
`release`/`mark_unknown`) previously rolled back memory
unconditionally on persist exception — but atomic replace may have
succeeded (lost response), leaving memory divergent from disk and
arming a future `save()` to overwrite the durable commit.

New `_repair_persist_resync(key, expect=...)`: on persist
exception, reloads durable state (`self.load()` — covers BOTH
single-file and sharded modes) and checks the observed post-state:

- `expect="claim"` → durable intent is our `claimed` → return tok;
- `expect="commit"` → durable `message_id == new_message_id` and
  intent cleared → return True (commit accepted);
- `expect="release"` → durable intent no longer ours → True;
- `expect="unknown"` → durable state `sent_unknown` w/ our token.

Rollback of in-memory state now happens ONLY when durable re-read
proves the write did not land (or re-read itself fails — then the
original object is restored if still current). Exception is never
equated with definite write failure.

### §3.6 Ultimatum concurrency — FIXED

- `refresh_registration` now serializes ALL main-card updates per
  stable tournament identity (`_REFRESH_LOCKS[t.id]` asyncio.Lock —
  NOT keyed by message_id, which changes on repair). Authoritative
  state is re-read from PG (`load_context`) INSIDE the lock, so a
  delayed render/edit can never revert a newer phase or final
  result.
- Cancelled tournaments: `t.status == "CANCELLED"` → no repair
  (preserved); completed tournaments keep historical final card.
- `repair_state` JSONB: additive column via
  `CREATE TABLE IF NOT EXISTS` in startup DDL (migration gate OFF —
  no production schema change; fresh and upgraded isolated DBs both
  verified by `test_ultimatum_pg.py` / `test_squad_hub_bindings_pg.py`
  pgserver fixtures).

## 5. §4 Competitive Logic Freeze — verification

- `tests/test_draft_freeze.py`: deterministic full draft for
  8/16/32 players — pick sequence vs PICK_ORDERS golden, captain
  order, team composition parity. **PASS** (unchanged draft code).
- Original-vs-integrated parity: S11 changed presentation only
  (`utils/embeds.py`, `views/br_view.py`, `views/ultimatum_view.py`
  rendering); draft algorithms, SR/ELO balancing, timers/autopick,
  registration, match confirmation, rewards/XP/ELO, VAC, betting —
  untouched (verified by diff audit + full suite incl. PG
  settlement/betting tests).
- Main cards: one authoritative `message_id` per tournament across
  registration→final; edits only via verified repair contract.
  BR Room System 2.0 preserved («Данные» single button, new room
  publication per update, password/time, room ID to participants
  only, parallel isolation — `test_br_rooms`, `test_room_publish`,
  `test_br_admin_access`).
- Statistics honesty: `test_competitive_ui.py` forbids
  score/DMG/assists/ADR strings; only real K/D, confirmed winner,
  actual ELO/SR rendered.
- Ultimatum Solo/Duo/Swiss/placement/duo-consent untouched.

## 6. §5 Squad Hub joint contract — verification

Permanent squad membership ≠ tournament roster (snapshot boundary
preserved). Covered by `test_squad_hub_bindings_pg.py` (37 tests,
real PG) + squad/team suite (139 tests): concurrent
registration/membership, captain transfer, invite acceptance,
leave/disband during tournament, recruitment card updates, LFG
exclusion of current members, cross-guild isolation
(`test_guild_isolation`), frozen tournament rosters
(`locked_team_on` snapshots), stale/orphan hub callbacks
(`_require_bound_card` → ephemeral refusal). No redesign — S13
mechanics preserved.

## 7. §6 Wave II financial residuals

- **Robbery escrow PG-only**: `_settle_item_reward` now
  fail-closed requires `user_balance_store._use_db` — the
  non-durable JSON fallback of `add_balance_once` can no longer
  satisfy item-reward recovery; op stays `item_pending` until PG
  grant path is available. No payout before confirmed removal,
  idempotent `robitem:{sid}:{uid}` keys, cap-clamped actual amount,
  review blocks payout — all preserved from Wave II.
- **B1–B7 blocker register**: carried forward unchanged (see
  WAVE2_INTEGRATION_REPORT §20) — no new finance defects found in
  Wave III audit; added B8 below.
- **PR #97/#100 compatibility matrix**: unchanged from Wave II
  report §10 — S11/S13 do not touch finance paths; PR #100's
  infra still absent (no hidden-game reactivation).

## 8. New blocker register entries (Wave III)

| ID | Item | Status |
|---|---|---|
| B8 | `test_ultimatum_audit.py` + `test_ultimatum_pg.py` pair-ordering: running audit AFTER pg file fails `vac_bans` missing (shared pgserver schema isolation). Alphabetical full-suite order unaffected; documented as test-isolation residual, not product defect. | OPEN (test hygiene) |
| B9 | Live Discord/staging E2E for repair/reconcile paths — mocks only; real guild verification pending SESSION 21 staging. | OPEN (staging) |
| B10 | Squad Hub legacy `squad_hub_state` read-only adopt path retained; removal requires explicit owner decision. | OPEN (owner) |

## 9. Schema changes

- `ult2_tournaments.repair_state` JSONB — additive, `CREATE TABLE
  IF NOT EXISTS` in startup DDL (S11), gate OFF. Fresh + upgraded
  DBs verified.
- `Tournament.card_repair` — JSON field in tournament store
  (single + sharded modes), no SQL.
- `ui_bindings` kind=`squad_hub` — existing Wave II table, no DDL.
- **Rollback**: dropping `repair_state` column or ignoring
  `card_repair` is safe — repair intents degrade to no-intent
  (fresh claims allowed); no financial data involved.
  Migration gate remains OFF; no production schema authorized.

## 10. Test results

- New: `tests/test_wave3_publication_integrity.py` — 9 tests
  (scan-limit→ambiguous, complete-scan absent, single/multiple
  match, foreign guild/author rejection, repair timestamps,
  commit/release persist-failure durable resync). **9/9 PASS**.
- Targeted: `test_update_dedup` + `test_draft_freeze` +
  `test_competitive_ui` 18/18; `test_squad_hub_bindings_pg` +
  `test_response_renderer` + `test_wave2_integration_pg` +
  `test_json_store_*` + `test_ultimatum_pg` green.
- Full suite on final code: **2823 passed, 7 skipped** (807s,
  real PostgreSQL embedded pgserver fixtures) — includes all
  S11/S13/Wave II/III tests.

## 11. Deliverables

- `docs/refactoring5/SOCIAL_AESTHETIC_MASTER_PLAN.md` — owner-approved
  channel structure, panel contract, event coexistence, palette.
- `docs/refactoring5/RELEASE_GATES.md` — updated gate statuses.
- `docs/refactoring5/WAVE3_SESSION19_HANDOFF.md` — SESSION 19 brief.
- This report + PR #87 update.

## 12. Freeze record

- Integration candidate branch: `integration/wave3-candidate`
  (merged into `integration/social-experience5` via fast-forward).
- Merges: `a840e70e` (S11), `3503509f` (S13) — both clean, zero
  conflicts. Integrity-closure commit: `bc5899d7`.
- Final integration SHA: `bc5899d78845bf438ebb3cc0bbd963c2f6c0a911`
  (+ docs-only freeze commit on top — see git log; CI verified on
  the exact pushed HEAD).
- CI 4/4 on final SHA: verified via check-runs API — see §13 note.

## 13. GO/NO-GO

| Gate | Status |
|---|---|
| Development | **GO** — suite 2823+7 green on final code |
| Integration | **GO** — clean merges, contracts preserved |
| Staging | Conditional — isolated Discord env required (B9) |
| Migration | NO-GO — gate OFF |
| Production | NO-GO — untouched |
