# Session 19 — speed_typing (Скоростная печать)

Автономный модуль ивента, подготовленный до утверждения Foundation SHA.
Общие файлы движка (`services/event_games.py`, `cogs/coin_drop.py`,
`storage/*`, `control_center/*`, схема PG) НЕ изменялись.

## Файлы

- `services/speed_typing.py` — чистая логика: каталог, валидация,
  нормализация, оценка ответа, presentation hooks.
- `content/events/speed_typing.json` — каталог (336 записей).
- `tests/test_speed_typing.py` — 47 unit-тестов.

## Контракт модуля (зеркалит history_kz/plot_guess)

- `GAME='speed_typing'`, `TITLE='Скоростная печать'`,
  `DURATION=25`, `SLOWMODE=5`, `DIFFICULTIES`, `LANGS=('ru','en','kk')`.
- `load_catalog()` / `validate_catalog(data)` / `enabled_entries()` /
  `catalog_stats()` / `pick_entry(entries, rng, lang=, difficulty=)`.
- `make_config(entry)` → config с `answer_mode='chat'`,
  `phrase`, `accepted` (фраза + явный вариант ё→е при наличии ё).
- `public_question(config)` → публичная фраза.
- `correct(config, text)` / `answer_matches(text, accepted)` —
  чистые функции, пригодны как evaluator для будущего Event Rush.
- `stable_id(phrase)` → `st_<sha256[:16]>`.
- `active_text(...)` / `final_text(...)` — presentation only,
  без утечки accepted/source_refs.

## Правила ответа (явное правило нормализации)

NFKC → удалить Cf (zero-width и пр.) → casefold → тире к '-'
→ пробелы к одному → strip. Пунктуация, буквы, цифры и порядок
слов значимы; ё/е не сливаются (вариант ё→е — только явный алиас
записи). Подстрока/fuzzy запрещены. Латиница ≠ кириллица.
Ввод > `MAX_INPUT_LEN` (600) — malformed, не ответ.

## Каталог

- 306 enabled: ru 152, en 154; по сложностям easy 119 /
  medium 110 / hard 77. Все `origin='original'`,
  `review_status='editorial_reviewed'`,
  `source_refs=['original:session19-editorial']`.
- 30 kk записей: `enabled=false`, `review_status='pending_review'`
  — требуют носительского редакторского ревью (validator запрещает
  включать pending-записи). После ревью: enabled=true +
  review_status='editorial_reviewed'.
- Категории: 10 тематических (RU-метки), минимум 5 записей каждая.

## Интеграция (после Foundation SHA)

1. Зарегистрировать `speed_typing` в едином registry по
   EVENT_EXTENSION_CONTRACT.md (game_id, kind='chat_answer',
   duration=25, slowmode=5, feature gate disabled-by-default).
2. В `event_content.py`/store добавить загрузку
   `content/events/speed_typing.json` (locale='mixed', валидатор
   `speed_typing.validate_catalog`).
3. В `coin_drop.py`: добавить 'speed_typing' в
   `_CHAT_ANSWER_GAMES`, `_chat_answer_correct` →
   `speed_typing.correct(cfg, text)`, `_reveal_answer` →
   `cfg['phrase']`, `_chat_attempt_shaped` — консервативная
   политика для длинных фраз (решение интегратора: длинный текст
   до ~180 символов можно считать попыткой).
4. Card UI: `active_text`/`final_text` маппинг на V2-компоненты.
5. Manual start/autocomplete: game_id 'speed_typing' должен
   появиться в owner-only forcedrop после foundation-изменений.
6. До rollout тип выключен (`enabled`/disabled_types feature gate).

## Проверено

- `pytest tests/test_speed_typing.py` — 47 passed.
- `pytest tests/test_history_kz.py tests/test_event_content.py
  tests/test_event_card_ui.py` — 90 passed (без регрессий).
- CI jobs (python-and-postgres/panel-build/docker-build/
  docker-smoke) — только после push/PR.

## Known limitations

- Нет интеграции в engine — по ТЗ до Foundation SHA.
- KK-контент pending_review (30 фраз, disabled).
- Игра честно измеряет скорость отправки; копирование фразы
  допускается, anti-cheat отсутствует by design.
