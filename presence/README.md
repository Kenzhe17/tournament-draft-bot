# r!z3 Presence

Облачный сервис Discord Rich Presence для сообщества r!z3.
Пользователь выбирает оформление на сайте — активность появляется
в его Discord-профиле без локальных программ.

## Как это работает

- **OAuth2 (public client + PKCE)**: пользователь один раз
  авторизуется через Discord со scope `openid sdk.social_layer_presence`.
  Client Secret не используется и не хранится.
- **Headless Sessions API** (`POST /users/@me/headless-sessions`):
  официальный механизм Discord Social SDK для установки активности
  без gateway-подключения. Сессия живёт ~20 минут — worker
  продлевает её каждые ~14 минут только для включённых пользователей.
- **PostgreSQL**: изолированная схема `presence` (users, oauth_states,
  events, kv). Токены хранятся зашифрованными (Fernet,
  `TOKEN_ENCRYPTION_KEY`).
- **Защита**: refresh токенов за 5 минут до истечения, retry при 401,
  honouring `retry_after` при 429, exponential backoff, kill-switch.

## Развёртывание

В проде модуль смонтирован в Control Center по пути `/presence`
(SERVICE_ROLE=combined, процесс панели — отдельно от бота).

Публичный URL: `https://<домен>/presence`

### Переменные окружения

| Переменная | Назначение |
|---|---|
| `DATABASE_URL` | PostgreSQL (та же БД, схема `presence`) |
| `PRESENCE_PUBLIC_URL` | Публичный базовый URL, напр. `https://host/presence` |
| `DISCORD_CLIENT_ID` | `1579156425161052213` |
| `DISCORD_CLIENT_SECRET` | опционально; для public client не нужен |
| `TOKEN_ENCRYPTION_KEY` | Fernet-ключ (`python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"`) |
| `PRESENCE_SESSION_SECRET` | подпись cookie-сессии |
| `PRESENCE_INTERNAL_TOKEN` | токен для `/api/internal/*` (бот, `/presence`) |
| `PRESENCE_ADMIN_TOKEN` | токен для `/api/admin/*` и `/presence/admin.html` |
| `DISCORD_BOT_TOKEN` / `DISCORD_TOKEN` | для invite polling и vanity URL |
| `DISCORD_GUILD_ID` | guild для vanity-резолва |
| `DISCORD_INVITE_URL` | опциональный override ссылки-приглашения |
| `PRESENCE_KILL_SWITCH` | `1` — остановить публикацию |

### Discord Developer Portal (owner)

1. Приложение `1579156425161052213` → **OAuth2 → Redirects**:
   добавить `https://core-production-51a15e1d.up.railway.app/presence/api/auth/callback`.
2. Убедиться, что **Public Client** включён (тогда client secret
   не нужен). Если нет — задать `DISCORD_CLIENT_SECRET` в Railway.
3. Social SDK → Getting Started уже активирован.

## API

- `GET /api/catalog` — шаблоны
- `GET /api/me` — состояние пользователя (cookie)
- `GET /api/auth/start?template=<id>` → OAuth → `/api/auth/callback`
- `POST /api/user/template|text|toggle|revoke`
- `GET /go/<template>?u=<id>` — клик-редирект на инвайт
- `GET /healthz`
- `GET /api/admin/stats`, `POST /api/admin/kill-switch`,
  `PUT /api/admin/invite-url` (header `X-Admin-Token`)
- `GET /api/internal/status/<discord_id>` (header `X-Internal-Token`)

## Аварийное отключение

1. Admin API: `POST /api/admin/kill-switch {"enabled": true}`
   или env `PRESENCE_KILL_SWITCH=1` + redeploy.
   Heartbeat прекращается → сессии Discord истекают ≤ 20 минут.
2. Для мгновенного снятия всех активностей — удалить сервис/маршрут
   или вызвать delete для каждой сессии (worker не делает это
   автоматически, чтобы неить rate limits).
3. Удаление данных пользователя: `POST /api/user/revoke` (сам
   пользователь) — отзыв токенов + удаление записей.
