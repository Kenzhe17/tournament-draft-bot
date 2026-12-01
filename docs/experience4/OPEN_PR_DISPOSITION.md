# Experience 4.0 — OPEN_PR_DISPOSITION (Session 00)

Карта незавершённых PR и предписанные действия. Политика: ничего не
закрывать, не retarget, не cherry-pick автоматически; агенты не
мержат в production-ветку.

## PR, релевантные Experience 4.0

| PR | → base | Статус | Действие |
|----|--------|--------|----------|
| #78 | feat/classic-riz3-cv2 | docs Session 00 (этот PR) | merge — только владелец; обновлён rev.2 |
| #74 | feat/classic-riz3-cv2 | clean, CI green | **отдельное решение владельца**; не включать в integration/experience4 без него |
| #75 | feat/classic-riz3-cv2 | clean, CI green | то же; whoami-фикс |
| #76, #77 | integration/events-expansion | clean | ВНЕ 4.0; не трогать |
| #40 | feat/classic-riz3-cv2 | открыт, старый | Session 01 проверяет: актуальность по коду, ancestry, patch-equivalence, regression tests |
| #20 | feat/classic-riz3-cv2 | открыт, старый | то же (Session 01) |

## PR → main (вне production-линии feat/classic-riz3-cv2)

| PR | Статус | Действие |
|----|--------|----------|
| #12 feat/classic-riz3-cv2 → main | clean | отражает prod-линию в main; решение владельца, вне 4.0 |
| #44 blackjack (draft), #18 club reconstruction (draft) | draft | не трогать |
| #4 ultimatum-start-hang, #5 native-png-render, #6 discord-edit-debounce, #7 rob-pet-bonuses-404, #8 ocr-worker-rss, #9 vote-deadlock-watchdog, #11 mm-vote-deadlock | открыты → main | Session 01 проверяет patch-equivalence против `abe1509c`: если эквивалент уже в feat-ветке — зафиксировать в отчёте; если нет — сообщить владельцу, НЕ переносить автоматически |

## Fix-ветки без открытых PR (кандидаты для проверки Session 01)

`fix/classic-production-stability`, `fix/classic-tournament-create-10062`,
`fix/classic-tournament-nickname-cleanup`, `fix/control-center-jsonb-runtime`
(влит как #73), `fix/format-vote-unique-key`, `fix/journal-resilience`,
`fix/shop-catalog-restore`, `fix/squad-hub-separators`, `fix/team-panel-enum`,
`fix/vac-event-key-migration`, `hotfix/*` (access-channel-pin,
access-rotation-channel, br-results-navigation, notify-button,
room-modal-card-overwrite, room-modal-ephemeral-defer),
`rollback/squad-hub-compat`, `fix/access-*`, `fix/banner-ddl-lock`,
`fix/blackjack-schema-init`, `fix/card-*`, `fix/chromium-idle-race*`,
`fix/mm-vote-deadlock`, `fix/ocr-worker-rss`, `fix/owner-only-admin-cmds`,
`fix/rob-pet-bonuses-404`, `fix/shop2-owner-only`, `fix/ultimatum-start-hang`,
`fix/vote-deadlock-watchdog`, `fix/whoami-squad-hub-removal` (=PR #75).

Метод верификации (Session 01):
1. `git merge-base --is-ancestor <branch> abe1509c` — уже в базе?
2. `git cherry abe1509c <branch>` / patch-id — эквивалентный патч есть?
3. Regression tests на `abe1509c` — дефект воспроизводится?
4. Отчёт: FIXED-IN-BASE / NEEDED / OBSOLETE / UNKNOWN → владельцу.

## Events-expansion (полностью вне 4.0)

`integration/events-expansion`, `coordination/events-expansion`,
`feat/event-*` (все ~30 веток), `audit/events-*`, PR #76/#77,
`.devin_sessions/`, `.session_specs/`, `riz3_sessions_*/` — не
включать, не rebase'ить, не закрывать.

## Stейджинг/инфра-ветки

`staging/e2e-all` (deployed на hopeful-purpose — обновление только
по решению владельца), `staging/e2e-fixtures`, `staging/railway-test*`,
`staging/sprint-e2e`, `integration/classic-*`, `release/rc1-stabilization`,
`handoff/codex-migration`, `codex/project-initialization` — вне scope.
