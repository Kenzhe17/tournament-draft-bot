# EVENT EXTENSION CONTRACT — v1

Технический контракт для разработчиков 23 новых типов
спонтанных событий (EVENTS EXPANSION). Foundation реализован в
Session 00; сами игры реализуются отдельными сессиями
(01–23) по этому документу.

**Главное правило:** новый игровой тип — это ОДИН модуль
`services/event_types/<game_id>.py` с module-level `SPEC:
GameSpec` плюс опциональные bundled-каталог/медиа и свои
тесты. Никаких изменений shared-файлов engine.

---

## 1. Файлы, которые может создавать агент игры

| Файл | Назначение |
|---|---|
| `services/event_types/<game_id>.py` | Модуль игры: `SPEC = GameSpec(...)` |
| `content/events/<game_id>.json` | Bundled-каталог (если `spec.catalog`) |
| `content/events/media/<game_id>/manifest.json` + файлы | Bundled-медиа (если `spec.media`) |
| `tests/test_event_<game_id>.py` | Свои тесты |

**ЗАПРЕЩЕНО изменять** (shared engine, только через PR
координатору): `cogs/coin_drop.py`, `services/event_games.py`,
`services/event_card_ui.py`, `services/event_content*.py`,
`services/event_rewards.py`, `services/event_config.py`,
`services/settings_*.py`, `storage/*`,
`control_center/*`, чужие `services/event_types/*`, workflow.

`game_id`: `^[a-z][a-z0-9_]{1,40}$`, НЕ из
`RESERVED_GAME_IDS` (12 legacy типов). Два модуля не могут
владеть одним `game_id` — `register()` бросает ValueError.

## 2. GameSpec — обязательные поля

```python
from services.event_types import (
    GameSpec, InputMode, UiSpec, CatalogSpec, MediaSpec,
    ActionVerdict, ActionContext, register)

SPEC = GameSpec(
    game_id="my_game",          # стабильный id, никогда не менять
    title="Моя игра",           # публичное название
    category="party",           # категория для панели/фильтров
    duration=45.0,              # секунд — публичный дедлайн по умолчанию
    input_mode=InputMode.BUTTON_CHOICE,
    difficulty="medium",        # easy|medium|hard
    version=1,                  # версия контракта/игры
    actions=("pick:",),         # допустимые action verbs (префиксы с ':' ок)
    ui=UiSpec(...),
    catalog=None,               # CatalogSpec | None
    media=None,                 # MediaSpec | None
    item_prize=True,            # False → только coins/xp/rep
    make_config=..., public_payload=..., validate_action=...,
    compute_outcome=..., reveal=...,
)
register(SPEC)   # в конце модуля, на верхнем уровне
```

### Обязательные хуки — ЧИСТЫЕ функции, без I/O

Модуль импортируется один раз при старте; Discord/PG/сеть/
`time.time()` на верхнем уровне и внутри prepare-хуков
запрещены. `rng` передаётся engine — используйте его, не
`random` напрямую.

- `make_config(prize, settings, rng, *, content=None) -> dict`
  — скрытая конфигурация события (секреты здесь, НЕ в
  public_payload). `prize` — зафиксированный
  `{type, amount, item_id, label}`; `settings` — снимок
  `event_config.event_settings(guild_id)`; `content` — запись
  каталога (payload + `id`) или None.
  Возврат не-dict → тип пропускается (fail-closed).
- `public_payload(config, *, now=None, start_ts=None) -> dict`
  — публичная часть карточки. Разрешённые ключи:
  `puzzle` (текст), `hint`, `status`, `counter`,
  `rule`, `rows` (см. §4), `hide_rule`, `hide_deadline`.
  Секреты сюда НЕ включать. Ошибка → `{}` (карточка всё
  равно рендерится).
- `validate_action(ctx: ActionContext) -> ActionVerdict | None`
  — единая точка проверки ВСЕХ действий (button/guess/chat/
  move). `None` = проигнорировать молча. См. §3.
- `compute_outcome(config, actions, prize, now) -> dict` —
  `{"winners": [uid,...], "reason": str,
  "payout": int|None, "detail": str}`; опционально
  `"payouts": {uid: int}` для персональных сумм.
  Вызывается внутри PG-транзакции settle (FOR UPDATE) —
  обязан быть детерминированным по (config, actions).
- `reveal(config) -> str | None` — ответ/итог для финальной
  карточки и result-сообщения; показывается ТОЛЬКО после
  завершения.

### Опциональные хуки

