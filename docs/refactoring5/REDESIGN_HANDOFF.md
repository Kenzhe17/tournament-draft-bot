# Social Experience 5.0 — REDESIGN HANDOFF

Единая база для SESSION 11–19 (полноценный Social Experience
5.0 redesign). Подготовлено интегратором Session 08.

## Что уже есть

- **Experience 4.0 Phase A+B** (`integration/experience4@c24e69f8`):
  renderer API v1, ui_bindings CAS-store, feature flags,
  daily atomicity, team PG-authority, permissions closure.
  Контракты: `docs/experience4/PHASE_B_HANDOFF.md`,
  `docs/experience4/renderer_handoff.md`.
- **S09 визуальный фундамент** (`feat/exp4-09-visual-identity`,
  PR #84): `utils/design/` (emojis, colors, card_families),
  `docs/design/` (SERVER_IDENTITY, VISUAL_AUDIT,
  MIGRATION_PLAN), расширенный response_renderer.
- **S10 функциональная очистка** (`feat/refactoring5-10-cleanup`):
  удалены MM/OCR, pets, wardrobe, moderation, legacy minigames;
  `collection_policy` — единый фильтр; durable settlement для
  shop ops; `compensation_dryrun` read-only отчёт.
- **P0 migration gate** (этот интеграционный коммит):
  `services/migration_gate.py` + `migration.operations_enabled`
  (default OFF, fail-closed). См. MIGRATION_BLOCKERS.md.

## Правила для redesign-сессий

1. **Не возвращать** удалённые системы без OWNER_DECISION.
2. Новые визуальные компоненты — через `utils/design/` tokens,
   не хардкодить цвета/эмодзи.
3. Новые ответы — через `response_renderer` (RenderResult),
   не прямые `interaction.response.send_message` там, где
   уже мигрировано.
4. Новые durable-операции — через shop_purchase_service/
   purchase_ops_store паттерн; recovery dispatch обязателен.
5. Новые feature-флаги — `settings_registry`, default OFF,
   реальный consumer обязателен.
6. Компенсации/миграции данных — только через migration gate;
   dryrun сначала, реальный запуск — по разрешению.
7. Security-инварианты exp4 не ослаблять: guild-gate команд,
   authz rechecks на callbacks, PG-авторитет membership,
   atomic daily, bindings CAS.

## Открытые вопросы к владельцу

- Политика по ambiguous minigame payouts (MIGRATION_BLOCKERS §1).
- Removed inventory assets: сохранить/скрыть/компенсировать (§6).
- Компенсационные суммы по категориям — после dryrun на реальных
  данных (G4).
- F-01..F-25 остаточные OWNER DECISIONS из
  `docs/experience4/permissions_findings.md`.

## Известные ограничения базы

- `payout_processed=FALSE` completed-сессии — held for review
  (намеренно, §3 gate).
- Deducted bets без session record — undetectable (legacy,
  задокументировано).
- Staging E2E не выполнялся — требует изолированного окружения.
