# r!z3 — Tournament Draft Bot (Minimal)

Discord-бот сервера r!z3: турниры, карточки сообщества, Presence-статусы,
VAC и голосовое управление. Минимальная утверждённая версия —
экономика, REP, магазин, ставки, мини-игры, BR/CashCup/Ultimatum/MM
в активной версии отсутствуют (архив — ветка
`archive/pre-minimal-2026-12-15`).

## Возможности

### Турниры
- `/create draft` — турнир с драфтом капитанами
- `/create random` — турнир со случайными командами
- Размеры: 8, 16, 32 игрока
- Фазы: регистрация → команды → квалификации → полуфиналы → финал
- Подтверждение победителя без ввода статистики; история матчей
  и журнал действий сохраняются
- Комнаты Free Fire с ID/паролем

### Randomizer
- `/randomizer teams:<2-64> players:<1-16> name:<текст>`
- Самостоятельная утилита распределения (не турнир): регистрация,
  выход, закрытие, перемешивание, завершение, неравные команды
  с подтверждением

### Карточки сообщества
- **Info Card** (`/d8panel info`) — описание + кнопки:
  Правила (ephemeral), Роли (канал), Статус (ephemeral выбор
  Presence-активности)
- **Role Card** (`/d8panel roles`) — self-assign ролей по каталогу
- **Org Panel** — роли организаторов ORG-1 / ORG-2 (роль «Доступ»)
- **Status Card** — постоянная карточка в `#статусы`: 15
  Discord Presence активностей, бесплатное переключение
- **Welcome Card** — приветствие новых участников

### Рейтинги
- **Voice Activity** (`/d8panel ratings_voice`) — время в голосовых
- **Chat Activity** (`/d8panel ratings_msgs`) — сообщения за неделю

### Модерация и голос
- `/vac`, `/unvac`, `/vacs` — VAC-баны участников
- `/voice`, `/voice_emergency` — Voice Control (временные войс-комнаты)

### AI Chat
- `@r!z3 ...` — вопрос/разговор с ИИ-собеседником
- Reply на сообщение r!z3 AI продолжает разговор без повторного mention
- Язык ответа определяется по языку сообщения; постоянная история не хранится
- Провайдер OpenAI-compatible (по умолчанию Groq), настраивается через env

## Slash-команды

| Команда | Назначение |
|---|---|
| `/create draft` `/create random` | создать турнир (организаторы) |
| `/tournament delete` | удалить активный турнир канала |
| `/tournament deleteall` | удалить все турниры (владелец бота) |
| `/tournament log` | журнал действий турнира |
| `/randomizer` | случайное распределение по командам |
| `/vac` `/unvac` `/vacs` | VAC-баны |
| `/voice` `/voice_emergency` | Voice Control |
| `/d8panel info\|roles\|org\|ratings_voice\|ratings_msgs` | публикация карточек |

## Запуск

```bash
pip install -r requirements.txt
cp .env.example .env   # заполнить переменные
python bot.py          # → MinimalBot
```

Docker: `docker build -t riz3 . && docker run --env-file .env riz3`
(`SERVICE_ROLE=panel|combined` поддерживаются для Control Center,
но для minimal нужен только bot-режим).

Presence-сервис (`presence/`, FastAPI) деплоится отдельно и
обязателен для кнопки «Статус»: `PRESENCE_SERVICE_URL` +
`PRESENCE_INTERNAL_TOKEN` у бота, у сервиса — `DATABASE_URL`,
`PRESENCE_INTERNAL_TOKEN`, `PRESENCE_PUBLIC_URL` (обязан быть
публичным **HTTPS** — бот отклоняет http-изображения активностей).

## Обязательные переменные окружения

| Var | Назначение |
|---|---|
| `DISCORD_TOKEN` | токен бота |
| `GUILD_ID` | id сервера |
| `DATABASE_URL` | PostgreSQL (опционально, без неё — JSON-хранилище) |
| `DATA_DIR` | каталог данных (`/app/data` в Docker) |
| `STATUS_CHANNEL_ID` | канал `#статусы` для Status Card |
| `PRESENCE_SERVICE_URL`, `PRESENCE_INTERNAL_TOKEN` | presence-сервис |
| `TOURNAMENT_CHANNELS`, `ORG_ROLE_MAP`, `ORG_1_ROLE_ID`, `ORG_2_ROLE_ID` | права каналов/организаторов |
| `ADMIN_USER_IDS`, `BOT_OWNER_ID` | админы / владелец |
| `INFO_CHANNEL_ID` | канал инфо-центра (ссылки разделов D8) |
| `AI_ENABLED`, `AI_PROVIDER`, `AI_API_KEY`, `AI_MODEL` | AI Chat (по умолчанию выключен) |

Полный список — `.env.example` и `docs/RIZ3_MINIMAL_DEPLOY.md`.

## Тесты и проверка

```bash
python -m pytest tests/ -q          # 3969+ тестов
python scripts/ci_minimal_check.py  # smoke: 6 cogs + дерево команд
```

Staging-чеклист перед production: `docs/RIZ3_STAGING_CHECKLIST.md`.
