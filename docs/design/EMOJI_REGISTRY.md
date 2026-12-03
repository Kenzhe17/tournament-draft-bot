# r!z3 Emoji Registry — Social Experience 5.0

Статус: **ФИНАЛЬНЫЙ каталог — 104 логических ключа**.
Реализация: `utils/design/emojis.py` (`RZ_EMOJI_SPECS`,
`resolve_rz_emoji`, `resolve_legacy_emoji`, `resolve_emoji`,
`rz_em`, `em`, `emoji_component`). Графические файлы и реальные
Discord IDs не требуются: все записи работают через Unicode
fallback; ID подключаются через env/`EMOJI_IDS['rz_*']` позже.

## 1. Визуальный стиль

- **Soft Matte** — decorative/social/collection emoji: без глянца,
  без свечения, читаемы в 16–24 px.
- **Duotone** — functional icons (gaming/economy/system/rank/
  rarity): спокойные двухцветные формы для статусов/действий.
- **Rank/rarity hierarchy** — отдельная визуальная иерархия для
  рангов (`rank_*`) и редкостей (`whoami_*`, `shop_*`); не
  смешивать с decorative.
- Минимум глянца и glow; хорошая читаемость на светлой/тёмной
  теме Discord.

## 2. Архитектура

`EmojiSpec`:

```text
key            = heart                 # логический ключ без rz_
discord_name   = rz_heart              # имя на Discord-сервере
category       = decorative|social|gaming|economy|system|
                 rank|whoami|shop_rarity|animated|collection
fallback       = ❤️ | None             # None = чисто декоративный, может отсутствовать
animated       = false                 # True только для category=animated
aliases        = [favorite, ...]       # legacy logical keys → этот spec
style          = matte|duotone
hierarchy      = base|social|reward|rank|rarity
decorative     = true|false            # True → допустим fallback=None
provisional    = false                 # финальный каталог
```

Префикс Discord-имён: `rz_`. Legacy-система (`EMOJI_IDS`,
`FALLBACKS`, `config.get_emoji`, `EMOJI_*` env) сохранена
отдельно: `em()` по-прежнему использует старые ключи без
`rz_`-aliases, пока интерфейсы явно не мигрированы. Новые
интерфейсы используют `rz_*` registry через
`rz_em()`/`resolve_rz_emoji()`/`emoji_component()`; `em("rz_*")`
делегируется в registry.

### 2.1 Целостность каталога

При импорте `utils/design/emojis.py` выполняется
`_validate_rz_registry()`: каждый `key`, `discord_name` и `alias`
может принадлежать только одной спецификации — коллизии имён
падают с `ValueError` при старте (fail-fast, не silent override).
Дополнительно `_rz()` запрещает `category="animated"` без
`animated=True`.

## 3. Разрешение

Text API:

- `em(name, *, guild=None) -> str` — backward-compatible legacy
  resolver; только `rz_`-имена и registry-алиасы делегируются
  в registry.
- `rz_em(name, *, guild=None) -> str` — Social 5.0 registry text.
- `resolve_rz_emoji(name, *, guild=None) -> EmojiResolution` —
  registry resolution.
- `resolve_legacy_emoji(name) -> EmojiResolution` — legacy
  resolution для component helpers.
- `resolve_emoji(name, *, guild=None) -> EmojiResolution` —
  dispatcher для component helpers: `rz_*`/aliases → registry,
  остальные → legacy.
- `emoji_component(name, *, guild=None) -> PartialEmoji | str |
  None` — Button/SelectOption emoji.

Порядок для `rz_*`/aliases:

1. `RZ3_EMOJI_{PROFILE}_{KEY}` — только если
   `RZ3_EMOJI_PROFILE=production|staging` явно задан.
2. `RZ3_EMOJI_{KEY}` — generic override; применяется при любом
   валидном/пустом/invalid profile.
3. `EMOJI_IDS['rz_*']` — только Discord-имена `rz_*`; legacy
   ключи вроде `coin` не подменяют `rz_coin`.
4. Unicode `fallback` или `""` для декоративных без fallback.

