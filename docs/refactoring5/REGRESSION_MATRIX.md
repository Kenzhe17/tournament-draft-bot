# Regression Matrix — SESSION 10

## Проверки и статус

| Область | Проверка | Статус |
|---|---|---|
| Импорты | `python -m pytest` сбор тестов; compileall по изменённым файлам | ✅ 2113 passed / 35 failed→fixed, целевые файлы зелёные |
| Bot startup | `bot.py` синтаксис, load_extension список без удалённых cogs | ✅ (py_compile + ревизия) |
| Slash-команды | удалённые `/mm*`, `/pet`, `/mod`, `/report`, `/appeal`, `/coin_flip`, `/dice_roll`, `/mathquiz`, `/guess_number`, `/highlow`, `/roulette` не регистрируются (cogs не загружены) | ✅ по коду; sync требует живого Discord (вне scope) |
| Persistent views | `bot.py add_view` — нет ссылок на mm/mod/pet views; `add_dynamic_items` только blackjack | ✅ |
| Callbacks удалённых систем | custom_id `mm:*`, `mod:*`, `pet:*`, shop `activate`/`wardrobe` убраны из views; старые сообщения → «функция недоступна» через Discord (unknown interaction), без traceback в коде | ✅ |
| Feature flags | `feature.ocr_enabled`, `feature.pet_enabled`, `feature.matchmaking_enabled` удалены из реестра; `feature.minigames_enabled` сохранён (blackjack) | ✅ |
| RBAC/panel | `matchmaking.manage`, `ocr.manage` убраны; `moderation.manage` сохранён для VAC; moderation actions/endpoints удалены | ✅ |
| Info center | 8→7 разделов, ranked.md/png удалены, validate() обновлён | ✅ tests/test_info_center |
| Shop | seed без color_roles/frames/bundles; purchase_pet/open_egg/color-role функции удалены; recovery dispatch безопасен для старых ops | ✅ tests/test_shop2, test_shop_audit_fixes |
| Squad | purpose-фильтры убраны, поле/карточки/LFG-метаданные сохранены | ✅ код-ревизия |
| Cash Cup | env-gated, organizer tools сохранены, `_is_admin` локальный | ✅ tests/test_cashcup_admin |
| Minigames | games_config: blackjack ready, 4 скрытых dev; minigame_init is_active | ✅ |
| Dashboard | pet API/routes/PetCard удалены, табы leaderboard/profile | ✅ код-ревизия (build не запускался — см. риски) |
| Panel | Moderation.tsx → VAC only; api.ts adminApi2 удалён | ✅ код-ревизия |
| PG | таблицы не тронуты; pg-тесты (`*_pg.py`) не запускались в этой сессии (embedded pg, время) — **BLOCKED: требуется прогон** |
| Docker | не собирался — **BLOCKED: требуется docker build + smoke** |

## Известные риски / BLOCKED

1. `*_pg.py` integration tests (27 файлов) не прогонялись — embedded postgres слишком долгий для сессии; изменения в PG-слое минимальны (только удаления), но требуется прогон перед merge.
2. `panel` (Next.js) и `dashboard` (Next.js) builds не запускались — TypeScript-изменения простые, но `npm run build` нужен.
3. `.github/workflows/reconstruction.yml` ссылался на legacy `bot/` — workflow устарел; не трогал (CI-конфиг).
4. Старые persistent-сообщения удалённых систем (MM-панели, mod-панель, pet-карточки) после деплоя будут «мёртвыми» — Discord вернёт unknown interaction; приемлемо, но можно добавить janitor-задачу позже.
5. `storage/db.py` всё ещё создаёт таблицы `pets`, `pet_invitations`, `ready_checks`, `mm_*` при старте (CREATE IF NOT EXISTS) — безвредно, оставлено для совместимости; удаление DDL — отдельная миграция.

---

## SESSION 20 additions — targeted closure (candidate `2cadf80b`)

| Scenario | Coverage | Status |
|---|---|---|
| Full-scan reconcile: first match + second match | `test_panel_publish.py::test_reconcile_two_nonce_matches_is_ambiguous` | ✅ |
| Scan exhaustion after first match | `test_panel_publish.py::test_reconcile_scan_exhaustion_is_unknown` + `test_message_repair.py::test_match_at_scan_limit_boundary_is_ambiguous` | ✅ |
| Identity parse failure | `test_panel_publish.py::test_reconcile_parse_failure_is_unknown` | ✅ |
| Late send beyond TTL windows | NO auto-release anywhere; `test_reconcile_absent_recovery_gate` + squad PG operator-path tests | ✅ |
| Missing/foreign intent during confirm | `test_confirm_missing_intent_fails_no_adoption`, `test_confirm_foreign_intent_is_orphan` | ✅ |
| Crash after send before receipt / after receipt before binding | `test_confirm_persists_receipt_before_binding`, `test_reconcile_uses_known_message_id_receipt` | ✅ |
| Exact nonce marker (no substring) | `test_reconcile_nonce_requires_exact_marker` | ✅ |
| Operator reconciliation path | `test_operator_clear_intent_releases_review_slot` + squad PG | ✅ |
| Relocation idempotency/rollback fencing | `_retire_published`/`_restore_published` state checks (code); dedicated concurrent-relocation test OPEN | PARTIAL |
| Stale/orphan callback rejection | `is_bound_message` + admin hub binding tests | ✅ |
| Classic authoritative-read fail-closed | code change in `update_tournament_message`; dedicated test OPEN | PARTIAL |
| JSON replace→exception→reread-fail | `_repair_persist_resync` tri-state; dedicated reread-fail test OPEN | PARTIAL |
| PR #97-equivalent atomicity | Economy 3.0 suites: `test_economy3_pg`, `test_economy_atomic`, `test_economy_hardening_pg`, `test_economy_pg_integration`, `test_shop_purchase_ops_pg` — 82 green | ✅ |
| Hidden games unreachable (B3) | `test_hidden_games_unreachable.py` — 5 structural tests | ✅ |
| Payout cap conservation (`43de99bc` port) | `test_settle_never_reduces_balance_at_or_above_cap` (CI PG) | ✅ |
| Betting close vs concurrent stake | existing bet/settlement PG suites | ✅ (existing) |
| Actual credited amount under caps | `receiver_credit` actuals in economy_ops + cap tests | PARTIAL (display audit open) |
| Fresh + upgraded schema | existing `*_pg.py` suite via pgserver | ✅ |
| Pending-op rollback safety | `test_shop_purchase_ops_pg`, item_reservations PG suites | ✅ (existing) |
| Concurrent recovery (B2) | audit incomplete — OPEN | OPEN |
| Inventory writer enforcement (B1) | OPEN — deployment contract needed | OPEN |
| Test-order independence (B8) | OPEN | OPEN |
| Live Discord E2E (B9) | OPEN — staging only | OPEN |

---

## SESSION 20C additions

| Area | Tests | Status |
|---|---|---|
| economy_ops namespace (fresh/legacy/prod/unknown/idempotent) | test_economy_ops_namespace_pg.py (5) | green |
| F1 bank divergent-op-id | test_financial_f_20c.py (5) | green |
| F2 reservation CAS rejection → no escrow | test_financial_f_20c.py (1) | green |
| F3 no JSON fallback on ambiguous PG | test_financial_f_20c.py (2) | green |
| P2 receipt identity | test_message_repair.py (+6) | green |
| P3 unknown JSON durability | test_wave3_publication_integrity.py (+3) | green |
| P1 quiescence evidence | test_panel_publish.py (updated) | green |
| B8 per-cluster DDL | bet PG suites cross-file | green |
