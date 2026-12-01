# Experience 4.0 — UI_CONTRACT (Session 00 → 04/05/06/07)

Контракты фиксируются ДО реализации 05/06/07. Имена API — по существующему
коду `utils/design/` (проверено на `abe1509c`). Новые имена — предложения,
финализирует Session 04 в `services/response_renderer.py` (рабочее имя).

## 1. Существующая база (не дублировать)

| Назначение | API | Файл |
|---|---|---|
| CV2 view с заголовком/accent | `DesignView(title, accent, timeout)` + `.text()/.lines()/.sep()/.row()/.section_text()/.component()` | `utils/design/layouts.py` |
| Готовые тематические карточки | `success_view/error_view/warning_view/info_view/profile_view/economy_view/ranking_view/tournament_view/match_view/queue_view/result_view/shop_view/game_view/moderation_view/menu_view` | `utils/design/layouts.py:148–400` |
| Embed+View → CV2 | `compose(embed, view, *, accent, text, top_media, top_media_inside)` | `utils/design/adapter.py:600` |
| Простой текст → V2 | `text_card(content, *, accent, title, timeout)` | `adapter.py:683` |
| Правка существующего V2-сообщения | `smart_view(message, view)` / `swap_view` | `adapter.py:792,714` |
| Кнопки/select | `btn(...)`, `action_row(...)`, `select(...)`, `option(...)` | `utils/design/components.py` |
| TextDisplay/Separator/Section, чанкование | `text_display`, `separator(large, visible)`, `section`, `chunk_text`, `CardBuilder` | `utils/design/containers.py` |
| Палитра | `colors.py`: BG/PANEL/BRAND/TEXT*/DIVIDER/SUCCESS/ERROR/WARNING/INFO/ECONOMY/NEUTRAL + семантические алиасы; тематические TOURNAMENT/DRAFT/MATCH | `utils/design/colors.py` |
| Отправка/редактирование карточек | `send_card`, `edit_card` | `layouts.py:401,420` |
| Обёртка всех app-команд (автор/аватар/meta) | `meta.install()`, `meta.wrap_all_commands(tree)` | `utils/design/meta.py`, вызов в `bot.py` (root) `setup_hook` |

## 2. Правила рендера (обязательные для 05/06/07)

R-1. **Только CV2.** Новые ответы — `discord.ui.LayoutView` через
`DesignView`/`compose`/`text_card`/`layouts.*_view`. Запрещены новые
`Embed`-only ответы и `allowed_mentions` без `none()`.
`AllowedMentions.none()` — дефолт; пинг только по существующим правилам
с явным allowlist.

R-2. **Сепараторы — нативные.** `containers.separator()` / `DesignView.sep()`.
Запрещены рисованные линии `────`, `━━━`, повторяющиеся декоративные
полосы. Одна карточка = один `Container`; `accent_color` не задаём
(см. `colors.py` docstring, `containers.py`).

R-3. **Фирменная палитра.** Только константы `utils/design/colors.py`.
Никаких новых глобальных тем; тематические акценты — существующие
TOURNAMENT/DRAFT/MATCH/… при необходимости расширять enum в colors.py
через Session 04, не локальными hex.

R-4. **Текст, не только цвет.** Статусы дублируются словом/эмодзи
(✅/❌/⚠️ + текст). Доступность: контраст TEXT на PANEL/BG, длинные
ники не ломают вёрстку (chunk_text), отсутствие кастомных эмодзи —
fallback на unicode.

R-5. **Mobile 320–390px и desktop.** Текстовые блоки ≤ лимитов
TextDisplay; кнопки ≤ 5 в ряду (`btn`/`action_row` валидируют);
нет горизонтального скролла; long-press/select работает.

R-6. **Редактирование.** Обновление панели — через `smart_view(message,…)`
или `edit_card`; никогда не редактировать публичное сообщение вместо
ephemeral-ответа. Component-ответы: ephemeral `defer(thinking=True)`
или followup; ACK до истечения interaction token (≤3s на, 15min webhook).

## 3. Предлагаемые контракты (hand-off 04 → 05/06/07)

### C-1. Render result DTO

```python
@dataclass(frozen=True)
class RenderResult:
    view: discord.ui.LayoutView      # готовая V2-карточка
    ephemeral: bool = False
    allowed_mentions: discord.AllowedMentions = discord.AllowedMentions.none()
    flags: frozenset[str] = frozenset()   # см. C-3
```

Правило: вся UI-сборка hub/panel возвращает `RenderResult`, а не
`(content, embed, view)`-кортежи. Legacy-адаптер для старых ответов —
внутри renderer'а, не в бизнес-коде.

### C-2. Action/visibility/error metadata

```python
@dataclass(frozen=True)
class UiAction:
    custom_id: str                    # "hub:tournament:<id>:<action>"
    label: str                        # русский, «ты»-обращение для player UI
    style: discord.ButtonStyle
    disabled: bool = False
    requires: frozenset[str] = frozenset()  # capability keys, C-4
    confirm: bool = False             # деструктив → modal/confirm

@dataclass(frozen=True)
class UiError:
    code: str                         # стабильный машинный код
    text: str                         # player-facing, русский
    severity: str = "error"           # info|warning|error
    retryable: bool = False
    admin_hint: str | None = None     # только для админ-видимых ошибок
```

