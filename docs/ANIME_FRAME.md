# anime_frame — «Угадай аниме по кадру»

Чат-ивент Session 01: показывается кадр из аниме, игроки 30
секунд называют произведение в чат, побеждает первый
правильный ответ. Slowmode 5 сек при применении режима «Баяу».

## Статус

Модуль самодостаточен (`services/anime_frame.py`) и **не
подключён к общему движку** — интеграция только через
утверждённый `EVENT_EXTENSION_CONTRACT.md` (Foundation,
Session 00). До появления SHA контрактная реализация
считается неактивной.

## Контент

- `content/events/anime_frame.json` — 150 заданий,
  94 произведения (>=60 по ТЗ), <=3 кадра на произведение.
- Категории: Аниме-сериалы / Аниме-фильмы / OVA и ONA.
- Алиасы: RU / EN / romaji / японское название; точное
  совпадение после `normalize()` (NFKC, ё→е, пунктуация →
  пробел, `×`→`x`, регистр не важен; fuzzy и substring
  запрещены).
- Источники названий: en/ja Wikipedia, ANN, MyAnimeList
  (см. `source_refs` каждой записи и
  `scripts/anime_frame_works.py`).

## Медиа и лицензии

Реальные кадры аниме **не включаются** в репозиторий без
подтверждённой лицензии. Статусы записей:

- `fixture_ready` — оригинальная SVG-иллюстрация
  (`assets/events/anime_frame/*.svg`, license
  `project-original`), НЕ кадр аниме; нужна только для
  проверки механики;
- `licensed_frame` — реальный кадр с подтверждёнными
  правами (манифест `anime_frame_assets.json`, checksum
  sha256, attribution);
- `pending_license` — кадр описан (`shot`), но прав нет →
  запись исключается из выбора (`playable_entries`).

Текущее состояние: 32 fixture_ready + 118 pending_license.
Игра остаётся выключенной, пока лицензионный пайплайн не
заполнит реальные кадры — `media_policy:
fail_closed_pending`.

## Файлы

- `services/anime_frame.py` — normalize, валидатор
  каталога, `make_config`/`correct`/`active_text`/
  `final_text`, доступ к ассетам;
- `scripts/anime_frame_works.py` — база произведений
  (slug, ответ, алиасы, сложность, описания кадров, refs);
- `scripts/build_anime_frame_catalog.py` — генератор
  каталога + fixture SVG + манифеста;
- `content/events/anime_frame{,_assets}.json` — артефакты;
- `assets/events/anime_frame/*.svg` — fixture-иллюстрации;
- `tests/test_anime_frame.py` — 16 тестов.

## Проверка

```
python scripts/build_anime_frame_catalog.py
python -m pytest tests/test_anime_frame.py -x -q
```
