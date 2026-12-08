# Session channel permissions (threads/voice deny)

During an active Quiz Time V2 session the game channel denies:

- `create_public_threads`
- `create_private_threads`
- `send_voice_messages`

Applied by the engine **after preflight, before the announcement**,
held for the whole session (voting, questions, intermissions,
results) and restored on every exit path. Applies to random,
custom and vote modes — all share `V2Engine.run()`. `/quiztest`
never creates an engine session, so it is unaffected. Other
channels, roles, tournaments and spontaneous events are untouched.

## Implementation

- `services/quiz_time/v2/channel_perms.py` — snapshot/apply/restore.
- `storage/quiz_time_store.py` — `quiz_sessions.channel_overwrites`
  JSONB (durable obligation, written BEFORE the first edit, CAS-cleared
  after verified restore — same pattern as `slowmode_original`).
- `services/quiz_time/v2/restrictions.py` — `QuizChannelControl.
  apply_session_permissions()` / `restore_session_permissions()`.
- `services/quiz_time/v2/session.py` — apply in `run()` before
  `_announcement()`; `PreflightFailed("channel_permissions_unsafe")`
  aborts startup fail-closed; restore in `finally` (covers normal
  completion, manual stop, cancel, failed startup, AutoMod safety
  abort, engine crash); `_perms_reconcile_loop` — periodic
  in-session drift check (15 s) cancelled before restore.
- `cogs/quiz_time.py` — `_emergency_cleanup` + `_watchdog_loop`
  sweep sessions with `channel_overwrites IS NOT NULL` whose V2
  runtime is dead (restart/crash recovery).

## Permission integrity

- Effective-permission inspection covers BOTH channel-level and
  category-level overwrites: any role/member overwrite whose `allow`
  intersects the three permissions gets a channel-level `deny`
  (channel deny beats category allow; role/member deny beats other
  roles' allows).
- `@everyone` deny alone is NOT relied upon.
- All unrelated permission bits are preserved: apply rewrites only
  the three permission bits per touched target; restore writes back
  the snapshot values for those bits only and keeps CURRENT values
  for everything else — admin changes during the session survive.
- Overwrites we created (target had none) are removed on restore,
  returning the target to its inherited/unset state — nothing is
  blindly granted.
- Apply is a single `channel.edit(overwrites=...)` — atomic, no
  partial state; failure → startup abort + obligation retained.
- Unresolvable granting targets are NOT silently skipped:
  channel-overwrite targets resolve via the overwrite map itself;
  category-level targets resolve via `get_role`/`get_member`, then
  `fetch_member` for uncached-member `Object`s. Proven-inert targets
  (deleted role / departed member → Discord ignores the overwrite)
  are skipped and logged; API errors or unresolvable non-@everyone
  granting targets abort startup (fail closed). `@everyone`
  unresolvable → abort.
- **Strict fresh fetch** (`_strict_fresh`) is used for apply,
  restore and every verify — unlike `fresh_channel` (fail-open to
  the cached object), an API failure raises and can never confirm
  state from stale local data. Apply fetch failure → abort before
  any change; restore/verify failure → `pending`, obligation kept.
- Verification: strict `fetch_channel` after edit/restore;
  unverified → obligation stays `pending` for watchdog. Restore
  clears the durable obligation ONLY when the post-edit state
  verifies — a failed/mismatched verify keeps it
  (watchdog/emergency retry).
- **Dynamic reconciliation during the session**: every 15 s
  `reconcile_session_permissions` re-derives granting targets from
  FRESH channel+category overwrites. An admin who adds a granting
  overwrite or removes our deny mid-session gets the denies
  re-asserted — restrictions hold until session end. Newly covered
  targets are CAS-merged into the durable snapshot: targets with a
  pre-existing channel overwrite get their pre-reconcile bits
  recorded as the restore baseline (admin values come back
  bit-exact); targets granted only via category keep no channel
  baseline → restore removes our created overwrite → inherited
  category state returns. Category overwrites themselves are never
  modified; the snapshot also durably records the category
  overwrite state (`snapshot["category"]`) for audit.

## Documented platform limits

- **Discord Administrator and the guild owner bypass channel
  overwrites by design** — they cannot be blocked without removing
  their privileges; this is intended Discord behavior, not a
  defect. `Manage Roles` does NOT bypass overwrites — it only lets
  a member edit them (which our bit-precise restore preserves).
- A member whose ONLY grant is a *category-level member overwrite*
  AND who is not in the member cache cannot be resolved to a
  `Member` object for a channel overwrite — residual edge, logged;
  all channel-level member/role overwrites are handled.

## Tests

`tests/test_qt3_channel_perms.py` — @everyone+role+category grants,
unrelated-bit preservation, idempotent apply, exact restore with
mid-session admin edits (incl. NEW granting overwrite created
mid-session — preserved bit-precise), created-overwrite removal to
inherited state, apply failure → obligation retained, crash-between-
edit-and-verify recovery, pending-on-API-error, uncached-member
fetch resolution, inert departed-member skip, resolve-error fail-
closed, restore-unverified keeps obligation, strict-fetch failure
semantics (apply abort / restore pending), category state snapshot,
reconcile clean/reapply/new-grant roundtrip with admin-value
restore, category grant → channel deny with category untouched,
dynamic admin grant reconciliation.
