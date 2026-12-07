# Server layout — owner design migration gate

Scope: same release as PR #111. This is a declarative migration, not a startup action. No automatic production changes. The 2026-12-01 server audit is historical (65 channels/categories, 49 roles); fresh read-only inventory is mandatory before applying. All IDs below are historical anchors, not fresh assertions.

## Target navigation (candidate pending fresh inventory)
Style: minimal Russian labels, `◜ категория` and `・канал`. Preserve server name/branding and invite voice. Do not create a separate Player Hub. Permanent panels remain in the configured existing channels.

- ◜ начало: ・начало, ・новости, ・доступ, ・приветствия, ・роли, ・уведомления, ・файлы.
- ◜ сообщество: ・общение, ・моменты, ・боты, ・репутация; existing info/ticket/social/ratings routes reused by ID (resolve against fresh settings).
- ◜ 4×4: ・4v4-01, ・4v4-02, ・4v4-03, ・без-руин, ・battle-royale, ・ультиматум, room-data with existing visibility.
- ◜ голосовые: existing static voice channels and TempVoice controls. Do not rename dynamic rooms or change AFK target.
- Existing private, journal and technical categories remain separate, their ACL unchanged.
- Removed/retired channels: move to an archive category only after effective access review. Preserve messages, threads, forum type, channel IDs. MM stays hidden, never deleted. No bulk overwrite/sync.

## Role and emoji migration
Authoritative desired names and assets: assets/roles/catalog.json (15 regular + 5 booster colors, 3 notification, 6 functional). Existing discord.role_map is the authoritative mapping; do not resolve roles by display name or assign roles based on guessed color equivalence. Preserve role IDs, position, permissions, member assignments, managed flag, access role 1566949895078940672, booster role 1207709399016013887 and organizer channel mappings. Do not rename managed roles or native booster role. New roles only after explicit mapping and audit. The separate existing tools/discord_provision.py handles missing assets: 29 role assets + 35 emoji assignments, not 64 new objects unconditionally. Existing IDs and icons must be reviewed for reuse before create. Never run booster strip or badge reset implicitly.

## Release sequence
1. Fresh read-only snapshot (all channels, roles, types, parents, positions, overwrites, role permissions, integrations and runtime settings). Keep raw private snapshot out of Git. Confirm active tournaments and voice sessions are drained before structural edits.
2. Resolve every manifest anchor against exact ID and guild, confirm current type/name/parent and ACL fingerprint. Report unknown routes/objects, duplicate targets, and name-based dependencies. No guessing. Existing aliases may be required by external bots.
3. Review complete diff with owner; preserve effective permissions (especially room data, archive, logs, organizers and MM). Never sync overwrites during moves. Category moves, ordering and retired-channel archive require separate reviewed plan. Existing category or role hierarchy is unchanged unless its exact before/after is approved.
4. Staging-only rehearsal using separate IDs and credentials, verification of role selections, links, bot commands, room privacy, notifications, onboarding, voice and panels. Save rollback before each operation; stop on unexpected drift or API failure. Do not automatically delete created objects.
5. Production release combines approved structure + asset provisioning + panel republish with bot deployment only after CI, staging and owner release gate. No migrations during bot startup. Snapshot after and compare IDs, types, ACL, memberships, message links and runtime bindings.

## Current limitations
Historical IDs do not establish current guild state. Exact names and order of unbound channels/roles, current ACL, external bot dependencies and merge of forum/highlight histories are unresolved. The candidate below is intentionally rename-only for known static objects; no live mutations, no channel creation, no reordering, no permissions/role changes. Existing channels with unclear use are KEEP until inspected. The previous separate server-redesign plan must not be assumed applied.
