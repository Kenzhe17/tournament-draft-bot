# Quiz Review Center — покрытие каталога и гайд владельца

## Что это

Расширение существующей Quiz Library в Control Center 2.0
(`/api/quiz-review` + страница **Quiz Review** в группе Content,
perm `quiz.library`). Единый каталог: prod-паки + все обнаруженные
.siq-паки из кв curate-пайплайна. Отдельный слой `quiz_review_*`
таблиц — production-контент, selection, AutoMod, scoring не
затрагиваются. Smart Answers OFF. Review-approve НЕ импортирует в
prod (проверено тестом `test_review_approve_no_prod_import`).

## Покрытие каталога (локальный прогон, 2026-12-06)

| Слой | Паки | Вопросы | Детали |
|---|---|---|---|
| Discovered bundles | 66 | 11 549 | все валидные паки из `qt2-curate/results.jsonl` (66 valid / 5 NSFW-flagged / 14 download errors из 85) |
| — playable (WM-2 verdicts из реальной валидации) | | 6 889 | verdicts переиспользованы из prepare+admission прогона, не пересчитаны |
| — unsupported/invalid | | 4 660 | top: unsupported_mechanic 742, invalid_question 631, answer_kind_not_playable 629, composition_missing 199 |
| Prod revisions | 2 пака | 400 | «Хороший пак, не пизди» rev1, «Долгий пак от Толяна 3» rev1 — индексируются через `POST /api/quiz-review/sync-prod` |
| Prod playable pool (WM-2) | | 337 | 223 + 114 (см. activation report) |

**Итого доступно для ревью: ~11 949 вопросов** (11 549 discovered +
400 prod) — выше цели 10 000.

### Чего НЕТ в каталоге (честно)

- ~330 кандидатов из `candidates.json`/`fp_top250.json`, не
  валидированных (done.txt не дошёл) — доступны как metadata в
  `qt2-curate/catalog.json`, но без вопросов/media → **не в review**.
- 5 NSFW-flagged паков — осознанно исключены.
- 14 download-error паков — нет .siq.
- ~1 009 scored firepacks reserve — только metadata.
- Prod V1-паки без V2-ревизий — не индексируются (нет IR).
- Media: оригиналы лежат в `data/quiz_review_bundles/*/media/`
  (~4.5 GB локально). На проде бандлы нужно либо держать вне
  контейнера, либо расширить volume — **prod volume имеет ~66 MB
  свободных, переносить нельзя без расширения**.

## Архитектура

- `storage/quiz_review_store.py` — DDL `quiz_review_packs`,
  `quiz_review_questions`, `quiz_review_collections`,
  `quiz_review_collection_items` (idempotent `_ensure_ddl`).
  Guild-scoped на всех запросах.
- `services/quiz_review_index.py` — индексеры: `index_revision`
  (prod V2 rev → flatten_ir_questions + admission_report),
  `index_bundle` (ext bundle → questions.json с готовыми verdicts
  ИЛИ re-flatten+admission fallback).
- `control_center/routers/quiz_review.py` — 14 endpoints, все под
  `require_perm("quiz.library")`, `_no_store` на каждом.
- `qt2_curate_bundles.py` — офлайн-билдер бандлов из results.jsonl
  (re-import .siq → ir.json + manifest.json + questions.json +
  media/, verdicts из валидации — БЕЗ ffmpeg).
- `panel/src/pages/QuizReview.tsx` — 3-pane UI.

## API (все `/api/quiz-review`, perm `quiz.library`)

- `GET /packs?q=&status=&source_kind=` — единый список паков
  (compat_pct, playable/unsupported/duplicate/rejected, size,
  relevance, meta с tags/level/plays/steam).
- `GET /questions?q=&pack_id=&pack_key=&review_status=&playable=
  &media=&is_duplicate=&collection_id=&limit=&offset=` — server-side
  поиск/фильтры/пагинация (search_text ILIKE по text+answer+aliases).
- `GET /questions/{id}` — полный payload: text, question/answer/
  explanation items, answer{display,aliases,kind}, wm2_variants
  (generated vs original — разделены), media map (URL для prod —
  через существующий quiz-library asset endpoint, для ext — через
  `/media/{bundle}`), admission status+reason, review_status.