Для legacy-ключей `em()` сохраняет прежний путь: `EMOJI_IDS` →
`DECORATIVE_EMOJI_KEYS` → `config.get_emoji()` (`EMOJI_*`,
ranks/icons/games) → `FALLBACKS`/`name`. Регистр ключа не
нормализуется: rank-ключи `Gold`/`Elite Heroic` регистрозависимы.

### 3.1 Env-формат

```text
RZ3_EMOJI_PROFILE=production|staging   # optional; missing/invalid → generic
RZ3_EMOJI_PRODUCTION_HEART=rz_heart:1234567890123456789
RZ3_EMOJI_STAGING_HEART=<a:rz_heart_staging:2234567890123456789>
RZ3_EMOJI_HEART=3234567890123456789   # generic, имя = rz_heart
```

Profile rules: `production`/`prod` и `staging` включают только
соответствующие `RZ3_EMOJI_{PROFILE}_{KEY}`. Пустой или
неизвестный `RZ3_EMOJI_PROFILE` → warning + `generic`:
profile-specific переменные игнорируются, generic
`RZ3_EMOJI_{KEY}` и `EMOJI_IDS['rz_*']` продолжают работать.
Это исключает автоматический переход staging→production.

Принимаются форматы: `id`, `name:id`, `name:id:animated`,
`<:name:id>`, `<a:name:id>`. ID — Discord snowflake (15–19
digits, ≤ `2^63-1`); animated flag строгий
(`a/animated/true/1/yes` или `0/false/no/static/none`); для
registry env/EMOJI_IDS имя должно начинаться с `rz_`.

### 3.2 Безопасность

- Invalid env/ID/name/animated flag → `logger.warning` + safe
  fallback; бот не падает из-за эмодзи.
- `guild=` проверяет `guild.emojis` по точному ID; имя и
  animated-флаг учитываются, когда известны. Совпадение только
  по имени при другом ID = emoji отсутствует → fallback.
- Custom emoji ID не коммитятся; production/staging значения
  живут только в env соответствующего контура; реальные Railway
  variables не меняются агентом.
- `emoji_component()` принимает `rz_*`/aliases, unicode emoji и
  полный `<:name:id>`/`<a:name:id>` tag; произвольный текст →
  `None`. Custom → `discord.PartialEmoji`, unicode → строка,
  недоступный/невалидный → безопасный fallback/`None`.

## 4. Финальный каталог — 104 ключа

### 4.1 Основные (54)

#### Decorative (9) — Soft Matte, минимум в тексте

| Key | Discord | Fallback | Aliases | Назначение / пример |
|---|---|---|---|---|
| `heart` | `rz_heart` | ❤️ | `favorite` | Симпатия/избранное. `rz_em("heart")` в профиле |
| `sparkle` | `rz_sparkle` | ✨ | `a_sparkle` | Декоративный блик, анонсы |
| `moon` | `rz_moon` | 🌙 | — | Ночной режим/режим ожидания |
| `flower` | `rz_flower` | 🌸 | — | Праздничные/социальные акценты |
| `star` | `rz_star` | ⭐ | `a_star` | Декоративная звезда (НЕ для денег — см. §6) |
| `cloud` | `rz_cloud` | — | — | Чисто декоративный, может отсутствовать |
| `clover` | `rz_clover` | 🍀 | — | Удача/бонусные события |
| `balloon` | `rz_balloon` | 🎈 | — | Праздники, уровни |
| `party` | `rz_party` | 🎉 | — | Статичный праздничный акцент |

#### Social (9) — duotone, социальная идентичность

| Key | Discord | Fallback | Aliases | Назначение / пример |
|---|---|---|---|---|
| `profile` | `rz_profile` | 👤 | — | Карточка игрока, `/profile` |
| `friends` | `rz_friends` | 👥 | `team`, `partners` | Социальные группы, партнёры |
| `ring` | `rz_ring` | 💍 | — | Отношения/дуо в Whoami |
| `cake` | `rz_cake` | 🎂 | — | Дни рождения, годовщины |
| `chat` | `rz_chat` | 💬 | `comment` | Чат, комментарии |
| `rep` | `rz_rep` | 🌟 | — | Репутация (social hierarchy) |
| `invite` | `rz_invite` | 📩 | `dm` | Приглашения, DM |
| `online` | `rz_online` | 🟢 | — | Онлайн-статус |
| `group` | `rz_group` | 👪 | `squad` | Squad/команды |

