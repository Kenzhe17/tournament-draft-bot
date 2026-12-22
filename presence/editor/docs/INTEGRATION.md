# r!z3 Rich Presence Editor — backend integration notes

This is a frontend prototype. It has no backend and never publishes to Discord.

## What needs the existing Presence Service (FastAPI + PostgreSQL + Discord OAuth)

| Feature | Prototype behaviour | Needs from the backend |
| --- | --- | --- |
| Sign in with Discord | Button explains it is not connected | OAuth login endpoint and a session |
| Save & Update Status | Validates, saves the draft locally, reports "not connected" | Endpoint that accepts the activity payload and publishes it |
| Presets | `localStorage`, max 20 | PostgreSQL storage owned by the Discord account |
| Uploaded images | Kept as data URLs in the browser, omitted from the Discord payload | Image hosting that returns an HTTPS URL or asset key |
| Hide when offline | Stored in settings | Lifecycle logic in the Presence Service |
| Buttons | Members type labels only; both buttons use `SERVER_INVITE_URL` from `server.ts` | Nothing, unless the invite should come from the service |
| Profile preview | Neutral placeholders | `GET /auth/me` returning `username`, `display_name`, `avatar_url`, `banner_url`, `banner_color` |
| «Пресеты» (all members' presets) | Shows only this browser's presets with a notice | `GET /presets` returning `[{ id, name, author, config }]` |
| Device icon (`platform`) | Preview only | Decide whether the service can set it; Discord does not let Rich Presence apps choose it freely |

## Where to connect

- `src/features/presence/presence-api.ts` is the only file that talks to a server. Set `VITE_PRESENCE_API_URL`
  and adjust the placeholder paths (`/auth/discord/login`, `/auth/me`, `GET /presets`, `PUT /presence`) to the real service routes.
- `src/features/presence/activity.ts` — `toDiscordActivity()` builds the payload (`name`, `type`, `details`,
  `state`, `status_display_type`, `timestamps` in ms, `party.size`, `assets`, `buttons`); `buildExport()` is the
  "Copy JSON" document (`schemaVersion`, `config`, `settings`, `activity`, `buttonLabels`, `warnings`).
- `src/features/presence/storage.ts` — replace with API calls when presets move to PostgreSQL.
- `src/features/presence/validation.ts` — Discord limits; mirror them on the server.
