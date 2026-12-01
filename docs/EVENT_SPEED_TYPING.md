# Session 19 — speed_typing (Скоростная печать)

Адаптировано под EVENT EXTENSION CONTRACT v1
(Foundation SHA `1573723027cbb69def2479a82aff30b00a133adb`,
integration base `integration/events-expansion` @ `cda95e37`).

## Файлы

- `services/event_types/speed_typing.py` — GameSpec-модуль,
  `register(SPEC)` на верхнем уровне. Самодостаточный: только
  stdlib + `services.event_types.spec`.
- `content/events/speed_typing.json` — bundled-каталог.
- `tests/test_event_speed_typing.py` — 25 contract-тестов.

Удалены автономные `services/speed_typing.py` и
`tests/test_speed_typing.py` — логика перенесена в spec-модуль
(единый источник истины, нет дублирующих валидаторов).

## GameSpec

- `game_id="speed_typing"`, title «Скоростная печать»,
  category «Слова», `duration=25.0`,
  `input_mode=CHAT_FIRST_CORRECT`, `slowmode=True` (контракт).
- `catalog=CatalogSpec(validate, bundled, bundled_version,
  entry_fields=("phrase","accepted","lang"),
  required_fields=("phrase","accepted"), locale="mixed")`.
- `media=None` — игра текстовая, ассетов нет.
- Хуки: `make_config` (требует запись каталога, fail-closed),
  `public_payload` (только `puzzle`=фраза + hint=категория,
  без accepted/источников), `validate_action` (kind="chat",
  первый точный ответ → `patch={"winner","winner_ts"}` +
  `must_absent=("winner",)` + `finish="correct_answer"`),
  `compute_outcome` (winner из actions, payout через prize,
  item→None), `reveal` (фраза — публична по определению).
- `attempt_shaped`: консервативная попытко-эвристика для
  activity-gate (≤260 символов, буквы/цифры/пробелы/пунктуация,
  без @/`<>`/ссылок/emoji/Cf).
- `result_extra`: категория/язык/сложность; `seed_fingerprint`:
  sha256(id|phrase|lang|difficulty).

## Правило нормализации ответа

NFKC → удалить Cf (zero-width и пр.) → casefold → тире к '-' →
пробелы к одному → strip. Пунктуация, буквы, цифры и порядок
слов значимы; ё/е не сливаются (вариант ё→е — только явный
алиас записи); латиница ≠ кириллица; substring/fuzzy запрещены;
ввод >600 символов — malformed. `accepted` записи = [phrase]
+ необязательный ё→е вариант (валидатор контролирует).

## Каталог

- 306 enabled: ru 152, en 154; easy 119 / medium 110 / hard 77.
- 30 kk: `enabled=false`, `review_status='pending_review'` —
  validator запрещает включать pending-записи; после носительского
  ревью → enabled=true + editorial_reviewed.
- `origin='original'`, `source_refs=['original:session19-editorial']`.
- Глобальные проверки объёма (≥300 enabled, ≥140/язык,
  ≥75/сложность) применяются ТОЛЬКО в `bundled_catalog()` —
  `spec.catalog.validate` остаётся per-entry, чтобы не ломать
  pseudo-каталоги Control Center из одной записи.
- id записей: `st_<sha256[:16]>` (bundled); валидатор также
  принимает uuid-id, которые генерирует store для panel-записей.

## Rollout

Тип выключен по умолчанию: выбор только при
`events.extension_enabled_types` ∋ `speed_typing` + отсутствие в
`events.disabled_types` + weight>0. Ручной запуск —
`/admin forcedrop` (autocomplete). Изменений shared-файлов,
storage, Control Center и схемы PG нет.

## Проверено

- `pytest tests/test_event_speed_typing.py` — 25 passed.
- `pytest tests/test_event_types_foundation.py
  tests/test_event_missing_letters.py
  tests/test_event_content.py` + speed_typing — 86 passed.
- `registry.discover()` регистрирует SPEC; eligible_extensions
  требует rollout-флаг (проверено тестом).

## Ограничения

- Игра честно измеряет скорость отправки; копирование фразы
  допускается, anti-cheat отсутствует by design.
- KK-фразы pending_review (30, disabled).
- PG-тесты engine-пути покрыты foundation-набором
  (`test_event_types_pg.py`); отдельный PG-тест для
  speed_typing не добавлялся — механика идентична
  chat_first_correct missing_letters.
