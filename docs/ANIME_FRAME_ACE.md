# anime_frame — Auto Content Engine (ACE) prep + KZ Edition

Дата: 2026-12-01. Ветка: `feat/event-anime-frame`.
Каталог: `content/events/anime_frame.json`
(`content_version = anime_frame-kz-2026-12-01.1`).

## 1. Content reset — Kazakhstan Edition

Старый каталог (94 works / 150 entries, fixture+pending)
**полностью заменён**. Новый пул: **ровно 30 заданий**,
30 уникальных произведений, по 1 узнаваемому кадру на
произведение. Старые вопросы/ответы/изображения в новый
пул не перенесены; fixture PNG/SVG удалены из media- и
asset-каталогов, media-манифест не ships (0 licensed
assets → файл отсутствует, fail-closed).

Аудитория: Казахстан, 14–22, RU/KZ youth, Free Fire
community. Только массово узнаваемые произведения.

### Сложность (ТЗ: 18/9/3)

- easy (18): naruto, one-piece, dragon-ball-z,
  sailor-moon, pokemon, doraemon, attack-on-titan,
  my-hero-academia, death-note, your-name,
  a-silent-voice, demon-slayer, jujutsu-kaisen,
  chainsaw-man, spy-x-family, gintama, k-on, haikyuu.
- medium (9): solo-leveling, frieren, oshi-no-ko,
  dandadan, tokyo-revengers, vinland-saga,
  mob-psycho-100, tokyo-ghoul, blue-lock.
- hard (3): cowboy-beepop, steins-gate,
  no-game-no-life — все легендарные/популярные.

### Canonical work IDs (whitelist)

`work_id` = slug из `scripts/anime_frame_works.py`
(единственный источник истины). Whitelist для ACE —
только эти 30 slug'ов; новый work добавляется только
через PR с ревью узнаваемости для KZ-аудитории.

### Aliases / ответы

`accepted = [answer] + [JP из wikipedia:ja ref] + aliases`.
Покрытие: RU canonical, EN, romaji, JP-название,
KZ-транслитерации (где отличаются: `Бір Пис`,
`Атака Титан`, `Өлім ноте`-стиль — см. файл данных).
Точная нормализация `af.normalize` (NFKC, casefold,
ё→е, ×→x, только alnum+кана) — fuzzy запрещён.

## 2. Структурная схема контента (entry)

```json
{
  "id": "af_<sha256[:16]>",          // stable_id(work_id, frame_idx)
  "work_id": "<slug>",
  "answer": "<canonical>",
  "accepted": ["..."],               // <=30, без normalized-дублей
  "scene": "Кадр из аниме · сериал|фильм|OVA/ONA · <year>",
  "shot": "<приватное описание кадра — НЕ публичное>",
  "year": 2019, "format": "tv|movie|ova_ona",
  "difficulty": "easy|medium|hard",
  "category": "Аниме-сериалы|Аниме-фильмы|OVA и ONA",
  "source_refs": ["wikipedia:en:X","wikipedia:ja:X"],
  "explanation": "<1 строка для reveal>",
  "enabled": false,                  // true ТОЛЬКО для licensed_frame
  "media_status": "pending_license|licensed_frame|fixture_ready",
  "asset": null | {"asset_id","kind"},
  "media": {"frame": "<asset_id>"}   // pending → несуществующий id
}
```

Catalog-level: `schema_version=1`,
`content_version`, `locale='ru'`, `game='anime_frame'`,
`media_policy='fail_closed_pending'`.

## 3. Источники данных и медиа (рекомендуемые)

- Метаданные: Wikipedia API (en/ja/ru), AniList
  GraphQL, TMDB, Kitsu — для title/aliases/year/refs.
- Медиа (licensed): **единственный легальный путь** —
  кадры с правами на редистрибуцию: официальные
  press-kit/press-screeners от правообладателей,
  purchased stock (Getty/Shutterstock —anime-лицензии
  редки), или публичные домены (практически отсутствуют
  для современного аниме). Коммерческие скриншоты
  (TMDB/Crunchyroll/Wikimedia) — **не** licensed для
  редистрибуции в Discord-боте.
- Автосбор с фан-сайтов/блогов — запрещён (нет прав).

## 4. Правила автоматической генерации (для Agent 24)

