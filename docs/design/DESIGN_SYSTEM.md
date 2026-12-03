# r!z3 Social Experience 5.0 — Design System

Статус: **foundation batch реализован** на `feat/exp4-09-visual-identity`. Это не финальный редизайн всех интерфейсов: массовая миграция выполняется в SESSION 11–19 после каталога SESSION 10.

## 1. Концепция

**r!z3 — Social Experience 5.0**: Social First, Competitive Second.

r!z3 — социальное игровое сообщество, а не только турнирный сервер. Интерфейс должен быть спокойным, современным и приятным для длительного использования.

Принципы:

- Soft Dark Social: тёмный нативный Discord UI + мягкие пастельные акценты.
- Социальная идентичность игрока важнее игрового рейтинга на главной странице профиля.
- Турнирные интерфейсы остаются функциональными и профессиональными.
- Минимум визуального шума: без больших баннеров в повседневных сообщениях, без декоративных эмодзи «для красоты».
- Фиолетовый `Signature` — фирменный акцент, а не цвет всего интерфейса.
- Не имитировать кастомную тему клиента Discord: цвета применяются только там, где Discord позволяет (accents/roles/assets), текст остаётся нативным.

## 2. Approved Design Tokens

| Token | Hex | Роль |
|---|---:|---|
| `SIGNATURE` | `#B9A2DB` | Фирменный акцент, info/primary, competitive accent. |
| `PEARL` | `#E1D9EC` | Светлый текст/акценты для тёмных asset'ов и server identity. |
| `BLUSH` | `#D6B2C8` | Social cards: welcome, marriage, birthday, rep. |
| `MIST` | `#A8B8D0` | Нейтральный info/secondary, utility/system. |
| `SAGE` | `#AAC6B3` | Success, подтверждения, positive deltas. |
| `CHAMPAGNE` | `#D4C19F` | Reward/economy/achievement. |
| `ROSE` | `#CF9EA8` | Error/danger, блокировки, негативные действия. |
| `AMBER` | `#CEAF8C` | Warning/cooldown/intermediate states. |
| `NIGHT` | `#292630` | Глубокий нейтральный фон для asset'ов/ролей; не текст. |

Семантические алиасы сохранены для совместимости: `SUCCESS=SAGE`, `ERROR=ROSE`, `WARNING=AMBER`, `INFO=SIGNATURE`, `ECONOMY=CHAMPAGNE`, `NEUTRAL=MIST`, `BRAND=SIGNATURE`, `TOURNAMENT=SIGNATURE`, `PROFILE=BLUSH`, `CASE=CHAMPAGNE` и т.д. См. `utils/design/colors.py`.

### 2.1 Card families

| Family | Semantic accent (metadata) | Применение |
|---|---|---|
| `social` | `BLUSH` | Welcome, marriage, birthday, social notifications. |
| `utility` | `MIST` | Daily, balance, shop, inventory, help, whoami, team. |
| `competitive` | `SIGNATURE` | Tournament registration, draft, rooms, results, BR, Ultimatum, CASH CUP. |
| `system` | `MIST`/semantic kind | Errors, confirmations, warnings, restrictions, admin ops. |

Foundation helpers: `render_result(..., family=..., thumbnail=...)`, `social_result`, `utility_result`, `competitive_result`, `system_result`, `status_result` в `services/response_renderer.py`; `family_view`/`CARD_FAMILIES` в `utils/design/card_families.py`.

`family`/`accent` — семантические маркеры для вызывающего кода и будущих тем. Текущий `DesignView` не задаёт `accent_color`, поэтому глобальной цветовой полосы у существующих карточек не появляется; акцент выражается через `kind`, заголовок, thumbnail и текст.

## 3. Правила карточек

- Один заголовок, одна главная мысль, один основной блок действий.
- `kind` задаёт семантику: `success`, `error`, `warning`, `info`, `neutral`; `family` задаёт визуальное семейство.
- `Separator` — только между смысловыми блоками; в компактной карточке 0–2 разделителя.
- Эмодзи — новые интерфейсы через `rz_em()`/`emoji_component()`; legacy `em()` сохраняет прежнюю семантику до явной миграции. Максимум 1–2 meaningful emoji на карточку.
- Пользовательские строки экранируются; упоминания — только где нужны; `allowed_mentions` по умолчанию `none`.
- Комнаты/ID/пароли — `inline code`; время — `<t:...:R>`.
- Длинные списки — пагинация/select/отдельная карточка, не простыня текста.
- Читаемость: ~350–400 px mobile width; длинные блоки разбивать.