Правила: custom_id несёт `(kind, guild_id?, entity_id, action)` и
парсится единым helper'ом (Session 04 предоставляет
`parse_custom_id`/`build_custom_id` — защита от коллизий и >100 chars).
`UiError` маппится на `error_view`/`warning_view`; stacktrace — только
в логи, не в UI. Отказ/неизвестность не превращается в ложный успех
и не в нули (SESSION 00 §обязательный контракт).

### C-3. Capability/feature flags

Ключи — строковые, регистрируются в `settings_registry.py` как
`feature.<name>_enabled` (scope `both`, default `False` для новых панелей)
+ `ALLOWED_GUILD_IDS`/тестовый guild env для первой волны. UI получает
`capabilities: frozenset[str]` из единой точки (Session 01 реализует
read-path `resolve_capabilities(guild_id) -> frozenset[str]`);
кнопка с невыполненным `requires` — `disabled=True` + текст причины,
не скрывается молча (кроме MM hidden-очередей — те не показываются
вовсе, по действующим правилам).

### C-4. Message bindings (предложение единого слоя — владелец Session 04/08)

```sql
CREATE TABLE IF NOT EXISTS ui_message_bindings (
    guild_id    BIGINT      NOT NULL,
    kind        TEXT        NOT NULL,   -- 'tournament_hub','player_hub','info_panel',…
    channel_id  BIGINT      NOT NULL,
    message_id  BIGINT      NOT NULL,
    version     INTEGER     NOT NULL DEFAULT 1,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, kind, channel_id, message_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ui_bindings_kind_guild
    ON ui_message_bindings (guild_id, kind) WHERE kind IN ('…singleton kinds…');
```

Альтернатива без новой таблицы — расширить `storage/info_store.py`
(там уже есть panel bindings). Решение фиксируется в DECISIONS.md (D-3)
до миграций. Требования: идемпотентная запись, восстановление после
рестарта через `message_id`+`channel_id`, версия для stale-edit
защиты, отсутствие удаления чужих сообщений.

### C-5. Сериализация fixtures

Каждая новая панель отдаёт pytest-fixture: входной DTO → serialized
LayoutView (children/custom_id/флаги) + golden-строки для ключевых
состояний (empty/loading/error/permission-denied). Формат fixture —
по образцу существующих `tests/test_event_card_ui.py`,
`test_squad_compact_ui_30.py`. 08 собирает их в общую матрицу.

## 4. Feature flags и rollback (rev.2 — обязательные требования)

F-1. **Default OFF.** Каждый новый panel-kind имеет
`feature.<name>_enabled` (`settings_registry.py`, scope `both`,
default `False`) + guild-allowlist через `ALLOWED_GUILD_IDS` или
guild-настройку. Включение — только на тестовом guild
`1568311292329074798` до GO.

F-2. **Проверка в каждом callback.** Флаг/capability проверяется
в обработчике каждого button/select/modal — не только при рендере.
Рендер может кэшироваться/переиспользоваться; callback —
авторитетная точка. При отказе — ephemeral-ответ с причиной,
не молчание и не ложный успех.

F-3. **Защита от обхода через старые custom_id.** Dispatch новых
элементов — только через `build_custom_id` с новыми префиксами
(`hub:`/`phub:`/`info:`). Если флаг выключен — даже старые
опубликованные сообщения с этими custom_id обязаны отдавать
deactivated-ответ (F-4), а не выполнять действие. Существующие
public custom_id не затрагиваются.

F-4. **Деактивация опубликованных карточек.** При выключении флага
карточки не удаляются и message_id не теряются: следующий
callback/edit рендерит состояние «панель отключена» (через
`error_view`/`warning_view` или dedicated disabled-card) —
игрок не получает мёртвые кнопки. При включении — карточка
возвращается к нормальному рендеру без пересоздания сообщения.

F-5. **Сохранение идентификаторов.** `message_id`, `channel_id`,
`custom_id` существующих сообщений не меняются и не
перепривязываются без version-check (C-4 bindings, `version`
increment). Массовая замена сообщений — только по решению
владельца.

F-6. **Rollback без потери данных.** Автоматический rollback =
выключение флагов + deploy предыдущего SHA. **Запрещены**
`DROP TABLE`/`DROP COLUMN`/любые деструктивные миграции в
rollback-пути; новые таблицы/колонки additive и игнорируются
старым кодом. Порядок безопасного отката: (1) flags OFF —
карточки деактивируются без битых кнопок; (2) deploy prev SHA;
(3) данные остаются. Удаление новых таблиц — отдельная
additive-миграция по явному решению владельца, не автоматически.

## 5. Что НЕ входит в контракт

- Формулы ELO/SR, цены, правила режимов — вне UI-слоя.
- Новые public custom_id без записи в реестр (DECISIONS D-4).
- Legacy-миграция всех ответов бота — только по мере касания модулей
  (05/06/07), остальное — отдельный backlog.
