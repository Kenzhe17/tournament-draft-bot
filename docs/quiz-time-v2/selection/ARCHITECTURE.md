# Quiz Time V2 — Selection & History (Agent 09)

Статус: **isolated core + contract docs, hardened per acceptance
review** (P0.1–P0.5 blockers, P1 items). Ветка
`feat/qt2-09-selection-history`, worktree
`tournament-draft-bot-qt2-09`. Ничего не мёржится, deploy не
выполняется, runtime wiring и миграции НЕ активированы — требуется
отдельное ревью Agent 00.

## Base / ownership report

- **Base**: `origin/integration/quiz-time-v2` @
  `0b865303b7c9fa45166e1d10c181f04bed592509`
  ("quiz_time v2: make smart shadow script stdin-safe…",
  2026-12-05 15:11 +0500). Verified via `git fetch` + `git log`.
- **Smart Answers P1**: `origin/feat/qt2-smart-answers-p1` @
  `1024d034…` подтверждён как shadow-only; в base НЕ входит и НЕ
  активируется. Selection-код не импортирует `v2/smart/*`.
- **Agent 08 Library seam**: существует только на
  `feat/qt2-08-library-readonly` (`services/quiz_library.py`,
  `control_center/routers/quiz_library.py`) и `coord/qt2-08-sync`;
  в integration HEAD отсутствует. Эта ветка определяет read-only
  API-контракт для будущего seam — реализации нет, зависимости нет.
- **Agent 00 coordination**: прямого канала нет; выбран
  integration HEAD как единственный coordinator-confirmed base.
  Все изменения additive (новые файлы), shared-файлы не тронуты —
  если Agent 00 укажет иной base, rebase тривиален.

## Owned files (Agent 09)

| Файл | Назначение |
|---|---|
| `services/quiz_time/v2/selection/__init__.py` | package exports |
| `services/quiz_time/v2/selection/fingerprint.py` | versioned question fingerprint |
| `services/quiz_time/v2/selection/core.py` | selection policy/modes/snapshot (pure) |
| `services/quiz_time/v2/selection/repository.py` | read-side: candidate pool assembly из revisions |
| `storage/quiz_time_v2_selection_store.py` | PG reservations + history + fingerprint registry (additive DDL) |
| `tests/test_quiz_time_v2_selection.py` | unit tests (pure core) |
| `tests/test_quiz_time_v2_selection_pg.py` | PG tests (pgserver, real asyncpg) |
| `docs/quiz-time-v2/selection/*` | этот комплект документов |

НЕ изменяются: engine (`session.py`), renderer, AutoMod, Smart
Answers, asset preparation, host (`host.py`), cogs, V1 store,
Agent 08 UI/Library.

## Documents

- `ARCHITECTURE.md` — компоненты, потоки данных, границы.
- `SELECTION_POLICY.md` — режимы, фильтры, counts, insufficient pool.
- `FINGERPRINT.md` — спецификация `qt2-fp/2` (+ legacy v1 audit).
- `RESERVATION_HISTORY.md` — жизненный цикл reservation/history.
- `API_SESSIONPLAN_CONTRACT.md` — seam для host start/preview и Agent 08.
- `MIGRATION_RECOVERY.md` — additive DDL, backfill, recovery.
- `TEST_MATRIX.md` — матрица тестов + команды + результаты.