1. Кандидат-work → проверка whitelist/узнаваемости
   (популярность среди KZ youth: MAL/AniList top,
   TikTok/YouTube meme-presence, локальные стриминги).
2. Алиасы: canonical RU + EN + romaji + JP (из
   wikipedia:ja ref) + KZ-транслитерация; каждый alias
   проходит `af.normalize` (≥3 символа, без дублей).
3. `shot` — приватное описание конкретного кадра
   (нужно для ручного подбора licensed-кадра).
4. `media_status` ставится `licensed_frame` ТОЛЬКО
   после загрузки реального кадра + записи в
   `content/events/media/anime_frame/manifest.json`
   (sha256, mime, bytes, rights{source,license,owner}).
5. `enabled=true` только при `licensed_frame` +
   валидном `media.frame` asset_id.
6. Ежедневный diff: новый `content_version`, bump в
   каталоге; старые entries заменяются целиком
   (см. §7 — PostgreSQL не обновляется bundled seed'ом).

## 5. Валидаторы качества

- `af.validate_catalog` (services/anime_frame.py):
  схема, ≤30 accepted, нет normalized-дублей,
  accepted[0]==answer, уникальность canonical answer
  между work_id, alias min-length, media_status enum,
  enabled⇒licensed_frame.
- `services/event_types/anime_frame.py` — contract
  validator (строже: ready-записи требуют
  `media.frame == asset.asset_id`).
- `event_media.validate_manifest` — non-empty assets,
  mime allowlist, sha256, bytes≤8MiB, rights.
- Тесты: `tests/test_anime_frame.py` (вкл. KZ-спеку
  30/18-9-3), `tests/test_event_anime_frame.py`
  (contract hooks, fail-closed).

## 6. Правила дубликатов

- `stable_id(work_id, frame_index)` — детерминированный
  id; повторная генерация того же кадра → тот же id
  (идемпотентность).
- Дубликат work: тот же `work_id` запрещён; похожие
  названия разных работ (напр. DB vs DBZ, Movie vs
  Series) — разные work_id, canonical answer не должен
  коллидировать после normalize.
- Дубликат alias между РАЗНЫМИ work_id — ошибка
  валидатора (см. `test_cross_work_alias_collision`).
- Дубликат кадра: sha256 файла уникален; один asset_id
  не переиспользуется между work_id.

## 7. Лицензионные требования (обязательные)

- `media_status=licensed_frame` ⇔ реальный кадр +
  manifest-запись с `rights.source`, `rights.license`,
  `rights.owner` — все непустые.
- AI-генерация, постеры, скриншоты без прав, fixtures —
  ЗАПРЕЩЕНЫ как production-контент.
- Pending-записи обязаны иметь `enabled=false` и битый
  `media.frame` (несуществующий asset_id) — двойной
  fail-closed.
- Текущее состояние: **0/30 licensed** → пул пуст,
  ивент не может стартовать. Блокер зафиксирован в
  `docs/ANIME_FRAME_CONTENT_STATUS.md`.

## 8. Для интегратора: безопасная замена каталога

Bundled seed (`content/events/anime_frame.json`) **не
заменяет записи PostgreSQL автоматически** —
`event_content_store` хранит загруженные каталоги
отдельно. Требования к миграции:

1. Перед включением `anime_frame` в
   `events.extension_enabled_types` — удалить/деактивиро-
   вать старые строки каталога game_id='anime_frame' в
   PostgreSQL (или пометить superseded по
   `content_version`), затем загрузить bundled KZ-каталог
   (`anime_frame-kz-2026-12-01.1`).
2. Старый `content_version` (`anime_frame-2026-11-30.1`)
   не должен остаться выбираемым — проверить, что pick
   фильтрует по активной версии.
3. Статистика игроков не затрагивается: каталог —
   контент, не результаты; записи игр в БД не трогаем.
4. До появления licensed-кадров тип должен оставаться
   выключенным (`extension_enabled_types` без
   `anime_frame`) — иначе pick вернёт None и ивент
   не стартует (fail-closed, безопасно, но бесполезно).

## 9. Галерея

`docs/anime_frame_gallery.html` — все 30 заданий,
изображения где есть (сейчас нет — pending),
раскрываемые ответ/алиасы/источники/приватное описание
кадра. Генератор: `scripts/build_anime_frame_gallery.py`.