- `attempt_shaped(text) -> bool` — «попытко-образность»
  сообщения для activity-gate чат-режима
  (default: `0 < len <= 200`).
- `action_allowed(action) -> bool` — допустимость button verb
  (default: точное совпадение или `prefix:` из `actions`).
- `public_deadline(config) -> float | None` — длительность в
  секундах от start_ts (None → `duration`).
- `close_deadline(config) -> float | None` — скрытое раннее
  закрытие в секундах от start_ts.
- `phase_boundaries(config) -> list[float]` — смещения фаз
  (секунды от start_ts) для перерисовки карточки
  (timed_phases); engine перепланирует refresh по ним.
- `result_extra(config, outcome) -> list[str]` — доп. строки
  финальной карточки (≤8, клиппятся).
- `seed_fingerprint(entry) -> str` — canonical fingerprint
  для seed-based procedural-контента.

## 3. ActionContext / ActionVerdict

```python
ctx = ActionContext(
    game_id, event_id, guild_id, channel_id, user_id,
    kind,        # "button" | "guess" | "chat" | "move"
    action,      # verb: "pick:red", "chest:2" (button) / None
    text,        # текст ответа (guess/chat) / None
    now, config, actions,   # снимки; actions — плоский dict
    prize, rng)
```

```python
ActionVerdict(
    ok=True/False,          # False → действие отклонено
    deny="текст",           # ephemeral-ответ (chat — молча)
    ack="текст",            # ephemeral-подтверждение
    patch={...},            # плоские ключи → merge в actions
    must_absent=("k",),     # ключи, обязанные отсутствовать в PG
    finish="reason",        # причина немедленного финала
    refresh=True)           # перерисовать карточку после patch
```

**Инварианты:**
- `patch` — ТОЛЬКО плоские ключи в `actions` JSONB. Ключи
  ходов: `"<prefix>:<uid>[:<seq>]"` или глобальные. Никаких
  вложенных словарей/списков как значений сложной структуры —
  JSONB merge `||` не глубокий.
- `must_absent` передаётся в `patch_actions` — гонки
  разруливаются PG-гардом, НЕ в UI/кэше. Для first-correct
  патч с `"winner"` автоматически получает `must_absent`
  с `"winner"` (защита в `ActionVerdict.__post_init__`).
- Проверка `patch_actions` обязательна: False = PG отклонил
  (дедлайн/закрыто/ключ занят) — не повторять, не считать
  успехом.
- `finish` запускает обычный финал: settle → обязательства
  наград → finish → правка карточки. Не вызывать ничего сами.
- Для `kind="chat"` `deny`/`ack` игнорируются (нет ephemeral) —
  возвращайте `None` для не-попыток, `ok=False` для явного
  отказа (тоже молча).

## 4. Пять input_mode

| mode | Ввод | Особенности |
|---|---|---|
| `chat_first_correct` | сообщения в чат | slowmode 5с принудителен (`slowmode=False` запрещён); первый верный → finish |
| `private_guess` | модалка (`action=="answer"`) | 1+ попыток на игрока — ключи `guess:<uid>`; исход — compute_outcome |
| `button_choice` | кнопки `se2:*` | `public_payload.rows` |
| `timed_phases` | кнопки + фазы | `phase_boundaries` → авто-refresh |
| `serial_moves` | ходы по очереди | состояние только в actions; reducer в compute_outcome |

`rows` формат (макс. 5 рядов × 5 кнопок):
```python
{"rows": [[{"label": "Текст", "action": "verb",
            "style": "primary|secondary|success|danger"}, ...], ...]}
```
`action` попадает в `se2:{eid}:{action}` — только
`[a-z0-9_:]`; verb должен проходить `action_allowed`.

## 5. Каталог контента (CatalogSpec)

Если игра берёт задания из каталога (`spec.catalog is not
None`):

```python
CatalogSpec(
    validate=lambda data: list[str],   # [] = валиден
    bundled=lambda: dict | None,       # bundled JSON или None
    bundled_version=lambda: "v1",
    entry_fields=("prompt", "answer"), # редактируемые в панели поля
    required_fields=("prompt", "answer"),
    locale="ru")
```

- `validate` получает полный pseudo-каталог
  `{schema_version, content_version, locale, game, entries}`;
  записи содержат `id/enabled/difficulty/category` + payload.
  Возвращайте список ошибок `"entries[i]: ..."`.
- `bundled()` возвращает тот же формат, что
  `content/events/<game_id>.json`.