#### Gaming (11) — duotone functional icons

| Key | Discord | Fallback | Aliases | Назначение / пример |
|---|---|---|---|---|
| `trophy` | `rz_trophy` | 🏆 | `tournament` | Турниры, победы |
| `match` | `rz_match` | ⚔️ | `sword` | Матчи, противостояния |
| `shield` | `rz_shield` | 🛡️ | `moderation` | Защита, модерация |
| `kill` | `rz_kill` | 💀 | `skull` | Поражения, статистика |
| `crown` | `rz_crown` | 👑 | `winner` | Победитель (rank hierarchy) |
| `streak` | `rz_streak` | 🔥 | `fire` | Серии, стрики |
| `dice` | `rz_dice` | 🎲 | — | Игры на кубиках |
| `slots` | `rz_slots` | 🎰 | — | Слоты/казино-игры |
| `target` | `rz_target` | 🎯 | — | Цели, ачивки |
| `controller` | `rz_controller` | 🎮 | `game` | Игровые разделы |
| `screenshot` | `rz_screenshot` | 📸 | — | Скриншоты результатов |

#### Economy (11) — duotone functional icons

| Key | Discord | Fallback | Aliases | Назначение / пример |
|---|---|---|---|---|
| `coin` | `rz_coin` | 🪙 | `money` | Монеты (основная валюта) |
| `wallet` | `rz_wallet` | 👛 | — | Баланс/кошелёк |
| `bank` | `rz_bank` | 🏦 | — | Банк, вклады |
| `gift` | `rz_gift` | 🎁 | — | Подарки, награды |
| `shop` | `rz_shop` | 🛒 | — | Магазин |
| `item` | `rz_item` | 🎒 | `inventory` | Инвентарь/предметы |
| `gem` | `rz_gem` | 💎 | `case_elite` | Премиум-награды |
| `daily` | `rz_daily` | 📅 | — | Daily-награда |
| `bet` | `rz_bet` | � | — | Ставки |
| `case` | `rz_case` | 📦 | `case_basic` | Кейсы |
| `chest` | `rz_chest` | 🧰 | — | Сундуки, лут |

#### System (14) — duotone functional icons

| Key | Discord | Fallback | Aliases | Назначение / пример |
|---|---|---|---|---|
| `check` | `rz_check` | ✅ | `success` | Успех/подтверждение |
| `cross` | `rz_cross` | ❌ | `error` | Ошибка/отказ |
| `warn` | `rz_warn` | ⚠️ | `warning` | Предупреждения |
| `time` | `rz_time` | 🕐 | `clock` | Время, кулдауны |
| `lock` | `rz_lock` | 🔒 | `security`, `block` | Закрытое/приватное |
| `info` | `rz_info` | ℹ️ | — | Информационные панели |
| `settings` | `rz_settings` | ⚙️ | — | Настройки |
| `eye` | `rz_eye` | 👁️ | — | Просмотр/видимость |
| `pin` | `rz_pin` | 📌 | — | Закреплённое |
| `bell` | `rz_bell` | � | `megaphone`, `announce` | Уведомления |
| `question` | `rz_question` | ❓ | — | Помощь/FAQ |
| `link` | `rz_link` | 🔗 | — | Ссылки |
| `search` | `rz_search` | 🔍 | — | Поиск |
| `filter` | `rz_filter` | 🎚️ | — | Фильтры |

### 4.2 Ранговые (10) — `category=rank`, `hierarchy=rank`

Зеркало `config.RANK_EMOJIS` (Bronze → Grandmaster). Использовать
в карточках рейтинга/ELO вместо legacy `EMOJI_*` env.