## 4. Social cards — final decision

Compact thumbnail **утверждён**. Welcome не является исключением.

Большие `MediaGallery`-баннеры удаляются из концепции для:

- Welcome.
- Marriage.
- Divorce.
- Birthday.
- Обычных социальных уведомлений.

Если legacy `compose()`/CV2 adapter конфликтует с компактным Embed, используется точечное решение без изменения глобального поведения всех карточек.

### 4.1 Welcome text contract

Title:

```text
welcome to r!z3, enjoy your stay!
```

Description:

```text
{user_mention} добро пожаловать ♡
начни с этих каналов:

✿・{info_channel}
✿・{roles_channel}
✿・{chat_channel}
```

Footer:

```text
♡ наше сообщество стало больше — теперь нас {member_count}
```

Реализация: `social_result`/`family_view` с `thumbnail` (Section+Thumbnail), реальный `member_count`, без MediaGallery banner. Согласование шаблона с SESSION 07 обязательно; не создавать две конкурирующие реализации welcome.

## 5. Emoji Registry

Архитектура `rz_*` registry утверждена; финальный каталог — 104 ключа (54 основных + 10 ранговых + 6 whoami + 4 shop rarity + 6 анимированных + 24 коллекционных), реализован в `utils/design/emojis.py` (см. `EMOJI_REGISTRY.md`):

- Discord-имена с префиксом `rz_`; aliases действуют в registry (`favorite→heart`, `team→friends`, `money→coin`, `winner→crown`, `fire→streak` и т.д.), но не меняют legacy `em()` для старых ключей.
- Static/animated custom emoji; Unicode fallback для функциональных элементов; декоративные эмодзи могут отсутствовать без поломки текста (`cloud` → `""`).
- Production/staging env: `RZ3_EMOJI_PROFILE`, `RZ3_EMOJI_{PROFILE}_{KEY}`, `RZ3_EMOJI_{KEY}`; missing/invalid profile → generic, без автоматического production.
- Валидация snowflake ID/name/animated flag; безопасный fallback при missing/invalid/deleted emoji (точная проверка `guild.emojis` по ID/имени/animated).
- `rz_em()` для текста новых интерфейсов; `em()` — legacy-compatible; `emoji_component()` для Button/SelectOption/`UiAction.emoji` (`PartialEmoji`/unicode/None).

Реальные Discord Emoji IDs не выдумываются и не коммитятся; Railway variables не меняются.

## 6. Scope Update — SESSION 10 exclusions

Не проектировать новые интерфейсы для функций, утверждённых к удалению в SESSION 10:

- Ranked Matchmaking.
- MM Ready Check.
- OCR.
- Питомцы и все связанные механики.
- Гардероб Free Fire.
- Рамки профиля.
- Цветовая косметика.
- Цветовые роли магазина.
- Отдельная система модерации.
- Coin Flip.
- Dice Roll.
- Старые неиспользуемые игры.

Сохраняются согласно политике скрытия: Guess Number, High-Low, Roulette, Math Quiz, Cash Cup.

SESSION 09 не удаляет эти системы и сохраняет совместимость с текущим кодом до интеграции SESSION 10. Они исключены из будущих публичных дизайн-макетов.

## 7. Compatibility

- Существующие импорты `utils.design.colors.*` и `utils.design.emojis.em/FALLBACKS/EMOJI_IDS` сохранены; `em()` сохраняет legacy-семантику (`DECORATIVE_EMOJI_KEYS`, case-sensitive ranks, `config.get_emoji`, `EMOJI_*`).
- `render_result()` остаётся backward compatible: новые параметры `family`/`thumbnail` optional; default `family="system"`; `UiAction.emoji` optional и не меняет custom_id/права/capabilities/publicity/confirm semantics.
- `actions` можно передавать generator'ом: renderer материализует iterable один раз, `has_confirm` не теряется.
- Component payloads проверяются реальными `to_components()`/`to_component_dict()` (Section+Thumbnail, без MediaGallery banner и без `accent_color`-полосы), не только metadata serializer.
- `compose()`/legacy embed path не меняется глобально.
- Persistent views, custom_id, права, ephemeral/public, hidden MM, экономика/ELO/SR/XP/REP/ставки — без изменений.

## 8. Что дальше

- SESSION 10: финальный emoji catalog и решения по удаляемым системам.
- SESSION 11–19: поэтапный редизайн Social/Utility/Competitive/System интерфейсов поверх foundation.
- Server identity proposals — только после отдельного approval.
