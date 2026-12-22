# RIZ3 MINIMAL — Deployment (new Railway account)

Цель: новый Railway-проект, СТАРЫЙ проект/production не трогаем.

## Что запускается

`python bot.py` → `bot_minimal.main()` → `MinimalBot` (минимальный набор).
Dockerfile и start.sh менять НЕ нужно — точка входа та же.

## Обязательные env

| Var | Назначение |
|---|---|
| `DISCORD_TOKEN` | токен бота |
| `DATABASE_URL` | PostgreSQL (Railway plugin) |
| `GUILD_ID` | id сервера (guild sync + welcome) |
| `TOURNAMENT_CHANNELS` | csv id каналов организаторов |
| `ORG_ROLE_MAP` | `channel_id:role_id,...` — права каналов |
| `ORG_1_ROLE_ID`, `ORG_2_ROLE_ID` | роли ORG-1/ORG-2 |
| `STATUS_CHANNEL_ID` | канал `#статусы` для карточки активностей |
| `INFO_CHANNEL_ID` | канал Info Card (0 = авто-поиск/параметр) |
| `PRESENCE_SERVICE_URL`, `PRESENCE_INTERNAL_TOKEN` | presence-сервис |

Presence-сервис (`presence/`) деплоится отдельно. Его
`PRESENCE_PUBLIC_URL` должен быть публичным **HTTPS** URL:
бот отклоняет каталог, если `image` активностей не https —
иначе «Статус» не работает. `DATABASE_URL` presence-сервиса —
отдельная БД (таблицы `presence_*`).
| `DATA_DIR` | `/app/data` (volume) |
| `ADMIN_USER_IDS` | csv id админов (опц.) |
| `BOT_OWNER_ID` | id владельца (deleteall, org reset) |

Опционально — AI Chat (`cogs.ai_chat`, выключен по умолчанию):
`AI_ENABLED=1`, `AI_PROVIDER=groq`, `AI_API_KEY=<secret>`,
`AI_MODEL=qwen/qwen3.8-27b` (или другая free-модель из консоли Groq),
лимиты/таймауты — `AI_*` в `.env.example`. API-ключ только в Railway
Variables, в репозиторий не коммитить. Без ключа бот работает как раньше.
Краткосрочная память диалога — `AI_MEMORY_MESSAGES` (по умолчанию 10,
хранится в памяти процесса и сбрасывается при рестарте).

Multi-provider chain (опционально, бюджет $0): `AI_PROVIDER_CHAIN`
(напр. `gemini,groq,openrouter,nvidia,cloudflare`) + ключи
`AI_<NAME>_API_KEY` — автоматический failover между бесплатными
провайдерами. Глобальный потолок успешных ответов —
`AI_GLOBAL_DAILY_LIMIT` (default 1000, UTC-сутки). Счётчики
квот хранятся в `ai_quota.json` внутри `DATA_DIR` (volume
`/app/data`) и переживают редеплои. Провайдер без ключа
отключается автоматически; у OpenRouter разрешены только
`:free`-модели (платные отсекаются кодом). См.
`docs/AI_FREE_MULTI_PROVIDER_PLAN.md`.

## Railway setup

1. New Project → PostgreSQL plugin → скопировать `DATABASE_URL`.
2. Service из этого репо (Dockerfile уже корректен).
3. Variables: таблица выше. Volume примонтировать на `/app/data`.
4. Deploy. При старте: `init_db()` создаёт недостающие таблицы
   (player_stats, message_activity и пр.); `tree.sync()` регистрирует
   команды глобально и per-guild — старые команды исчезнут после sync.

## Данные для переноса (вручную, НЕ автоматически)

- PostgreSQL: `tournaments`-архив/история (`match_history`,
  `tournament_journal`, `player_stats` — опционально),
  `banner_voice_daily`, `panel_message_daily`, `ui_panel_bindings`,
  `organizer_store`-эквивалент (channel organizers), VAC-таблицы.
- `DATA_DIR`: `tournaments.json` (активные турниры), `org_slot.json`,
  `status_card.json`, `randomizers.json`, `info_store` данные.
- НЕ переносить: `user_balance*`, `bet*`, `shop*`, `rep*`, `pet*`,
  `br_*`, `cashcup_*`, `ultimatum_*`, economy-ledger.

Резервная копия перед миграцией: `pg_dump` + архив `DATA_DIR`.

## Проверка после деплоя

- `/create draft` → регистрация → драфт → победитель без статистики.
- `/create random` → то же.
- `/randomizer` → join/close/shuffle/finish.
- `/d8panel info|roles|org|ratings_voice|ratings_msgs`.
- `/vac`, `/voice`.
- #статусы: карточка с 15 активностями, бесплатное переключение.
- Отсутствие старых команд в Discord (sync лог в Railway).
