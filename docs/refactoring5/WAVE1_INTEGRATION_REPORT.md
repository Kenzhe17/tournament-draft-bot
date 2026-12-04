# Wave I Integration & Hardening — Report

**Base:** `integration/social-experience5` @ `0a2128c0` (frozen Emoji Contract HEAD)
**Result branch:** `integration/social-experience5` (this branch, pushed)
**Scope:** merge S12 + S16 + S18, P0/P1 hardening, regression evidence.

## 1. Source SHAs (verified against origin)

| Session | Branch | HEAD | PR |
|---|---|---|---|
| 12 Player Experience | `feat/social5-12-player-experience` | `821d85df7ac17a130c4d575ed9f4b894b2e1f830` | — |
| 16 Social Experience | `feat/social5-16-social-experience` | `03cc1786466f81ebbf367aa758f41c1074a5cbb2` | #88 (draft → this branch) |
| 18 Information & Identity | `feat/social5-18-information-identity` | `c6c7da6cc3170ec18520928cf54cb9e3ad4577d1` | — |

Unrelated PRs checked: #85 (quiz draft — not integrated), #86
(game-sessions durability — merged to production
`feat/classic-riz3-cv2`, NOT in this base; no removed games
resurrected for it).

## 2. Merge commits

- `f0bf33f1` merge S12 — clean
- `c1825e94` merge S16 — clean
- `99fe0203` merge S18 — one conflict, see §3

## 3. Shared-file conflict resolutions

**`cogs/tournament.py` (S18 merge):** HEAD carried legacy
`/help` embed+select code (~205 lines, `cogs/tournament.py`
old block). S18 relocated help to `views/help_view.py` +
`services/help_guide.py`. Resolved by taking the S18 side and
deleting the dead HEAD block. All three sessions' independent
handlers preserved; S12 `/player profile|top`, S16 `/marry`,
`/player divorce`, S18 `/help` + banner coexist.

`bot.py`, `config.py`, `settings_registry.py`,
`player_stats_store.py`, banner DDL, marriage DDL, persistent
registration — merged without conflicts; additive only.

## 4. Fixed defects

### P0 — Marriage transaction integrity (S16)

Commit `f4d44a7d`. `storage/marriage_store.py`,
`services/social/proposal.py`, `services/social/divorce.py`,
`cogs/tournament.py` `/marry`, `tests/test_marriage_pg.py` (new, 11 tests).

- `marriage_proposals.proposal_id` (uuid, additive ALTER) — every
  proposal gets a unique token; accept/decline/timeout/release act
  only on that token. Stale callbacks cannot touch a newer
  reservation.
- `try_claim_proposal` returns `proposal_id`; inserts ordered by
  `user_id` — cross A→B / B→A claims cannot deadlock.
- `accept_proposal`: single PG txn — `FOR UPDATE` proposal rows,
  TTL/addressee/both-reserve/family-state validation inside the
  atomic op, slot release, `player_stats ... FOR UPDATE` in
  stable user_id order, `spouse_id=0` check, UPDATE both,
  `marriages` insert with history dedup. DB error = fail-closed
  rollback; no `return True` on uncertainty.
- `decline_proposal`/`release_proposal` token-scoped;
  `resolve_proposal` kept as legacy fallback only.
- `try_divorce_versioned`: divorce confirms the exact union
  version (`married_at`) shown on the confirm card — a stale card
  cannot dissolve a newer marriage.
- `/marry`: claim is fail-closed (was fail-open
  `except Exception: claimed=True`); proposal_id propagated to
  the view; token-scoped release on send failure.
- DivorceView: guild check + versioned divorce path.
- **Behavior change documented:** Feb-29 birthdays congratulate
  on Feb-28 in non-leap years (S16 semantics, kept).
- Evidence: `tests/test_marriage_pg.py` — 11 real-PostgreSQL
  tests: token scoping, stale callback rejection, concurrent
  claims/accepts, busy/expired, decline authz, versioned divorce.

### P0 — Profile privacy & authorization (S12)

Commit `04fe4da8`. `views/profile_hub_view.py`,
`services/profile_hub.py`.

- Public card renders birthday as `ДД.ММ` only — year and age are
  never shown publicly (`_public_birthday`; unknown formats are
  dropped rather than leaked).
- Settings section answers with a **separate ephemeral response**;
  the public card is never edited into private state.
- Card navigation (section select + pagination) restricted to
  `invoker_id`; `guild_id` verified on every callback and on
  modal submit.
- `asyncio.Lock` serializes concurrent view-state mutations.
- FF unlink re-renders the card so binding removal is visible.

### P1 — Free Fire binding integrity

Same commit. `storage/ff_links_store.py`,
`services/profile_hub.py`, `views/profile_hub_view.py`.

- Per-link `rev` fencing token. UID/region change invalidates the
  cached `info`/`stats`/`fetched_at` and bumps `rev` — an API
  response started for the old UID cannot write into the new
  binding (`update_snapshot` checks `expected_rev` + uid/region).
- Corrupt `ff_links.json` → writes fail-closed
  (`FFLinksCorruptError`); never silently overwritten with empty
  state.
- Durable write failure raises `FFLinksStoreError` — a failed
  save is not reported as a successful link.
- `refresh_ff_snapshot`: per-user `asyncio.Lock` + fence captured
  before API calls; partial API failure writes only the
  successful fields for the same UID/region; full failure returns
  the existing snapshot untouched.
- `FFLinkModal.on_submit`: guild+owner re-check, shared
  info/stats cooldown respected (modal submit no longer bypasses
  the API rate limit), save errors reported honestly.
