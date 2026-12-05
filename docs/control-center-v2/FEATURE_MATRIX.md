# Feature Matrix (production @ 67493e4d)

| Module | Route/section | Backend | Permission | Status |
|---|---|---|---|---|
| Dashboard | dashboard | /api/dashboard, /api/health | panel.view | rebuild S03 |
| Players | players | /api/players*, /api/admin/* | varies | rebuild S04 |
| Settings (all) | settings | /api/settings/* | settings.* | rebuild S10 |
| Feature Flags | feature-flags | /api/settings (module=feature) | settings.* | rebuild S10 |
| Shop | shop | /api/shop/* | shop.manage owner | rebuild S09 |
| Event Content | event-content | /api/event-content/* | event.* | rebuild S09 |
| Games | games | /api/games/* | games.manage | rebuild S09 |
| Economy (legacy grants) | economy | /api/admin/economy/* | economy.* | rebuild S06/07 |
| Economy Center | economy-center | /api/economy-center/* | owner only | rebuild S06–S08 |
| Audit Log | audit | /api/admin/audit* | audit.view | rebuild S11 |
| Tournaments | tournaments | /api/admin/tournaments* | tournament.* | rebuild S05 |
| Matchmaking | matchmaking | settings module=matchmaking | settings.* | rebuild S05 |
| Moderation | moderation | /api/admin/moderation/* | moderation.* | rebuild S08 |
| Discord Settings | discord | settings module=discord | settings.* | rebuild S10 |
| Design | design | /api/design* | design.* | rebuild S10 |
| OCR | ocr | — | — | unsupported (no cog) |
| Status | status | /api/health | public | rebuild S11 |

## Implementation status (integration/control-center-v2)

| Module | Route | Rebuilt | Verified |
|---|---|---|---|
| App shell | all | ✅ grouped nav, deep links, palette, mobile drawer | build + typecheck |
| Dashboard | dashboard | ✅ StatCards, honest unavailable states | smoke+build |
| Players | players | ✅ search+sort+profile drawer | smoke+build |
| Settings/Flags/Discord | settings, feature-flags, discord | ✅ module filter, changed badges, history/rollback | smoke+build |
| Shop | shop | ✅ filters, rarity badges, ConfirmDialog | smoke+build |
| Event Content | event-content | ✅ tabs, table, drawer editor, import/export, confirms | smoke+build |
| Games | games | ✅ cards, editor drawer, enable toggle | smoke+build |
| Economy (grants) | economy | ✅ restyled | smoke+build |
| Economy Center ×7 | economy-center | ✅ split into pages/economy/*: Overview, Explorer (tx grouping, CSV), Player Finance (user picker), Analytics (periods+charts), Integrity, Alerts, Cases | smoke (7 tabs, fixtures) |
| Audit | audit | ✅ filters, detail drawer | smoke+build |
| Tournaments | tournaments | ✅ cards, MM queues view, cancel confirm | smoke+build |
| Matchmaking | matchmaking | ✅ dedicated page: live queues + embedded settings | smoke+build |
| Moderation | moderation | ✅ VAC/cases/reports tabs | smoke+build |
| Design | design | ✅ restyled | smoke+build |
| Status | status | ✅ real dashboard/health data, no fabricated metrics | smoke+build |
| OCR | ocr | ❌ unsupported (no cog) — unchanged | — |

Backend: snowflake serialization aligned (`control_center/serial.py` `ser_ids`),
15/15 control-center API tests pass. No financial logic changes.

## S12 verification evidence (HEAD fa1366be)

Isolated local env: pgserver scratch PG + init_db schema + deterministic
fixtures + production panel/dist + uvicorn + Playwright chromium.
Auth: sessions minted via control_center.security.issue_session (same HMAC
signing as production; no auth bypass added).

- 14/14 owner API probes → 200 (me, dashboard, health, all 7 econ tabs,
  players search, snapshot, settings, audit)
- Page sweep: owner 19 routes, admin/viewer/grant 6 routes each,
  desktop 1440×900 + mobile 390×844 — zero console errors, zero failed
  requests (ALL CLEAN)
- Role coverage: owner(*), admin(module perms), viewer(read-only),
  grant-viewer+shop.manage — permission enforcement verified live
- Interaction: case created via UI, case detail opened, player search
- Screenshots: tools/cc_smoke/shots/ (76 PNGs)
- Snowflake fixtures: 18-digit IDs (>2^53) round-trip as strings
- Backend diff vs origin/feat/classic-riz3-cv2: ONLY
  services/economy_reports.py (read-only reporting: display_name joins,
  top-player names). Zero financial writer changes.
- Tests: 2814 passed / 8 skipped full suite; 15/15 control-center API;
  18/18 economy_center_pg; ruff clean on touched files.