- Хранение/выбор/резервации/циклы — `storage/
  event_content_store` (generic по game_id, DDL не меняется).
- Tuning через generic-ключи настроек:
  `events.catalog_difficulty_weights[game]` =
  `{easy|medium|hard: int}`,
  `events.catalog_disabled_categories[game]` = `[category]`.
- Control Center `/api/event-content/{game}/...` работает для
  всех catalog-игр автоматически; `entry_fields`/`required_fields`
  определяют редактируемые поля и patch-allowlist.

## 6. Медиа (MediaSpec)

```python
MediaSpec(manifest="content/events/media/<gid>/manifest.json",
          max_asset_bytes=8*1024*1024)
```

- Только bundled-файлы `content/events/media/<game_id>/` +
  `manifest.json`. Никаких runtime-URL.
- Манифест: `{schema_version:1, game, assets:{id:{file,mime,
  bytes,sha256,rights:{source,license,...}}}}`.
- MIME allowlist: png/jpeg/webp/gif. Имя файла — opaque
  `<sha256[:16]>.<ext>` (генерируется `event_media.
  build_manifest`).
- Ссылки на ассеты: в записи каталога `entry["media"]` =
  `{slot: asset_id}` или `entry["assets"]` = `[asset_id]`;
  в prepared config — `config["media"] = {slot: asset_id}`.
- **Fail-closed:** `make_config` обязан собрать
  `config["media"]`; engine проверяет `verify_config_assets`
  при prepare — битая ссылка исключает тип из выбора и
  освобождает резервацию. `resolve()` перепроверяет
  размер/MIME/sha256 при каждой отправке.

## 7. Включение типа (rollout)

Новые типы **выключены по умолчанию**. Чтобы тип мог быть
выбран на конкретной гильдии:

1. `events.extension_enabled_types` (JSON-массив game_id,
   scope=both) должен содержать id — per-guild rollout.
2. id НЕ должен быть в `events.disabled_types`.
3. `events.type_weights[game_id]` (default 1.0; 0 — исключает).
4. Каталожная игра дополнительно требует непустой каталог
   (bundled-seed или Control Center import).

`/admin forcedrop game_type:<id>` — ручной запуск владельцем;
список типов — autocomplete (35+ id > лимита 25 статических
choices Discord — поэтому autocomplete, не choices).

## 8. Инварианты engine (агенту не нужно и нельзя обходить)

- один активный слот на канал (partial UNIQUE index);
- иммутабельные deadline_at/close_at в PG;
- first-correct через must_absent + `actions || patch`;
- reward ledger `event:{eid}:{uid}` — exactly-once;
- restart safety: state/config/actions в JSONB, сессии
  восстанавливаются из БД;
- slowmode ownership для chat-режима;
- ровно одна публичная карточка + отдельный result card;
- settle() вычисляет outcome из атомарного снимка actions —
  compute_outcome обязан быть чистой функцией снимка.

## 9. Тесты (обязательны для PR игры)

- `tests/test_event_<game_id>.py`: unit на spec-хуки
  (make_config/public_payload/validate_action/
  compute_outcome/reveal), все ветки validate_action,
  malformed input, секреты не утекают в public_payload;
- интеграция с `CoinDropCog` по образцу
  `tests/test_event_types_foundation.py` (моки
  event_store/grant);
- PG-тесты по образцу `tests/test_event_types_pg.py`, если
  игра каталожная;
- `python -m pytest tests/test_event_<game_id>.py -x -q` зелёный.

## 10. Версионирование

- `GameSpec.version` — semver-ish int; расширение контракта
  (новые поля GameSpec, новые ключи payload) — только через
  PR координатору с миграцией `CONTRACT_VERSION`.
- `game_id` стабилен навсегда: переименование = новый тип +
  deprecated-обработка старого.
- Catalog `content_version` инкрементируется при изменении
  bundled-файла; seed не затирает рабочий каталог.

## 11. Чеклист агента игры

1. Прочитать `services/event_types/spec.py` (точные типы).
2. Выбрать `game_id` (не reserved, не чужой).
3. Реализовать 5 обязательных хуков чистыми функциями.
4. При необходимости — CatalogSpec + bundled JSON,
   MediaSpec + manifest.
5. `register(SPEC)` в конце модуля.
6. Тесты §9.
7. Прогнать `pytest tests/test_event_types_foundation.py
   tests/test_event_<game_id>.py` + смежные event-тесты.
8. НЕ включать тип в проде: rollout только через настройки
   после ревью.
