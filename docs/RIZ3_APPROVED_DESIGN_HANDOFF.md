# r!z3 — Approved Design Integration Handoff

> **Purpose:** durable continuation log for a new ChatGPT conversation or another contributor. Read this file before making changes. Update it after each implementation stage.

## 1. Current state

- Working repository: `Kenzhe17/tournament-draft-bot`
- Working branch: `feat/riz3-approved-design-integration`
- Latest verified source/test checkpoint: `0b03f90de4d967a718d6e952f21db56951878df2`. For the live branch HEAD, fetch PR #130 metadata; latest journal-only commits are recorded in sections 33–35.
- Previous integration checkpoint: `8ff0a92cfad21a56d0d6b2794749f89c8699a4d6`
- Production base: `feat/classic-riz3-cv2`
- No production deployment, Railway operation, or Discord server mutation was performed as part of this work.
- Existing PR **#129** (`feat/soft-ui-recreate-v2`) remains open and untouched. Do not overwrite, close, merge, or deploy it as part of this integration.

## 2. Source of truth

The current approved design reference is the user-provided file:

- `riz3_full_approved_design_preview.html`
- 39 total screens/sections: **34 active** and **5 explicitly archived**.
- Archived keys: `coindrop`, `tournaments`, `control`, `system`, `games-old`.
- Do not reintroduce archived screens as current features.
- Older recovered previews are not substitutes for this exact file.

The active reference is grouped into server panels, user-facing profile/economy, games, management panels, social features, tournament/team features, Presence, and technical operations. Preserve the existing approved decisions listed below.

## 3. Latest completed implementation slice

### Welcome card alignment

Files changed:
- `services/welcome_card.py`
- `tests/test_welcome_layout.py`

Changes committed:
- `0de4d756a9b5077470f9085fce3c2f185fa0efd0` — align welcome renderer with the approved preview.
- `97580ebdca06c40d1e7654ab45d08eb828d17f51` — update welcome renderer contract tests.

Implementation intent:
- Replace the old `#начало / #роли / #команды-бота` copy with the approved compact welcome copy.
- Show the live guild member count (never use the demo count from the HTML).
- Use the joining member avatar, with guild icon fallback.
- Use the configured same-guild rules/roles routes and add link buttons for configured social/chat routes.
- Keep the compact Components V2 card; do not attach the large legacy welcome banner.
- Resolve configured routes against the joining guild and skip invalid/unavailable links.

Important current configuration caveat:
- `soft_welcome_config()` still validates the legacy stored settings shape (`welcome_id`, `info_id`, `roles_id`, `commands_id`). Do not silently remove or rename this persisted schema without checking its settings writer/migration.
- Rules route currently prefers optional `rules_id`, then falls back to the legacy `info_id`.
- Social and chat links use existing `channel_routing` routes (`social`, `chat`); roles can fall back to the configured `roles` route.
- Verify the actual stored settings shape and route IDs before treating this screen as fully production-ready.

### Verification state

- The updated test file was committed. CI has **not yet reported a run** for the latest head `1e62828a01b081e97cb582774066b0ede6c8b708`: workflow-run and combined-status queries returned empty results after opening the draft PR.
- Do not describe this commit as CI-green until a real workflow result is available.
- Discord visual/interaction E2E has not been performed.
- Next step: trigger/check CI for this branch and fix any test failures before moving on.

## 4. PR #129 — preserve and reconcile, do not overwrite

PR #129:
- URL: https://github.com/Kenzhe17/tournament-draft-bot/pull/129
- Title: `Soft UI v2: permanent card replacement, ticket art, restart recovery and command audit`
- Head branch: `feat/soft-ui-recreate-v2`
- Head SHA when last inspected: `63cc92a6299f999992ebea9305190c7abb6921e5`
- Base: `feat/classic-riz3-cv2`
- State: open, not merged.

PR #129 reports work on:
- Recreating six verified canonical D8/social cards plus Voice Control with new message IDs.
- Strict Profile → Shop → Ticket ordering.
- Persisted snapshot/send/bind/cleanup and restart recovery.
- Ticket artwork and compact hub layout.
- Persistent views, command metadata suppression, private help, owner audit and rating pagination.
- Organizer artwork repository integration and visual refresh still pending in that PR description.
- Actual Discord visual/interaction E2E still required.
- No user balances, gameplay mechanics, active matches, channels or roles are changed by that PR description.

There are eight shared/overlapping files between the two branches. Reconcile per-file diffs; never replace a shared file wholesale from one branch. Keep the current integration branch independent until a deliberate merge/rebase plan is approved.

## 5. Non-negotiable user decisions

### Visual and language
- Compact Discord-like cards, monochrome/social aesthetic, manga accents where approved.
- Russian interface; avoid oversized banners, clutter, excess panels/select menus, technical route/debug text.
- Keep consistent card widths and spacing.
- Use spaces around colons in user-facing copy (example: `Status : ...`).
- Generic Info copy says “в наш сервер”, not the bot name.
- Welcome card should be compact, use real member count and a member thumbnail/fallback.

### Cards and panels
- In `#боты`: Profile → Shop → Ticket, with Ticket at the bottom.
- Cards same width; profile/shop thumbnails and ticket illustration.
- User-facing buttons should open private/ephemeral responses in the same channel.
- For permanent panel replacement, user requested delete-and-recreate behavior rather than edit-in-place where that is the approved canonical panel workflow.
- Remove visible internal strings such as `profile_hub:` and `shop_hub:`.
- Info sections: profile, social, economy, FAQ, rules, about the community; FAQ at the end. Use label “Тикет”.

### Roles
- Do not alter role catalog counts: **15 ordinary colors + 5 booster colors** (latest explicit correction).
- No newcomer/regular/veteran/owner roles.
- Do not invent role IDs or mutate roles.
- Booster role ID recorded by user: `1207709399016013887`.
- No custom-role perk.

### Features
- Keep Squad Hub 2.0, Tournament Hub, Control Center, economy/shop/game management, diagnostics/backups and infrastructure diagnostics.
- No Player Hub.
- No pets, Free Fire wardrobe, old moderation, old shops, frames or item sets.
- No compensation items.
- Item gifting only after transaction protection.
- Mini-games to keep: Blackjack, coin flip, High-Low, Guess Number.
- Coin Drop is archived/not a mini-game. Whoami and Quiz Time are separate visual experiences; do not change their mechanics.
- Economy game constraints: RTP 80%, max net profit 10,000, invite reward +3 REP.
- Presence: 15 templates, per-template install counts, first install free, switching costs 3 REP; public wording “Оформления активности в профиле”. Do not create a public website/catalog/editor/admin dashboard.

## 6. Safety boundaries

- Do not deploy to Production.
- Do not access or mutate Railway production resources.
- Do not perform Discord server mutations or publish panel messages without explicit authorization.
- Do not use Devin; user wants direct implementation.
- Do not use the removed staging bot/environment.
- Do not merge PR #129 or change its branch.
- Preserve production branch and existing user data, balances, roles, channels, active matches and game mechanics.

## 7. Next work queue

1. Check CI for latest integration commit `97580ebdca06c40d1e7654ab45d08eb828d17f51`; if no workflow is triggered, create/use a draft PR only after checking for an existing PR for this branch.
2. Fix welcome tests or renderer issues based on actual CI output. Check newline rendering and Components V2 link buttons in the supported discord.py version.
3. Inspect the stored `discord.soft_welcome` settings writer and configuration data shape; document a safe migration if new `rules_id` is to be persisted. Do not guess channel IDs.
4. Compare the welcome result to the uploaded HTML at full size; then continue through the 34 active screens.
5. Reconcile PR #129 overlapping files by reviewing exact patches and preserving both branches' independent changes.
6. Update this file with every commit SHA, changed files, test/CI result, remaining risk and next exact task.

## 8. Reporting format for future updates

Append a dated entry with:
- Commit SHA and branch.
- Files changed and behavior implemented.
- Tests run and exact result.
- CI run URL/status (or explicitly “not yet available”).
- What remains incomplete.
- Explicit confirmation that Production/Railway/Discord were not touched.


## 9. Work log — 2026-12-09

### Welcome implementation follow-through
- Commits: `0de4d756a9b5077470f9085fce3c2f185fa0efd0`, `97580ebdca06c40d1e7654ab45d08eb828d17f51`, `e74579357ebea8af5ed238d9e84a3e966e6e9f97`, `1e62828a01b081e97cb582774066b0ede6c8b708`.
- Fixed a second escaped-newline issue found during source review: details now join with actual line breaks; test asserts actual newline behavior.
- Welcome links now use the explicit same-guild configured rules/roles/social/chat channel routes. Rules uses legacy `info_id` fallback; roles can use configured roles route. Invalid links are omitted.
- Tests updated to check the approved copy, live member count, avatar fallback, and Social/Chat URL buttons.
- Added this durable handoff document.
- Opened **draft PR #130**: https://github.com/Kenzhe17/tournament-draft-bot/pull/130 (base `feat/classic-riz3-cv2`). PR #129 remains separate and untouched.
- CI for PR #130 latest head was queried; workflow runs and combined status were both empty at query time. **CI status: pending / not yet available, not green.**
- Discord visual/interaction E2E remains untested. Stored welcome settings writer and actual route values still need inspection before any live rollout.
- Production, Railway, and Discord were not touched.


### Follow-up regression assertion
- Commit: `4dc72bfee13e4ba98d6a522d4ffb7264ea3d9966`.
- Corrected the test to assert a real newline character, not the two-character literal backslash-n sequence.
- No tests have been executed locally in this tool flow; wait for CI and report its exact result.


### Route precedence hardening
- Commit: `a6f661e3fc1fb9688343d95f4fe19f669e179cb5`.
- Dedicated runtime `rules` and `roles` routes now take priority over legacy welcome settings; invalid routes are ignored and legacy values are only fallbacks.
- GitHub Actions run for this commit: [48242169839](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48242169839) — queued at last check, no result yet.
- Still no local test execution or Discord E2E.


## 10. PR #129 overlap review — 2026-12-09

Reviewed the exact PR #129 file patches for the eight known overlapping files:
- `cogs/d8_panels.py`
- `cogs/social_panels.py`
- `cogs/tournament.py`
- `services/d8_panels.py`
- `services/social_panel_style.py`
- `tests/test_d8_panels.py`
- `tests/test_owner_native_design.py`
- `utils/embeds.py`

Relevant findings from the PR #129 patches:
- D8 and Social panel persistent views are restored with explicit `message_id` and duplicate-restoration guards.
- Owner-targeted canonical panel publication is directed through `/softinstall` when an active binding exists.
- The PR adds `assets/panels/ticket.webp`, but the shown patch maps it to `ticket_panel` (functional ticket service), while the approved Profile → Shop → Ticket bundle uses the separate `ticket_hub` slot in `#боты`.
- On the current integration branch, `ticket_hub` is built by `_hub_view(... kind="tickets" ...)` with no thumbnail, and the branch's `assets/panels/` directory does not yet contain `ticket.webp`.
- Therefore the ticket illustration requirement is **not yet satisfied** by simply taking the PR #129 mapping. When reconciling, preserve the PR asset and explicitly wire it to the `ticket_hub` card (and keep functional `ticket_panel` behavior separate).
- PR #129 also removes the old ticket embed from the functional `ticket_panel` send/edit path; verify compatibility with the actual Components V2 ticket workflow before adopting.
- `cogs/tournament.py` makes `/help` ephemeral. Preserve this if it matches the approved private-help behavior.
- PR #129 changes social hub copy formatting and adds a wallet test confirming item gifts remain disabled until transaction protection is ready.

No PR #129 files or branch refs were modified by this review. PR #129 remains open and separate.


## 11. Latest verified checkpoint — 2026-12-09 12:10 (Almaty)

This section supersedes any earlier "latest head" or CI statements above.

