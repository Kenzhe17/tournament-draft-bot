# Route Map (hash-based deep links, no router dep)

`#/section` — e.g. `#/economy-center/explorer`, `#/players/123…`,
`#/cases/42`. Sections:

dashboard, players, player/:id, tournaments, matchmaking, moderation,
economy, economy-center/{overview,explorer,player/:id,analytics,
integrity,alerts,cases/:id}, shop, event-content, games, settings,
feature-flags, discord, design, audit, status.

Nav groups: Главная (dashboard,status) · Игроки (players,moderation)
· Соревнования (tournaments,matchmaking) · Экономика (economy,
economy-center/*) · Контент (shop,event-content,games) ·
Администрирование (settings,feature-flags,discord,design,audit).
Owner-only: economy-center group, audit (audit.view).
