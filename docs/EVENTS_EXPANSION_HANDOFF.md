# EVENTS EXPANSION — Foundation Handoff (Session 00)

## Статус

Foundation для 23 новых типов спонтанных событий реализован и
проверен. Сами игры НЕ реализованы (сессии 01–23). Новые типы
выключены по умолчанию — production-поведение не меняется.

- Ветка: `feat/events-expansion-foundation`
- Foundation commit: `c7a6d629aa4ffe936a7a5134a47ce4492fb90703`
  (код+тесты+контракт; последующие коммиты ветки — только docs)
- База интеграции: `feat/classic-riz3-cv2` @
  `abe1509c92fbcec0a3097a42637c22647266b616`
  (ожидаемый anchor `9a2eede…` устарел — remote ушёл вперёд;
  JSONB hotfix PR #73 уже в базе, не дублировался)
- PR: открыт, НЕ мержить в production до завершения сессий 01–23
  и integration-сессии (24).

## Что сделано

### Extension registry + контракт v1
- `services/event_types/spec.py` — `GameSpec` (game_id/title/
  category/duration/input_mode/difficulty,
  5 обязательных чистых хуков, capability flags, опциональные
  deadline/phase/result хуки), `ActionContext`,
  `ActionVerdict`, `InputMode` (5 режимов), `CatalogSpec`,
  `MediaSpec`, `UiSpec`.
- `services/event_types/registry.py` — auto-discovery
  `services.event_types.<game_id>` модулей, `register()`,
  `get_spec()`, `eligible_extensions()` (явный rollout-гейт),
  `all_supported_ids()`, обёртки spec_* с fail-safe fallback.
- `services/event_types/__init__.py` — публичный API.

### Engine integration (`cogs/coin_drop.py`)
- Выбор типа: legacy `enabled_games` + `eligible_extensions`
  (только `events.extension_enabled_types` per-guild И не в
  `disabled_types`); веса через `pick_game`/`type_weights`.
- Prepare-цикл: `spec.make_config` → `verify_config_assets`
  (fail-closed media) → исключение типа без падения, внутри
  того же retry-loop что и legacy.
- Дедлайны: `spec.public_deadline`/`close_deadline`.
- Actions: `_action_allowed` → `spec_action_allowed`;
  `_apply_action`/`handle_modal_answer`/`_handle_chat_answer`
  → `_extension_dispatch` → `spec.validate_action` →
  `patch_actions(must_absent)` → `finish`.
- Private_guess: `_modal_game` + заголовок из `spec.ui`.
- Chat: `_is_chat_session`/`_chat_attempt_shaped` для
  `chat_first_correct`; slowmode через существующий путь.
- Outcome: `_compute_outcome` → `spec.compute_outcome`;
  payouts: `outcome["payouts"]{uid}` per-winner.
- Card: `_session_files`/`_edit_attachments` — media
  вложения в send/edit (без повторной загрузки).
- `/admin forcedrop`: статические choices (лимит 25) →
  autocomplete `_event_game_type_autocomplete` (35+ id).

### Media pipeline (`services/event_media.py`)
- `content/events/media/<game_id>/manifest.json`; rights
  (source/license обязательны), MIME allowlist
  (png/jpeg/webp/gif), size ≤8MiB, sha256 checksum, opaque
  `<sha256[:16]>.<ext>` имена, fail-closed `resolve()`/
  `verify_config_assets`/`verify_entry_assets`,
  `build_manifest` для tooling.

### Content catalog
- `services/event_content.py`: `is_catalog_game()`,
  `catalog_games()`, dispatch `validate_catalog`/
  `bundled_catalog`/`bundled_version`/`catalog_locale` на
  `spec.catalog`.
- `storage/event_content_store.py`: `is_catalog_game` гейт в
  import/upsert (DDL не менялась — additive-only).
- `services/event_card_ui.py`: `_extension_active_view`
  (public_payload → puzzle/hint/status/counter/rows),
  reveal + result_extra в `final_view`/`result_view`.
- `control_center/routers/event_content_api.py`:
  динамический список catalog-игр, `EntryBody extra=allow`,
  patch-allowlist из `entry_fields`/`required_fields`,
  audit-маскинг секретных полей.

### Настройки (`settings_registry.py`, `event_config.py`)
- `events.extension_enabled_types` (json, default []) —
  per-guild rollout новых типов.
- `events.catalog_difficulty_weights` = `{game: {diff: int}}`.
- `events.catalog_disabled_categories` = `{game: [cat]}`.

## Интерфейсы для агентов игр (кратко; полный текст —
`docs/EVENT_EXTENSION_CONTRACT.md`)

