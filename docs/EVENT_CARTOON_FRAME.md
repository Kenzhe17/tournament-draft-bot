# cartoon_frame — «Угадай мультфильм по кадру» (Session 03)

Статус: **адаптирован под EVENT EXTENSION CONTRACT v1**
(Foundation `15737230`, интеграционная сборка
`integration/events-expansion` @ `cda95e37`) и
**пересобран по Entertainment Content Reset —
Kazakhstan Edition** (content_version
`cartoon_frame-kz-2026-12-01.1`).

## Kazakhstan Edition — состав

- `services/event_types/cartoon_frame.py` — GameSpec-модуль:
  `InputMode.CHAT_FIRST_CORRECT`, 30 с, slowmode 5 c,
  `register(SPEC)` на верхнем уровне. Все хуки чистые
  (без Discord/PG/сети/I-O при импорте).
- `content/events/cartoon_frame.json` — CatalogSpec-каталог:
  **ровно 30 заданий / 30 произведений** (1 кадр/работа),
  **18 easy / 9 medium / 3 hard**, 16 фильмов / 14
  сериалов. Аудитория: KZ 14–22, RU/KK, Free Fire-комьюнити.
  Старый пул (120 заданий/60 работ) полностью заменён —
  записи не переносятся, `content_version` обновлён.
- `content/events/media/cartoon_frame/` — **удалён**:
  fixture-изображения запрещены новым ТЗ и не переносятся.
- `tools/build_cartoon_frame_catalog.py` — детерминированный
  генератор каталога (единый источник правды для 30 работ).
- `tests/test_event_cartoon_frame.py` — 15 тестов.

## Whitelist произведений (30)

Easy (18): Маша и Медведь, Губка Боб, Король Лев, Шрек,
Смешарики, Ну погоди!, Симпсоны, Мадагаскар, История
игрушек, В поисках Немо, Лунтик, Тачки, Холодное сердце,
Гриффины, Фиксики, Кунг-фу Панда, Мой маленький пони,
Рик и Морти.

Medium (9): Футурама, Южный парк, Время приключений,
Зверополис, Ледниковый период, Барбоскины, ВАЛЛ-И,
Крокодил Гена и его друзья, Кот Леопольд.

Hard (3): Трям! Здравствуйте!, Трое из Простоквашино,
Бременские музыканты.

Казахские алиасы добавлены точечно и только проверенные
(напр. «Маша мен аю», «Смешаруиктер»); расширение KK-алиасов —
через ручной review, без машинной транслитерации.

## Механика

Первый точный ответ произведения в чат за 30 с.
`scene` («Кадр из мультфильма · 1994») публичен; ответ —
произведение (фильм/сериал), не герой. Алиасы RU/EN/
оригинальное название/проверенные KK — только точное
совпадение после NFKC/casefold-нормализации, без fuzzy.

## Медиа и правовой статус — БЛОКЕР

- **Все 30 записей `media_status='pending_license'`**,
  `asset=null`, `media.frame=cf_pending_<work_id>_0`.
  Fixture/AI/постеры/тестовые изображения новым ТЗ
  запрещены и не используются.
- Реальные лицензионные кадры в этой среде получить
  невозможно (нет доступа к лицензированным стокам и
  подтверждённых прав) → **игра корректно неиграбельна**:
  `verify_config_assets` помечает все asset_id битыми,
  engine исключает тип fail-closed.
- Для запуска нужны 30 реальных кадров с подтверждёнными
  правами → перевод записей в `licensed_frame` с полным
  provenance (license/source_url/attribution/checksum/
  width/height в manifest.json).

## Подготовка к Auto Content Engine (агент 24)

Машиночитаемая секция `catalog.ace` в `cartoon_frame.json`
содержит: правило canonical work_id, dedupe-правила,
требования к лицензиям, кандидатов источников медиа,
валидаторы качества, whitelist из 30 `work_id` и правила
автогенерации. Кратко:

- **Canonical work IDs**: `work_id` = стабильный slug
  (lowercase, `-`), ремейки/части — отдельные id;
  `entry.id = cf_` + sha256(work_id|frame)[:16] —
  детерминирован, повторная генерация идемпотентна.
- **Дубликаты**: work_id уникален в content_version;
  `normalize(answer)` уникален; коллизия → ошибка валидации.
- **Лицензии**: разрешены собственная графика, CC0/CC-BY
  с атрибуцией, public domain, письменные разрешения;
  запрещены AI-кадры, постеры, тестовые изображения,
  скриншоты без прав.
- **Источники**: Wikimedia Commons (PD/CC stills),
  официальные press-kits студий, агентства прав;
  для RU-мультфильмов — архивы правообладателей.
- **Валидаторы**: `cf.validate_catalog` (схема/алиасы/
  утечки scene/media_status), `event_media.verify_*`
  (fail-closed), ручной QA-гейт на узнаваемость кадра.

## Rollout

Тип выключен по умолчанию: выбирается только при
`cartoon_frame ∈ events.extension_enabled_types` (per-guild)
и отсутствии в `disabled_types`; ручной запуск —
`/admin forcedrop game_type:cartoon_frame` (autocomplete).

## Замена каталога в PostgreSQL (для интегратора)

- Bundled `content/events/cartoon_frame.json` — seed;
  **PG-таблица заданий НЕ обновляется автоматически**.
- Старый пул (120 записей) может остаться в БД →
  необходима явная процедура: `DELETE`/`UPDATE` строк
  `game_id='cartoon_frame'` и вставка 30 новых `entry.id`
  по `content_version='cartoon_frame-kz-2026-12-01.1'`,
  либо версионирование по `content_version` с выбором
  активной версии. Делать только на staging → миграция
  через интегратора; production не трогать.
- Статистика игроков (`coin_drop` results и пр.) не
  затрагивается — замена только контентного пула.

## Проверки

- `pytest tests/test_event_cartoon_frame.py` — 15 passed.
- Ранее на этой ветке: foundation suite 116 passed,
  `test_event_types_pg.py` 6 passed (до reset; механика
  spec не менялась — перепроверить после merge).
- `event_types.discover()` → `cartoon_frame` в реестре;
  `catalog.validate(bundled) == []`; все 30 записей
  корректно fail-closed по media.

## Известные ограничения

- **Нет реальных кадров — игра неиграбельна до licensed
  media** (осознанный fail-closed, не дефект).
- Гранулярность ответа: произведение; продолжения —
  отдельные work_id.
- Граница с `movie_frame`/`anime_frame`: сюда — только
  не-аниме анимация (`non_anime` обязателен в валидаторе).
