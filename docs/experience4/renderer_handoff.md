# SESSION 04 — renderer_handoff.md (API v1)

**Ветка:** `feat/exp4-04-response-design` → base `integration/experience4`
**Baseline:** `abe1509c92fbcec0a3097a42637c22647266b616` (integration HEAD `2a41d63e`)
**Статус:** foundation + первая волна миграций ответов. Live-проверки NOT RUN (нет разрешения).

Документ — handoff контрактов C-1..C-5 и F-1..F-6 для Sessions 05/06/07
и patch requests для Session 08.

---

## 1. Что реализовано (foundation)

| Контракт | Реализация | Файл |
|---|---|---|
| C-1 RenderResult | `RenderResult(view, ephemeral, allowed_mentions, flags, hints)` | `services/response_renderer.py` |
| C-2 UiAction/UiError | frozen dataclasses; `render_result`, `error_result` | `services/response_renderer.py` |
| C-2 custom_id | `build_custom_id`/`parse_custom_id`/`is_managed_custom_id`, ≤100 chars, namespace `hub:`/`phub:`/`info:`/`cfg:` | `utils/design/custom_ids.py` |
| C-3 capabilities | `UiAction.requires` vs `capabilities: frozenset[str]`; `capabilities_for(guild_id)` — читает `services.capabilities.resolve_capabilities` (Session 01), при отсутствии модуля → `frozenset()` (fail-closed) | `services/response_renderer.py` |
| C-4 bindings | `ui_bindings_store` — `bot_settings` JSON backend (ключ `ui_bindings`), memory+file fallback, per-guild lock, version per kind | `storage/ui_bindings_store.py` |
| C-5 fixtures | `serialize_layout_view`/`serialize_result` → JSON-stable dict; golden-тесты в `tests/test_response_renderer.py` | `services/response_renderer.py`, `tests/` |
| F-1..F-4 flags | `panel_enabled` (fail-closed: незарегистрированный ключ → False), `ensure_panel_enabled` (проверка в каждом callback), `deactivated_result` («панель отключена», сообщение не удаляется) | `services/response_renderer.py` |
| F-5/F-6 | bindings versioning; никаких DROP; старый код игнорирует ключ `ui_bindings` | `storage/ui_bindings_store.py` |

### Форматтеры (дополнение к `utils/design/formatters.py`)

- `plural(n, one, few, many)` — русская плюрализация.
- `format_duration(seconds)` — «2 ч 15 мин», «45 сек», «1 д 3 ч».
- `md_escape(text)` (в response_renderer) — `discord.utils.escape_markdown`
  для пользовательских ников/строк.
- `safe_label(text, limit)` — метка кнопки без markdown/переносов.

---

## 2. API v1 — как использовать (05/06/07)

### 2.1 Обычный ответ

```python
from services.response_renderer import render_result, UiAction, respond
from utils.design.custom_ids import build_custom_id

async def cmd(interaction):
    await interaction.response.defer(ephemeral=True)
    caps = await capabilities_for(interaction.guild_id)
    result = render_result(
        title="Ежедневная награда",
        body=["Получено: **300** 🪙", "Серия: **3** дня"],
        kind="success",
        fields=[("Баланс", money(balance))],
        actions=[UiAction(label="Профиль",
                          custom_id=build_custom_id("phub", "profile", "open"),
                          style="primary")],
        footer=f"Следующая — {dt(next_ts)}",
        ephemeral=True,
        capabilities=caps,
    )
    await respond(interaction, result)
```

`kind`: `success | error | warning | info | neutral` → semantic accent
через `layouts.*_view`. `accent=` зарезервирован, но accent_color
контейнера в дизайн-системе не используется (colors.py docstring) —
для тематических карточек используйте `layouts.tournament_view` и т.п.
напрямую или передавайте готовый `view` в `RenderResult`.

### 2.2 Ошибка

```python
result = error_result(
    UiError(code="insufficient_funds",
            text="Стоимость: 500 • Твой баланс: 380 • Не хватает 120",
            severity="warning"),
    actions=[UiAction(label="К наградам", style="primary",
                      custom_id=build_custom_id("phub", "rewards", "open"))],
    include_admin_hint=is_admin,   # только если проверены права!
)
await respond(interaction, result)
```