- `POST /questions/status` `{ids, status}` — single/bulk ids.
- `POST /questions/status-bulk` `{status, pack_id, q, review_status,
  playable, media, is_duplicate}` — по фильтру, с confirm в UI.
- `GET|POST /collections`, `DELETE /collections/{id}`,
  `PUT /collections/{id}/items` `{question_ids, mode:add|replace}`.
- `POST /sync-prod` — индексировать все V2-ревизии guild-паков.
- `POST /sync-bundles` — индексировать все `quiz_review_bundles/*`.
- `POST /index-bundle/{bundle_id}` — точечная переиндексация.
- `GET /media/{bundle_id}?key=` — media ext-бандлов: asset_key →
  meta.asset_map → storage_path; containment-check, mime allowlist,
  ≤64MB, single-range 206, `private, no-store`, nosniff.

Review statuses: `pending | approved | rejected | favorite |
later | excluded`. Approve/reject — ТОЛЬКО review-слой; prod import
остаётся через `/quiz import` + `/quiz v2_prepare` (owner-gated).

## Безопасность

- 401 без сессии, 403 без `quiz.library` (viewer/moderator → 403).
- Guild scoping: все store-запросы по `guild_id` из PanelUser;
  чужой question id → 404; media бандлов тоже за perm (гильдия
  проверяется сессией, бандлы общие — осознанно: контент один на
  guild, бандл-неймспейс не per-guild).
- Ответы/aliases только в review-API — публичных endpoints нет;
  prod media идёт через существующий защищённый asset endpoint.
- Path traversal в media: `..`/absolute → None → 404; mime
  allowlist (image/audio/video), oversize → 413.

## Развёртывание (без prod-изменений до approve)

1. Бандлы уже собраны локально: `data/quiz_review_bundles/` —
   66 шт, ~4.5 GB media. Для прода: либо поднять review на
   staging/локально, либо расширить volume на ~5 GB.
2. `POST /api/quiz-review/sync-bundles` + `/sync-prod` после
   первого входа.
3. Коллекции создаются вручную в UI (Аниме/Мемы/Игры/Музыка/
   Казахстан/Мобильные/Смешанные) — авто-классификация по tags
   намеренно не делалась.

## Тесты

`tests/test_quiz_review_api.py` — 10 тестов на реальном PG
(pgserver): 401/403/perm, catalog+search+filters, detail, guild
isolation (404), status/bulk/collections, no-prod-import invariant,
media (200/206/404/traversal/no-store). **10/10 passed.**
Роутер импортируется чисто; `tsc -b` + `vite build` — clean.

## Curation Handoff (2026-12-06, update)

- **Все 11 549 вопросов** доступны (включая unsupported/invalid —
  `NOT playable` фильтр), не только unique playable.
- **Views**: `GET /api/quiz-review/views` — счётчики по представлениям:
  all / unique_playable / first_batch (10 паков из
  `qt2-curate/first_batch.json` → `_first_batch.json` bundle map) /
  anime / memes / games / mobile / music / kz / flagged /
  unsupported / awaiting / rejected. Категории — по pack meta tags.
- **Reserve catalog**: невалидированные кандидаты остаются в
  `qt2-curate/catalog.json` + `results.jsonl` — отдельно от review
  bundles (labels: только metadata, без вопросов/media).
- **Duplicate groups**: `is_duplicate` флаг на вопросе (cross-pack
  text dedup при билде бандлов); групповой просмотр — через фильтр
  `is_duplicate=1`.
- **Import planning**: `POST /api/quiz-review/import-plan`
  `{question_ids}` → per-pack разбивка, unique media files после
  shared dedup по storage_path, originals bytes + оценка
  prepared-derivatives (~+10–30% для A/V). prod-rev вопросы → 0
  нового storage (assets уже на volume). Импорт НЕ выполняется.
- **Local review**: бандлы + media локально в
  `data/quiz_review_bundles/` (~4.5 GB); prod volume (~66 MB free)
  не трогаем — review-env независим от бота. Запуск: локальный
  uvicorn control_center с локальным Postgres + `POST
  /api/quiz-review/sync-bundles` + `/sync-prod`.
- **Screenshots**: НЕ сделаны (нет живого инстанса с сессией) —
  TODO при первом локальном запуске.
