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
