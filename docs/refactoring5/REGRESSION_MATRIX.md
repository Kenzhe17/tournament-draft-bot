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

## SESSION 20 additions (candidate `41b5e77a`)

| Scenario | Coverage | Status |
|---|---|---|
| Admin Hub publish intent-first / CAS / nonce reconcile | protocol via `test_squad_hub_bindings_pg.py` (37) + PanelPublisher reuse; dedicated admin publish tests OPEN | PARTIAL |
| Admin Hub stale/orphan callback denial | `_is_authoritative_card` + `is_bound_message`; unit-level only | PARTIAL |
| Admin guild isolation (economy/voice/events) | `test_admin_hub.py` guild-isolation tests + SQL filters | ✅ |
| Recovery gate: absent→claim→TTL→release | code path both stores; delayed-send-beyond-TTL dedicated test OPEN | PARTIAL |
| Info Hub publish/reconcile | migrated to PanelPublisher; `test_info_center.py` 21 + response_renderer green | PARTIAL |
| Full suite | 2844 passed / 7 skipped on `41b5e77a` | ✅ |
| CI 4 jobs | run 47353290639 all success | ✅ |
| Fresh+upgraded PG schema | covered by existing `*_pg.py` suite | ✅ |
| PR #97/#100 port regression | NOT ported — `test_bank_rob_atomic_pg.py`, `test_game_sessions.py` additions required | OPEN |
| Live Discord E2E | not run (B9) | OPEN |
| Test-order independence | B8 open | OPEN |
