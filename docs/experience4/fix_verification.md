# Experience 4.0 — Fix-branch verification (Session 01)

Baseline: `integration/experience4` @ `2a41d63e` (= production
`abe1509c` + CI-trigger). Метод: ancestry (`merge-base`) +
patch-equivalence — для каждой ветки/PR проверено, содержит ли
HEAD эквивалентные изменения (по diff `658f2c22..branch` против
содержимого HEAD), а не только факт мержа. Ветки НЕ переносились
и НЕ закрывались (правило OWNERSHIP §6).

`658f2c22` — общий merge-base fix-веток (main-era).

## Сводная таблица

| Ветка / PR | Назначение | Статус | Доказательство |
|------------|-----------|--------|----------------|
| `fix/mm-vote-deadlock` (PR #11) | дедлок голосований MM | **OBSOLETE** | патчит `services/format_vote.py`, `services/rules_vote.py`, `views/format_vote_view.py` — все три файла ОТСУТСТВУЮТ в HEAD; stores (`storage/format_vote_store.py`, `rules_vote_store.py`) есть, но никем не импортируются (dead). Фича голосований удалена рефакторингом `212a23a0`-эпохи |
| `fix/vote-deadlock-watchdog` (PR #9) | watchdog дедлока голосований | **OBSOLETE** | те же отсутствующие файлы; diff vs base: `services/format_vote.py` +382, `rules_vote.py` +407 — целевых файлов нет |
| `fix/format-vote-unique-key` | unique key формат-голосов | **OBSOLETE** | `services/format_vote.py` +506, `views/format_vote_view.py` — отсутствуют в HEAD |
| `fix/discord-edit-debounce` (PR #6) | debounce message.edit (429) | **NEEDED** | `utils/message_refresher.py` отсутствует; `cogs/mm.py` в HEAD делает прямые `message.edit` (L1207, L1277) без coalescing — фикс не в base |
| `fix/ocr-worker-rss` (PR #8) | RSS-лимиты OCR-воркера | **OBSOLETE** | весь OCR-пайплайн удалён из base (`212a23a0` «remove OCR/PNG pipeline»): `services/ocr_service.py`, `services/ocr_worker.py`, `services/fast_cs_ocr.py`, `cogs/ocr_upload.py`, `cogs/statistic.py` — все отсутствуют; `feature.ocr_enabled` — мёртвый флаг (см. capabilities.md) |
| `fix/rob-pet-bonuses-404` (PR #7) | UnboundLocalError pet_bonuses + 404 message_id | **FIXED-IN-BASE** | `cogs/rob.py:148` — `pet_bonuses` инициализирован до первого использования; `bot.py:60-73` — `_clear_stale_message_id()` персистит `message_id=0` и вызывается в обоих NotFound-путях (fetch L874, edit L901) |
| `fix/ultimatum-start-hang` (PR #4) | атомарный start + VAC fail-closed | **FIXED-IN-BASE** (по существу фикса) | `ultimatum/service.py:99-100` — advisory lock `ult2reg:<tid>`; `store.py:277` — атомарный `try_start`; `services/vac_service.py:52` — `VacCheckUnavailable` (эквивалент `VacStoreUnavailable` ветки, fail-closed с тем же контрактом). Ветка также содержит большой рефактор `ultimatum/` (другая файловая структура) — merge невозможен, но цель фикса в base достигнута иначе |
| `feat/native-png-render` (PR #5) | native PNG backend | **FIXED-IN-BASE / OBSOLETE** | `services/banner/renderer.py` в HEAD: `PNG_EXECUTOR` (L55), `PNG_RENDER_WORKERS/MAX_INFLIGHT` (L56,61), нативный Pillow backend `_render_banner_native` (L449), `_png_run_native` (L141). `utils/profile_renderer.py` УДАЛЁН из base (коммит `212a23a0`), playwright/chromium в зависимостях нет → resvg-часть ветки не нужна |
| PR #40 `fix/classic-tournament-nickname-cleanup` | очистка турнирных ников | **FIXED-IN-BASE** | `utils/cosmetics.py:68` `clean_tournament_nickname`; применён в `views/draft_view.py:67-181`, `views/setup_view.py:517`, `views/br_view.py:170-210`, `utils/cosmetics.py:116-139`; тесты `test_cosmetic_display.py`, `test_registration_identity.py`, `test_nickname_change.py` существуют |
| PR #20 `feat/banner-remove-voice-cap` | убрать cap 6ч голосовой активности | **FIXED-IN-BASE** | `MAX_VOICE_SECONDS` отсутствует; `activity_score` (`services/banner/activity.py:53`) без cap; `cogs/banner.py:104` — `new = prev + elapsed` без `min()`; `banner_store.get_voice_day_map` без `min(...,21600)`; `tests/test_banner_activity.py` обновлён под no-cap |
| `fix/vac-event-key-migration` (local) | ALTER колонок до индексов | **FIXED-IN-BASE** | `storage/vac_store.py` в HEAD: `ALTER TABLE vac_bans ADD COLUMN IF NOT EXISTS level/reason/event_key` идут ДО `idx_vac_event_key` (partial unique index) — тот же порядок, что в ветке |
| `fix/whoami-squad-hub-removal` (PR #75) | убрать Squad Hub блок из /whoami | **NEEDED** (вне scope 4.0) | `cogs/tournament.py:57-71` — блок Squad Hub в `/whoami` присутствует; PR #75 — owner-кандидат, в integration/experience4 не входит по OWNERSHIP |
| `feat/access-academy` | Access Academy | **FIXED-IN-BASE** | коммит `a78fc518` — ancestor HEAD |

## Детали по NEEDED-веткам

### `fix/discord-edit-debounce`

- Добавляет `utils/message_refresher.py` (288 строк): `EditRequest`,
  `MessageRefresher` — debounce/coalescing `message.edit` с пропуском
  неизменённого контента; `cogs/mm.py` переводит `_update_ready_message`
  и panel-апдейты на scheduler.
- В HEAD прямые `await message.edit(...)` остались (`cogs/mm.py:1207,
  1277` и далее по файлу) — 429-спам на динамических панелях не
  закрыт.
- **Рекомендация владельцу**: перенести через cherry-pick/patch после
  проверки конфликтов `cogs/mm.py` (файл сильно изменился с `658f2c22`).
  НЕ переносилось в рамках Session 01.

### `fix/whoami-squad-hub-removal` (PR #75)

- Убирает блок Squad Hub из `/whoami` (`cogs/tournament.py`).
- PR принадлежит owner-кандидату feat/classic-riz3-cv2; по
  OPEN_PR_DISPOSITION в `integration/experience4` не входит.
- **Статус**: NEEDED относительно UX-цели PR, но out-of-scope для
  4.0 — решение владельца.

## OBSOLETE-ветки — пояснение

Голосования (`format_vote`/`rules_vote`) и OCR/PNG-пайплайн были
удалены из production-линейки рефакторингом (коммит `212a23a0`
«remove OCR/PNG pipeline, consolidate ultimatum engine» и
последующие). Ветка патчит несуществующие файлы → применить
невозможно без предварительного возврата фичи. Если фичи вернутся —
ветки снова актуальны, зафиксировано здесь для истории.

## Не проверялось / вне scope

- Живое воспроизведение багов на staging (staging deploy stale —
  P1-01, блокер live-проверок до обновления Railway).
- `hotfix/*` ветки (`access-channel-pin`, `access-rotation-channel`,
  `br-results-navigation`, `notify-button`,
  `room-modal-ephemeral-defer`) — не входили в список Session 01;
  при необходимости — отдельная верификация.
- Прочие PR #4–#11 → `main`: проверены только перечисленные в
  задании; остальные — тем же методом при необходимости.
