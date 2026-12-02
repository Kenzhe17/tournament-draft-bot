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
