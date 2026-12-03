# r!z3 Emoji Registry — Social Experience 5.0

Статус: **архитектура approved with changes; каталог provisional до SESSION 10**. Реализация foundation + hardening: `utils/design/emojis.py` (`RZ_EMOJI_SPECS`, `resolve_rz_emoji`, `resolve_legacy_emoji`, `resolve_emoji`, `rz_em`, `em`, `emoji_component`).

## 1. Визуальный стиль

- **Soft Matte** — decorative/social emoji: без глянца, без свечения, читаемы в 16–24 px.
- **Duotone** — functional icons: спокойные двухцветные формы для статусов/действий.
- **Rank/rarity hierarchy** — отдельная визуальная иерархия для рангов и редкостей; не смешивать с decorative.
- Минимум глянца и glow; хорошая читаемость на светлой/тёмной теме Discord.

## 2. Архитектура

`EmojiSpec`:

```text
key            = heart                 # логический ключ без rz_
discord_name   = rz_heart              # имя на Discord-сервере
category       = decorative|social|gaming|economy|system
fallback       = ❤️ | None             # None = чисто декоративный, может отсутствовать
animated       = false
aliases        = [favorite, ...]       # legacy logical keys
style          = matte|duotone
hierarchy      = base|social|reward|rank
provisional    = true                  # до финального каталога SESSION 10
```

Префикс Discord-имён: `rz_`. Legacy-система (`EMOJI_IDS`, `FALLBACKS`, `config.get_emoji`, `EMOJI_*` env) сохранена отдельно: `em()` по-прежнему использует старые ключи без `rz_`-aliases, пока интерфейсы явно не мигрированы. Новые интерфейсы используют `rz_*` registry через `rz_em()`/`resolve_rz_emoji()`/`emoji_component()`; `em("rz_*")` делегируется в registry.

## 3. Разрешение

Text API:

- `em(name, *, guild=None) -> str` — backward-compatible legacy resolver; только `rz_`-имена делегируются в registry.
- `rz_em(name, *, guild=None) -> str` — Social 5.0 registry text.
- `resolve_rz_emoji(name, *, guild=None) -> EmojiResolution` — registry resolution.
- `resolve_legacy_emoji(name) -> EmojiResolution` — legacy resolution для component helpers.
- `resolve_emoji(name, *, guild=None) -> EmojiResolution` — dispatcher для component helpers: `rz_*`/aliases → registry, остальные → legacy.
- `emoji_component(name, *, guild=None) -> PartialEmoji | str | None` — Button/SelectOption emoji.

Порядок для `rz_*`/aliases:

1. `RZ3_EMOJI_{PROFILE}_{KEY}` — только если `RZ3_EMOJI_PROFILE=production|staging` явно задан.
2. `RZ3_EMOJI_{KEY}` — generic override; применяется при любом валидном/пустом/invalid profile.
3. `EMOJI_IDS['rz_*']` — только Discord-имена `rz_*`; legacy ключи вроде `coin` не подменяют `rz_coin`.
4. Unicode `fallback` или `""` для декоративных без fallback.

Для legacy-ключей `em()` сохраняет прежний путь: `EMOJI_IDS` → `DECORATIVE_EMOJI_KEYS` → `config.get_emoji()` (`EMOJI_*`, ranks/icons/games) → `FALLBACKS`/`name`. Регистр ключа не нормализуется: rank-ключи `Gold`/`Elite Heroic` регистрозависимы.

### 3.1 Env-формат

```text
RZ3_EMOJI_PROFILE=production|staging   # optional; missing/invalid → generic
RZ3_EMOJI_PRODUCTION_HEART=rz_heart:1234567890123456789
RZ3_EMOJI_STAGING_HEART=<a:rz_heart_staging:2234567890123456789>
RZ3_EMOJI_HEART=3234567890123456789   # generic, имя = rz_heart
```

Profile rules: `production`/`prod` и `staging` включают только соответствующие `RZ3_EMOJI_{PROFILE}_{KEY}`. Пустой или неизвестный `RZ3_EMOJI_PROFILE` → warning + `generic`: profile-specific переменные игнорируются, generic `RZ3_EMOJI_{KEY}` и `EMOJI_IDS['rz_*']` продолжают работать. Это исключает автоматический переход staging→production.

Принимаются форматы: `id`, `name:id`, `name:id:animated`, `<:name:id>`, `<a:name:id>`. ID — Discord snowflake (15–19 digits, ≤ `2^63-1`); animated flag строгий (`a/animated/true/1/yes` или `0/false/no/static/none`); для registry env/EMOJI_IDS имя должно начинаться с `rz_`.

### 3.2 Безопасность

- Invalid env/ID/name/animated flag → `logger.warning` + safe fallback; бот не падает из-за эмодзи.
- `guild=` проверяет `guild.emojis` по точному ID; имя и animated-флаг учитываются, когда известны. Совпадение только по имени при другом ID = emoji отсутствует → fallback.
- Custom emoji ID не коммитятся; production/staging значения живут только в env соответствующего контура; реальные Railway variables не меняются агентом.
- `emoji_component()` принимает `rz_*`/aliases, unicode emoji и полный `<:name:id>`/`<a:name:id>` tag; произвольный текст → `None`. Custom → `discord.PartialEmoji`, unicode → строка, недоступный/невалидный → безопасный fallback/`None`.

