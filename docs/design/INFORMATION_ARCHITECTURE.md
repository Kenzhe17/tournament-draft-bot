# Information Architecture — r!z3 (Session 18)

Единая карта информационных разделов и публичная навигация.
Это **информационная** архитектура: она не создаёт новые каналы,
не дублирует существующие панели и не обходит ACL.

## 1. Информационный центр (`/info`)

8 разделов (`services/info_content.py::SECTIONS`), контент —
`content/info/*.md`, баннеры — `assets/info/*.png`:

| key | Заголовок | Файл |
|-----|-----------|------|
| about | О сообществе | about.md / info.png |
| rules | Правила и безопасность | rules.md / pravila.png |
| profile | Профиль и социальное | profile.md / reputatsiya.png |
| tournaments | Турниры | tournaments.md / turniry.png |
| teams | Команды | teams.md / osnovnoe.png |
| economy | Экономика и коллекции | economy.md / mekhaniki.png |
| entertainment | Развлечения | entertainment.md / nagrady.png |
| faq | Частые вопросы | faq.md / faq.png |

Публичные карточки не содержат внутренних команд, персональных
данных, технических ID и административных инструкций.

## 2. Публичная навигация (8 маршрутов)

| # | Раздел | Реальные маршруты |
|---|--------|-------------------|
| 1 | Мой профиль | `/player profile`, `/player rank`, `/player history`, `/whoami`, `/birthdays` |
| 2 | Сообщество | `/rep`, `/reputation`, `/tag claim`, `/invites`, `/marry`, `/player divorce` |
| 3 | Турниры | `/top`, `/booyah`, `/player ulti`, карточки записи от организаторов, `/team status` |
| 4 | Команды | `/team create|status|delete|admin`, Squad Hub |
| 5 | Экономика | `/economy`, `/daily`, `/crime` |
| 6 | Магазин и коллекция | `/shop`, `/inventory` |
| 7 | Развлечения | `/games`, «Счастливые монеты», дни рождения |
| 8 | Помощь | `/help` (Help 5.0, permission-aware) |

Эти маршруты покрыты разделами Help 5.0 (`services/help_guide.py`)
и информационными карточками. Кнопки навигации (`info:nav`,
`info:section`) открывают только публичный контент — приватные
экраны остаются ephemeral, ACL не обходится.

## 3. Маршруты будущих SESSION 11–17 (для интегратора)

Недостающие публичные кнопки/карточки, которые появятся в
параллельных сессиях и должны быть подключены к навигации позже:

- Player Hub / Tournament Hub — не заменяются; навигация ссылается
  на них, а не дублирует.
- Economy/Shop/Collection dashboards — если SESSION 13–15 выпустят
  persistent-карточки, добавить их в `info_panel` select или в
  разделы `/help` (новые `HelpSection` с `audience="member"`).
- Marriage/Birthday карточки — уже имеют assets в `assets/social/`;
  при появлении persistent-вью добавить пункт в навигацию.

Не создавать публичные кнопки на несуществующие команды.

## 4. Channel & Role Audit (read-only предложение)

**Статус: предложение, ничего не применено.** Каналы, роли,
permissions, overwrites и tournament-маршруты не изменялись.

### 4.1 Текущие назначения (production)

| Назначение | Channel ID | Источник конфига |
|------------|-----------|------------------|
| Welcome-посты | `WELCOME_CHANNEL_ID` env / `discord.welcome_channel_id` | config.py + settings_registry |
| Инфо-центр (`/info`) | `INFO_CHANNEL_ID` env / `discord.info_channel_id` / info_store | config.py + info_store |
| Роли | `ROLES_CHANNEL_ID` env / `discord.roles_channel_id` | config.py + settings_registry (NEW) |
| Общий чат | `CHAT_CHANNEL_ID` env / `discord.chat_channel_id` | config.py + settings_registry (NEW) |

Production ID welcome-маппинга (info/roles/chat) задаются через
env на production-окружении; в staging они не попадают —
resolver возвращает `None`, карточка просто опускает строку канала.

### 4.2 Предложение по категориям (НЕ применять без владельца)

- `📌 INFORMATION` — info-центр (уже существует), правила, FAQ.
- `🎮 TOURNAMENTS` — турнирные каналы и Squad Hub (без изменений
  маршрутов).
- `💬 COMMUNITY` — общий чат, знакомства,_memes_-каналы.
- Роли: верифицированные участники / организаторы / admin — уже
  существуют; welcome-карточка ссылается на канал ролей, новых
  ролей не требуется.

### 4.3 Принципы

- Не создавать, не перемещать, не переименовывать, не удалять
  реальные каналы и роли.
- Не менять permissions/overwrites/access settings.
- Сохранить действующие каналовые назначения и турнирные маршруты.

## 5. Feature flags

| Flag | Default | Что включает |
|------|---------|--------------|
| `feature.info_panel_enabled` | OFF | кнопка «Навигация» на карточках + `/info panel` хаб |
| `feature.welcome_enabled` | (существующий) | отправка welcome-карточки |

Все новые flags — default OFF через `settings_registry`; включение —
решение интегратора.