```python
# services/event_types/<game_id>.py
from services.event_types import (GameSpec, InputMode, UiSpec,
    CatalogSpec, MediaSpec, ActionVerdict, register)

SPEC = GameSpec(
    game_id="<unique_id>",           # ^[a-z][a-z0-9_]{1,40}$, не reserved
    title="...", category="...",
    duration=45.0,
    input_mode=InputMode.CHAT_FIRST_CORRECT,  # или один из 5
    make_config=...,                  # (prize, settings, rng, *, content=None)->dict
    public_payload=...,               # (config, *, now, start_ts)->dict
    validate_action=...,              # (ActionContext)->ActionVerdict|None
    compute_outcome=...,              # (config, actions, prize, now)->dict
    reveal=...,                       # (config)->str|None
    # опционально: catalog=CatalogSpec(...), media=MediaSpec(...),
    #   actions=("verb:",), ui=UiSpec(...), item_prize=False,
    #   public/close_deadline, phase_boundaries, result_extra,
    #   attempt_shaped, action_allowed, seed_fingerprint
)
register(SPEC)
```

- Хуки — ЧИСТЫЕ, без I/O; `actions` — плоский JSONB dict;
  `must_absent` для гонок; `"winner"` в patch автоматически
  получает must_absent-гард.
- Разрешённые файлы: свой `event_types/<id>.py`,
  `content/events/<id>.json`, `content/events/media/<id>/`,
  `tests/test_event_<id>.py`. Shared-файлы не трогать.

## Тесты

- Unit: `tests/test_event_types_foundation.py` — 24 теста
  (реестр, все 5 input_mode, autocomplete 35 id, media
  fail-closed, catalog dispatch, card UI, dispatch через
  CoinDropCog с моками).
- PG: `tests/test_event_types_pg.py` — 6 тестов (pgserver:
  catalog pick/reserve/release, import-валидация,
  disabled_categories, ext game_type, must_absent-гонка,
  settle exactly-once).
- JSONB hotfix: `tests/test_coin_drop_hotfix.py` — без
  изменений, зелёный.
- Полный прогон: `python -m pytest tests -x -q` →
  **2621 passed, 7 skipped** (12.5 мин, включая pgserver).

## Что дальше (сессии 01–26)

1. Каждая сессия реализует свою игру строго по контракту;
   регистрация — только через свой модуль.
2. Каталожные игры: bundled JSON + CatalogSpec; media-игры:
   manifest + MediaSpec.
3. Новые типы остаются disabled до rollout через
   `events.extension_enabled_types`.
4. Integration-сессия (24): включение/проверка, Event Rush.
5. НЕ мержить foundation в production до интеграции.

## Риски/заметки

- `discover()` импортирует все `services.event_types.*`
  модули; модуль с ошибкой импорта логируется и пропускается
  (fail-closed — тип просто не регистрируется).
- `bundled_catalog`/`bundled_manifest` кэшированы —
  bundled-файлы статичны в образе.
- `config["media"]` — единственный источник asset_id для
  карточки; `make_config` обязан его заполнить из контракта.
- Autocomplete `/forcedrop` работает для всех 35+ id;
  статические choices удалены (лимит Discord 25).