- Draft PR: [#130](https://github.com/Kenzhe17/tournament-draft-bot/pull/130)
- Working branch: `feat/riz3-approved-design-integration`
- PR head at checkpoint: `9a8b40fa977a6024614ea7b56a4ffec0d3573491`
- PR base: `feat/classic-riz3-cv2`
- PR #130 remains open and draft. PR #129 remains open, separate, and unchanged.
- CI run: [48242393930](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48242393930), workflow `r!z3 reconstruction checks`, run #509.
  - `docker-build`: success.
  - `panel-build`: success.
  - `docker-smoke`: success (feature flag OFF and ON).
  - `python-and-postgres`: **cancelled** at the full-suite step. This is not a passing test result. Combined commit status returned no statuses.
- No local test suite was run in this tool session. Discord visual/interaction E2E is still outstanding.

### Welcome configuration inspection

Confirmed on this branch:
- `services/channel_routing.py` has explicit guild-scoped routes for `welcome`, `social`, `rules`, `roles`, and `chat`. Route lookup reads the corresponding `discord.*_channel_id` setting via `services/discord_cfg.py`; no channel names or guessed IDs are used.
- `services/settings_registry.py` registers `discord.soft_welcome` as a guild-scoped JSON setting and separately registers the runtime channel-ID settings.
- `services/discord_cfg.py` resolves runtime channel IDs through `settings_service.peek`.
- `cogs/bot_settings.py` only toggles `feature.welcome_enabled`; it is not the writer for `discord.soft_welcome`. A writer for the JSON soft-welcome config was not located in the inspected cog. Do not infer the stored JSON's actual live value or assume its writer has been validated.
- `soft_welcome_config()` still requires the legacy JSON keys `welcome_id`, `info_id`, `roles_id`, and `commands_id`. Keep this compatibility check until the actual writer and migration behavior are found. The current renderer uses dedicated `rules`, `roles`, `social`, and `chat` routes first and uses legacy JSON IDs only as documented fallbacks.
- The repository has not been connected to a live server for reading actual guild setting values. No channel IDs were inspected in production.

### Next exact actions

1. Re-trigger CI with a new branch commit (the prior full-suite job was cancelled) and capture the complete Python/PostgreSQL result; do not mark tests green based on the three successful build/smoke jobs.
2. Locate the actual writer/UI/API for `discord.soft_welcome` and verify its schema against the compatibility validator. If no writer exists, record that as an implementation gap; do not invent a schema or live values.
3. Inspect current integration-branch implementations of the Profile → Shop → Ticket hub and the ticket art path, then reconcile PR #129 patches per file without modifying PR #129.
4. Continue the 34 active preview sections only; preserve the five archived sections and all user constraints.
5. Every subsequent handoff update must set the current PR head SHA and list exact CI run URLs/conclusions.

### Safety confirmation

At this checkpoint, only GitHub repository metadata and source files were read. No Production deployment, Railway operation, Discord server mutation, channel/role change, balance change, or active-match mutation was performed.

## 12. Ticket hub artwork follow-through — 2026-12-09

- Confirmed the approved #боты card order is implemented by publish_bots_bundle() as profile_hub → shop_hub → ticket_hub.
- Confirmed the integration branch had no assets/panels/ticket.webp, and ticket_hub called build_hub("tickets", ...) without a thumbnail.
- Reused the existing assets/panels/ticket.webp asset from PR #129 without modifying PR #129 or its branch. Added the binary asset to the integration branch as a Git blob/tree commit:
  - Asset source blob SHA: 3ac7fb074fe618dff29f70aa9a0df1953096df1e
  - Commit: ef63c048a93cc29f995e98d40a1213eee4b43a55
- Updated services/d8_panels.py:
  - PANEL_ART["ticket_hub"] = ("ticket.webp",)
  - Ticket hub renderer now passes thumb=_art_ref("ticket.webp").
  - The functional ticket_panel slot remains separate; the new artwork is mapped to the approved ticket_hub card only.
  - Commit: c9f91e2cae88253ed9c38234d81989a7fe18bb75
- Added test_ticket_hub_uses_approved_ticket_thumbnail to tests/test_d8_panels.py.
  - Commit: aa797a2651d5d60b9077b7889b376e1a3bb68ed3
- CI query for current head aa797a2651d5d60b9077b7889b376e1a3bb68ed3 returned no workflow runs at the time of the query. The test has NOT yet been executed. Do not claim it passes until CI reports it.
- No Discord messages were published and no server state was changed. PR #129 remains open and untouched; only its existing ticket image asset was copied into this branch.
## 13. Full-suite failure diagnosis and fix — 2026-12-09

- CI run 48249998044: docker-build SUCCESS, panel-build SUCCESS, docker-smoke SUCCESS, python-and-postgres FAILURE.
- Full test result: 1 failed, 4373 passed. Failure: tests/test_owner_soft_install.py::test_soft_welcome_text_links_and_count.
- Root cause: stale test called soft_welcome_text(1250, member, 2, 3, 4) with five positional arguments. Current approved renderer intentionally accepts four args (member count, member, rules channel ID, roles channel ID); social/chat are separate buttons rendered by build_soft_welcome_view(..., social_id=..., chat_id=...). The stale test also expected the participant count in the greeting and a third commands-channel text link, which no longer matches the approved renderer.
- Fixed only the obsolete test contract: now calls four arguments, checks the formatted member count in details and verifies only the rules/roles text links. Existing tests/test_welcome_layout.py already separately checks Social/Chat buttons.
- Fix commit: c4416ba622e9525eebdb5b8a0a40d476c187e2b5.
- No production code change was needed for this failure. Await a fresh full CI run before marking fixed.
- Previous run URL: https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48249998044

### Current safety status
- No deployment, Railway operation or Discord server mutation. No production settings, channels, roles, economy, matches or game mechanics changed.
- PR #129 remains separate and untouched; the ticket.webp binary asset was copied into the working branch only.
## 14. PR #129 reconciliation notes — 2026-12-09

- Reviewed the actual PR #129 patches for cogs/d8_panels.py, cogs/social_panels.py, services/d8_panels.py, services/social_panel_style.py, utils/embeds.py, tests/test_d8_panels.py and tests/test_owner_native_design.py.
- PR #129 adds persistent-view restoration keyed to message ID/generation and guards some owner panel commands behind /softinstall. These changes require careful per-file reconciliation; do not replace whole files.
- PR #129 maps ticket.webp to ticket_panel (functional ticket service). This integration branch maps the same asset to ticket_hub (the approved card in #боты). When reconciling, retain both mappings if the functional ticket panel still needs its own art: ticket_panel and ticket_hub must not be conflated.
- PR #129 changes Shop hub to add an Inventory button. The exact approved HTML has only Магазин and Кошелёк; do not import the extra Inventory button unless the owner explicitly changes the approved source.
- PR #129 changes the copy formatting for Profile/Shop/Ticket cards. The approved preview remains source of truth; reconcile only if text matches the approved wording and layout.
- PR #129 changes Info and social panel internals? Check each patch independently before applying; PR #129 remains separate and untouched.


## 15. Profile / Shop hub regression coverage — 2026-12-09

- Branch: `feat/riz3-approved-design-integration`.
- Test commit: `15a1e336c2b99bea9ccc9bf8f5f8c3c5123e16ad`.
- File changed: `tests/test_d8_panels.py`.
- Added `test_profile_and_shop_hubs_use_approved_thumbnails_and_actions`:
  - Profile hub must use `profile.jpg` and exactly the approved actions `Мой профиль` / `Статистика`.
  - Shop hub must use `shop.png` and exactly `Магазин` / `Кошелёк`; no Inventory action is introduced.
  - Existing Ticket thumbnail regression remains separate.
- Source comparison: current `services/d8_panels.py` and `services/social_panel_style.py` render the approved Profile, Shop and Ticket copy and button labels. Profile and Shop use their own thumbnail assets; Ticket uses `ticket.webp`. The social guide's three section labels/descriptions are present in the approved HTML.
- CI run `48254124513` was still running at the time of this entry: docker-build, panel-build and docker-smoke succeeded; full Python/PostgreSQL suite remained in progress. This run predates commit `15a1e336` and therefore does not validate the new test.
- A new CI run for `15a1e336` is required. Do not claim this regression test passes until that run completes.
- No production code was changed in this slice. No Production, Railway, Discord, PR #129, roles, channels, balances or match state were touched.



## 16. Latest CI checkpoint — 2026-12-09

- Current branch HEAD: `487feda237a2ce882f07567915ed5955946e97e3`.
- Latest code/test commit: `15a1e336c2b99bea9ccc9bf8f5f8c3c5123e16ad`; the subsequent commit updates this handoff.
- Fresh workflow run for the Profile/Shop regression test commit: [48255651285](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48255651285), workflow `r!z3 reconstruction checks`, run #526.
- At the latest poll all four jobs had started; the Python/PostgreSQL suite had not yet reached its test step. No conclusions are available yet.
- Earlier run [48254124513](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48254124513) was still running at the last poll and predates the latest test commit; do not use it as validation for the new regression test.
- PR #130 remains Draft and open. No merge or deployment.
- Safety: no Production, Railway or Discord operations; PR #129 remains untouched.



## 17. Info panel Ticket deep-link safety test — 2026-12-09

- Code/test commit: `bf252f78497c4035909b4cd192c0bfcd5cd250b1`.
- File changed: `tests/test_d8_panels.py`.
- Compared the Info renderer with the approved preview: its action row is Правила → Роли → FAQ → Тикет. The Ticket destination is a deep link to the actual Ticket card in `#боты`, not a guessed channel-only URL.
- Added a regression test proving:
  - without a confirmed Ticket channel + message binding, no Ticket button is rendered (no dangling link);
  - with the confirmed pair, Ticket is rendered and points to the exact `/channels/{guild}/{channel}/{message}` destination.
- The production implementation was not changed; this locks the existing fail-closed behavior and the approved action order.
- CI run `48255651285` is still running for the previous test commit `15a1e336...`; it cannot validate this new test. A fresh CI run for `bf252f784...` is required.
- No Production, Railway, Discord or PR #129 operations.



## 18. Info external-link labels aligned to approved preview — 2026-12-09

- Production renderer fix commit: `83252848bd97be00bc088f68ac48a977facbd773`.
- Regression assertion commit: `ec85ec68dc3e4eb88978f18f320b4d13722955f4`.
- Compared the exact Info HTML controls: external links are visibly labelled `Роли ↗` and `Тикет ↗`; Правила and FAQ remain unchanged.
- Updated `services/social_panel_style.py` to match those two exact visible labels. Ticket remains conditional on a confirmed channel + message binding; it does not invent a target.
- Strengthened `tests/test_d8_panels.py` to assert the arrow labels and exact deep-link URL.
- Earlier CI run `48256835203` was started for commit `bf252f784...` and predates these renderer/test commits. A fresh run is required for the current code.
- No live Discord/Production deployment, Railway operation or PR #129 changes.



## 19. Info Ticket destination now rejects partial bindings — 2026-12-09

- Renderer fix: `aaedbccd0c848660f37153412b0e5bb0487fcfca`.
- Regression test: `5869a5712b3952cf050046bd4fceb66c458e2498`.
- Tightened the Info renderer condition: the external Ticket button is rendered only when both channel ID and message ID are present. A partial binding now fails closed instead of attempting to build an incomplete URL.
- Added a test for no binding, channel-only partial binding, and a complete binding with exact message deep link.
- Latest CI run previously queued for `ec85ec68...` predates these latest commits. Fresh CI for `5869a571...` is required.
- No Production/Discord/Railway actions; PR #129 remains untouched.

## 20. Info Ticket regression test fixture correction — 2026-12-09

- Test fix commit: `5a5ce90cf9c467a0e669c733fa8eeb8bce44ddfe`.
- CI run `48257045189` for prior test commit `5869a571...` completed:
  - `docker-build`: SUCCESS.
  - `panel-build`: SUCCESS.
  - `docker-smoke`: SUCCESS.
  - `python-and-postgres`: FAILURE — 1 failed, 4,375 passed.
- Exact failure: `tests/test_d8_panels.py::test_info_ticket_button_requires_confirmed_ticket_message`. The test reused Discord UI Button instances across multiple `build_info()` renders; the first render binds them into a LayoutView, so the second render correctly rejects them as non-fresh controls.
- Fixed the test fixture to create fresh Rules/FAQ controls for each render. This preserves the renderer's production safety behavior and the assertions for absent, partial, and complete Ticket bindings.
- A new workflow run for `5a5ce90...` is required; do not report the suite green until it completes.
- Current branch HEAD after this commit: `5a5ce90cf9c467a0e669c733fa8eeb8bce44ddfe`.
- No Production deployment, Railway operation, Discord server mutation, or PR #129 change. PR #130 remains Draft; PR #129 remains separate and untouched.

## 21. Approved-screen code audit — 2026-12-09

- Reopened the exact owner preview file `riz3_full_approved_design_preview.html` (39 entries: 34 active, 5 archived). Archived `coindrop`, `tournaments`, `control`, `system`, and `games-old` remain excluded.
- Profile screen audit: `services/panel_factories.py` already renders the approved ELO/SR, personal section, birthday (public day/month only), level, REP and joined date. The private settings tab is owner-gated; description and birthday edits use the existing 7-day setting policy. No profile behavior was rewritten.
- Social/relationship audit: `views/relationships_hub_view.py`, `services/social/marriages.py`, and `services/social/birthdays.py` provide the native relationship and birthday views. Regression coverage exists in `tests/test_social_views.py`.
- Squad/draft/rating audit: `views/squad_hub_view.py`, `views/draft_view.py`, and `views/leaderboard_view.py` are present. Tests cover the approved three-button public Squad Hub, private extended actions, PostgreSQL lifecycle/concurrency, draft pick locking, and leaderboard history/actions.
- Ticket audit: PostgreSQL ticket lifecycle and claim-CAS tests exist in `tests/test_social_tickets_pg.py`. Keep `ticket_hub` (the approved #боты card) separate from `ticket_panel` (the actual ticket workflow).
- Item-gifting safety: `services/item_gifts.py` is explicitly single-writer JSON and disabled unless `RIZ3_ITEM_GIFTS_SINGLE_WRITER=1`; its module warns not to enable with concurrent external inventory writers. Do not enable or expose item gifting as part of this design integration. The legacy `services/gift_service.py` is a separate flow and must not be treated as proof that the single-writer safety gate is satisfied.
- No changes were made to these feature modules during this audit. The current implementation work remains scoped to approved rendering, exact routes/assets, regression tests, and handoff. Do not introduce archived screens or alter role counts/IDs, balances, match state, or gameplay mechanics.
- CI run `48273343331`: `docker-build`, `panel-build`, and `docker-smoke` are SUCCESS; `python-and-postgres` is still running at the time of this checkpoint. Recheck before reporting overall CI status.
- No Production deployment, Railway operation, live Discord mutation, merge, or PR #129 modification.

## 22. Shop slot documentation aligned — 2026-12-09

- Commit `2ae09f329fb8cf69d19260fc85d881391de95ec9` updates only the module header comment in `services/d8_panels.py`: the approved Shop hub actions are `Магазин` / `Кошелёк`; the stale comment suggesting an Inventory action was removed.
- No runtime behavior changed. The separate inventory service/view was not enabled, exposed, or modified.
- The current #боты card builder still registers only the two approved Shop actions.



## 23. CI and configuration audit — 2026-12-09 14:56 (Almaty)

- Branch before this handoff update: `feat/riz3-approved-design-integration`, HEAD `cda8bcb9fdc910edf61207deccc59258d0794e7c`.
- Draft PR #130 remains open against `feat/classic-riz3-cv2`; PR #129 remains separate and untouched.
- CI run [48273343331](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48273343331), triggered by the Info Ticket test fixture correction `5a5ce90...`: **all four jobs SUCCESS**, including the full Python/PostgreSQL suite. This is the first complete green full-suite result for the corrected fixture.
- CI run [48274900674](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48274900674), triggered by the subsequent comment-only Shop documentation commit `2ae09f3...`: Docker build, panel build, and Docker smoke are SUCCESS; Python/PostgreSQL remains IN_PROGRESS at the full-suite step at the time of this update. Do not claim run #554 fully green until that job completes.
- Welcome config follow-up: `discord.soft_welcome` is registered as a guild-scoped JSON setting in `services/settings_registry.py`. There is no dedicated welcome-specific writer in `cogs/bot_settings.py`; however, the generic Control Center Settings page (`panel/src/pages/Settings.tsx`) has a JSON editor, and `control_center/routers/settings_api.py` exposes the generic validated settings write endpoint. Therefore the configuration is writable through the generic settings UI/API; the actual live guild JSON value and channel IDs remain unverified.
- The generic JSON editor serializes/parses the value, while `services/welcome_card.py::soft_welcome_config()` requires a dict containing matching `guild_id` and valid `welcome_id`, `info_id`, `roles_id`, and `commands_id`. Keep this schema compatibility check; do not invent or migrate live IDs without reading the real guild-scoped value with authorization.
- Role catalog audit: `assets/roles/catalog.json` and `tests/test_role_catalog.py` confirm 15 regular colors, 5 booster colors, 3 notification roles, and 6 functional roles. Role assignment is fail-closed on missing `discord.role_map` IDs, and booster colors require the configured booster role at interaction time. No role IDs or role assignments were changed.
- No source/runtime behavior changed in this audit entry. No Production deployment, Railway operation, Discord server mutation, merge, or PR #129 modification.
- Next: re-poll run #554; continue screen-by-screen comparison of the remaining active preview entries; record any real gaps before changing runtime behavior.


## 24. Current-head CI green + role lifecycle audit — 2026-12-09

- Current branch HEAD before this journal update: `3f8f51041f92f407ec046fb1eec06182c2cbcae3`.
- Workflow [48276238850](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48276238850), run #559, completed with all four jobs SUCCESS:
  - Docker build + runtime import/DynamicItem/PNG render + FFmpeg smoke: SUCCESS.
  - Control Center panel build: SUCCESS.
  - Docker smoke with feature flag OFF and ON: SUCCESS.
  - Full Python/PostgreSQL suite: **4,376 passed, 39 warnings, 0 failures** (pytest output from job 148206647838).
- This is the first full-suite green result on the exact current source/test head before this documentation-only commit.
- Additional role lifecycle audit:
  - `assets/roles/catalog.json` contains 29 entries: 15 regular color roles, 5 booster color roles, 3 notification roles, and 6 functional roles (boy/girl plus organizer/admin/bot/member).
  - `services/role_catalog.py` validates catalog entries, resolves role IDs only from guild-scoped `discord.role_map` or explicit env fallback, and fails closed for missing role IDs/roles/permissions. Booster colors are gated against `BOOSTER_ROLE_ID` on each assignment.
  - `cogs/booster_roles.py` removes managed booster color roles after booster loss only when `RIZ3_BOOSTER_STRIP_ENABLED` is enabled. Startup does not auto-mutate roles; explicit `/boosterstrip dry|apply` is required for a guild sweep. Do not enable or run APPLY without separate owner approval.
  - No live guild role map was read and no roles were assigned, removed, created, or edited.
- This is a read-only source audit plus documentation. No runtime code changed.
- PR #130 remains Draft/open, based on `feat/classic-riz3-cv2`. PR #129 remains separate and untouched.
- No merge, Production deploy, Railway operation, or Discord server mutation.
- Next: continue the approved active-screen comparison. The exact 21 MB source file named `riz3_full_approved_design_preview.html` is not currently mounted in this session; do not substitute older `riz3_approved_preview.html` / I8.3 artifacts as the authoritative source. Reuse the exact full approved file from the prior conversation/Library if it becomes accessible; otherwise continue only audits that can be grounded in current repo code and previously recorded approved decisions.

## 25. Games Experience G2.3 — compact menu cleanup — 2026-12-09

- Branch: `feat/riz3-approved-design-integration`.
- Source fix commit: `fd14014b833a9b4ef433a68dd2402772e48a70ef`.
- Regression test commit: `3595e9e196fef66efc00252baa013d2cb60d0af3`.
- Files changed:
  - `views/games_view.py`: removed all six user-avatar thumbnail calls from the games menu/category/game-card navigation. This aligns the game UI with the approved compact G2.3 direction (no profile thumbnails).
  - `tests/test_games_view_style.py`: added a regression assertion that the games menu renderer does not reintroduce thumbnail calls.
- Read-only audit confirmed:
  - `storage/games_config.py` exposes exactly four active paid games: Blackjack, Coin Flip, Guess Number, High-Low.
  - Retired games `dice_roll`, `roulette`, and `math_quiz` are excluded from the active game catalogue; historic rows are retained/deactivated.
  - `services/game_rules.py` remains the read-only G3 source: MIN_BET=100, MAX_NET_PROFIT=10,000, invite reward +3 REP, RTP targets around 80%.
  - Blackjack uses its separate durable engine/store path; `services/game_sessions.SESSION_GAMES` covers the other three durable session games. Do not add Blackjack to that set without redesigning its separate settlement path.
- This slice changes presentation only; no game mechanics, payout rules, RTP, balances, sessions, or catalogue entries changed.
- CI for the new source/test commits: not yet verified at time of writing. Do not claim green until a run for the resulting branch head completes.
- No Production deployment, Railway operation, Discord server mutation, role/channel mutation, or PR #129 change.
- Next: continue the approved-screen audit through the economy and social entry screens; verify exact copy/layout against the full approved HTML when it is available. Avoid importing legacy menu designs or changing gameplay mechanics.

## 26. Shop category allowlist — 2026-12-09

- Branch: `feat/riz3-approved-design-integration`.
- Source commit: `3f03e8c179325dd7d14e39a156d1129fecf8f492`.
- Regression test commit: `f2128b9cba30cfb1938e03bbe2880ca1e0ab7b7d`.
- Files changed:
  - `views/shop2_view.py`: `_item_source()` now fails closed for categories not present in `MAIN_CATEGORIES`; the Personalization route accepts only the two declared subcategories (icons/tags), and non-personal categories reject unexpected subcategory arguments.
  - `tests/test_shop2.py`: parameterized regression coverage for frames, bundles, pets, wardrobe, eggs, plus an invalid Personalization subcategory.
- Why: the visible Shop 2.0 menu already omits retired sections, and `services/shop_purchase_service.py::retired_item()` blocks purchases of legacy items. This closes a second path: stale/internal browse calls can no longer enumerate those categories.
- Data preservation: no catalog rows, inventory, ownership, case data, or purchase history were deleted or migrated. Existing ownership/recovery paths are untouched. No purchase/REP/balance logic changed.
- CI for this new source/test head: pending; do not claim green until the run completes.
- Read-only adjacent audit: Shop 2.0 remains the compact main route with Personalization, Color Roles, Discord Roles, Cases, Services; legacy pet/wardrobe screens remain in source as unreachable compatibility code and were not deleted in this slice.
- No Production deployment, Railway operation, Discord server mutation, role/channel mutation, or PR #129 change.
- Next: continue with wallet/bank and social navigation presentation; inspect for stale legacy entry routes before changing anything.


## 27. Wallet and social navigation audit — 2026-12-09

- Branch checkpoint before this documentation update: `feat/riz3-approved-design-integration`, HEAD `a3384e97dd654151d91543f7df570225a7a6088f`; draft PR #130 remains open against `feat/classic-riz3-cv2`.
- Read-only review covered `services/social_navigation.py`, `services/social_economy_style.py`, `services/social_panel_style.py`, `cogs/social_panels.py`, `views/bank_wallet_view.py`, `views/relationships_hub_view.py`, `views/inventory2_view.py`, and `services/item_gifts.py`.
- Navigation distinction: `services/social_navigation.py` explicitly describes itself as I7 read-only command-migration planning. It does not register slash commands, sync commands, or dispatch routes. Its listed aliases are candidates/metadata, not evidence that command migration is live. Do not describe or expose these aliases as active routes.
- Economy style distinction: `services/social_economy_style.py` is an opt-in presentation layer only. Its wallet/shop/case renderers and `wallet_rows()` require caller-supplied controls; the module itself performs no economy writes, fee calculation, or dispatch. The actual current wallet/bank screen remains `views/bank_wallet_view.py`. Do not treat the style helper as wired into runtime without tracing a concrete caller.
- Wallet/bank safety: wallet reads use existing stores; bank deposit/withdraw controls are disabled unless both stores report PostgreSQL mode. Amount submission uses a quote/confirmation flow, a one-shot guard, per-user lock, and the existing `apply()` transaction path. No balance, fee, or bank logic was changed.
- Item gifts remain gated by `RIZ3_ITEM_GIFTS_SINGLE_WRITER=1`. The wallet's Gift control is disabled while the gate is off; the separate transfer service remains single-writer JSON and explicitly warns against enabling it with concurrent inventory writers. No gift transfer was enabled or executed.
- Social entry: the canonical social panel uses the existing private-hub dispatcher and owner-bound factories for reputation, birthdays, relationships, and Presence. The relationship chooser validates the selected member and keeps the active-pairs response ephemeral; its existing proposal workflow was not rewritten. No relationship records were created or changed during this audit.
- Inventory archive remains read-only for retired items; current collection routes do not make archived/retired items equipable or giftable.
- No source/runtime code changed in this audit. No tests were run locally.
- CI recheck: run [48305735425](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48305735425) (#569; shop allowlist source/test head) has Docker build, panel build, and Docker smoke SUCCESS; full Python/PostgreSQL suite remains IN_PROGRESS. Run [48305787038](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48305787038) (#570; documentation commit) has the same three jobs SUCCESS and full Python/PostgreSQL suite IN_PROGRESS. Neither run is fully green yet.
- Safety: no Production deployment, Railway operation, Discord server mutation, role/channel change, balance change, merge, or PR #129 modification.
- Next: continue the approved active-screen audit on the economy entry and daily reward path. Before changing any visible action, verify the exact approved preview wording/controls; do not infer from opt-in style helpers or migration metadata.


### CI completion update — 2026-12-09

- Run [48305735425](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48305735425), workflow run #569, completed with overall conclusion **SUCCESS** for source/test HEAD `f2128b9cba30cfb1938e03bbe2880ca1e0ab7b7d`. All four jobs passed: Docker build, panel build, Docker smoke, and Python/PostgreSQL full suite.
- This validates the Shop category allowlist source/test commit. It does not by itself validate later documentation-only commits.
- Run #570 ([48305787038](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48305787038)) for the subsequent handoff update still has the Python/PostgreSQL job IN_PROGRESS; its other three jobs are SUCCESS. Recheck before reporting the latest PR head fully green.
- No runtime changes were made after the source/test commit as part of the wallet/social audit; only this handoff documentation was updated.


## 28. Daily-reward path and REP entry audit — 2026-12-09

- Reviewed `cogs/reputation.py`, `services/reputation.py`, `storage/reputation_store.py`, `storage/rep_store.py`, `cogs/tournament.py` (/rep), and `services/event_rewards.py`.
- No standalone daily-login / daily-claim reward command or service was found in the active branch tree. Search for daily reward/claim identifiers and review of the reputation command registration did not identify an active daily reward path. Do not add a new daily reward feature based only on the phrase “daily reward” in this audit; it is not established as an approved screen/feature in the currently recorded design decisions.
- Important distinction: `/rep` is a social reputation-giving action, not a daily reward claim. It grants +1 REP through `services.reputation.give_manual_rep()`, uses PostgreSQL-backed `reputation_store.try_give_manual_rep()`, enforces a 24-hour cooldown and a permanent one-time giver→recipient pair. The legacy `rep_given.json` lookup preserves blocks for pairs recorded before Reputation 2.0; the new PG store enforces the active rules.
- Other REP acquisition paths currently visible in the code are invitation verification (+3 REP after 72 hours), boost verification (+10 REP after 7 days), and server-tag claim (+5 REP once). The reputation cog's periodic worker processes due invite/boost rewards; it is not a daily login grant.
- `services/event_rewards.py` is a separate spontaneous-event prize system (coins/XP/REP/item), with durable grant stores and idempotency; it is not a daily claim mechanism. Event rewards should not be surfaced as a daily bonus.
- No code or tests changed in this audit. No balances, reward records, settings, or Discord state were touched.
- Latest PR #130 head at this checkpoint: `647ee948dc4b82b603422d3859b0a0f8ce4d0d38`; PR remains Draft/open against `feat/classic-riz3-cv2`.
- CI run [48308384656](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48308384656), run #575 for this latest head: Docker build, panel build, and Docker smoke SUCCESS; full Python/PostgreSQL suite still IN_PROGRESS at last poll. Recheck before claiming latest-head CI green.
- Safety: no Production deploy, Railway operation, Discord mutation, role/channel change, merge, or PR #129 modification.
- Next: inspect the remaining economy-entry renderers and their actual callers, then compare only against confirmed approved screen copy/actions. If the approved preview does not contain a daily claim, leave it out.

## 29. Economy entry and wallet/bank renderer audit — 2026-12-09

- Reviewed `views/bank_wallet_view.py`, `services/bank_card.py`, `cogs/bank.py`, and the existing panel-factory entry architecture.
- Confirmed wallet/bank card path is a private interaction flow: wallet and bank views are rebuilt on navigation; interaction guards bind actions to the initiating guild/user. The wallet shows wallet + safe balances, history, transfer information, and bank navigation. The bank view shows level-based safe capacity, current fill, 5% deposit fee, 0% withdrawal fee, and disables deposit/withdraw when PostgreSQL prerequisites or balance/capacity conditions are not met.
- Card transactions use a quote → explicit confirmation → apply flow. The quote validates positive integer or `all`, available funds, safe capacity and deposit fee; apply rechecks quote against fresh balances, requires PG mode, uses the existing transaction methods and an operation ID, validates the committed receipt, and reports uncertain outcomes without claiming success. No financial logic was changed.
- `cogs/bank.py` legacy `/economy bank` command remains a separate interface: `status` routes to the private bank card, while `deposit` / `withdraw` retain the existing direct command handlers and storage transaction methods. Do not assume all legacy command actions have been migrated to the card.
- The wallet's visible Gift button remains feature-gated by `RIZ3_ITEM_GIFTS_SINGLE_WRITER=1`; it is disabled while the gate is off. This audit did not enable it or alter its callback.
- No runtime source or tests changed. This was a read-only renderer/transaction-path audit.
- PR #130 remains Draft/open; latest recorded head after this journal commit is `f7a2fdb4a02dee7affa89a3557feff086ed35e28`, base `feat/classic-riz3-cv2`.
- CI run [48308384656](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48308384656) (#575) still has Docker build, panel build, and Docker smoke SUCCESS; Python/PostgreSQL suite remains IN_PROGRESS. New documentation-head run [48309864587](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48309864587) (#577) has started; all jobs are IN_PROGRESS at the last poll.
- No Production deploy, Railway operation, Discord mutation, role/channel change, balance change, merge, or PR #129 modification.
- Next: continue tracing the active Shop/Wallet/Social panel callbacks into their private view factories, and verify the exact visible copy/action set before making any UI changes. Keep the wallet and bank transaction code unchanged absent a concrete approved-design mismatch.

## 30. Active panel callback trace — 2026-12-09

- Audited the active integration branch at source HEAD `178a77558e51ee2798f578fdfc3bc16e4b7016c4`.
- Traced the actual D8 `#боты` callbacks from `services/d8_panels.py` through `services/social_private_hub.py` into `services/panel_factories.py`:
  - Profile → `factory_profile` → `_build_profile_hub` → `services.profile_card.collect_profile_data`.
  - Stats → `factory_stats` → `views.profile_view.build_profile_stats_layout`.
  - Shop → `factory_shop` → `views.shop2_view.build_main_view` and the existing shop preview attachment.
  - Wallet → `factory_wallet` → `views.bank_wallet_view.build_wallet_view`; on renderer failure it uses a static balance fallback, not a public response.
  - Ticket → `factory_ticket_open` checks the configured ticket channel and current ticket-panel binding before exposing the workflow.
- `services/social_private_hub.open_private` defers ephemerally, checks invoking guild/channel plus the active panel binding and route authorization, then sends only an ephemeral factory result. It rejects unexpected kwargs and has no public-channel fallback.
- Traced the Social panel in `cogs/social_panels.py`: routes are reputation, birthdays, relationships, and Presence status. The same private dispatcher is used; relationship chooser and its active-pairs response remain owner-bound/ephemeral.
- Confirmed `services/social_panel_style.py` is used by the active D8/Social panel builders. The previously audited `services/social_economy_style.py` remains an optional style layer; no evidence in this trace establishes that its renderers replace the active wallet/shop factories.
- Confirmed the `#боты` recreation command path: `cogs/d8_panels.py` calls `publish_bots_bundle`; that iterates `profile_hub`, `shop_hub`, `ticket_hub` in order and invokes `publish_panel(..., recreate=True)`. Recreate mode verifies bot ownership before deleting the old bound message, then sends and CAS-binds a replacement. A failed slot stops the sequence and reports a partial result; the bundle does not silently reorder cards.
- Confirmed the ticket-hub artwork remains mapped to `ticket.webp`; this is separate from the functional `ticket_panel` service.
- Wallet renderer review reconfirmed that the visible `Подарок` control is disabled unless `RIZ3_ITEM_GIFTS_SINGLE_WRITER=1`. Do not enable it. Existing bank transaction and confirmation code was not changed.
- No implementation mismatch was established from the currently available approved decisions. Exact screen copy/layout still requires the authoritative 21 MB HTML preview; do not substitute an older preview or guess.
- No source code or tests changed in this stage. This is a read-only source trace plus this handoff update.
- CI for source HEAD `178a77558e51ee2798f578fdfc3bc16e4b7016c4`: run [48310027267](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48310027267) — Docker build SUCCESS, panel build SUCCESS, Docker smoke SUCCESS; Python/PostgreSQL full suite was still IN_PROGRESS at the last poll. Not fully green.
- PR #130 remains Draft/open against `feat/classic-riz3-cv2`; PR #129 remains separate and untouched.
- Safety: no Production deployment, Railway operation, Discord message publication/deletion, role/channel mutation, balance change, gameplay change, merge, or PR #129 modification.
- Next: continue a read-only trace of the remaining active entry points and user-visible labels. Make source/test changes only for mismatches grounded in the approved HTML or explicit recorded decisions. Obtain the exact source preview before final screen-by-screen sign-off.

- Handoff update commit: `44bc1a9161f7706a9feafa255cbdce90fec6fe94`. Its Actions run [48312189750](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48312189750) was QUEUED at the last poll; do not claim this documentation-head run is green.


## 31. Info / FAQ legacy-content audit — 2026-12-09

- Read-only trace of `services/info_content.py`, `services/panel_factories.py::factory_faq`, and all eight files under `content/info/`.
- The current FAQ factory enumerates the `SECTIONS` registry and links any section whose message ID exists in `info_store`. The registry currently exposes eight legacy sections in this order: Информация, Основное, Ranked Matchmaking, Турниры, Механики, Репутация, Награды, Правила. There is no dedicated FAQ section in the registry.
- Several source texts are visibly stale against the currently recorded approved decisions and active-feature audit:
  - `content/info/info.md` still positions the server as Free Fire CS 4×4 and advertises pets.
  - `content/info/mekhaniki.md` describes pets, feeding, robbery/crime and legacy mechanics.
  - `content/info/osnovnoe.md` and `content/info/nagrady.md` advertise `/daily` as a daily bonus, while the current branch audit did not find a standalone daily-login/daily-claim implementation.
  - `content/info/turniry.md` and `content/info/ranked.md` retain tournament/Ranked-first positioning, which should not be assumed to match the new social-gaming direction.
- This is a confirmed source-content mismatch, but not yet safe to rewrite: the exact approved HTML source is required to confirm the six desired Info destinations, their order, and the copy/actions. No new Profile/Social/Economy/About content should be invented from feature names alone.
- Do not assume these legacy pages are currently published: live `info_store` message IDs were not read. No Discord messages were edited or deleted.
- No source content, runtime code, tests, or live state changed in this audit. The finding is documented as a blocker for Info/FAQ sign-off.
- Next: obtain the exact `riz3_full_approved_design_preview.html`, map its Info/FAQ destinations to real active feature paths, then replace only confirmed stale public copy and add renderer/content tests. Until then, do not republish legacy content as approved.
- Safety: no Production deployment, Railway operation, Discord mutation, role/channel change, balance change, merge, or PR #129 modification.


## 32. Presence / birthdays / shop / inventory / ticket UI audit — 2026-12-09

- Presence source review confirmed the catalog-driven selector shows per-template `Используют : N` counts when supplied by the API, and the UI charges 3 REP for a non-first install while preserving free first install and free reinstall of the last installed template. Backend/PG transaction code remains authoritative; the view asks for explicit confirmation and the API must advertise `install_ops` before paid switches are enabled.
- Found one confirmed public-copy mismatch in `cogs/presence.py::StatusView._render`: the header called the entire feature “бесплатное оформление активности в Discord”, which is misleading because later switches cost 3 REP and conflicts with the approved public wording “Оформления активности в профиле”. Changed only that header to the approved neutral wording. No Presence mechanics or prices changed.
- Added `tests/test_presence_panel_copy.py` to prevent reintroducing the misleading “free” wording. Source commit: `3d5e3f2baa76a16a3783e85203e04a9098850176`; test commit: `f036a46e5a2cc3f91533a431f799051fe61b58e1`.
- Birthday card audit: `views/birthdays_view.py` calculates date boundaries in Astana timezone and displays birthday day/month only (not year); `services/social/birthdays.py` renders today/upcoming lists, limits each group to five entries, safely escapes departed members' names, and does not expose the birth year. No confirmed mismatch or code change.
- Shop audit: active main menu categories are personalization (icons/tags), color roles, Discord roles, cases, and services. `_item_source` rejects unknown categories and invalid subcategories; retired catalog items are filtered before browse results. Legacy frames/bundles/pets/wardrobe/eggs remain named only in compatibility/rejection paths or historical item-kind labels, not active main-menu categories. Do not delete legacy ownership/history records.
- Inventory audit: collection views distinguish active items and archive; archived, service, and retired items open read-only history cards. Existing history preserves legacy operation types such as gift/pet/egg/wardrobe; these labels do not activate those features. No data or inventory mutation performed.
- Ticket audit: `services/social_ticket_policy.py` allows claim/unclaim only for staff in valid states, close only for owner/staff, and reopen only for staff on closed tickets. `cogs/social_tickets.py` defers private interactions, validates panel binding, checks archive channel ACLs and staff configuration, and writes an escaped HTML transcript without remote scripts/images/links (attachments are metadata only). No confirmed policy mismatch; no ticket state changed.
- CI before this source/test change: documentation audit run [48312482227](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48312482227) completed SUCCESS. New source/test commits require their own full CI result; do not infer from the previous run.
- No live Discord state, tickets, birthday data, shop catalog, balances, or inventory records were read or changed. No Production deployment, Railway operation, merge, or PR #129 modification.

- The exact source preview `riz3_full_approved_design_preview.html` was searched by exact title and content in both the Library and conversation file surfaces on 2026-12-09; no matching file was returned. Do not claim screen-by-screen approval or invent missing Info screen content. Ask for the file only when proceeding to exact visual/copy reconciliation.
- Presence copy source/test commits: `3d5e3f2baa76a16a3783e85203e04a9098850176` and `f036a46e5a2cc3f91533a431f799051fe61b58e1`. CI run [48326297170](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48326297170): panel build and Docker build SUCCESS; Docker smoke and Python/PostgreSQL were still IN_PROGRESS at last poll. Handoff run [48326388785](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48326388785) was also still in progress at last poll.


## 33. Handoff refresh and CI completion — 2026-12-09 20:51 (Almaty)

### Verified repository state
- Repository: `Kenzhe17/tournament-draft-bot`.
- Working branch: `feat/riz3-approved-design-integration`.
- Code/test checkpoint supplied by the preceding session: `0b03f90de4d967a718d6e952f21db56951878df2`.
- Draft PR: [#130](https://github.com/Kenzhe17/tournament-draft-bot/pull/130), base `feat/classic-riz3-cv2`; still open and draft in the latest PR search result. No merge requested or performed.
- PR #129 remains a separate branch/PR; do not overwrite, close, merge, or deploy it.
- The branch handoff file previously had stale top-level HEAD metadata; this entry corrects it and records the latest verified CI evidence. The GitHub journal-refresh commit becomes the new branch HEAD; use that commit SHA from the next tool result, not the pre-refresh code SHA, when continuing.

### CI result — latest code checkpoint
- Commit `0b03f90de4d967a718d6e952f21db56951878df2` has workflow run [48326580297](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48326580297), run #596, workflow `r!z3 reconstruction checks`.
- Verified overall conclusion: **SUCCESS**.
- All four jobs completed successfully:
  - `docker-build` — SUCCESS; includes runtime import/DynamicItem/PNG smoke and FFmpeg audio/video conversion smoke.
  - `docker-smoke` — SUCCESS; feature flag OFF and ON.
  - `panel-build` — SUCCESS; Control Center build.
  - `python-and-postgres` — SUCCESS; full suite including real PostgreSQL tests.
- The earlier run [48326562510](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48326562510) was also polled and all four jobs subsequently completed SUCCESS. The commit-specific workflow lookup for `0b03f90...` returned run #596 above; use #596 as the canonical CI record for this code checkpoint.
- This CI result validates the code at `0b03f90...`; it does not validate any future code changes. The journal-only commit will receive its own workflow run if the PR workflow triggers; check it separately and do not assume it is green.

### Work completed by the preceding session (source/test commits)
- Presence public-copy correction:
  - Source: `3d5e3f2baa76a16a3783e85203e04a9098850176`.
  - Regression test: `f036a46e5a2cc3f91533a431f799051fe61b58e1`.
  - Header corrected to the approved neutral wording `Оформления активности в профиле`; removed misleading claim that the whole feature is free. First install / 3 REP subsequent switch behavior was not changed.
- Read-only audits completed and recorded in sections 27–32: wallet/bank and social navigation, REP/daily reward path, economy entry and bank renderer, active panel callback trace, Info/FAQ legacy content, Presence/birthdays/shop/inventory/ticket.
- Shop category allowlist and regression tests are already recorded in section 26 and earlier entries; retired catalog/history data was preserved.
- No new runtime source/test changes were made in the latest audit pass; only the journal was refreshed here.

### Known blockers and exact next actions
1. **Exact design reference missing:** `riz3_full_approved_design_preview.html` (about 21 MB; 39 sections, 34 active and 5 archived) was searched in both conversation and Library file surfaces on 2026-12-09 without a match. Exact screen-by-screen visual/copy verification cannot be signed off until the user reattaches this exact file. Do not substitute an older preview or invent the missing Info/FAQ copy.
2. **Info/FAQ source is stale:** `content/info/` still contains legacy Free Fire/pet/daily-reward/Ranked-first copy; the FAQ registry has eight legacy sections and no dedicated FAQ section. Do not rewrite or republish these texts until the exact preview confirms destinations, order, wording and actions. Live `info_store` message bindings were not inspected.
3. **Welcome settings:** `discord.soft_welcome` is a guild-scoped JSON setting, and the generic Control Center Settings JSON editor/API can write it. Actual live guild values and the complete intended stored schema remain unverified; retain legacy compatibility keys and do not guess IDs.
4. **Live E2E:** Discord visual/interaction E2E and live message binding checks remain outstanding. No panel publication/deletion was performed.
5. **PR #129 reconciliation:** keep its branch independent. Reconcile only exact file patches when needed; do not import the Inventory button. Keep `ticket_panel` (functional ticket service) separate from `ticket_hub` (the approved #боты card).
6. **Continue audit:** next inspect the remaining active profile/settings and Squad/Draft/Leaderboard/role entry callbacks. Read-only first; only change a renderer when the mismatch is supported by the exact HTML or a recorded explicit user decision. Add focused regression tests for any source change.
7. **After this journal commit:** record its resulting commit SHA as current branch HEAD, then check its own Actions run. CI green for `0b03f90...` must not be generalized to later commits.

### Safety confirmation
- No Production deployment, Railway operation, Discord server mutation, message publication/deletion, role/channel change, balance/inventory/ticket/relationship change, active-match change, gameplay-mechanics change, merge, or PR #129 modification was performed during this refresh.
- Item gifting remains disabled behind `RIZ3_ITEM_GIFTS_SINGLE_WRITER=1`; do not enable it.
- Do not deploy, merge PR #130, or make Discord/Railway changes without explicit owner authorization.


## 34. Profile / Squad Hub / Draft / Leaderboard callback audit — 2026-12-09

### Repository and CI checkpoint
- Audited branch: `feat/riz3-approved-design-integration`.
- HEAD before this journal update: `e2294aa76711222baa4e80e90ec89feec4295e67`; PR #130 currently points to this SHA, base `feat/classic-riz3-cv2`, open and Draft. PR metadata was checked directly; no merge or deployment.
- Journal-only commit `e2294aa...` has push workflow run [48341818528](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48341818528), run #597. At the last poll: `docker-build`, `docker-smoke`, `panel-build` SUCCESS; `python-and-postgres` IN_PROGRESS. Do not report this journal HEAD fully green until the full suite finishes.
- The earlier code checkpoint `0b03f90...` remains fully green under run [48326580297](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48326580297), all four jobs SUCCESS. This is not a substitute for CI on later commits.

### Profile rendering and detailed stats
- Read `views/profile_view.py` and `services/profile_card.py`.
- `build_profile_layout()` gathers profile data and renders a compact CV2 card: name/header, avatar thumbnail, ELO/XP and the existing profile blocks; the detailed-stats button uses `profstats:<guild_id>:<user_id>`.
- `ProfileStatsButton` is a DynamicItem and can be restored after restart. Its handler verifies the expected guild, ACKs ephemerally before network fetches, resolves the original profile subject (not the clicking user), and sends the detailed stats privately. It does not edit the original profile card.
- `services/profile_card.collect_profile_data()` has one important read-path side effect: when the subject is still a guild member and their stored stats name differs from their current Discord display name, it updates `player_stats_store` during profile rendering. It deliberately does not sync a departed user's global Discord name into the guild record. This behavior was observed, not changed; confirm whether it is intended to remain before attempting to make profile reads strictly read-only.
- Profile values are assembled from existing player stats, match history, REP, balance and inventory stores. No profile data or player record was changed during this audit.
- Exact visual comparison to the approved Profile screens is still blocked by the missing authoritative HTML preview. Do not infer missing profile controls/settings from the current renderer alone.

### Squad Hub and team flows
- Read `views/squad_hub_view.py`, `views/squad_panels.py`, `views/team_create_view.py`, and relevant `services/squad_service.py` paths.
- Public Squad Hub exposes exactly three buttons: `Моя команда`, `Найти команду`, `Создать команду`. LFG and Invitations remain in the private expanded menu, not on the public hub card.
- The public actions open private flows. Team catalog, team details, invites, LFG, applications and create flow send ephemeral views; the catalog stores filters/page state by (guild_id, user_id). Invite acceptance checks the invited user; application/join handlers recheck current team state.
- Team joining is centralized through `team_store.join_team(...)`, which is documented as the transactional authority. Post-commit panel synchronization/publication occurs after the join transaction. No team, invitation, application or roster was changed.
- `services.squad_service.restore_hub_views()` restores the persistent public Squad Hub view for a saved message binding after restart and checks saved recruitment messages. It does not auto-publish a new hub card during restoration.
- No confirmed mismatch against the explicit approved Squad Hub decisions was established. Exact copy/layout verification remains pending the original HTML.

### Draft callback safety and lifecycle
- Read `views/draft_view.py` callback and select construction.
- Draft pick flow verifies the tournament exists and is in DRAFT phase, validates the current picker by Discord user ID where available (legacy nickname fallback remains), rejects already-selected players, ACKs before slower Discord API work, then rechecks state after acquiring a per-(guild, channel) lock.
- A valid pick is persisted with `store.set(tournament)` before Discord message updates and ping housekeeping. The code records an audit event after persistence. If the draft is complete it sends a private completion response.
- No pick, tournament, captain assignment, match state or draft mechanics were changed. Existing legacy fallback behavior was not altered.

### Leaderboard callbacks
- Read `views/leaderboard_view.py`.
- The current `UniversalLeaderboardView` stores the opener's user ID and binds category switching, pagination, profile and history actions to that user. Attempts by another user are rejected ephemerally. History/profile open ephemeral views for the original opener and validate guild/member availability.
- The public leaderboard path is ELO/SR; legacy category selector remains only for non-ELO views/legacy commands. Do not add legacy categories to the approved public menu without the source preview.
- No leaderboard records or player stats were changed.

### Follow-up observations / unresolved
1. Profile rendering currently syncs a member's changed Discord display name into player stats. This is a deliberate-looking behavior but it means profile rendering is not completely read-only. Decide only with explicit owner/design confirmation; do not silently remove it.
2. The canonical Social panel publisher in `cogs/social_panels.py::publish_panel` edits an existing bound message in place when it still exists. The #боты bundle separately uses its confirmed recreate flow. The user's delete-and-recreate preference is confirmed for the #боты cards; do not broaden it to every independent panel without confirmation. No Social panel was edited or published.
3. The role catalog and fail-closed assignment policy were audited earlier (sections 25/32), but the exact role-selection UI entry/callback file was not located in this pass. Continue locating the active role UI and trace its caller before claiming full role-screen sign-off.
4. The authoritative `riz3_full_approved_design_preview.html` remains unavailable in the current conversation/Library search. Exact 39-screen reconciliation, especially Info/FAQ and profile settings copy, is still blocked.
5. Next recommended pass: locate and trace the active role-selection UI and profile settings entry points, then inspect remaining active panel publish/recovery paths. Read-only first; no Discord live checks or publishing without explicit authorization.

### Safety
- This stage was a source/metadata audit only. No source runtime files, tests, user data, teams, drafts, leaderboards, roles, channels, Discord messages, balances, tickets, or inventories were changed.
- No Production deployment, Railway operation, merge, PR #129 modification, or gifting activation. Keep `RIZ3_ITEM_GIFTS_SINGLE_WRITER=1` gate closed.
- Do not merge PR #130 or deploy until the authoritative preview is available, exact screen review is complete, and the final code-head CI is fully green.


## 35. Journal checkpoint and outstanding CI — 2026-12-09

- This handoff metadata refresh was committed as `fb343c8c2aff47776df6a8992841144d220846f1`; PR #130 was verified open, Draft, base `feat/classic-riz3-cv2`, with its head pointing to this journal commit at the time of the check.
- The preceding audit commit is `58c22b25457f9c3cd0b3335bcd28c73ee1ddec2b`; section 34 records the audit scope and findings.
- Push workflow run [48341818528](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48341818528) (#597), associated with the earlier journal commit `e2294aa...`, was re-polled: Docker build, Docker smoke, and panel build SUCCESS; Python/PostgreSQL full suite remained IN_PROGRESS. This run is not for the latest `fb343c8...` commit and must not be represented as its validation.
- A commit-specific push-run lookup for `fb343c8...` returned no run at the time of checking. The latest journal commit therefore has no verified CI result yet. Recheck Actions for the current PR head before reporting it green.
- The next continuation should begin by fetching current PR #130 metadata and polling any run for its exact head SHA, then continue the role-selection/profile-settings audit from section 34. Do not use the stale head SHA embedded in the PR description; the PR metadata is authoritative.
- No runtime source/test changes, Discord actions, Railway operations, Production deployment, merge, or PR #129 changes occurred in this journal checkpoint.


## 36. Role-selection UI and profile-settings entry audit — 2026-12-09

### Verified branch and CI
- Working branch: `feat/riz3-approved-design-integration`; PR #130 remains open/Draft with base `feat/classic-riz3-cv2`.
- Audited source HEAD: `5541813d1a284f0de2abcd43bbe8b0bcbde61f8c`.
- Both workflows are now confirmed successful for this exact HEAD:
  - Push run [48343183684](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48343183684): all four jobs SUCCESS, including `python-and-postgres` full suite.
  - PR run [48343199349](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48343199349): all four jobs SUCCESS, including `python-and-postgres` full suite.
- This verifies the current source/test checkpoint at `5541813...`; a subsequent journal-only commit still needs its own CI check.

### Role-selection entry and callbacks
- Located the active role UI path:
  - `services/d8_panels.py::build_roles_view` builds the persistent role panel for the canonical `roles` slot.
  - `cogs/d8_panels.py::D8PanelsCog.cog_load` registers `services.role_selects.RoleSelectItem` as a DynamicItem; role controls survive restart through stateless custom IDs `rz3:roles:<guild_id>:<kind>`.
  - The four kinds are regular color, booster color, notification multi-select, and gender.
- The builder uses only catalog entries marked `self_assign` and only when a role ID is configured in guild-scoped `discord.role_map` (with the documented environment fallback). No IDs are guessed.
- Catalog regression test confirms 29 entries: 15 regular colors, 5 booster colors, 3 notification roles, 6 functional roles. Functional admin-assigned roles are excluded from self-service selectors; gender roles are the only self-assign functional entries included by the builder.
- Fail-closed behavior observed:
  - With no configured regular color options, the panel remains frozen/disabled.
  - Booster selector appears only when the configured booster role exists in the guild and booster options have mapped IDs.
  - Each interaction validates guild ID, current canonical `roles` panel binding, current member, catalog key/group, and selection cardinality.
  - Assignment services re-read the role map and check self-assign policy, booster membership, bot Manage Roles permission, role existence and hierarchy before assignment. Responses are ephemeral.
- No live `discord.role_map`, emoji map, guild role state, or panel binding was read. No roles were assigned/removed and no panel was published.

### Profile settings entry and mutation path
- Active entry is `services.panel_factories.factory_profile` → `_build_profile_hub`; the private hub dispatcher checks guild/channel binding and route authorization before building the ephemeral response.
- The profile card's navigation selector opens a private Settings tab. The tab exposes Description and Birthday controls; both callbacks check that the interacting user is the profile owner before opening their modal.
- Modal submissions call `services.profile_settings.set_description` / `set_birthday`:
  - Description is required and capped at 256 characters.
  - Birthday accepts `ДД.ММ.ГГГГ` or ISO `YYYY-MM-DD`; `-`, em dash, `none`, or `нет` clears it.
  - Each field has a seven-day cooldown (bot owner exempt); public profile date formatting omits the birth year.
  - Writes update the existing player-stats store and then mark the JSON cooldown store.
- `services.social_profile_settings.py` is a separate opt-in adapter with stricter scope/submit contracts; no active call from the canonical profile factory was identified in this audit. Do not assume it is the live path or wire it in without a deliberate migration.
- Hardening observation, not changed: the active `profile_settings` cooldown check, stats write, and `mark_changed` are separate operations without a per-field atomic reservation. Concurrent submissions could race the seven-day check. Assess whether this warrants a single-writer/transaction change before modifying it; preserve the existing profile store and command compatibility.
- No profile data, descriptions, birthdays, cooldown timestamps, or player records were changed.

### Remaining work
1. Continue auditing remaining active panel publication/recovery paths, keeping the confirmed delete-and-recreate rule scoped to the `#боты` bundle unless the approved design explicitly extends it.
2. Exact screen/copy reconciliation remains blocked by the missing authoritative `riz3_full_approved_design_preview.html`; do not invent Info/FAQ or profile-setting visual details.
3. Before any live rollout, validate the actual guild role map and panel bindings only with explicit authorization, then perform Discord visual/interaction E2E separately.
4. After this journal commit, fetch PR #130 metadata again and check CI against its resulting exact HEAD.

### Safety confirmation
- This stage was read-only source/metadata review plus this handoff update. No Production deployment, Railway operation, Discord mutation/publication, role/channel change, balance/inventory/ticket/team/draft/leaderboard/profile-data change, merge, PR #129 change, or gifting activation occurred.


## 37. Persistent panel publication and restart-recovery audit — 2026-12-09

### D8 panel lifecycle
- Read `cogs/d8_panels.py`, `services/d8_panels.py`, and `storage/ui_bindings_store.py`.
- Startup behavior is restore-only:
  - D8 cog installs the binding schema and registers persistent views for active saved bindings.
  - `info`, `roles`, `profile_hub`, `shop_hub`, and `ticket_hub` rebuild their current views and register them; this does not send messages.
  - ORG uses its dedicated persistent view restoration; `ticket_panel` is registered by TicketService; ratings use their DynamicItem dispatcher.
- Explicit `/d8panel` is the publication entry point. Ordinary slots update the existing bot-owned message in place when the saved binding still points to the configured channel. Missing messages are republished. Foreign messages are not edited.
- The special `/d8panel bots` path invokes `publish_bots_bundle` in the required Profile → Shop → Ticket order and sets `recreate=True` for each slot. Each replacement view is built before the old message is deleted; deletion is restricted to a verified bot-owned message. The new message is sent and bound with compare-and-swap generation control. A non-published status stops the sequence and returns a partial status. An exception (for example, a send failure) propagates to the command handler, which reports an error; retry can continue from the saved per-slot bindings.
- After all three cards are rebound, an already-existing Info panel is refreshed with the newly verified Ticket deep link; a missing Info panel is not created as a side effect.
- The explicit #боты recreate workflow therefore matches the user's delete-and-recreate requirement. Do not apply it to unrelated panels by default.

### Social panel lifecycle
- Read `cogs/social_panels.py`.
- Startup registers the persistent view for an active binding only; no automatic publication.
- Explicit `/socialpanel` updates the existing bot-owned message in place when the active binding and configured channel match. If the saved message was deleted, it publishes a replacement and CAS-binds it. A foreign message is not edited.
- Social publisher has no recreate flag. This remains unchanged because the confirmed delete-and-recreate requirement is scoped to the #боты bundle; no Social panel was published or edited.
- Route migration to a different channel can leave the old message behind when a new message is bound; this is a cleanup consideration, not authorization to delete an old message without a defined migration policy.

### Binding registry and recovery guarantees
- `ui_bindings_store` uses one authoritative PostgreSQL row per (guild, slot), with a monotonically increasing generation and active flag.
- `bind` uses expected-generation compare-and-swap; stale concurrent publishers receive `BindingConflict`. Publishers delete their newly sent orphan message on binding conflict/error.
- `deactivate` retains a tombstone and increments generation, preventing a stale publisher from rebinding with generation zero.
- Recovery uses the saved message/channel/generation; it does not infer channel IDs from names or publish replacement messages during startup.
- No live binding rows, guild messages, channel routes, or Discord server state were read. All conclusions above are from source code.

### Risks / next checks
1. D8 #боты replacement intentionally deletes the old verified card before sending/binding the replacement. If the send fails, the saved binding may temporarily point to the deleted message; a retry should republish, but the channel can be missing that card until retry. Preserve the user's recreate preference; consider a recovery test for this failure window rather than silently switching to edit-in-place.
2. Route migration for non-bundle D8/Social panels may leave an old message orphaned. Define an explicit cleanup policy before changing this behavior.
3. Exact visual/copy validation still requires the authoritative `riz3_full_approved_design_preview.html`. No production/Discord E2E was run.

### Safety confirmation
- Read-only source review plus this journal update only. No Production deployment, Railway operation, Discord message publication/deletion/edit, role/channel mutation, balance/profile/team/draft/leaderboard/ticket/inventory change, merge, PR #129 modification, or gifting activation.


## 38. Recreate retry regression coverage — 2026-12-09

- Added `test_recreate_recovers_after_old_card_deleted_but_send_fails` to `tests/test_d8_panels.py`.
- The test simulates the exact #боты recreate failure window: a verified old bot-owned message is deleted, the replacement send fails, the old CAS binding remains at generation 1, and a subsequent retry sees the old message as missing, sends a replacement, and advances the binding to generation 2.
- Test commit: `2529fa271ae2c176d69de6bd64018bfd9f8e7157`.
- No production/runtime source changed; no panel was published or deleted. This is regression coverage for the existing recovery behavior.
- CI for `2529fa2...`: no push or pull_request workflow run was returned at the time of this entry. Do not claim the new test passed until a run for this exact commit completes successfully.
- Clarified section 37: a returned non-published status yields a partial bundle result; an exception is caught by the slash-command handler and reported as an error. Both cases can be retried from per-slot bindings.
- Current branch HEAD at this entry: `2529fa271ae2c176d69de6bd64018bfd9f8e7157`; fetch PR #130 metadata before any further update.
- Safety: no Production deployment, Railway operation, Discord mutation/publication, role/channel change, user data/economy/match/ticket/inventory change, merge, PR #129 change, or gifting activation.


## 39. Info-center safe update and duplicate prevention — 2026-12-09

### Finding
- Read `cogs/info.py::InfoCog._sync_section`.
- Previous behavior attempted `msg.edit()` on any message ID in the Info store without checking message author. If edit failed for a reason other than `NotFound` (e.g. missing permissions/transient API error), code fell through and sent a replacement, potentially leaving the original message in place and creating a duplicate.
- This conflicted with the function's own no-duplicate expectation and lacked the bot-ownership guard used by the D8 publisher.

### Change
- `cogs/info.py` now verifies the fetched message author matches the current bot user before editing. If bot identity is unavailable or author differs, it fails closed and does not send a replacement.
- A replacement is sent only when the stored message is confirmed missing via `discord.NotFound`.
- Fetch errors and edit errors now return an explicit failure status and do not send a second message.
- If the edit succeeds but updating the stored version fails, it reports that metadata was not saved and does not send another message.
- This is safety hardening of the existing Info publisher; no layout, content, channel routing, or update-in-place policy was changed.

### Regression tests
- Added three async tests in `tests/test_info_center.py`:
  1. foreign saved message is neither edited nor replaced;
  2. edit error does not create a duplicate;
  3. confirmed `NotFound` permits republishing and storing the new message ID.
- Source commit: `61e7fdd8d822588fbec00f4739ec0c711cc2d7f7`.
- Test commit: `adba56d64fc60ec4255e12489832e05195b2011c`.
- CI for exact test HEAD `adba56d...`: no workflow run returned at the time of this journal update. Tests are added but not yet verified by CI; do not claim they passed.

### Safety confirmation
- No Info messages were read from Discord, edited, deleted, or published. No channel/role/config changes, profile/economy/game/ticket data changes, Production deploy, Railway operation, merge, PR #129 changes, or gifting activation.


## 40. Organizer panel duplicate-prevention hardening — 2026-12-09

### Finding
- Continued panel lifecycle review at `services/d8_panels.py::_publish_org`.
- When an active `org` binding pointed to the current channel, fetch/edit exceptions were caught together and the function proceeded to send a replacement. A transient fetch or edit failure could therefore create a duplicate while the original card remained.
- The publisher already compared author ID before editing when fetch succeeded, but a foreign message did not produce an explicit refusal status.

### Change
- Existing message fetch:
  - `discord.NotFound` permits recovery by sending a replacement.
  - Any other fetch error returns `old_message_unverified` and does not send.
- Existing message author must match the current bot user; missing bot identity or foreign author returns `foreign_message` without edit/send.
- Edit:
  - success returns `updated`;
  - `discord.NotFound` between fetch and edit permits safe replacement;
  - other errors return `update_failed` and do not send a duplicate.
- No changes to ORG role assignment, eligibility, state format, panel layout, or route migration behavior.

### Regression coverage
- Added parameterized coverage for foreign message, fetch error, and edit error; all assert that no replacement send occurs.
- Source commit: `6286c200ce1aecee3f8abe860071d37b589fb0fa`.
- Test commit: `ec8360edcff5cae25269f5655cd96bce3f0373da`.
- CI run #621 [48358880375](https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48358880375) was in progress when this entry was written. Do not claim the new ORG tests passed until the exact commit's full suite completes.

### Safety confirmation
- No ORG slots/roles were assigned or removed; no panel was published, edited, or deleted in Discord. No channel/config/profile/economy/team/ticket/game changes, Production deployment, Railway operation, merge, PR #129 change, or gifting activation.


## 41. Social panel publisher cross-check — 2026-12-09

- Read `cogs/social_panels.py::publish_panel` after the Info/ORG hardening.
- The Social publisher already follows the safer pattern:
  - verifies the saved message author against the bot user before editing;
  - returns `foreign_message` for a foreign author;
  - only republishes after `discord.NotFound`;
  - lets other fetch/edit failures propagate instead of silently sending a duplicate;
  - binds replacements with expected-generation CAS and deletes its own orphan on binding conflict.
- No source change required for this publisher.
- Startup only registers the view for an active saved binding; it does not auto-publish.
- The current Social panel's update-in-place behavior remains unchanged. The confirmed delete-and-recreate requirement remains scoped to the #боты bundle.
- Read-only review only; no Discord message or binding was accessed/changed.


## 42. Welcome-card active route cross-check — 2026-12-09

- Traced `bot.py::on_member_join` → `services.welcome_card.send_welcome_message`.
- For guilds with valid guild-scoped `discord.soft_welcome` config, the active renderer is `build_soft_welcome_view`:
  - approved copy `welcome to r!z3, enjoy your stay!`;
  - member mention and live `guild.member_count` (no extra +1);
  - member avatar thumbnail with guild-icon fallback;
  - compact rules/roles lines and optional same-guild Social/Chat links;
  - no large welcome banner.
- Channel IDs are validated/resolved within the joining guild; route mismatch causes a fail-closed skip. The feature flag `feature.welcome_enabled` remains required.
- If the soft config is absent, the legacy welcome renderer remains as fallback. Do not rewrite legacy configuration keys without a migration.
- Existing `tests/test_welcome_layout.py` cover approved copy, member count, thumbnail fallback, same-guild links, and active soft-welcome send path.
- Read-only audit; no member joined/tested and no welcome message or configuration changed.


## 43. Access rotation panel lifecycle cross-check — 2026-12-09

- Read cogs/access.py, views/access_panel.py, services/access_rotation.py, and tests/test_access_panel_banner.py.
- Existing publisher uses a per-guild in-process lock plus PostgreSQL advisory mutex when available.
- It resolves only the configured/pinned channel; it does not create channels or choose a channel by name.
- If a saved message is confirmed missing, it searches the pinned channel for an existing panel before sending. An incomplete search fails closed and does not send a possible duplicate.
- Fetch/edit permission and HTTP errors stop the publish attempt; 429 retry waits for the full retry-after interval.
- Existing tests cover initial publish, edit without duplicate, missing banner restoration, deleted-message recovery, and persistent button custom IDs.
- No source change required from this review. Visual question remains: the Access panel currently includes access_rotation_banner.png in a MediaGallery; exact approved HTML must decide whether this large banner is intended or should be compacted. Do not change it based on assumptions.
- Read-only review; no access role, queue, exemption, panel message, or Discord configuration was changed.

## 44. Ratings and leaderboard restart/interaction cross-check — 2026-12-09

- Read services/ratings_board.py, cogs/d8_panels.py, views/leaderboard_view.py, views/rating_history_view.py, and tests/test_leaderboard_view.py.
- Weekly ratings use three distinct real sources: positive REP transactions, voice daily seconds, and batched message activity. Pagination/help controls use stateless DynamicItem custom IDs and are registered during D8 cog startup.
- Each rating interaction verifies the current panel binding through panel_binding_guard; invalid/stale bindings fail closed. The exact rating thumbnail attachment is retained across message edits or restored from the matching asset.
- Legacy personal leaderboard is an owner-bound interaction; category switching and page controls reject other users. ELO/SR history is delivered ephemerally and uses saved match history plus the current player aggregates.
- Existing tests cover page interactions, owner rejection, category switching, rank consistency/tie-breaks, ELO/SR reconstruction, and approved ELO action labels.
- No source change required from this cross-check. The info copy for voice and message ratings still says AFK/spam/technical-channel exclusion rules need approval; confirm these rules against the exact design/owner policy before presenting them as final.
- Read-only review; no rating data, leaderboard messages, or panel bindings were changed.

## 45. Ticket persistent-view recovery after gateway READY — 2026-12-09

### Finding
- bot.py setup_hook loads extensions before the first Discord gateway READY event.
- SocialTicketsCog.cog_load previously iterated bot.guilds only. At that lifecycle point the guild cache may still be empty, so the active ticket_panel binding could exist in PostgreSQL while the TicketService persistent views were never registered after a process restart.
- This was a restart-recovery gap: no message publication was needed, but ticket buttons could be undispatchable until /d8panel ticket_panel was manually run again.

### Change
- Added SocialTicketsCog.on_ready, which iterates the now-populated guild cache and calls the existing idempotent ensure_service for each guild.
- Kept the existing cog_load path for extensions loaded after READY; ensure_service remains the single gate and returns exists for already registered services.
- The READY listener only restores the in-memory service and persistent views from verified runtime configuration and the active ticket_panel binding. It does not publish messages, create channels, alter roles, or migrate tickets.
- Added tests/test_social_tickets_lifecycle.py to simulate empty guild cache during cog_load, then a populated cache on READY and repeated READY/reconnect calls.

### Commits and verification
- Source commit: d43e681d1d3661f6e983549ac4130c986ce45cbc.
- Regression test commit / current code HEAD at this entry: 3178be31cb6f81f8da85408dfa8ebeb8879a2e39.
- New workflow run for this exact test commit had not yet appeared when checked. CI status is pending/not available; do not claim the new lifecycle test passed until a workflow for this commit completes.
- Earlier workflow #621 https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48358880375 remains in progress on its Python/PostgreSQL full-suite job; the three other jobs are successful.

### Safety confirmation
- No TicketService was activated against a live guild in this tool flow; no ticket, channel, message, role, or transcript was created/changed.
- No Production deployment, Railway operation, Discord server mutation, merge, PR #129 change, economy/game/match change, or item-gifting activation.


## 46. CI result for source/test checkpoint ec8360e — 2026-12-09

- Workflow run #621: https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48358880375
- Exact source/test checkpoint: ec8360edcff5cae25269f5655cd96bce3f0373da.
- Final result: all four jobs SUCCESS:
  - python-and-postgres — SUCCESS; full suite: 4,391 passed, 39 warnings, 0 failures.
  - panel-build — SUCCESS.
  - docker-smoke — SUCCESS (feature flag OFF and ON).
  - docker-build — SUCCESS (runtime/import/render and FFmpeg smoke).
- This closes the pending CI check described in section 40. It does not validate later commits d43e681 / 3178be3 or the journal-only update; their own workflows must complete before claiming CI green for the current branch head.
- New runs for the ticket lifecycle fix are active: #629/#630 for source commit d43e681 and #631/#632 for test commit 3178be3. At this entry, #632 is in progress; no final result yet.
- Current PR #130 remains open and Draft; base remains feat/classic-riz3-cv2. No merge or deploy.


## 47. D8 and Social persistent panel recovery after gateway READY — 2026-12-09

### Finding
- Reviewed bot.py setup_hook and the lifecycle methods in cogs/d8_panels.py and cogs/social_panels.py.
- Both extensions are loaded from setup_hook before the first gateway READY event.
- Their previous cog_load methods iterated bot.guilds only. Because the guild cache can be empty before READY, persistent views for active D8 slots (Info, Roles, Profile Hub, Shop Hub, Ticket Hub, Organizer) and the Social panel could remain unregistered after process restart.
- TicketService had the same lifecycle gap; its separate READY restoration was added in section 45.

### Changes
- cogs/d8_panels.py now runs _register_guild_views for cached guilds from on_ready as well as cog_load.
- D8 registration tracks (guild_id, slot, binding generation, message_id), so repeated READY/reconnect events do not add the same view twice. A new binding generation/message gets a fresh registration. Failed or unavailable view builds are not marked as registered, allowing retry.
- cogs/social_panels.py now centralizes active-binding restoration in _restore_bound_views, called from both cog_load and on_ready.
- Social restoration tracks guild/channel/message/generation and skips duplicate add_view calls on reconnect. Failed registrations remain retryable.
- These listeners only restore in-memory dispatchers from active saved bindings. They do not publish, edit, delete, or migrate Discord messages.

### Regression tests
- Added tests/test_panel_view_lifecycle.py:
  1. D8 cog_load with an empty guild cache, followed by READY restoration;
  2. repeated READY does not duplicate the same D8 view;
  3. Social cog_load with an empty guild cache, followed by READY restoration;
  4. repeated READY does not duplicate the same Social view;
  5. a new Social binding generation/message is registered.
- Source commits:
  - D8: 6185f2cc4481f44bfb65fa87fd80bbc48c972031.
  - Social: 9b401c895e4da721cf3f3e498bcd72bac47c8563.
- Test commit / code HEAD at this entry: d4117a9f8af4e9fc2b14816bffe47519969333b7.
- CI for these changes is pending: push run #641 https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48362404211 is queued at this entry; earlier runs #637/#638 are validating the D8 source commit. Do not claim the new lifecycle tests passed until the exact test-head workflow completes.
- Ticket lifecycle runs #631/#632 remain in progress; see section 45. The earlier #621 run for ec8360e completed successfully as recorded in section 46.

### Safety confirmation
- No Discord persistent messages were fetched, edited, deleted, or published. No roles, channels, settings, bindings, ticket rows, economy, matches, or game data were changed.
- No Production deployment, Railway operation, merge, PR #129 change, or item-gifting activation.


## 48. Access panel readiness retry after transient publisher failure — 2026-12-09

### Finding
- Reviewed AccessCog.rotation_loop and its before_loop restart catch-up path.
- Both paths previously called ensure_panel(guild) and then unconditionally added guild.id to _panel_ready, even when ensure_panel returned False.
- ensure_panel returns False for unresolved channel, failed fetch/edit/send, permission/API errors, or lock contention. Marking the guild ready after False suppressed subsequent scheduler retries for the lifetime of the process.

### Change
- Added AccessCog._ensure_panel_ready(guild), which memoizes readiness only after ensure_panel returns True.
- Both normal scheduler ticks and restart catch-up now use the same helper. Failed attempts remain retryable on the next tick/restart; successful attempts are memoized.
- Added tests/test_access_panel_retry.py covering False -> retry -> True -> memoized success.
- No panel layout, channel routing, access role, rotation decision, queue, exemption, or panel message behavior changed.

### Commits and CI
- Source commit: 299b00a983d9af36225e52833f202ed7cbc5dc92.
- Regression test / code checkpoint: 4213fd651ec48081314bf0076e8b9a3e211e549a.
- CI for this checkpoint has not yet been checked at this entry; do not claim the test passed until the exact workflow completes.
- The D8/Social lifecycle checkpoint d4117a9f8af4e9fc2b14816bffe47519969333b7 and its workflow runs #641/#642 were still in progress/queued at the time of the previous check.

### Safety confirmation
- No live guild panel, role, queue, exemption, message, or configuration was touched.
- No Production deployment, Railway operation, merge, PR #129 change, economy/game/match change, or item-gifting activation.



## 49. Access rotation CI failure triage and fixture correction — 2026-12-10

### CI finding
- Workflow #646: https://github.com/Kenzhe17/tournament-draft-bot/actions/runs/48364323275
- Exact tested commit: 4213fd651ec48081314bf0076e8b9a3e211e549a.
- Three jobs passed: panel-build, docker-smoke, docker-build.
- python-and-postgres ran 4,394 passed and 1 failed. The only failure was the pre-existing focused test `tests/test_access_rotation.py::test_rotation_loop_skips_disallowed_guilds`, which used a minimal fake cog with no `_ensure_panel_ready` method after the scheduler was refactored to call that helper. The failure was a test-fixture mismatch, not a product/runtime failure. The dedicated helper behavior is independently covered by `tests/test_access_panel_retry.py`.
- Ticket lifecycle workflow #631 (run 48361812407), D8/Social lifecycle workflow #641 (run 48362404211), and its paired run #642 (run 48362420992) completed with all four jobs SUCCESS.

### Correction
- Updated the rotation-loop test fake to implement a successful no-op `_ensure_panel_ready`. This keeps that test scoped to its stated purpose—skipping disallowed guilds—while the separate Access retry test validates failure/retry/memoization.
- Test-fixture correction commit: cec531f8cd9d94017b0361d55ac12452c6a24489.
- New CI for this correction must complete before claiming the branch is green.

### Safety confirmation
- Test-only change. No production source, guild, panel, role, queue, exemption, message, database, or runtime configuration was changed.
- PR #130 remains Draft; no merge, deploy, Railway operation, Discord mutation, PR #129 change, or item-gifting activation.


## 50. Voice Control startup reconciliation retry — 2026-12-10

### Finding
- Read cogs/voice_control.py and services/voice_control.py startup lifecycle.
- The cog set `_startup_done = True` before awaiting `vc.startup_reconcile`. If the top-level reconcile raised (for example, a transient database/Discord failure in the initial overwrite reconciliation), the listener logged the error but permanently suppressed retries on subsequent READY/reconnect events.
- The persistent public card view itself is registered globally in cog_load with a static custom ID and does not depend on the guild cache; no READY view-registration gap was found there.

### Change and regression test
- Moved the `_startup_done` assignment until after startup_reconcile returns successfully. On exception, the listener now logs and returns without marking startup complete, allowing a later READY event to retry. Public-card refresh is queued only after successful reconciliation.
- Added `tests/test_voice_control.py::test_voice_control_startup_reconcile_retries_after_failure`: first attempt raises, second succeeds, and subsequent READY remains idempotent.
- Source commit: f306d520102935f694d65fa671e0d8997b59adce.
- Test commit: 76e1dab9833b9f5c429ba328b0d484b9c2c6a064.
- CI for this change is pending; do not claim it passed until a workflow for the exact test commit completes.

### Safety confirmation
- No voice-channel mode, restriction, overwrite, Discord message, role, guild setting, or user state was modified. This is startup retry behavior only.
- No Production deployment, Railway operation, live Discord mutation, merge, PR #129 change, economy/game/match change, or item-gifting activation.


## 51. Matchmaking queue recovery waits for gateway READY — 2026-12-10

### Finding
- Reviewed additional startup paths after the D8/Social/Ticket lifecycle fixes.
- MMCog.cog_load starts _recover_queues as a background task from setup_hook, before Discord gateway READY. The recovery task previously relied on a fixed 10-second sleep before registering persistent queue views and updating saved queue panels. If gateway readiness took longer, the timer could expire while guild/channel cache was unavailable; per-view registration errors were logged and the one-shot recovery then continued without a lifecycle retry.

### Change and regression test
- _recover_queues now awaits bot.wait_until_ready() before the existing 10-second settling delay and the queue recovery pass.
- Added tests/test_mm_recovery_lifecycle.py to verify READY is awaited before the delay/recovery.
- Source commit: 775172ae1dedf3c2db8c3a1cd18d6be0a2890c3f.
- Test commit: 43744e7869ce330158ecc01b452e20f76278c5e9.
- CI for this change is pending; do not claim it passed until the exact test-head workflow completes.

### Safety confirmation
- This changes only the startup gate for existing saved matchmaking queue recovery. No match, queue, player, channel, panel message, or tournament state was changed during the audit.
- No Production deployment, Railway operation, live Discord mutation, merge, PR #129 change, economy/game rule change, or item-gifting activation.


### Section 52/53 follow-up — exception handling and comment cleanup
- Kept Quiz Time's READY wait inside its existing recovery `try` so readiness failures are logged through the established recovery error path rather than escaping the detached startup task.
- Clarified the Matchmaking cog-load comment: FREE-slot Discord overwrites are now intentionally applied from the READY-gated recovery pass.
- Follow-up source commits: `98e9379b6218a44461dc9786b20e7ce2f79ad564` (MM comment), `6404a149719936d826f967c59eb82c13ab9727a0` (Quiz Time exception handling).
- The original tests remain unchanged; CI must validate the final PR head, not only the earlier test commits.


## 54. Matchmaking sweeper waits for gateway READY — 2026-12-10

### Finding
- The queue recovery pass and FREE-slot overwrite reconciliation now wait for READY (sections 51 and 53), but the separate recurring `_match_sweeper` also starts from `cog_load`.
- Its first 10-second tick could attempt to start waiting matches or update queue cards before guild/channel cache population. Unlike one-shot recovery, it retries periodically, but the early pass was unnecessary and could emit transient errors.

### Change and regression test
- `_match_sweeper` now awaits `bot.wait_until_ready()` once before entering its recurring loop.
- Extended `tests/test_mm_recovery_lifecycle.py` with a cancellation-driven test verifying READY precedes the first 10-second tick.
- Source commit: 7aec1b5bcb7cee7dd99307e055c6abbfb6aa4b1e.
- Test commit: 8942b1420b717c1309ca721a40eb7437c23e9798.
- CI pending for the final branch head.

### Safety
- No match start, queue state, channel allocation, player, tournament, or Discord message was changed by this review. The existing sweeper still runs with the same 10-second cadence after READY.
- No Production/Railway/Discord live operation, merge, PR #129 change, or item-gifting activation.


### Section 54 follow-up — serialize first sweeper pass
- Added an explicit dependency: after READY, the recurring matchmaking sweeper awaits the one-shot `_queue_recovery_task` before its first 10-second cycle. This prevents a waiting match from starting concurrently with the initial FREE-slot permission and queue-panel reconciliation.
- Extended the lifecycle test to assert READY → initial recovery complete → first sweeper tick.
- Follow-up source commit: `0baef7e6a301143cf730b6970e6b2200c47c0a0b`.
- Follow-up test commit: `cb3beffaf9922c80a4394a81c7820f4c875e5728`.
- CI pending for this final test head.


## 55. Quiz Time watchdog waits for gateway READY — 2026-12-10

### Finding
- The startup recovery path already waits for bot.wait_until_ready() before emergency restriction/AutoMod cleanup, but the separate periodic _watchdog_loop starts immediately from cog_load.
- Its first 60-second pass can release overdue channel restrictions and delete orphaned Quiz Time AutoMod rules. If gateway startup takes longer than that, the first pass can run before guild/channel caches are ready. Later passes retry, but the early pass is avoidable and can create transient false skips.

### Change and regression test
- _watchdog_loop now awaits self.bot.wait_until_ready() once before entering its existing 60-second loop.
- Added tests/test_quiz_time_recovery_lifecycle.py::test_quiz_watchdog_waits_for_gateway_before_first_sweep, asserting READY precedes the first 60-second sweep.
- Source commit: f4a06474f77eee0497c4ec8b501059f0966c1e73.
- Test commit / current branch HEAD: e9615fb26878f09118a952feaa8434cb71a87f10.
- CI for this exact head is not yet confirmed; do not report it green until all four workflow jobs complete successfully.

### Safety
- No Quiz Time session, reward, restriction, AutoMod rule, Discord message, or live guild state was changed by this code review.
- No Production/Railway operation, Discord live mutation, merge, PR #129 change, economy/game/match state change, or item-gifting activation.


## 56. Voice Control timer sweep waits for gateway READY — 2026-12-10

### Finding
- VoiceControlCog starts _sweep_loop from cog_load, before gateway READY. The loop's first 20-second pass calls vc.sweep_timers, which may release Discord voice restrictions and reconcile pending_apply/pending_release rows.
- If gateway startup takes longer than 20 seconds, the first pass could run while guild/member caches are not ready. Later passes retry, but an early claim/reconciliation attempt is unnecessary and can delay recovery when Discord state is not yet resolvable.

### Change and regression test
- _sweep_loop now awaits bot.wait_until_ready() before its existing 20-second periodic loop.
- Added tests/test_voice_control.py::test_voice_control_sweep_waits_for_gateway_ready, asserting READY precedes the first timer tick.
- Source commit: 86d3494613ede9aad68dc2efec1c43dc4cfb7bff.
- Test commit: ef445e072c5fb373266f186f5e194d68c5b7ef9b.
- CI for the final branch head must complete all four workflow jobs before this change is called validated.

### Safety
- No Voice Control restriction, timer, channel overwrite, Discord message, role, or live guild state was changed by this audit.
- No Production/Railway operation, Discord live mutation, merge, PR #129 change, economy/game/match state change, or item-gifting activation.


## 57. Cross-cog startup lifecycle audit checkpoint — 2026-12-10

### Read-only findings
- Access rotation scheduler and restart catch-up already wait for gateway READY in the loop before-hook.
- D8 message-activity flush loop already waits for READY; D8 and Social persistent views are restored again from on_ready with idempotent binding guards.
- Social Ticket service/view setup has its own on_ready recovery path.
- Presence Tracker heartbeat waits for READY; its initial cog_load mark is DB-only, while member seeding occurs from on_ready/on_resumed.
- Paid-game recovery waits for READY before its first recovery tick.
- Presence REP operation recovery is PostgreSQL-only and does not access guild/channel caches.
- Ultimatum active tournament resume is invoked from bot on_ready, not from cog_load.
- Matchmaking recovery/sweeper and Quiz Time session recovery/watchdog now have explicit READY gates; Voice Control timer sweep now also waits for READY.

### Result
- No additional code change was justified in the reviewed paths. Avoid adding redundant READY waits to DB-only work or duplicating existing on_ready/before_loop recovery.
- This is a source review only; no runtime Discord, database, match, economy, role, or channel state was inspected or mutated.
