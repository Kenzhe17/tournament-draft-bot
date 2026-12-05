# Integration Gate

A session branch merges into `integration/control-center-v2` only when:
- `npm run build` (tsc -b && vite build) passes.
- No edits outside owned files (git diff --name-only reviewed).
- No new runtime dependency without integration-owner approval.
- No raw JSON rendered on user-facing pages; loading/empty/error/
  forbidden states present.
- Snowflake IDs remain strings; no financial mutation calls added.
- Russian labels via i18n dictionary.
- Session 12 verifies one exact SHA: full CI + real-PG backend suite +
  browser smoke desktop/mobile + zero console errors.
