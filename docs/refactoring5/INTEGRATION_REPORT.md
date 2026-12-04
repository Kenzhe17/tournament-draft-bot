# Social Experience 5.0 — INTEGRATION REPORT

Дата: Session 08 integration gate.

## Ветки и HEAD

| Компонент | Ветка | HEAD | Статус |
|-----------|-------|------|--------|
| База | `integration/experience4` | `c24e69f8` | Phase A+B complete, CI 4/4 |
| S09 visual foundation | `feat/exp4-09-visual-identity` | `e7c69c83` (PR #84 draft → experience4) | merged |
| S10 cleanup | `feat/refactoring5-10-cleanup` | `b1b7e257` | merged |
| **Интеграция** | `integration/social-experience5` | branch tip (code HEAD `c5f3be52`) | draft PR #87 → experience4 |

Production `feat/classic-riz3-cv2` @ `b3d968d8` — НЕ тронута.

S05/S07 веток не существует (по состоянию GitHub); S06
(`feat/exp4-06-player-hub` @ `fff09324`, PR #83) нацелен на
`integration/experience4` и в эту базу не входит — остаётся
отдельным треком exp4.

## Что влито

- `318f7c93` merge S09: `utils/design/*` (emojis, colors,
  card_families), `services/response_renderer.py` +244,
  `docs/design/*`, `tests/test_social_design_foundation.py`.
  Final edge-case patch S09 — отдельного коммита после
  `e7c69c83` не обнаружено; ветка актуальна.
- `fab88d5c` merge S10: −25.7k строк. Удалены MM (cogs/mm.py,
  mm_search, match_channel_pool, smart_balance), pets, wardrobe,
  moderation (cogs/mod, moderation_service→utils/permissions),
  legacy games/* (~40 модулей), bot/ package. Добавлены
  collection_policy, minigame_store drain, compensation_dryrun,
  minigame_drain_pg тесты.
- Migration gate commit (P0, этот интегратор):
  `services/migration_gate.py`, gate в bot.py on_ready,
  recover_pending, settle_refund_debts, drain; ambiguous
  completed-payouts held; `minigame_ambiguous_payouts` в dryrun;
  `tests/test_migration_gate.py` (7 тестов).

Конфликтов при merge не было (подтверждено merge-tree S10 и
фактическими merge S09/S10 — clean).

## P0 — Migration Safety Isolation: DONE

- Централизованный gate `services/migration_gate.py`:
  `migration.operations_enabled` (settings, scope=global,
  default **OFF**) ИЛИ env `MIGRATION_OPERATIONS_ENABLED=1`
  (явный ops-запуск). Fail-closed: ошибка чтения флага = OFF.
- Под gate: `drain_blocked_minigame_sessions` (и на call-site
  в on_ready, и внутри функции — обход через ручной вызов
  невозможен), `_recover_removed_op` (pet/egg/wardrobe),
  settle `kind='minigame_refund'` (включая ops, созданные до
  gate — остаются pending).
- НЕ под gate: обычный recovery (purchase/case/sell/nickname,
  blackjack, room publish, settle обычных refund-долгов),
  catalog sync (insert-only, идемпотентный).
- Control Center / callbacks: drain недоступен ни из одного
  endpoint'а — проверено grep'ом; единственные входы —
  on_ready и recover_pending, оба gated.

## P0 — Historical Settlement Evidence: DONE (в рамках scope)

- `completed + payout_processed=FALSE` → ambiguous, авто-выплата
  УБРАНА из drain; held for manual review; видны в
  `minigame_ambiguous_payouts` dryrun-секции.
- Charged purchase с removed-компонентами → `review` до grant
  (S10, сохранено).
- Event rewards policy-denied → `review:removed_item`
  (S10, сохранено).
- Undetectable случай (bet deducted без session row) —
  задокументирован в MIGRATION_BLOCKERS.md §2; ретроспективно
  не восстанавливается, переработка legacy economy вне scope.
- Новый idempotency key не считается доказательством —
  minigame_refund ops при OFF-gate не сеттлятся.

## Regression

- Удалённые системы: импортов/команд/фоновых задач нет
  (grep по bot.py, cogs/, services/, storage/, control_center/).
  `load_extension` — 27 штук, все указывают на существующие
  модули.
- exp4 fixes на месте: team PG-authority, daily atomicity,
  permissions closure, bindings CAS, renderer hardening
  (panel_enabled DM-deny + permission_check + binding_kind).
- Welcome contract: compact-реализация единственная,
  конкурирующих нет.
- Полный pytest: **2531 passed, 7 skipped** локально
  (PG-тесты на pgserver, синтетические данные).
- CI на `c5f3be52`: **4/4 success** — python-and-postgres,
  panel-build, docker-smoke, docker-build.
- Дополнение: финальный `rz_*` emoji registry — 104 ключа
  (54+10+6+4+6+24), `docs/design/EMOJI_REGISTRY.md`,
  import-time validation коллизий имён.
- Skipped (7): PG/env-gated тесты без локальных сервисов
  (как в Phase A).

## Статусы GO/NO-GO

| Gate | Статус | Обоснование |
|------|--------|-------------|
| Development | **GO** | merge чистый, suite green, gate P0 внедрён |
| Integration | **GO** | база стабильна, контракты задокументированы |
| Staging | **NO-GO → pending** | требует изолированное окружение; чеклист готов (RELEASE_GATES G3) |
| Migration | **NO-GO** | dryrun на реальных данных — только после разрешения; ambiguous ops ждут владельца |
| Production | **NO-GO** | отдельное решение владельца; production untouched |

## Документы

- `docs/refactoring5/INTEGRATION_REPORT.md` (этот файл)
- `docs/refactoring5/SESSION_OWNERSHIP.md`
- `docs/refactoring5/RELEASE_GATES.md`
- `docs/refactoring5/MIGRATION_BLOCKERS.md`
- `docs/refactoring5/REDESIGN_HANDOFF.md`
- `docs/refactoring5/SESSION10_HANDOFF.md` (S10, влит)
- `docs/refactoring5/OWNER_DECISIONS.md` (S10, влит)
- `docs/refactoring5/COMPENSATION_REPORT.md` (S10, влит)
