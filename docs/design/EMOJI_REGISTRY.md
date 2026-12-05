# r!z3 Emoji Registry — Social Experience 5.0

Статус: **ФИНАЛЬНЫЙ каталог — 77 логических ключей (Emoji Registry 2.0)**.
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

## 4. Финальный каталог — 77 ключей (SESSION 21, Emoji Registry 2.0)


Всего ключей: **77**. Снятые ключи каталога 104 → compat-перенаправления `_RZ_COMPAT` (см. §5).

### 4.1 identity (5)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `flower` | `rz_flower` | 🌸 _(decorative)_ | — |
| `heart` | `rz_heart` | ❤️ _(decorative)_ | — |
| `moon` | `rz_moon` | 🌙 _(decorative)_ | — |
| `sparkle` | `rz_sparkle` | ✨ _(decorative)_ | — |
| `star` | `rz_star` | ⭐ _(decorative)_ | — |

### 4.2 social (8)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `cake` | `rz_cake` | 🎂 | — |
| `chat` | `rz_chat` | 💬 | — |
| `friends` | `rz_friends` | 🧑‍🤝‍🧑 | — |
| `group` | `rz_group` | 👪 | — |
| `invite` | `rz_invite` | 📩 | — |
| `profile` | `rz_profile` | 👤 | — |
| `rep` | `rz_rep` | 🌟 _(social)_ | — |
| `ring` | `rz_ring` | 💍 | — |

### 4.3 economy (10)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `bank` | `rz_bank` | 🏦 | — |
| `bet` | `rz_bet` | 🎲 | — |
| `case` | `rz_case` | 📦 | — |
| `coin` | `rz_coin` | 🪙 | — |
| `daily` | `rz_daily` | 📅 | — |
| `gift` | `rz_gift` | 🎁 | — |
| `item` | `rz_item` | 🎒 | — |
| `shop` | `rz_shop` | 🛒 | — |
| `transfer` | `rz_transfer` | 💸 | — |
| `wallet` | `rz_wallet` | 👛 | — |

### 4.4 competitive (7)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `blackjack` | `rz_blackjack` | 🃏 | — |
| `crown` | `rz_crown` | 👑 _(rank)_ | — |
| `match` | `rz_match` | ⚔️ | — |
| `screenshot` | `rz_screenshot` | 📸 | — |
| `shield` | `rz_shield` | 🛡️ | — |
| `streak` | `rz_streak` | 🔥 | — |
| `trophy` | `rz_trophy` | 🏆 | — |

### 4.5 system (10)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `bell` | `rz_bell` | 🔔 | — |
| `check` | `rz_check` | ✅ | — |
| `cross` | `rz_cross` | ❌ | — |
| `history` | `rz_history` | 🗂️ | — |
| `info` | `rz_info` | ℹ️ | — |
| `lock` | `rz_lock` | 🔒 | — |
| `search` | `rz_search` | 🔍 | — |
| `settings` | `rz_settings` | ⚙️ | — |
| `time` | `rz_time` | 🕐 | — |
| `warn` | `rz_warn` | ⚠️ | — |

### 4.6 hof (8)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `achievement` | `rz_achievement` | 🏅 _(decorative)_ | — |
| `podium_bronze` | `rz_podium_bronze` | 🥉 _(rank)_ | — |
| `podium_gold` | `rz_podium_gold` | 🥇 _(rank)_ | — |
| `podium_silver` | `rz_podium_silver` | 🥈 _(rank)_ | — |
| `trend_down` | `rz_trend_down` | 📉 | — |
| `trend_up` | `rz_trend_up` | 📈 | — |
| `weekly` | `rz_weekly` | 🗓️ | — |
| `whoami` | `rz_whoami` | 🔮 | — |

### 4.7 hof_badge (5)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `hof_economy` | `rz_hof_economy` | 🪙 _(rank)_ | — |
| `hof_elo` | `rz_hof_elo` | 🥇 _(rank)_ | — |
| `hof_rep` | `rz_hof_rep` | 🌟 _(rank)_ | — |
| `hof_ultimatum` | `rz_hof_ultimatum` | 🎯 _(rank)_ | — |
| `hof_xp` | `rz_hof_xp` | ⭐ _(rank)_ | — |

### 4.8 whoami (6)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `whoami_common` | `rz_whoami_common` | ⚪ _(rarity)_ | — |
| `whoami_epic` | `rz_whoami_epic` | 🟣 _(rarity)_ | — |
| `whoami_legendary` | `rz_whoami_legendary` | 🟠 _(rarity)_ | — |
| `whoami_mythic` | `rz_whoami_mythic` | 🔴 _(rarity)_ | — |
| `whoami_rare` | `rz_whoami_rare` | 🔵 _(rarity)_ | — |
| `whoami_uncommon` | `rz_whoami_uncommon` | 🟢 _(rarity)_ | — |

### 4.9 shop_rarity (4)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `shop_basic` | `rz_shop_basic` | 📦 _(rarity)_ | — |
| `shop_elite` | `rz_shop_elite` | 💠 _(rarity)_ | — |
| `shop_premium` | `rz_shop_premium` | ⭐ _(rarity)_ | — |
| `shop_special` | `rz_shop_special` | ✨ _(rarity)_ | — |

### 4.10 rank (10)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `rank_bronze` | `rz_rank_bronze` | 🥉 _(rank)_ | — |
| `rank_diamond` | `rz_rank_diamond` | 💎 _(rank)_ | — |
| `rank_elite_heroic` | `rz_rank_elite_heroic` | 🌪️ _(rank)_ | — |
| `rank_elite_master` | `rz_rank_elite_master` | 👑 _(rank)_ | — |
| `rank_gold` | `rz_rank_gold` | 🥇 _(rank)_ | — |
| `rank_grandmaster` | `rz_rank_grandmaster` | 🏆 _(rank)_ | — |
| `rank_heroic` | `rz_rank_heroic` | 🔱 _(rank)_ | — |
| `rank_master` | `rz_rank_master` | 🎯 _(rank)_ | — |
| `rank_platinum` | `rz_rank_platinum` | 💠 _(rank)_ | — |
| `rank_silver` | `rz_rank_silver` | 🥈 _(rank)_ | — |

### 4.11 animated (4)

| Key | Discord | Fallback | Aliases |
|---|---|---|---|
| `anim_case` | `rz_anim_case` | 🎁 _(animated)_ | — |
| `anim_mythic` | `rz_anim_mythic` | 🌠 _(animated; decorative)_ | — |
| `anim_wedding` | `rz_anim_wedding` | 💒 _(animated; decorative)_ | — |
| `confetti` | `rz_confetti` | 🎊 _(animated; decorative)_ | — |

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