- PG migration of ff_links evaluated separately — **not
  performed**; JSON store kept. Single-writer limitation:
  in-memory `_links` dict + atomic file write; documented here —
  file must be included in backup contract.
- Self-declared UID is not presented as verified FF ownership —
  UI says "привязан", never "подтверждён".

### P0 — Help 5.0 async (S18)

`views/help_view.py`: `_send_category` is now `async`; all
`response.send_message` calls awaited in both select callbacks
(previously fire-and-forget — interaction could hang without a
response). DM guard added. `category_embed` permission filtering
(owner/staff/member, post-open permission loss) unchanged.

### P0 — Information panel publication (S18)

`services/info_panel.py`:

- `sync_info_panel` refuses to re-publish while the latest
  binding is `pending`/`unknown` — unknown delivery requires
  repair, not a blind second send (prevents duplicate hub
  messages on concurrent first publish).
- Channel resolution distinguishes confirmed `NotFound`
  (recreate allowed) from timeout/Forbidden/HTTPException
  (abort — no recreate on unknown outcome).
- `info:nav` button and section cards re-check
  `feature.info_panel_enabled` + guild on every callback.
- Existing `ui_bindings_store` CAS contract reused — no second
  bindings store created.

## 5. New commands & feature flags

New user-facing surface from merged sessions:

- `/player profile` (S12 Profile Hub 4.0), `/top` (S12 leaderboard)
- `/marry`, `/player divorce` (S16)
- `/birthdays` (S16), social card/proposal/divorce views
- `/help` relocated to `views/help_view.py` (S18)
- Info panel hub — behind `feature.info_panel_enabled`
  (**default OFF**)
- Server banner settings — existing settings keys reused;
  classic rollback preserved; banner hash no-op unchanged

No new shop items or achievements were introduced by the
`badge_*` emoji-registry keys — they are presentation keys only.

## 6. Data/schema contracts

- `marriage_proposals.proposal_id` — additive `ALTER TABLE`,
  existing proposals/marriages preserved (no destructive
  migration).
- `marriages` — versioned divorce via `married_at` match.
- `ff_links.json` — added `rev` field (backward compatible;
  old entries get `rev=0`/missing → treated as 0).
- Info panel bindings — `kind="info_panel"`, payload
  `state ∈ {pending, published, unknown}` + `nonce`.
- Migration gate remains **default OFF**
  (`migration.operations_enabled`); unchanged by Wave I.

## 7. Compatibility checks (P1)

- Welcome: single publisher `services/welcome_card.py` used by
  both `on_member_join` (bot.py) and `/welcometest` — compact
  contract preserved, no competing implementation.
- REP/invites/tag read-contract between S12 profile hub and S16
  social views — consistent via shared stores; profile hub tests
  18/18.
- Birthday: single public format `ДД.ММ` (S16 birthdays view and
  S12 profile card agree; year never public).
- Ranks/statistics: existing `utils.ranks` + player_stats
  contracts unchanged.
- Legacy commands: all pre-existing slash/prefix handlers intact;
  removed systems (Ranked MM, OCR, pets, wardrobe, moderation,
  Coin Flip, Dice Roll, legacy cosmetics) have zero imports.
- Emoji registry: 104 keys from the frozen contract; component
  helpers resolve `rz_*` aliases; missing custom emoji falls back
  to Unicode — no interface breakage.
- Persistent callbacks: help/info custom_ids are stable module
  constants; views registered persistent where required.

## 8. Verification

- `tests/test_marriage_pg.py` — 11 PG tests (real PostgreSQL).
- `tests/test_profile_hub.py` — 18 tests.
- `tests/test_social_views.py` — updated double-accept test for
  token API (passes).
- Full suite: see §9 CI / local run.
- Regression checklist coverage: public birthday privacy,
  private settings isolation, foreign-user/guild callbacks,
  FF UID switch during pending API request, FF API failure +
  failed durable write, marriage stale proposal / DB failure /
  concurrent claim / accept-divorce race, help callback real
  response, info concurrent publish, info fetch errors +
  unknown delivery, legacy info bindings, missing custom emoji,
  migration gate OFF — all covered by unit + PG tests above
  (Discord-live E2E remains staging-gated).

## 9. CI

- Code HEAD `04fe4da8` + test/report commit — final pushed HEAD
  recorded in git log and PR #87.
- On pushed HEAD `43d1757f`: **4/4 green** —
  python-and-postgres, panel-build, docker-build, docker-smoke
  (GitHub check-runs, verified via API).

## 10. Known limitations

- `ff_links.json` remains JSON (single-writer, in-memory +
  atomic file). PG migration evaluated separately — not done;
  file must be in backup contract.
- Info panel "unknown" delivery requires manual repair flow —
  automated reconciler is future work.
- Staging Discord E2E not run (no confirmed isolated env).
- PR #86 (game-sessions durability) targets production branch —
  its fixes are not in this base; do not resurrect removed games
  when syncing.

## 11. GO/NO-GO

| Gate | Status |
|---|---|
| Development | **GO** |
| Integration | **GO** (this branch) |
| Staging | pending (isolated env required) |
| Migration | **NO-GO** (gate OFF, owner decision pending) |
| Production | **NO-GO** |

## 12. Frozen SHA

`integration/social-experience5` @ `43d1757fc587c787e063bd52cda70b3995680eff`
— pushed; draft PR #87 → `integration/experience4` updated with
Wave I summary. Code HEAD `04fe4da8`; `43d1757f` adds the updated
social-views test + this report (docs/test-only delta on top of
the hardened code).
