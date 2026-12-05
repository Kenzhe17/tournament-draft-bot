# Session Ownership (file-level)

- FOUNDATION (owner): `panel/src/components/**`, `panel/src/tokens.css`,
  `panel/src/i18n/**`, `panel/src/nav.ts`, `panel/src/api.ts` (additive
  types only), `panel/src/App.tsx`, `panel/src/style.css` (tokens layer),
  `docs/control-center-v2/**`.
- S03 dashboard: `pages/Dashboard.tsx` (+ `components/dashboard/*`).
- S04 players: `pages/Players.tsx`, `pages/PlayerProfile.tsx`.
- S05 competitive: `pages/Tournaments.tsx`, `pages/Matchmaking.tsx`.
- S06–08 economy/security: `pages/economy/*` (split from EconomyCenter),
  `pages/Moderation.tsx`.
- S09 entertainment: `pages/Shop.tsx`, `pages/Games.tsx`,
  `pages/EventContent.tsx`.
- S10 admin: `pages/Settings*.tsx`, `pages/DiscordSettings.tsx`,
  `pages/Design.tsx`.
- S11 system: `pages/Audit.tsx`, `pages/Status.tsx`.
- INTEGRATION owner resolves conflicts; new deps need approval.
