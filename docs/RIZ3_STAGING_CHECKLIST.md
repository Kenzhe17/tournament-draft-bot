# RIZ3 MINIMAL — Staging checklist

Цель: проверить `feat/riz3-minimal` в изоляции ДО любого production
выката. Production Discord, старый Railway и боевые credentials
не использовать.

## 1. Окружение

| Компонент | Требование |
|---|---|
| Discord | Отдельный test guild (не production server) |
| Bot token | Тестовый бот, добавлен только в test guild |
| `GUILD_ID` | ID test guild |
| `DISCORD_TOKEN` | токен тестового бота |
| `DATABASE_URL` | Отдельная PostgreSQL (новая БД, не production) |
| `DATA_DIR` | Отдельный каталог (volume/папка), не production data |
| `STATUS_CHANNEL_ID` | канал `#статусы` в test guild |
| `INFO_CHANNEL_ID` / `discord.info_panel_channel_id` | канал Info Card |
| `discord.roles_channel_id`, `discord.rules_channel_id`, `discord.status_channel_id` | через settings_service (Control Center) или env-fallback |
| `PRESENCE_SERVICE_URL`, `PRESENCE_INTERNAL_TOKEN` | развёрнутый presence-сервис (presence/) |
| `ORG_1_ROLE_ID`, `ORG_2_ROLE_ID`, `ACCESS_ROLE_ID` | тестовые роли test guild |
| `ADMIN_USER_IDS`, `BOT_OWNER_ID` | тестовые аккаунты |

## 2. Presence Service

```bash
cd presence
pip install -r requirements.txt
# env: INTERNAL_TOKEN, DISCORD_CLIENT_ID/SECRET (test app),
#      DATABASE_URL или SQLite, RIZ3_SERVER_INVITE_URL
uvicorn presence.app.main:app --port 8081
```

Бот: `PRESENCE_SERVICE_URL=http://localhost:8081`,
`PRESENCE_INTERNAL_TOKEN=<тот же>`.

ВАЖНО: `PRESENCE_PUBLIC_URL` у presence-сервиса обязан быть
публичным **HTTPS** URL — бот валидирует `image` каждой активности
как https (`validate_catalog`), иначе весь каталог отклоняется и
Status Card/меню покажут «сервис недоступен». Для staging подойдёт
туннель (cloudflared/ngrok) на тот же порт.

## 3. Команды для проверки

- [ ] Первый запуск: `python bot.py` — лог `Minimal mode`, 6 cogs,
      список slash-команд в логе.
- [ ] Повторный запуск: persistent views восстановлены
      (Status Card, Info Card, Org panel, tournament cards).
- [ ] `/d8panel info` → Info Card: ровно 3 кнопки
      (Правила / Роли / Статус). Повторный `/d8panel info` →
      `updated`, дубля сообщения нет.
- [ ] `Правила` → ephemeral карточка правил; `Роли` → канал ролей;
      `Статус` → ephemeral выбор из 15 активностей.
- [ ] Status Card в `#статусы`: одна карточка, select из 15
      активностей. После рестарта бота карточка жива, дублей нет
      (`status_card.json` + add_view).
- [ ] Presence API реально: выбрать активность → «Установить» →
      статус в Discord-профиле меняется; переключение между
      активностями бесплатное и мгновенное; kill-switch/недоступный
      API → «временно недоступна», без падения; рестарт бота →
      выбор сохраняется (сервис владеет состоянием).
- [ ] `/create draft` и `/create random` → регистрация, драфт/комнаты,
      подтверждение победителя БЕЗ ввода K/D; история турнира пишется.
- [ ] `/randomizer` → join/close/shuffle/finish; неравные команды →
      подтверждение; не создаёт турнир; переживает рестарт.
- [ ] `/vac`, `/unvac`, `/vacs` — баны участников.
- [ ] `/voice`, `/voice_emergency` — Voice Control.
- [ ] `/d8panel ratings_voice`, `/d8panel ratings_msgs` — рейтинги
      (Voice Activity scanner + message counter).
- [ ] ORG-панель: роль «Доступ» → взять ORG-1/ORG-2; ORG-3
      отсутствует в UI и логике.
- [ ] Slash-дерево: только утверждённый список команд; старые
      (/status, /top, /help, экономика, игры) отсутствуют после sync.

## 4. Критерии FAIL

- Дубли Info Card / Status Card после republish или рестарта.
- Кнопка «Статус» ведёт на канал вместо ephemeral-меню.
- Победитель требует статистику.
- ORG-3 доступен.
- Лишние slash-команды в дереве.
- Presence-сервис недоступен → карточка статуса не публикуется
  (допустимо: ретрай каждые 60с).