## 4. Provisional collection — 30 emoji

Окончательный каталог формируется после SESSION 10. Текущий `RZ_EMOJI_SPECS` — рабочий provisional набор.

| Key | Discord name | Category | Fallback | Style | Aliases |
|---|---|---|---|---|---|
| `heart` | `rz_heart` | decorative | ❤️ | matte | `favorite` |
| `sparkle` | `rz_sparkle` | decorative | ✨ | matte | `a_sparkle` |
| `moon` | `rz_moon` | decorative | 🌙 | matte | — |
| `flower` | `rz_flower` | decorative | 🌸 | matte | — |
| `star` | `rz_star` | decorative | ⭐ | matte | `a_star` |
| `cloud` | `rz_cloud` | decorative | — | matte | — |
| `profile` | `rz_profile` | social | 👤 | duotone | — |
| `friends` | `rz_friends` | social | 👥 | duotone | `team`, `partners` |
| `ring` | `rz_ring` | social | 💍 | duotone | — |
| `cake` | `rz_cake` | social | 🎂 | duotone | — |
| `chat` | `rz_chat` | social | 💬 | duotone | `comment` |
| `rep` | `rz_rep` | social | 🌟 | duotone | — |
| `trophy` | `rz_trophy` | gaming | 🏆 | duotone | `tournament` |
| `match` | `rz_match` | gaming | ⚔️ | duotone | `sword` |
| `shield` | `rz_shield` | gaming | 🛡️ | duotone | `moderation` |
| `kill` | `rz_kill` | gaming | 💀 | duotone | `skull` |
| `crown` | `rz_crown` | gaming | 👑 | duotone | `winner` |
| `streak` | `rz_streak` | gaming | 🔥 | matte | `fire` |
| `coin` | `rz_coin` | economy | 🪙 | duotone | `money` |
| `wallet` | `rz_wallet` | economy | 👛 | duotone | `bank` |
| `gift` | `rz_gift` | economy | 🎁 | duotone | — |
| `shop` | `rz_shop` | economy | 🛒 | duotone | — |
| `item` | `rz_item` | economy | 🎒 | duotone | `inventory` |
| `gem` | `rz_gem` | economy | 💎 | duotone | `case_elite` |
| `check` | `rz_check` | system | ✅ | duotone | `success` |
| `cross` | `rz_cross` | system | ❌ | duotone | `error` |
| `warn` | `rz_warn` | system | ⚠️ | duotone | `warning` |
| `time` | `rz_time` | system | 🕐 | duotone | `clock` |
| `lock` | `rz_lock` | system | 🔒 | duotone | `security`, `block` |
| `info` | `rz_info` | system | ℹ️ | duotone | — |

## 5. Legacy compatibility

- `EMOJI_IDS` и `FALLBACKS` не удалены; `em()` сохраняет прежнюю семантику до явной миграции интерфейса.
- `DECORATIVE_EMOJI_KEYS` semantics сохранены: decorative-ключи без custom ID возвращают `""`, а не Unicode emoji.
- Aliases действуют только в `rz_*` registry, не в `em()` для legacy-ключей: `rz_em("money")` → `rz_coin` 🪙, но `em("money")` → legacy 💰/`config.get_emoji`; `rz_em("winner")` → `rz_crown` 👑, но `em("winner")` → legacy 🥇/`FALLBACKS`; `em("check")` → `""` (decorative), `rz_em("check")` → ✅.
- `EMOJI_*` env/settings и `config.get_emoji()` consumers не меняются; rank-ключи регистрозависимы (`Gold` ≠ `gold`).
- SESSION 10 может изменить финальный состав; aliases должны сохранять старые ключи или дать migration map.

## 6. Правила использования

- Новые интерфейсы: `rz_em("coin")`/`em("rz_coin")` для текста; `emoji_component("rz_coin")`/`emoji_component("check")` для Button/SelectOption.
- Старые интерфейсы: `em()` без массовой миграции; не подменять `EMOJI_*`/`EMOJI_IDS` legacy-ключей `rz_*` env.
- В кнопках/select options: `emoji=emoji_component(...)` — не `label="✅ OK"` с custom tag внутри; `UiAction.emoji` принимает registry key/unicode/`PartialEmoji`.
- Максимум 1–2 meaningful emoji на карточку; decorative emoji не обязательны.
- Для ошибок/cooldown: `rz_warn`/`rz_cross` + semantic `AMBER`/`ROSE`.
- Для наград/денег: `rz_coin`/`rz_wallet`/`rz_gift` + `CHAMPAGNE`; `rz_star` не использовать для денег.
- `rz_lock` — закрытые регистрации/приватные данные, не обычные кнопки.
- Если emoji недоступен/удалён — текст остаётся корректным благодаря fallback/empty.
