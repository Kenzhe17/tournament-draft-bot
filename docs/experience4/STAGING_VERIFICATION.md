# Experience 4.0 — STAGING VERIFICATION (Session 00, read-only)

Дата: 2026-12-01. Метод: `railway status --json`,
`railway variable list --json` (значения секретов НЕ выводились;
сравнение через sha256-префиксы и booleans; файлы с переменными
удалены сразу после анализа). Discord API с токенами не
запрашивался. Production не изменялся.

## Объекты

| | Production | Staging (de-facto) |
|---|---|---|
| Railway project | `riz3-classic` (`1775e7b0-…`) | `hopeful-purpose` (`6c79a98d-…`) |
| Environment | `production` (`62cbbdb6-…`) | `production` (`db0fa344-…`) — имя env, не production-данные |
| Bot service | `core` | `tournament-draft-bot-bot` (`27fbc876-…`) |
| Deployed commit | `abe1509c` (feat/classic-riz3-cv2, 2026-11-30) | `3b50191a` (`staging/e2e-all`, 2026-11-29) — **stale ~2 дня** |
| Status | RUNNING | RUNNING (SUCCESS) |
| БД | `Postgres` service (postgres-ssl:18) | `Postgres` service (project-internal) |
| Cache | `Redis` 8.2 | отсутствует (REDIS_URL не задан) |
| Volume | `core-volume` → `/app/data` (112/500MB) | `tournament-draft-bot-bot-tournament-draft-bot-volume` → `/data` |

## Проверки изоляции

| Проверка | Результат | Доказательство |
|---|---|---|
| Guild ID | ✅ ИЗОЛИРОВАНО | staging `GUILD_ID`=`ALLOWED_GUILD_IDS`=`1568311292329074798` (исторический тестовый сервер); prod = `1196165488565289012` |
| Discord token | ✅ РАЗНЫЕ | sha256-префиксы DISCORD_TOKEN различны (staging `9686f7b5…`, prod `a14a2f08…`) → отдельное приложение/бот |
| PostgreSQL | ✅ ИЗОЛИРОВАНО | DATABASE_URL различны; staging host `postgres.railway.internal` — внутренний домен проекта hopeful-purpose → его собственный Postgres |
| Redis | ✅ N/A | REDIS_URL задан только в prod; staging без Redis |
| DATA_DIR / volumes | ✅ ИЗОЛИРОВАНО | staging `/data` на dedicated volume; prod `/app/data` на `core-volume` |
| Channel/role bindings | ✅ ТЕСТОВЫЕ | staging channel IDs (напр. `ACCESS_ROTATION_CHANNEL_ID=1568311292941307998`, CASHCUP-каналы `1573746…`) — snowflake тестового сервера, не production guild |
| Production credentials в тесте | ✅ ОТСУТСТВУЮТ | все проверенные секреты различны; staging имеет только 32 env vars vs 131 в prod — prod-only переменные не скопированы |
| Deployment commit | ⚠️ STALE | `3b50191a` — предок `abe1509c` на ~2 дня; для проверок 4.0 требуется обновление |

## Чего проверить НЕ удалось read-only

- **Discord application/bot username и ID** — требует использования
  токена (запрещено). Различие токенов + различие guild ID — сильное,
  но не прямое доказательство отдельного application. Рекомендуется
  владельцу подтвердить bot-tag на тестовом сервере вручную.
- **Фактическое содержимое staging БД** (нет ли prod-данных) —
  DATABASE_URL хост project-internal, риск низкий; прямой запрос к БД
  не выполнялся (нет необходимости/доступа).
- **Runtime env после последнего деплоя** — переменные прочитаны из
  текущей конфигурации сервиса; расхождений с deployed commit по
  составу фич (`MM_ENABLED=0`, `ECONOMY_BRIDGE_WRITES_ENABLED=0` на
  staging vs иные значения в prod) не проверялось построчно.

## Вывод

** hopeful-purpose удовлетворяет требованиям изоляции** для
live-проверок Experience 4.0 при условии:
1. Обновления deployed commit до проверенного SHA (владелец/08 —
   deploy staging-ветки или integration/experience4).
2. Подтверждения владельцем bot-identity на тестовом сервере
   (один ручной взгляд — `/whoami` или список ботов).

Новый Railway staging environment **не создавать** (подтверждено
инструкцией). Live-тесты до обновления commit — только на текущем
stale коде, что для верификации нового функционала 4.0 недостаточно.

Unit / serialization / isolated PostgreSQL (pgserver) tests —
разрешены без ограничений.
