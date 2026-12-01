# cartoon_frame — «Угадай мультфильм по кадру» (Session 03)

Статус: **адаптирован под EVENT EXTENSION CONTRACT v1**
(Foundation `15737230`, интеграционная сборка
`integration/events-expansion` @ `cda95e37`).

## Состав

- `services/event_types/cartoon_frame.py` — GameSpec-модуль:
  `InputMode.CHAT_FIRST_CORRECT`, 30 с, slowmode 5 c,
  `register(SPEC)` на верхнем уровне. Все хуки чистые
  (без Discord/PG/сети/I-O при импорте).
- `content/events/cartoon_frame.json` — CatalogSpec-каталог:
  **120 заданий, 60 произведений** (2 кадра/работа),
  86 фильмов / 34 сериала; техники 2d/3d/stop_motion/other;
  страны US/GB/FR/DK/RU.
- `content/events/media/cartoon_frame/` — MediaSpec:
  `manifest.json` + 120 fixture-PNG (320×180, ~1.4 КБ).
- `tools/build_cartoon_frame_catalog.py` — детерминированный
  генератор каталога и fixture-медиа.
- `tests/test_event_cartoon_frame.py` — 16 тестов.

## Механика

Первый точный ответ произведения в чат за 30 с.
`scene` («Кадр из мультфильма · 1994») публичен; ответ —
произведение (фильм/сериал), не герой. Алиасы RU/EN/
оригинальное название — только проверенные, точное
совпадение после NFKC/casefold-нормализации, без fuzzy.

## Медиа и правовой статус

- Все 120 записей `media_status='fixture_ready'`: кадры —
  проектные placeholder'ы генератора, в manifest явно
  указано `project-original placeholder — NOT the actual
  film frame`. Это позволяет прогнать механику end-to-end;
  это НЕ попытка выдать заглушку за реальный кадр.
- Реальные лицензионные кадры добавляются как
  `media_status='licensed_frame'` с полным provenance
  (license/source/attribution в правах манифеста);
  `pending_license`-записи с битыми ссылками engine
  исключает fail-closed (`verify_config_assets`).

## Rollout

Тип выключен по умолчанию: выбирается только при
`cartoon_frame ∈ events.extension_enabled_types` (per-guild)
и отсутствии в `disabled_types`; ручной запуск —
`/admin forcedrop game_type:cartoon_frame` (autocomplete).

## Проверки

- `pytest tests/test_event_cartoon_frame.py` — 16 passed.
- `pytest tests/test_event_types_foundation.py
  tests/test_event_anime_frame.py tests/test_event_movie_frame.py
  tests/test_event_flag_quiz.py tests/test_event_missing_letters.py
  tests/test_event_cartoon_frame.py` — 116 passed.
- `pytest tests/test_event_types_pg.py` — 6 passed.
- `event_types.discover()` → `cartoon_frame` в реестре;
  `catalog.validate(bundled) == []`;
  `event_media.resolve` для всех 120 asset_id — OK.

## Известные ограничения

- Реальных кадров нет — вся текущая медиа-партия fixture.
  Для production-качества нужен куратор licensed-ассетов
  (права: своя графика / CC / public domain / разрешение).
- Гранулярность ответа: произведение; продолжения/ремейки —
  разные записи (напр. «Шрек» ≠ «Шрек 2»).
- Граница с `movie_frame`: сюда отнесена только не-аниме
  анимация (поле `non_anime` обязательно в валидаторе).
