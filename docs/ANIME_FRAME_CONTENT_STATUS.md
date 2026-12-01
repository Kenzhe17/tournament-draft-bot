# anime_frame — статус контента (P0/P1 review)

Дата: 2026-12-01 (P1, RC `062c9afd`). Ветка:
`feat/event-anime-frame`, совместимо с integration
`062c9afd23d35481904f687584811e107de0cfb7`.

## Вердикт: BLOCKED по контенту — ивент отключён

**Production-пул пуст (0 enabled записей).** Запуск
невозможен: `event_content_store.pick` отфильтровывает
`enabled=false`, а все 150 записей каталога имеют
`enabled=false`. Дополнительно media fail-closed:
fixture/pending `media.frame` не резолвится в licensed-кадр.

- `fixture_ready` (32) — тестовые SVG/PNG-иллюстрации, НЕ
  кадры аниме → `enabled=false`, исключены из production-
  пула (ранее были enabled — исправлено в P1).
- `pending_license` (118) — `enabled=false` + битый
  `media.frame` asset_id → двойной fail-closed.
- `licensed_frame` — 0 записей: реальных кадров с
  подтверждёнными правами не существует.

## Что нужно для разблокировки

См. раздел «Блокер» ниже — нужен лицензионный источник
реальных кадров. После получения: `licensed_frame` +
`enabled=true` + валидный asset_id в манифесте
(rights{source,license,owner}, sha256), регенерация
`scripts/build_anime_frame_catalog.py`.

---

Дата: 2026-12-01. Ветка: `feat/event-anime-frame`,
совместимо с integration `cda95e37`.

### Что проверено

- **32 fixture-изображения**: все валидны — PNG 400×225,
  уникальные sha256, MIME `image/png`, ~1.6–2.3 KB,
  `rights.source`/`license` заполнены
  (`project-original — NOT anime content`). Это
  оригинальные векторные заглушки, **не кадры аниме**.
- **118 pending_license записей**: `enabled=false` в
  bundled-каталоге → исключены из пула `event_content_store.
  pick` ещё до prepare; дополнительно `media.frame` ссылается
  на отсутствующий asset_id → `verify_config_assets`
  fail-closed на prepare. Двойная защита.
- **Манифест**: `content/events/media/anime_frame/
  manifest.json` — 32 ассета, `validate_manifest` чист,
  `resolve()` читает байты и сверяет sha256 — проверено.
- **Каталог**: 150 записей, 94 произведения (≥60), ≤3 кадра
  на произведение; валидатор контракта и модуля — 0 ошибок.
- **Узнаваемость**: подборка ориентирована на массовую
  аудиторию СНГ — Ghibli, Dragon Ball, One Piece, Naruto,
  AoT, Demon Slayer, JJK, MHA, Chainsaw Man, Spy x Family,
  Frieren, Oshi no Ko, Dandadan, Solo Leveling, Apothecary
  Diaries, Bocchi, K-ON, классика 80–90-х (Sailor Moon,
  Slam Dunk, YuYuHakusho, Rurouni Kenshin, Inuyasha, Ranma).
  Популярность adequate; проблема не в выборе работ, а в
  отсутствии licensed-кадров.

### Блокер

Требование «настоящие узнаваемые кадры с подтверждёнными
правами использования» для 150 заданий **юридически
невыполнимо** в текущих условиях:

- Кадры аниме — copyrighted-контент студий (Toei, Kyoto
  Animation, ufotable, MAPPA, Bones и др.).
- Легального bulk-источника кадров с правом на
  **редистрибуцию внутри Discord-бота** не существует:
  press-kit'ы и скриншоты на fan-сайтах/Wikipedia/IMDB не
  дают license на реюз.
- «Fair use» не покрывает раздачу ассетов сторонникам
  через бота — это воспроизведение, а не цитирование.
- AI-генерация вместо кадров запрещена ТЗ и всё равно не
  решила бы задачу «угадай по кадру».

### Что нужно для разблокировки

1. Лицензионный пайплайн: договор/сток с правами на
   аниме-скриншоты (практически недоступно для indie-бота)
   ИЛИ собственные кадры/арты, явно лицензированные
   правообладателями.
2. После получения кадров: `media_status=licensed_frame`,
   `enabled=true`, asset_id в манифесте с rights
   {source, license, owner}, sha256-checksum.
3. Генератор `scripts/build_anime_frame_catalog.py`
   пересобирает каталог; тесты `tests/test_anime_frame.py`,
   `tests/test_event_anime_frame.py` должны остаться
   зелёными.

### Текущее состояние

- Готовых к запуску заданий: **32** (fixture — только для
  проверки механики, не для прода).
- В рабочем пуле: **32** (fixture_ready + enabled).
- Реальных playable-заданий: **0** → ивент MUST оставаться
  выключенным (`events.extension_enabled_types` не должен
  содержать `anime_frame` до готовности licensed-контента).

## Артефакты проверки

- `docs/anime_frame_gallery.html` — галерея всех 150
  записей (генерируется `scripts/build_anime_frame_gallery.py`):
  изображение где есть + раскрываемые ответ/алиасы/источники/
  приватное описание кадра.
- Проверка манифеста/sha256/MIME/размеров — пройдена
  (см. выше); `event_media.resolve` fail-closed работает.