| Key | Discord | Fallback | Назначение |
|---|---|---|---|
| `rank_bronze` | `rz_rank_bronze` | 🥉 | Бронзовый ранг |
| `rank_silver` | `rz_rank_silver` | 🥈 | Серебряный ранг |
| `rank_gold` | `rz_rank_gold` | 🥇 | Золотой ранг |
| `rank_platinum` | `rz_rank_platinum` | 💠 | Платиновый ранг |
| `rank_diamond` | `rz_rank_diamond` | 💎 | Бриллиантовый ранг |
| `rank_heroic` | `rz_rank_heroic` | 🔱 | Heroic ранг |
| `rank_elite_heroic` | `rz_rank_elite_heroic` | 🌪️ | Elite Heroic ранг |
| `rank_master` | `rz_rank_master` | 🎯 | Master ранг |
| `rank_elite_master` | `rz_rank_elite_master` | 👑 | Elite Master ранг |
| `rank_grandmaster` | `rz_rank_grandmaster` | 🏆 | Grandmaster ранг |

Пример: `emoji_component(f"rank_{tier}")` в лидерборде;
`rz_em("rank_gold")` → 🥇 до загрузки ID.

### 4.3 Редкости Whoami (6) — `category=whoami`, `hierarchy=rarity`

Редкости карточек/ответов Whoami 2.0.

| Key | Discord | Fallback | Назначение |
|---|---|---|---|
| `whoami_common` | `rz_whoami_common` | ⚪ | Обычный ответ |
| `whoami_uncommon` | `rz_whoami_uncommon` | 🟢 | Необычный |
| `whoami_rare` | `rz_whoami_rare` | 🔵 | Редкий |
| `whoami_epic` | `rz_whoami_epic` | 🟣 | Эпический |
| `whoami_legendary` | `rz_whoami_legendary` | 🟠 | Легендарный |
| `whoami_mythic` | `rz_whoami_mythic` | 🔴 | Мифический |

### 4.4 Редкости магазина (4) — `category=shop_rarity`, `hierarchy=rarity`

Зеркало `models.shop_item.CosmeticRarity` (basic/premium/elite/
special). Замена legacy `rare_*` emoji map.

| Key | Discord | Fallback | Назначение |
|---|---|---|---|
| `shop_basic` | `rz_shop_basic` | 📦 | Базовая редкость |
| `shop_premium` | `rz_shop_premium` | ⭐ | Премиум |
| `shop_elite` | `rz_shop_elite` | 💠 | Элитная |
| `shop_special` | `rz_shop_special` | ✨ | Спецэффект |

Пример: `emoji_component(f"shop_{item.rarity.value}")`.

### 4.5 Анимированные (6) — `category=animated`, `animated=True`

Только эти ключи требуют `<a:...>` custom emoji; unicode-fallback
остаётся статичным. Discord-имя при загрузке — `rz_{key}` с
animated-флагом (env `<a:rz_key:id>`).

| Key | Discord | Fallback | Назначение |
|---|---|---|---|
| `fireworks` | `rz_fireworks` | 🎆 | Праздничные награды |
| `confetti` | `rz_confetti` | 🎊 | Достижения, победы |
| `rocket` | `rz_rocket` | 🚀 | Прокачка, бусты |
| `tada` | `rz_tada` | 🎉 | Общий праздник (animated) |
| `disco` | `rz_disco` | 🪩 | Ивенты, вечеринки |
| `jackpot` | `rz_jackpot` | 🎰 | Крупные выигрыши |

### 4.6 Коллекционные (24) — `category=collection`, `decorative=True`

Бейджи достижений и коллекционные метки профиля. Появляются в
карточках коллекций/ачивок; не использовать как функциональные
иконки.

