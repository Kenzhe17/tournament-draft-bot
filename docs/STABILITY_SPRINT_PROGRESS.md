# Stability & Integration Sprint — прогресс

Ветка: `integration/classic-stability-sprint` (worktree `../tdb-stability`)
База: `origin/feat/classic-riz3-cv2` @ 41b7803 (= последний известный production SHA)
WIP викторины истории КЗ сохранён в `wip/events-history-kz-preserved` (коммит 8afb225), не включён в релиз.

## Инвентаризация PR (24 open)

| PR | Ветка | mergeable | CI | Коммитов | Статус |
|----|-------|-----------|----|---------|--------|
| 59 | feat/voice-control-redesign | clean | green | 3 | READY |
| 58 | feat/chat-based-event-answers | clean | green | 4 | READY |
| 44 | feat/classic-blackjack -> main | clean | — | 138 | draft, проверить замещение BJ2.0 |
| 42 | fix/classic-room-card-cleanup | clean | green | 1 | READY |
| 41 | fix/classic-tournament-create-10062 | clean | green | 1 | READY |
| 40 | fix/classic-tournament-nickname-cleanup | dirty | green | 1 | CONFLICT |
| 39 | fix/owner-only-admin-cmds | clean | green | 2 | READY |
| 38 | fix/banner-ddl-lock | clean | green | 1 | READY |
| 37 | audit/p0-final-winner | clean | green | 1 | READY |
| 36 | feat/cashcup-public | dirty | green | 3 | CONFLICT |
| 35 | feat/cashcup-isolated-test | dirty | green | 10 | CONFLICT |
| 34 | fix/access-hardening | clean | green | 2 | READY |
| 33 | fix/journal-resilience | dirty | green | 4 | CONFLICT |
| 32 | feat/cashcup-alert | clean | green | 5 | READY |
| 20 | feat/banner-remove-voice-cap | clean | green | 1 | NEEDS_UPDATE (входит в #38?) |
| 18 | feat/classic-club-reconstruction | dirty | — | 17 | draft, большой |
| 12 | feat/classic-riz3-cv2 -> main | clean | — | 226 | = рабочая ветка, не вливать |
| 11 | fix/mm-vote-deadlock -> main | clean | — | 4 | -> main, оценить cherry-pick |
| 9 | fix/vote-deadlock-watchdog -> main | clean | — | 2 | draft -> main |
| 8 | fix/ocr-worker-rss -> main | clean | — | 4 | draft -> main, OCR out of scope |
| 7 | fix/rob-pet-bonuses-404 -> main | clean | — | 1 | draft -> main |
| 6 | fix/discord-edit-debounce -> main | clean | — | 2 | draft -> main |
| 5 | feat/native-png-render -> main | clean | — | 4 | PNG out of scope |
| 4 | fix/ultimatum-start-hang -> main | clean | — | 2 | оценить |

## Ход работ

- [x] Сохранён WIP викторины в wip/events-history-kz-preserved
- [x] Создан integration worktree
- [ ] Интеграция P0/P1

## Интегрировано (коммиты)

- PR #37 audit/p0-final-winner — confirm_final_winner валидация (clean merge)
- PR #41 fix/classic-tournament-create-10062 — early ACK/defer (clean)
- PR #38 fix/banner-ddl-lock — advisory lock DDL (clean)
- PR #39 fix/owner-only-admin-cmds — owner-only rep/banner (clean)
- PR #34 fix/access-hardening — fail-closed access (clean)
- PR #33 fix/journal-resilience — CONFLICT разрешён: версия PR + сохранён _bg_gate/_note_rate_limit hotfix; 156 тестов green
- PR #58 + feat/events-compact-ui — объединены (compact UI уже содержит #58); 151 тест green
- PR #59 feat/voice-control-redesign — clean; 92 теста green
- PR #42 fix/classic-room-card-cleanup — clean
- PR #40 fix/classic-tournament-nickname-cleanup — CONFLICT: br_view.py переписан (BRTournament/slots, captain_id вместо имён); портировано через clean_user_name/_public_name → clean_tournament_nickname; captain по имени неактуален (идентификация по Discord ID)
- PR #35 feat/cashcup-isolated-test + PR #36 feat/cashcup-public — CONFLICT: isolated-test является superset; public оставлен через docs; CASHCUP_TEST_ENABLED/CASHCUP_*_CHANNEL_ID по умолчанию выключены
- PR #32 feat/cashcup-alert — clean; 96 cashcup тестов green

## P2 — классификация остальных PR и веток

| PR/ветка | Классификация | Обоснование |
|---|---|---|
| #44 feat/classic-blackjack -> main | SUPERSEDED | Blackjack 2.0 уже в cv2 (PR #47/#52, free mode); старый BJ не возвращать |
| #20 feat/banner-remove-voice-cap | ALREADY_DEPLOYED | commit 9d7d049 в cv2: лимит 6ч снят, MAX_VOICE_SECONDS отсутствует |
| #18 feat/classic-club-reconstruction (draft) | WIP / NEEDS_UPDATE | Club Hub + server migration, 62 файла, draft, конфликтует; отдельный ревью, не blind merge |
| #12 feat/classic-riz3-cv2 -> main | N/A | = рабочая ветка; PR в main не закрыватьmerge |
| #11 fix/mm-vote-deadlock -> main | SUPERSEDED | services/format_vote.py отсутствует в CV2 (MM переписан, MM_ENABLED скрывает); голосования за формат нет |
| #9 fix/vote-deadlock-watchdog -> main | SUPERSEDED | то же — rules_vote/format_vote сервисов нет в CV2 |
| #8 fix/ocr-worker-rss -> main | OBSOLETE (scope) | OCR-воркер удалён из CV2; возвращать не требуется |
| #7 fix/rob-pet-bonuses-404 -> main | PARTIALLY_IMPLEMENTED → портировано | pet_bonuses UnboundLocalError + stale message_id 404 перенесены вручную (коммиты 814ce91 + тесты) |
| #6 fix/discord-edit-debounce -> main | SUPERSEDED | utils/message_refresher.py отсутствует; update_tournament_message имеет signature gate + _EDIT_CACHE |
| #5 feat/native-png-render -> main | OBSOLETE (scope) | PNG/Chromium-архитектура не входит в CV2 |
| #4 fix/ultimatum-start-hang -> main | ALREADY_DEPLOYED | CV2 ultimatum/service.start атомарен: advisory lock + try_start + rollback; VAC-миграция портирована (1326b86) |

## Ветки вне PR

- `hotfix/access-channel-pin` / `hotfix/access-rotation-channel` (27a078a) — ALREADY_DEPLOYED (c71a07d)
- `hotfix/room-modal-ephemeral-defer` (66bdc33) — ALREADY_DEPLOYED
- `rollback/squad-hub-compat` — ALREADY_DEPLOYED (team_store.delete FK-safe, squad-таблицы общие)
- `perf/railway-ram-cpu` (5b16a94) — OBSOLETE: utils/profile_renderer.py отсутствует в CV2
- `fix/vac-event-key-migration` (009ac1d) — NEEDS_UPDATE: DDL-порядок уже исправлен; fail-closed VacCheckUnavailable требует аудита ~20 call-site'ов в переписанных CV2 views — зафиксировано как follow-up
- `feat/br-registration-ui` (2df06bf, сегодня) — NEEDS_REVIEW: расширение BR-прав на всех админов — решение владельца, не мержить без подтверждения
- `feat/vote-buttons-rules-format` / `fix/format-vote-unique-key` — SUPERSEDED по vote-части; кнопки «Правила/Формат» (tournament_info_buttons) портируемы, но зависят от удалённых services.rules_vote/format_vote — NEEDS_UPDATE при необходимости
- `feat/cashcup-double-elimination` + `feat/classic-cashcup-moderation-integration` (local) — WIP: Double Elimination + CASH CUP RC + moderation suite, не в PR, требует отдельного ревью
- `feat/arcade-economy-bridge` — отдельная инициатива (Arcade stakes), вне scope CLASSIC
- `staging/e2e-all`, `audit/release-integration`, `release/rc1-stabilization` — содержат только уже интегрированные коммиты + cherry-pick 71e05a2 (json_store mtime fail-closed, перенесён)
- `staging/railway-test*`, `perf/ocr-speed` — OCR/PNG staging, out of scope
- `wip/events-history-kz-preserved` — WIP викторины истории КЗ, НЕ включать в релиз

## Итог

- Integration HEAD: см. `git rev-parse HEAD`
- Release PR: https://github.com/Kenzhe17/tournament-draft-bot/pull/62 (base: feat/classic-riz3-cv2)
- Локальный suite: 2281 passed, 7 skipped (pytest tests/), panel-build OK
- docker-build/docker-smoke: локально недоступно (нет docker) — проверит CI PR #62
- Staging E2E: не выполнялся — нет изолированного Discord/PG/Redis окружения; ручные проверки перечислены в финальном отчёте
- Production НЕ изменён. Merge/deploy — только после разрешения владельца.

## Раунд 2 — Final Release Hardening (2026-11-29)

- Догнаны новые коммиты: merge `523898f` + fix `b5efd83` (events-compact-ui, PR #61), voice `6aa21d0` (PR #59). HEAD: `b587857`.
- Подтверждено: все 8 slowmode/chat-hint тестов присутствуют и проходят; `test_chat_hint_slowmode_only_when_applied` в test_event_card_ui.py.
- Локальный suite на b587857: **2302 passed, 7 skipped, 0 failed**.
- CI на b587857: все 4 job SUCCESS.
- Staging: Railway `hopeful-purpose` / `tournament-draft-bot-bot`, deployment `02c130f0-9ec5-4f3e-a81e-baea90e91afd` SUCCESS, фактический SHA в контейнере `b587857033` (лог `Startup: commit=b587857033`). Slash-команды: 43, `/тест` зарегистрирован (CASHCUP_TEST_ENABLED=1). Crash loop отсутствует.
- Изоляция подтверждена: отдельные DISCORD_TOKEN/GUILD_ID(1568311292329074798)/DATABASE_URL/DATA_DIR/volume; все channel ID отличаются от prod; ECONOMY_BRIDGE_WRITES_ENABLED=0; CASHCUP_TEST_ENABLED=1 только на staging.
- Redis: не требуется (REDIS_URL ни одним модулем не используется).
- `staging/sprint-e2e` запушена (= b587857) для переиспользования.
- Interactive E2E в Discord — NOT_RUN (нет пользовательского клиента); покрытие логики — unit/PG тестами.

## Раунд 3 — Final Release Candidate (2026-11-29)

- Синхронизация: origin/feat/classic-riz3-cv2 @ 921cc25 (PR #58/#59/#61 в базе) влит чисто; events/voice файлы байт-в-байт идентичны базе. HEAD: f7587cd.
- VAC security review: подтверждён fail-open дефект → исправлено fail-closed (VacCheckUnavailable + 15 call-site'ов). Тесты обновлены под новый контракт.
- Staging smoke (bot token, test guild): bot identity r!z3 TEST#0731, guild+9 каналов, send/edit/delete, Components V2 send+edit, thread create (id==msg.id), slowmode 0→5→0 restore, cashcup каналы perms — все PASS.
- Production read-only: АКТИВНЫЙ турнир 1196165488565289012_1795950552512 (юзеры join/exit в логах), journal 429 retry. Деплой только в безопасное окно.
- Rollback SHA: 2bdfb9f (prod, deployment 3fe076d9) — включает #58/#59.

## Раунд 4 — Final Staging Verification (2026-11-29)

- HEAD: cd43c63 (+docs). Sync: prod base 921cc25 уже в истории; staging/e2e-all force-updated на integration HEAD (старая ветка содержала только superseded merge-коммиты; единственный уникальный файл views/team_view.py — obsolete, не импортируется).
- Staging deploy: commit=cd43c63cc7 в контейнере, 43 команды, PG pool OK, 0 ошибок, cogs loaded.
- Discord API smoke на cd43c63: все PASS (send/edit/delete, CV2, thread, slowmode 0→5→0, cashcup perms).
- VAC на реальной staging PG: ban→deny→revoke→recovery PASS; симуляция outage → VacCheckUnavailable на check/is_active/batch/list; list_active_vacs исправлен на fail-closed (cd43c63).
- PG probes: spontaneous_events slowmode-колонки созданы (lazy DDL), pending slowmode=0, cashcup_store.last_completed читает реальный завершённый E2E турнир.
- Production audit (read-only, railway ssh): 1 активный турнир phase=final (channel 1569430369122525204, size 8); BR/Ultimatum/BJ/MM/CashCup — неактивны; rewards pending=0; journal sync 2104 synced/7 partial/2 error; spontaneous_events все finished; vac_bans 80.
- Prod Cash Cup каналы 1573744942088593569/1573745175338025111 → HTTP 404 для ОБОИХ ботов — проверить существование/права до включения CASHCUP_ENABLED.
- Rollback: prod 921cc25 (deployment d8968f3c).

## Раунд 5 — Sync с PR #63 (2026-11-29)

- Синхронизация: origin/feat/classic-riz3-cv2 @ eb9f9ab (PR #63 history_kz) влит чисто → merge 7632f8d. Конфликтов нет; VAC-файлы не затронуты (diff пуст).
- 12 ивентов подтверждены: history_kz в GAME_DEFS, content/events/history_kz.json (234 entries, schema_version+explanation+accepted), services/history_kz.py (normalize/answer_matches), тесты test_history_kz*.py.
- pytest: 2333 passed, 7 skipped (было 2302 — +31 новых теста PR #63).
- CI на 7632f8d: все 4 job success.
- Staging: commit=7632f8dbd1, 43 команды, 0 ошибок, PG pool OK.
- Rollback prod: eb9f9ab / deployment c5f67105-7ce3-4498-a081-bd3fd33bf3b3.
