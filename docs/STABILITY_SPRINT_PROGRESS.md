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
