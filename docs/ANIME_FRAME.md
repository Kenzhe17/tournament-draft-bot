# anime_frame — «Угадай аниме по кадру»

Чат-ивент Session 01: показывается кадр из аниме (media-
вложение карточки), игроки 30 секунд называют произведение
в чат, побеждает первый правильный ответ. Slowmode 5 сек —
обязательная часть `chat_first_correct`.

## Статус

Реализовано по `docs/EVENT_EXTENSION_CONTRACT.md` v1
(Foundation `feat/events-expansion-foundation` @
`c7a6d629`, handoff SHA `15737230`). Тип **выключен по
умолчанию** — rollout только через per-guild
`events.extension_enabled_types`.

## Файлы

- `services/event_types/anime_frame.py` — `SPEC = GameSpec`
  (chat_first_correct, CatalogSpec + MediaSpec), `register()`.
- `services/anime_frame.py` — нормализация ответов,
  валидатор каталога, хелперы (`make_config`/`correct`/
  `active_text`/`final_text`) для совместимости и тестов.
- `content/events/anime_frame.json` — bundled-каталог:
  150 заданий, 94 произведения (>=60 по ТЗ), <=3 кадра
  на произведение.
- `content/events/media/anime_frame/` — media-манифест +
  32 PNG-фикстуры (opaque-имена `<sha256[:16]>.png`).
- `content/events/anime_frame_assets.json` —
  дополнительный манифест SVG-фикстур (legacy-хелперы
  модуля).
- `assets/events/anime_frame/*.svg` — исходные SVG-
  иллюстрации-фикстуры.
- `scripts/anime_frame_works.py` — база произведений
  (slug, ответ, алиасы, сложность, описания кадров, refs).
- `scripts/build_anime_frame_catalog.py` — генератор
  каталога + fixture PNG/SVG + манифестов.
- `tests/test_anime_frame.py` — 16 unit-тестов модуля;
  `tests/test_event_anime_frame.py` — 12 контрактных
  тестов spec/каталога/медиа.

## Контент и ответы

- Категории: Аниме-сериалы / Аниме-фильмы / OVA и ONA.
- `accepted`: канонический ответ + RU/EN/romaji/JP алиасы
  (японское название подставляется из `wikipedia:ja:` ref).
- `normalize()`: NFKC, ё→е, пунктуация → пробел, `×`→`x`,
  регистр не важен; канва сохраняется; только точное
  совпадение — без fuzzy/substring.
- `public_payload` возвращает только `puzzle`/`hint`/
  `status` — секреты (`answer`/`accepted`/`shot`/
  `source_refs`) живут в `config`.

## Медиа и лицензии

Реальные кадры аниме **не включаются** без подтверждённой
лицензии. Механика fail-closed:

- `fixture_ready` (32 записи) → `media.frame` = реальный
  PNG-asset_id из манифеста. Фикстуры — оригинальные
  векторные иллюстрации (`license: project-original —
  NOT anime content`), НЕ кадры аниме; нужны только для
  проверки пайплайна.
- `pending_license` (118 записей) → `media.frame` =
  детерминированный, но отсутствующий в манифесте
  asset_id → `verify_config_assets` отклоняет запись при
  prepare, резервация освобождается. Игра не может
  показать нелицензированный кадр.

Пока лицензионный пайплайн не заполнит реальные кадры
(`licensed_frame` + валидный asset_id), тип остаётся
неиграбельным по факту — все pending-записи отсекаются.

## Источники

Названия/алиасы: en/ja Wikipedia, ANN, MyAnimeList
(`source_refs` каждой записи). Романизации — Hepburn;
RU-варианты — общеупотребимые.

## Проверка

```
python scripts/build_anime_frame_catalog.py
python -m pytest tests/test_anime_frame.py \
    tests/test_event_anime_frame.py -x -q
```