| Key | Discord | Fallback | Назначение |
|---|---|---|---|
| `badge_duelist` | `rz_badge_duelist` | ⚔️ | Дуэлянт |
| `badge_hunter` | `rz_badge_hunter` | 🏹 | Охотник |
| `badge_streak` | `rz_badge_streak` | 🔥 | Серийный игрок |
| `badge_marathon` | `rz_badge_marathon` | 🏃 | Марафонец |
| `badge_night_owl` | `rz_badge_night_owl` | 🦉 | Ночной игрок |
| `badge_early_bird` | `rz_badge_early_bird` | 🐦 | Ранний игрок |
| `badge_socialite` | `rz_badge_socialite` | �️ | Общительный |
| `badge_economist` | `rz_badge_economist` | 📊 | Экономист |
| `badge_sniper` | `rz_badge_sniper` | 🎯 | Снайпер |
| `badge_speedster` | `rz_badge_speedster` | ⚡ | Скоростной |
| `badge_perfectionist` | `rz_badge_perfectionist` | 💯 | Перфекционист |
| `badge_explorer` | `rz_badge_explorer` | 🧭 | Исследователь |
| `badge_veteran` | `rz_badge_veteran` | 🎖️ | Ветеран |
| `badge_spring` | `rz_badge_spring` | 🌷 | Весенний ивент |
| `badge_summer` | `rz_badge_summer` | ☀️ | Летний ивент |
| `badge_autumn` | `rz_badge_autumn` | 🍂 | Осенний ивент |
| `badge_winter` | `rz_badge_winter` | ⛄ | Зимний ивент |
| `badge_anniversary` | `rz_badge_anniversary` | 🎂 | Годовщина сервера |
| `badge_beta` | `rz_badge_beta` | 🧪 | Бета-участник |
| `badge_founder` | `rz_badge_founder` | 🏛️ | Основатель |
| `badge_streamer` | `rz_badge_streamer` | 🎙️ | Стример |
| `badge_mvp` | `rz_badge_mvp` | 🥇 | MVP ивента |
| `badge_legend` | `rz_badge_legend` | 🌟 | Легенда сервера |
| `badge_collector` | `rz_badge_collector` | 🗃️ | Коллекционер |

## 5. Legacy compatibility

- `EMOJI_IDS` и `FALLBACKS` не удалены; `em()` сохраняет прежнюю
  семантику до явной миграции интерфейса.
- `DECORATIVE_EMOJI_KEYS` semantics сохранены: decorative-ключи
  без custom ID возвращают `""`, а не Unicode emoji.
- Aliases действуют только в `rz_*` registry, не в `em()` для
  legacy-ключей: `rz_em("money")` → `rz_coin` 🪙, но
  `em("money")` → legacy 💰/`config.get_emoji`; `rz_em("winner")`
  → `rz_crown` 👑, но `em("winner")` → legacy 🥇/`FALLBACKS`;
  `em("check")` → `""` (decorative), `rz_em("check")` → ✅.
- `EMOJI_*` env/settings и `config.get_emoji()` consumers не
  меняются; rank-ключи регистрозависимы (`Gold` ≠ `gold`).
- Новые ключи (`rank_*`, `whoami_*`, `shop_*`, `badge_*`,
  `animated`) не имеют legacy-аналогов — миграция только
  через явный переход интерфейса на `rz_*` registry.

## 6. Правила использования

- Новые интерфейсы: `rz_em("coin")`/`em("rz_coin")` для текста;
  `emoji_component("rz_coin")`/`emoji_component("check")` для
  Button/SelectOption.
- Старые интерфейсы: `em()` без массовой миграции; не подменять
  `EMOJI_*`/`EMOJI_IDS` legacy-ключей `rz_*` env.
- В кнопках/select options: `emoji=emoji_component(...)` — не
  `label="✅ OK"` с custom tag внутри; `UiAction.emoji` принимает
  registry key/unicode/`PartialEmoji`.
- Максимум 1–2 meaningful emoji на карточку; decorative emoji не
  обязательны.
- Для ошибок/cooldown: `rz_warn`/`rz_cross` + semantic
  `AMBER`/`ROSE`.
- Для наград/денег: `rz_coin`/`rz_wallet`/`rz_gift` +
  `CHAMPAGNE`; `rz_star` не использовать для денег.
- `rz_lock` — закрытые регистрации/приватные данные, не обычные
  кнопки.
- Ранги: `emoji_component(f"rank_{tier}")` по тиру из
  `config.RANK_EMOJIS`; не смешивать с `badge_*`.
- Редкости: whoami → `whoami_{rarity}`, магазин →
  `shop_{rarity.value}`; не использовать общие `gem`/`star`.
- Анимированные: только для праздничных/крупных наград; в
  текстовых списках предпочитать статичные fallback.
- Коллекционные `badge_*` — только в коллекциях/ачивках, не в
  функциональных кнопках.
- Если emoji недоступен/удалён — текст остаётся корректным
  благодаря fallback/empty.
