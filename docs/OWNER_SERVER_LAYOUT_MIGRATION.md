# r!z3 Soft — owner-approved migration (2026-12-07)

Authoritative target: [owner_server_layout_manifest.json](owner_server_layout_manifest.json), approved role assets and names in assets/roles/catalog.json. The owner supplied updated channel/role IDs on 7 Dec; the 1 Dec export is historical, not a current production snapshot. This supersedes the earlier rename-only design. No automatic startup mutation.

## Scope
- About, social, arena, private, voice, separate good night, staff, journal, backstage. Preserve invitation voice, dynamic voice rooms, hidden MM, IDs and effective ACLs of retained objects.
- Create fresh read-only card channels social_panel and bot_panel in social. Trash (1551167853741219880) remains for slash commands. Do not reuse legacy reputation (1570352606742577202) for the new social panel; delete only after history preservation, routing and panel validation.
- Retire explicitly listed channels (BR, BR/Ultimatum data, rosters, notifications, mini-games, legacy reputation, highlights) after verifying dependencies and migrating functions/history. No blanket deletion of unlisted channels.
- Keep AFK separate and preserve its ID. Preserve exact existing emojis on say, r!z3 and voice control. Verify TempVoice integrations. Private staff category moves must not sync overwrites or broaden effective access.
- Apply owner-approved role names, catalog icon PNGs and exact primary/secondary HEX colors. Reuse existing role IDs when compatible; create missing roles and remove confirmed obsolete roles. Never touch managed roles, @everyone or native booster role. Catalog keys and collection badge assets stay stable. Existing numbered organizer roles and access roles remain distinct.
- Booster role candidates require complete member audit; non-boosters cannot retain exclusive colors. If unsafe to reuse, provision replacement and migrate explicitly. Do not use admin/organizer catalog entries as substitutes for access roles. Two historical admin roles are above bot; do not rename or merge them automatically.

## Execution order and release gates
1. Read-only live preflight: enumerate actual guild channels/roles, feature flags, bot permissions and hierarchy, all members for booster reuse. Compare manifest IDs/types, permissions, overwrites, parents, positions, role memberships and current runtime settings. Keep private exports out of Git. Validate external dependencies and ensure active tournaments/voice state are safe.
2. Staging rehearsal (separate guild IDs and credentials), then reviewed cosmetic edits with names, colors and icons only. Confirm role icon feature and enhanced role styles perk independently; never claim a gradient applied if Discord does not support it. Verify API echo, actual Discord rendering and hierarchy. Preserve ACL, hoist, member assignments and existing role permissions.
3. Create staff category with explicit private ACL. Move retained channels with sync_permissions=false only after before/after effective-access check. Create new card channels with explicit read-only member policy and bot write access; validate interactions. Save newly returned IDs; do not guess or hardcode future IDs. Update guild-scoped runtime settings through the registered settings service, including social/bots/tickets routes and discord.role_map; inspect rep_log and notification routes before changing them. Keep slash commands in trash.
4. Publish cards using existing supported panel commands and persistent views. Verify links, interactions, permissions, onboarding, profile/shop/collection, reputation/relationships, role selections, notifications, quiz, classic 4v4, and voice. Confirm no active references to retiring IDs; preserve history/export before owner-authorized deletion. Deletion is irreversible: snapshot does not restore original channel/role IDs.
5. Delete only confirmed retirement targets, never unknown objects. Postflight compare, journal every mutation, report unresolved IDs. No production deployment before CI and staging verification.

## Tooling and status
- tools/owner_layout_plan.py is offline/read-only; it exposes approved visual specs and pending creates/moves/retirements but does not execute them.
- tools/discord_provision.py is the older create-by-name provisioner, NOT a migration tool. Do not run its apply against production as a shortcut: it can create duplicate roles instead of reusing owner IDs.
- The existing production connector does not expose a Discord write action or shell in the running service. A local authenticated bot process or authorized deployment runner is required for live migration.
- No live Discord mutation is claimed by this document. CI and staging must be verified on the final SHA.

## Phase 1 runner
`python tools/owner_soft_live.py --token-env DISCORD_TOKEN` — live GET only, prints eligible cosmetic changes, blockers and plan fingerprint. Token must already exist in the trusted execution environment. Never paste or expose it in chat.
After independent review, the explicit invocation is:
```sh
python tools/owner_soft_live.py --token-env DISCORD_TOKEN --apply-fingerprint REVIEWED_SHA256 --journal /secure/path/soft-phase1.jsonl
```
The runner recomputes the plan and refuses a changed fingerprint. It only PATCHes eligible retained IDs; role permissions, member assignments, positions and channel ACL are not changed. It verifies response name/visual and nonvisual fields, journals each operation and stops on failure. Protected external voice controls, booster candidates, admin/organizer ambiguity and all create/move/delete/routing/publish operations remain gated. This is not a full migration or a rollback guarantee. Test on fixtures and staging before using production credentials.

## Phase 2: explicit owner command (implementation candidate)
The cog is loaded by bot.py. Mutating commands are disabled unless SOFT_INSTALL_ENABLED=1 and the configured BOT_OWNER_ID supplies confirmation SOFT-20261207 on the single production guild. Do not enable until CI, staging/isolated integration and live read-only preflight pass. The owner command has individual backup, emojis, roles, layout, channels, cards and verify phases, plus all for the non-destructive sequence. Status is read-only with respect to Discord. It uses a private PostgreSQL intent/done journal and a session advisory lock; uncertain intent is never blindly retried. Reconciliation is still a manual operator task. Long phases may exceed the Discord interaction token; inspect journal/status before any repeat.

- Backup: metadata, role assignments, settings and overwrites; not a message/attachment archive or a complete rollback.
- Emoji: 35 catalog assets, capacity and exact pixel checks; persisted ID map is restored on ready without creating objects.
- Roles: 27 catalog keys (20 colors plus 7 non-admin/non-organizer functional and notification keys); both existing admin roles excluded, organizer access roles are not replaced by the catalog organizer. Full membership enumeration required. Replacements of unsafe booster candidates are journaled; old assignments are not stripped automatically.
- Layout: verified name-only edits and private staff moves. External voice controls/AFK, unconfirmed hidden IDs, ordering and extra-role changes are still outside this automatic phase. Actual existing say/r!z3 emoji extracted, not invented.
- Channels: two new read-only card channels, exact marker and route settings; trash ID stays intact. Existing routing settings are global in this branch, so mutating command fails closed if connected to multiple guilds.
- Cards: canonical info, roles, social, profile_hub, shop_hub, functional ticket_panel, voice control via existing publishers. Ticket service config must be verified, and an existing voice panel in another channel is a blocker. The postflight checks canonical D8 bindings and components, not user E2E.
- Cleanup: NOT implemented as an automatic deletion executor. Do not remove any channel/role until full history/attachment archive where required, runtime and external references, eligibility migration, active sessions, E2E, and owner-reviewed deletion allowlist are verified. Metadata is not sufficient for irreversible deletion.
- Test files are added; no passing CI or live rehearsal is asserted.
