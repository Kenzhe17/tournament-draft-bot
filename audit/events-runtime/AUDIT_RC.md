# FINAL RUNTIME AUDIT — RC `062c9afd`

- **RC SHA**: `062c9afd23d35481904f687584811e107de0cfb7` (`origin/integration/events-expansion`)
- **Audit branch**: `audit/events-rc` — fix commit поверх RC
- **Дата**: 2026-12-01. Production PG/merge/deploy не трогались.

## Покрытие

- **34 типа**: 12 legacy + 22 extension — `discover()` чистый,
  конфликтов/импорт-ошибок нет (проверено импортом реестра).
- **Полный regression**: `pytest tests -q` → **3104 passed,
  7 skipped** (13 мин, весь проект, не только events).
- **Post-RC-fix event subset**: `pytest tests -k "event or coin
  or drop"` → **781 passed**; memory_quiz unit+PG+audit → 44 passed.
- **Реальный PostgreSQL**: все `*_pg.py` на pgserver (чистая БД,
  ensure_schema с нуля); конкурентные `patch_actions`/`settle`
  гонки покрыты (first-correct, settle-once, fencing).
- **Миграции**: схема создаётся идемпотентно (`ensure_schema`,
  CREATE … IF NOT EXISTS) — подтверждено PG-тестами на чистой БД.
  Обновление существующей prod-БД: новые таблиц RC не добавляет
  (event_content_* были в foundation, уже проверены ранее).

## Исправленный дефект (P1 → fixed)

**Memory Quiz: conceal подтверждался только временем.**
`conceal_status_effective` возвращал `'done'` при
`elapsed >= show_seconds` — без проверки, что Discord edit
реально скрыла последовательность. При двойном сбое
`msg.edit` публичная карточка продолжала показывать ответ,
`answers_open`/`compute_outcome` уже открывали приём и выплату.

Fix (audit-ветка):
- `cogs/coin_drop.py`: `_refresh_card_locked`/`_refresh_card`
  возвращают bool; `_phase_refresher` durable-записывает в
  actions маркеры `phase_edit_ok:<offset>` /
  `phase_edit_failed:<offset>` через `patch_actions` (переживают
  рестарт).
- `memory_quiz.conceal_status_effective`: `'done'` теперь
  требует `elapsed>=show` **И** наличия `phase_edit_ok:*` в
  actions. Без маркера → `'pending'` → ответы закрыты,
  `compute_outcome` → `conceal_pending` без выплаты (fail-closed).
- Тесты: `audit/events-runtime/test_rc_fixes.py` (4 кейса) +
  обновлены `test_event_memory_quiz{,_pg}.py` под новый контракт.

## Проверки по чек-листу

| Область | Результат |
|---|---|
| 34 типа, import/registry | PASS — 22 ext + 12 legacy, 0 ошибок |
| Полный regression suite | PASS — 3104/3111 (7 skip) |
| PG integration (чистая БД) | PASS — pgserver, реальные транзакции |
| Конкурентные ответы/ходы | PASS — must_absent PG-гарды; word_chain `wc:m:<seq>` seq-гард; closest_guess `guess:<uid>` one-try |
| Награды exactly-once | PASS — grant_key + lease/fencing; payouts{uid} per-winner |
| Дедлайны/рестарты | PASS — immutable deadline_at, restore из JSONB, phase_bounds пересчёт |
| Memory Quiz conceal/фазы | **DEFECT → FIXED** (см. выше) |
| Word Chain атомарность | PASS — чистый evaluate_move, seq+must_absent, dead-end finish |
| Closest Guess ничьи | PASS — сортировка (error, ts, uid) детерминирована; одна попытка атомарна |
| Slowmode ownership | PASS — `_is_chat_session` покрывает CHAT_FIRST_CORRECT; per-channel locks, durable snapshot, sweeper |
| Media fail-closed | PASS — bundled-only, MIME/size/sha256, opaque names, prepare-time verify, release резервации |
| Утечки ответов | PASS — секреты только в config; reveal() только в финале; валидаторы режут answer-в-prompt/scene |
| Components V2 / API лимиты | PASS (код) — autocomplete ≤25, choices убраны; live-проверка ниже |
| Control Center | PASS — catalog CRUD для extension через is_catalog_game; API тесты зелёные после фикса stale-ожиданий в RC |

## P2 (не блокируют, задокументировано ранее)

- `finish` без `patch` обходит PG-гард (contract caveat).
- Media zip-fallback temp-файлы без cleanup.
- `/forcedrop` autocomplete: 35 id > 25 — нужен ввод подстроки.
- Generic `catalog_*` tuning JSON без per-game схемы.
- D1: growing prize start>amount при инвертированном диапазоне.
- Нет явных таймаутов Discord API (обязательства durable, свиперы доводят).

## Требует настоящего Discord staging

- Реальные HTTP rate-limits и таймауты на send/edit с media-
  attachments (до 10×8MiB).
- `msg.edit(attachments=[Attachment,...])` — сохранение вложений
  на живом API (в тестах замокано).
- Components V2 рендеринг карточек с attachments на мобильных.
- Autocomplete `/forcedrop` под реальной нагрузкой Discord.
- Slowmode set/restore на канале с реальными permission-окнами.
- END-TO-END: publish→answer→settle→result card на staging-боте.

## Вердикт

RC `062c9afd` + audit-fix: **PASS для staging**. Единственный
подтверждённый P1 (conceal time-based) исправлен с regression-
тестами; полный suite зелёный. Блокеров для staging-deploy нет;
live-Discord проверки — по списку выше.
