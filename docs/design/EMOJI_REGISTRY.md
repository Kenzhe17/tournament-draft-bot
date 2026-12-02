# r!z3 Emoji Registry — Social Experience 5.0

Статус: **архитектура approved with changes; каталог provisional до SESSION 10**. Реализация foundation: `utils/design/emojis.py` (`RZ_EMOJI_SPECS`, `resolve_emoji`, `em`, `emoji_component`).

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

Префикс Discord-имён: `rz_`. Существующие логические ключи (`EMOJI_IDS`, `FALLBACKS`, `em()`) сохранены через aliases и legacy path.

## 3. Разрешение

`resolve_emoji(name, *, guild=None) -> EmojiResolution`; `em(name, *, guild=None) -> str`; `emoji_component(name, *, guild=None) -> PartialEmoji | str | None`.

Порядок для `rz_*`/aliases:

1. `RZ3_EMOJI_{PROFILE}_{KEY}` — profile из `RZ3_EMOJI_PROFILE` (`production` default, `staging`).
2. `RZ3_EMOJI_{KEY}` — generic override.
3. `EMOJI_IDS[...]` — transitional legacy IDs (могут использовать non-`rz_` имена; env `rz_*` строже).
4. Unicode `fallback` или `""` для декоративных без fallback.

Для legacy-ключей вне registry сохраняется старый путь: `EMOJI_IDS` → `config.get_emoji()` → `FALLBACKS`/`name`.

### 3.1 Env-формат

```text
RZ3_EMOJI_PROFILE=production|staging
RZ3_EMOJI_PRODUCTION_HEART=rz_heart:1234567890123456789
RZ3_EMOJI_STAGING_HEART=<a:rz_heart_staging:2234567890123456789>
RZ3_EMOJI_HEART=3234567890123456789   # generic, имя = rz_heart
```

Принимаются форматы: `id`, `name:id`, `name:id:animated`, `<:name:id>`, `<a:name:id>`. ID — numeric snowflake (15–20 digits); для registry env имя должно начинаться с `rz_`.

### 3.2 Безопасность

- Invalid env/ID/name → `logger.warning` + fallback; бот не падает из-за эмодзи.
- `guild=` позволяет проверить `guild.emojis`: известное отсутствие → fallback вместо битого тега.
- Custom emoji ID не коммитятся; production/staging значения живут только в env соответствующего контура.
- `emoji_component()` возвращает `discord.PartialEmoji` для custom, unicode-строку для fallback или `None`; использовать в `Button(emoji=...)` и `SelectOption(emoji=...)`, не вставлять `<:name:id>` в label.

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

- `EMOJI_IDS` и `FALLBACKS` не удалены; старые ключи работают.
- Aliases не меняют business logic: `em("money")` → `rz_coin` fallback 🪙; `em("winner")` → `rz_crown` fallback 👑.
- Legacy ключи вне registry (`daily`, `dice`, `rating`, `medal`, `num_*`, rank emojis и др.) продолжают использовать `config.py`/`EMOJI_*` env path.
- SESSION 10 может изменить финальный состав; aliases должны сохранять старые ключи или дать migration map.

## 6. Правила использования

- В тексте: `em("check")`, `em("rz_coin")`.
- В кнопках/select options: `emoji=emoji_component("check")` — не `label="✅ OK"` с custom tag внутри.
- Максимум 1–2 meaningful emoji на карточку; decorative emoji не обязательны.
- Для ошибок/cooldown: `rz_warn`/`rz_cross` + semantic `AMBER`/`ROSE`.
- Для наград/денег: `rz_coin`/`rz_wallet`/`rz_gift` + `CHAMPAGNE`; `rz_star` не использовать для денег.
- `rz_lock` — закрытые регистрации/приватные данные, не обычные кнопки.
- Если emoji недоступен/удалён — текст остаётся корректным благодаря fallback/empty.