`severity`: `info|warning|error` → info_view/warning_view/error_view.
`retryable=True` добавляет «Можно повторить попытку…». `admin_hint`
показывается только при `include_admin_hint=True` — решение о правах
принимает вызывающий код (UI не авторизация).

### 2.3 Feature flag + callback guard (F-2)

```python
# При рендере панели:
if not await panel_enabled(guild_id, FLAG_PLAYER_HUB):
    await respond(interaction, deactivated_result(
        feature_key=FLAG_PLAYER_HUB))
    return

# В КАЖДОМ callback кнопки панели:
if not await ensure_panel_enabled(interaction, FLAG_PLAYER_HUB):
    return  # уже отправлен deactivated-ответ
# ... основная логика
```

`mode="edit"` в `ensure_panel_enabled` редактирует публичную карточку
в disabled-state вместо ephemeral — для публичных hub-панелей.

### 2.4 Message bindings (C-4)

```python
from storage.ui_bindings_store import ui_bindings_store

version = await ui_bindings_store.upsert(
    guild_id, kind="player_hub", channel_id=ch, message_id=msg)
binding = await ui_bindings_store.latest(guild_id, "player_hub")
by_msg = await ui_bindings_store.get_by_message(guild_id, ch, msg)
```

`kind` — свободная строка (`tournament_hub`, `player_hub`, `info_panel`…),
конвенция: `<panel>_hub`/`<panel>_panel`. Version per kind — для
stale-edit защиты: перед edit сверяйте `binding["version"]` с версией,
под которой карточка была отрендерена.

### 2.5 custom_id

```python
cid = build_custom_id("phub", "inventory", "use", item_id)  # <=100 chars
parsed = parse_custom_id(interaction.data["custom_id"])
# parsed.namespace == "phub"; parsed.parts == ("inventory","use","42")
```

Legacy custom_id → `parse_custom_id` возвращает `None` — не
перехватывать. Malformed внутри managed-префикса → `CustomIdError`
(отдавать deactivated/error-ответ, не молчать).

---

## 3. Решение D-6: bindings store

Выбран **вариант «собственный JSON-бэкенд на `bot_settings`»**
(прецедент `info_store`), НЕ новая таблица `ui_message_bindings`.

Обоснование:
- `storage/db.py` — shared file (S5), любая правка = patch request 08;
  JSON-подход не требует миграций вообще → меньше contention, нулевой
  риск для rollback;
- объём bindings — десятки записей на guild, JSON достаточно;
- `bot_settings` уже существует и используется (`info_store`,
  `reputation_store`) — старый код ключ `ui_bindings` игнорирует.

Ограничение: нет SQL-запросов по bindings (не нужно — доступ всегда
через guild_id+kind/message). Если 08/00 предпочтут таблицу —
миграция тривиальна: store изолирован за одним классом.

## 4. Feature flags — patch request S3 (для 08)

Имена согласованы с D-5 (`feature.<name>_enabled`, scope `both`,
default `False`, permission `feature_flags.manage`). До применения
patch request `panel_enabled()` возвращает False → панели выключены
(fail-closed, безопасно для staging/prod).

| Ключ | Владелец | Назначение |
|---|---|---|
| `feature.tournament_hub_enabled` | 05 | Tournament Hub |
| `feature.player_hub_enabled` | 06 | Player Hub |
| `feature.info_panel_enabled` | 07 | Info/help panels |

## 5. Примеры сериализованных fixtures

Golden-фикстуры генерируются `serialize_result()` (JSON-stable).
Референс-карточки в `tests/test_response_renderer.py`:
`test_golden_fixture_success_card`, `test_golden_fixture_error_card`.
Формат: `{ephemeral, flags, hints, view:{texts[], buttons[], selects[], separators}}`.

## 6. Мигрированные ответы (Stage B, эта ветка)

См. `docs/experience4/response_migration.md` — матрица BEFORE/AFTER,
12+ сценариев, команды тестов.

## 7. Known limitations

- `capabilities_for` без Session 01 → пустой набор → кнопки с
  `requires` disabled (fail-closed by design).
- `panel_enabled` для незарегистрированных flag-ключей → False;
  включение возможно только после patch request S3 + guild-настройки.
- `UiAction.confirm` — только метаданные; confirm-UX реализует
  обработчик (существующие modal/confirm-паттерны).
- Live Discord rendering NOT RUN — проверены serialization fixtures,
  unit-тесты и pgserver-тесты bindings.
