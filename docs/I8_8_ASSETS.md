# I8.8 — Финальные ассеты: реестр, роли, эмодзи

Утверждённый пакет `riz3_I8_8_release_bundle.zip` интегрирован без
генерации новой графики. Все имена, HEX-пары, силуэты и композиции —
точная копия `roles.json` / `asset_manifest.json`.

## Инвентарь (44 значка)

| Группа | Кол-во | Файлы |
|---|---|---|
| Цветовые (обычные) | 15 | `assets/roles/{iskra,yantar,sun,lime,jade,mint,sky,sapphire,iris,wisteria,sakura,ruby,maple,pearl,shadow}.png` |
| Цветовые (бустеры) | 5 | `assets/roles/{moonlight,dawn,cosmos,kitsune,ether}.png` |
| Уведомления | 3 | `assets/roles/{events,news,free_fire}.png` |
| Функциональные | 6 | `assets/roles/{boy,girl,organizer,admin,bot,member}.png` |
| Core-эмодзи | 15 | `assets/emoji/{birthday,boost,cancel,chat,coin,confirm,flower,guild_tag,heart,invite,moon,rep,ring,sparkle,voice}.png` |

Каталог ролей: `assets/roles/catalog.json` ( валидируется при
импорте `services/role_catalog.py`; ошибка → пустой каталог,
fail-closed). Манифест: `assets/asset_manifest.json`.

## Эмодзи-реестр

`config.py`: `ASSET_EMOJIS` (env `EMOJI_ASSET_<NAME>` = Discord
emoji ID), `ASSET_EMOJI_FALLBACKS` (Unicode), `ASSET_EMOJI_USAGE`,
`get_asset_emoji(name)` → `<:name:id>` или fallback.

- Имена тегов = ключи ассетов (`birthday`, `boost`, …) — PNG
  загружаются на сервер под этими именами.
- Без env ID — Unicode fallback; ID не выдумываются.
- Существующие ключи (`RANK_EMOJIS`, `GAME_EMOJIS`, `ICON_EMOJIS`,
  `STANDARD_EMOJIS`, rank-эмблемы, GIF монеты `assets/coin_flip/`)
  не затронуты — `asset:coin` ≠ gif монетки.

### Карта использования

| Ключ | Unicode | Предполагаемая поверхность |
|---|---|---|
| birthday | 🎂 | дни рождения, поздравления |
| boost | 🚀 | буст-статус, бустерские поверхности |
| cancel | 🚫 | отмена операций |
| chat | 💬 | основной чат |
| coin | 🪙 | валюта в UI (не gif монетки) |
| confirm | ✔️ | подтверждение ставок/покупок |
| flower | 🌸 | социальные/праздничные поверхности |
| guild_tag | 🏷️ | тег сервера, инвайты |
| heart | ❤️ | репутация/социальные реакции |
| invite | ✉️ | приглашения (/invites) |
| moon | 🌙 | ночные/ивентовые поверхности |
| rep | ⭐ | репутация, рейтинги |
| ring | 💍 | браки/отношения |
| sparkle | ✨ | премиум/новое |
| voice | 🔊 | войс-активность |

## Цветовые роли

Каталог: `services/role_catalog.py`. Discord role ID задаются
владельцем через `discord.role_map` (json, Control Center) или env
`DISCORD_ROLE_MAP`. Без ID — fail-closed.

- 15 `regular` + 5 `booster`: взаимоисключающие — при выборе
  снимаются ВСЕ остальные цветовые роли (`assign_color`).
- `booster`-цвета требуют `BOOSTER_ROLE_ID` при каждом клике;
  потеря бустер-статуса → роль недоступна (проверка в callback,
  уже выданная роль не снимается автоматически — см. примечание).
- Роли не дают прав — только цвет ника/иконку; иерархия
  проверяется против `bot.top_role` при каждом назначении.

## Роли уведомлений и пол

- `notification` (events/news/free_fire) — независимый multi-assign,
  не связан с цветом.
- `boy`/`girl` — взаимоисключающая пара, независима от цвета.
- `organizer`, `admin`, `bot`, `member` — `self_assign=false`:
  через пользовательский select НЕ выдаются (только админка/автоматика).
  Существующие права, иерархия, ACL не меняются.

## Панель ролей

`services/d8_panels.build_roles_view` → `social_panel_style.build_roles`
(`interactive` режим) + persistent dispatcher
`services/role_selects.RoleSelectItem` (`rz3:roles:{gid}:{kind}`,
color/boost/notif/gender). Каждый клик: guild-match →
panel_binding_guard(slot `roles`) → свежий member → role_map →
каталог → назначение. Отклонённые значения → ephemeral отказ.

Без настроенного `discord.role_map` панель остаётся в owner freeze
(disabled selects) — обратная совместимость.

## Dry-run

`await role_catalog.dry_run_plan(guild)` — read-only отчёт:
configured/missing IDs, наличие роли на guild, позиция vs
bot.top_role, иконка/цвет, флаги self_assign/below_bot. Ничего не
создаёт и не назначает. Использовать перед созданию ролей.

## Необходимые ID (заполняет владелец)

| Сущность | Где задать |
|---|---|
| 29 Discord role ID | `discord.role_map` = `{"iskra": …, …}` |
| 15 emoji ID | env `EMOJI_ASSET_*` |
| BOOSTER_ROLE_ID | env (уже `1207709399016013887`) |
| ACCESS_ROLE_ID | env (уже `1566949895078940672`) |

## Staging-чеклист (I9.4)

1. Создать 29 ролей на тестовом сервере, выставить HEX-цвета и
   иконки из `assets/roles/*.png`, заполнить `discord.role_map`.
2. Загрузить 15 эмодзи под ключевыми именами, прописать
   `EMOJI_ASSET_*`.
3. `/d8panel roles` → проверить selects, взаимоисключение, бустер-гейт.
4. Проверить градиенты/role icons на реальном клиенте (desktop/mobile,
   светлая/тёмная темы) — зависит от уровня буста; зафиксировать
   ограничения, НЕ подменять молча.
5. Рестарт бота → persistent selects живы; повторные клики
   идемпотентны; потеря бустер-роли → отказ на следующий выбор.
