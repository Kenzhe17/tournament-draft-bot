# Rollback Plan — SESSION 10

## Код

- Ветка `feat/refactoring5-10-cleanup` изолирована; production (`feat/classic-riz3-cv2`, `main`) не тронута.
- Полный откат: не мержить ветку / `git revert` merge-коммита. Рабочий вариант — revert отдельных коммитов сессии.
- Частичный откат функций: каждый REMOVE — отдельные файлы; hidden-функции возвращаются добавлением `load_extension` + `status="ready"` в `games_config` + `is_active` в `minigames`.

## Данные

- PG: ни одна таблица/строка не удалена и не изменена → откат кода полностью восстанавливает поведение. `pets`, `pet_invitations`, `mm_*`, `ready_checks`, `wardrobes.json`, moderation cases/reports, `user_inventory` удалённых категорий — всё на месте.
- JSON: `data/wardrobes.json`, `data/pets*.json` не тронуты.
- Discord: каналы/роли не удалялись → ничего не нужно восстанавливать на стороне Discord.
- `progress_reset.py` больше не трогает `wardrobes.json` и не проверяет `mm_queues`/`ready_checks` — при откате кода старое поведение вернётся.

## После деплоя (если что-то пойдёт не так)

1. Откатить деплой (Railway — предыдущий образ/коммит).
2. Старые persistent views удалённых систем не восстановятся автоматически — при необходимости повторно запустить старую версию бота (views persistent по custom_id).
3. Данные не пострадали — повторный запуск новой версии безопасен (stores идемпотентны, сиды — upsert).

## Точки невозврата

- Нет. Все деструктивные операции отложены и помечены BLOCKED.

---

## SESSION 20 candidate rollback notes

- Candidate branch `integration/social5-final-candidate` is
  isolated; `integration/social-experience5` and PR #87 are
  UNTOUCHED — rollback = do not merge / delete branch.
- `services/panel_publish.py` is additive; squad_service delegates
  to it with identical semantics (37 PG tests green). Revert
  commit `9f793254` restores inline squad protocol.
- Admin Hub changes are confined to `cogs/admin_hub.py`,
  `services/admin_hub.py`, `views/admin_hub_view.py`,
  `tests/test_admin_hub.py` — revert `9f793254` restores S19
  behavior (including the P0-A1 violation; do not redeploy S19
  publish path to production).
- Info Hub: revert `77e0629d` restores prior intent/bind
  sequence; ui_bindings records written by PanelPublisher are
  schema-compatible (same kind/items format) — published cards
  remain bound and functional either way.
- Recovery gate (`41b5e77a`): `card_repair`/`repair_state` gain
  optional `recovery`/`updated_at` fields — additive JSON keys;
  older code ignores them. Reverting restores immediate-release
  semantics (weaker, but compatible).
- Store signature changes (`guild_id=None` params) are
  backward-compatible; global recovery callers unchanged.
- No schema migrations, no data deletions, no Discord mutations.

---

## SESSION 20C rollback addendum

- `economy_ops` → `economy_ops_v2` rename: rollback BEFORE any
  v2 writes is safe (additive/unused tables ignored by old code).
- Rollback AFTER v2 contains non-terminal ops: **binary rollback
  PROHIBITED** — old code cannot see `economy_ops_v2`; ops would
  strand pending. Forward-recovery: leave v2 dormant (disjoint
  namespace) or rename back ONLY if production registry absent.
- Never DROP `economy_ops_v2` with unsettled ops.
- P3 change: ambiguous commit/release now leaves `sent_unknown`
  intent — old reconcile treats it conservatively (busy/unknown),
  no automatic resend; operator clear path unchanged.
- P1 change: `operator_clear_intent` pending clears now require
  `quiescence_evidence` — runbooks must supply it.
- Full matrix: MIGRATION_VERIFICATION_REPORT.md §3.

## FINAL-20 correction — rollback accuracy

- Production-schema pre-write rollback ≠ legacy-candidate-schema
  pre-write rollback. After `economy_ops`→`economy_ops_v2`
  rename, older candidate code would recreate an EMPTY
  `economy_ops` and lose all existing ops — binary rollback is
  PROHIBITED in that scenario.
- Proven rollback: production-shape DB, pre-v2-writes.
- Prohibited rollback: any DB where `economy_ops_v2` holds
  non-terminal ops or unresolved publication intents exist
  without forward-recovery procedure (rename-back precondition:
  production registry absent).
- Forward recovery always preferred; see
  MIGRATION_VERIFICATION_REPORT.md §3.
