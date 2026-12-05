# Social Experience 5.0 — RELEASE GATES

Каждый gate — отдельный GO/NO-GO. Статусы на момент интеграции
см. INTEGRATION_REPORT.md.

## G1. Development GO/NO-GO

Критерии:
- Единая ветка `integration/social-experience5` содержит S09+S10
  поверх `integration/experience4@c24e69f8` без конфликтов.
- Все exp4 security fixes (P0-01 team membership, daily atomicity,
  permissions F-02..F-22, bindings CAS, renderer hardening) на месте.
- Удалённые системы не имеют импортов/команд/фоновых задач.
- Полный pytest suite green; PG-тесты green.

## G2. Integration GO/NO-GO

- `git merge-tree` / фактический merge S09×S10 чистый.
- Session 05–08 изменения сохранены (ветка — надмножество
  experience4, не замена).
- Нет конкурирующих реализаций (welcome contract — compact,
  единственная реализация).

## G3. Staging GO/NO-GO

Только изолированное окружение: отдельные Discord token, guild,
DB, persistent volume. НЕ production PG.

Обязательные проверки (чеклист SESSION10_HANDOFF §Staging E2E):
1. Fresh DB init → старт, seed каталога без removed-категорий.
2. Upgrade со старым каталогом → purchase/equip/gift/sell/case/
   event denied для removed; owned скрыты из inventory/profile.
3. /games — только Blackjack; hidden games не запускаются даже
   при is_active=TRUE.
4. Pending ops → done/refund/review по фактам; minigame sessions
   blocked-игр → cancelled+refund ТОЛЬКО при включённом gate;
   повторный on_ready не дублирует.
5. Manual results E2E: Classic 4×4, BR, Ultimatum Solo/Duo,
   Cash Cup — confirm→winner→finalize→ELO/SR/XP/coins; рестарт
   между результатом и наградами; screenshot; multi-room.
6. Cash Cup вне публичной навигации; organizer tools при турнире.
7. Legacy callbacks → «Эта функция больше недоступна.» (ephemeral).
8. compensation_dryrun на staging → корректные статусы,
   read-only.
9. **Migration gate OFF при обычном старте** — drain не вызывается,
   removed-ops не трогаются, minigame_refund-долги не сеттлятся.
10. Smoke: Classic, BR, Ultimatum, Cash Cup, manual results,
    multi-room, shop/inventory, economy, blackjack, whoami,
    events, VAC, access, voice control, welcome, persistent
    callbacks.

## G4. Migration GO/NO-GO

- `tools/compensation_dryrun.py` выполнен на копии/реальных данных
  ТОЛЬКО после отдельного разрешения владельца (read-only).
- Все ambiguous-операции (MIGRATION_BLOCKERS.md) перечислены с
  суммами по категориям.
- Владелец утвердил политику компенсаций.
- `migration.operations_enabled` включается точечно для
  конкретного запуска на конкретной БД; после миграции — OFF.

## G5. Production GO/NO-GO

- Отдельное решение владельца. Текущая ветка — НЕ production.
- Требуется: staging GO + migration GO + owner sign-off +
  production backup/rollback plan.

---

## Wave III gate snapshot (SESSION 08)

| Gate | Status | Evidence |
|---|---|---|
| Development | GO | S11 `b015e5d8` + S13 `a7eddfd2` merged clean onto `64176973`; §3.1–3.6 defects fixed; new `test_wave3_publication_integrity.py` 9/9; full suite on final SHA — see WAVE3_INTEGRATION_REPORT §10/§12 |
| Integration | GO | Merges `a840e70e`/`3503509f` zero-conflict; Wave I/II contracts preserved (finance untouched by S11/S13); squad↔tournament boundary tested (37 PG tests) |
| Staging | Conditional | Isolated Discord env still required; live repair/reconcile E2E not run (blocker B9) |
| Migration | NO-GO | Gate OFF; `repair_state` JSONB + `card_repair` are additive/non-financial; rollback = ignore intents |
| Production | NO-GO | Untouched; PR #97/#100 matrix in WAVE2 report §10 remains valid |

---

## SESSION 20 candidate gate snapshot (`integration/social5-final-candidate` @ `315fb052`)

| Gate | Status | Evidence |
|---|---|---|
| Development | GO (candidate scope) | Full suite 2844 passed / 7 skipped on `315fb052`; CI run 47353290639 4/4 success |
| Integration | **NO-GO** | PR #97 `01aa32c6` / PR #100 `884c174f` not ported; R1/R4/R5/R6/R7, B1–B10 open — FINAL_RELEASE_BLOCKERS.md |
| Staging | NO-GO | Live Discord E2E (B9) not run; Admin Hub publish/relocate paths lack live verification |
| Migration | NO-GO | Gate OFF; R7/B6 schema-rollback compat unverified |
| Production | NO-GO | Owner approval required; candidate NOT merged to integration/social-experience5 or PR #87 |

SESSION 20 closures (code+unit evidence): P0-A1/A2/A3 Admin Hub
integrity, R3 recovery gate (Classic+Ultimatum), Info Hub on
shared PanelPublisher protocol. See FINAL_INTEGRATION_REPORT.md.

---

## SESSION 20C gate status

- **A. Development acceptance** — MET for 20C scope: all bounded
  items implemented with regression evidence (see
  SESSION20C_RELEASE_FOUNDATION.md §10).
- **B. Technical integration acceptance** — MET conditionally:
  schema collision resolved candidate-side; isolated PG suites
  green; full suite + CI on final SHA (see report).
- **C. SESSION 21 readiness** — PREPARED: permanent-panel
  inventory in SESSION21_HANDOFF.md; no channel changes made.
- **D. Isolated staging readiness** — PREPARED: migration gate
  OFF but upgrade/rollback procedures documented and tested on
  pgserver fixtures; sanitized-dump exercise pending.
- **E. Staging E2E** — NOT DONE (B9, requires isolated staging).
- **F. Migration approval** — NOT GRANTED (owner decision;
  economy_ops_v2 rename verified only on fixtures).
- **G. Production approval** — NOT GRANTED.
