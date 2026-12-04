# Dependency Map — removal audit (Stage A)

## Ranked Matchmaking

- **Entry points**: `bot.py load_extension("cogs.mm")`, `/mm*` и `/mmsquad` команды, `MmMatchTemplateView`/`MmSearchView` persistent views, ready-check кнопки, MM-каналы из `MM_MATCH_CHANNEL_POOL`.
- **Files**: `cogs/mm.py` (1698 строк), `views/mm_{search,match}_view.py`, `models/{mm_search,ready_check}.py`, `storage/{mm_search_store,ready_check_store}.py`, `services/match_channel_pool.py`, `utils/smart_balance.py`, `utils/locks.py` (OCR docstring).
- **Coupling found & resolved**: `bot.py` (load, restore, perf gauge), `cogs/tournament.py` (LOCKED_CHANNELS, help), `cogs/vac.py` `_eject_from_mm`, `cogs/isolate.py` pool, `models/tournament.py` field, `services/{admin_snapshots,capabilities,binding_diagnostics,tournament_audit_service,match_announcer,progress_reset}.py`, `config.py` константы, `control_center/rbac.py`, `admin_modules.py` snapshot sections, `settings_registry`/capabilities feature-флаг.
- **Data**: `mm_searches`, `mm_matches`, `ready_checks`, `mm_queues` таблицы — сохранены в PG (archive, без DROP). История матчей/ELO/SR не затронута.
- **Rollback**: `git revert` ветки; таблицы нетронуты.

## OCR

- PNG-пайплайн удалён ранее (212a23a0). Остатки: `models/tournament.py ocr_sessions` (поле данных — сохранено для совместимости сериализации), `utils/design/meta.py`, `control_center/rbac.py ocr.manage`, `settings_registry feature.ocr_enabled` — флаг и перм удалены в этой сессии.
- Ручной сценарий результата (победитель → K/D → скриншот-доказательство → подтверждение → ELO/XP/награды) не зависит от OCR и работает во всех режимах (Classic/BR/Ultimatum/Cash Cup). Multi-room агрегация по Discord ID сохранена (`temp_match_stats`).

## Pets

- **Entry**: `/pet`, pet-вкладки shop2/inventory, покупка pet/egg в shop, pet-bonus в rob/sell/pay/gift/case rewards, `pet_hunger_check_loop`, dashboard pet API.
- **Coupling resolved**: `cogs/{rob,sell,tournament}.py` bonus-логика, `storage/case_store.py`, `views/shop2_view.py`, `views/shop_view.py` (удалён целиком), `views/inventory2_view.py`, `services/shop_purchase_service.py` (purchase_pet/open_egg_safe/_recover_pet_op), `services/progress_reset.py`, `dashboard/`, `config.PET_HUNGER_CHANNEL_ID`, `bot.py` loops/`_pets_for_members`.
- **Shared kept**: `utils/smart_balance` удалён вместе с MM (других consumers не было — проверено grep); `ff_catalog` сохранён (Free Fire API).
- **Data**: `pets`, `pet_invitations` таблицы и `pet_store` JSON — НЕ удалены. Компенсации НЕ начислены (BLOCKED, см. COMPENSATION_REPORT).

## Wardrobe

- `cogs/wardrobe.py`, `storage/wardrobe_store.py`, `data/wardrobes.json`, shop2 `_open_wardrobe`, inventory FF-строка, `_recover_wardrobe_op`. `services/ff_catalog.py` + `cogs/freefire.py` — KEEP.

## Moderation

- Удалены cog-слой и panel cases/reports. `storage/moderation_store.py` сохранён: `services/voice_control.py` использует `moderation_store.voice_state`, `services/admin_actions.py` — voice-операции. VAC (`vac_store`, `/api/admin/moderation/vac/*`) сохранён полностью — имя роута историческое.
- `cashcup*.py`/`cashcup_test.py` переведены с `moderation_service.is_admin` на локальную `_is_admin` (admin/owner/BOT_OWNER_ID/ADMIN_USER_IDS — семантика сохранена).

## Minigames

- Удалены coin_flip/dice_roll cog+views+game_state locks. Скрыты guess_number/high_low/roulette/math_quiz (cogs не грузятся; games_config `status="dev"`; minigame_init `is_active=FALSE`). Blackjack — единственная видимая.
- Event-игры (`services/event_games.py`, `event_card_ui.py`, `cogs/coin_drop.py` — «Счастливый кубик», «Угадай число», «Быстрый счёт») — отдельная система, НЕ тронута.
- `views/games_view.py` меню работает от `games_config` — скрытые игры показаны как «Скоро», запуск недоступен.

## Collection cleanup

- `storage/shop_items.py`: удалены seeds `color_roles` (`_color_role_items`, env `SHOP_COLOR_ROLES`), `frames`, `bundles`; `tag_shadow` сохранён как самостоятельный тег.
- `shop_purchase_service`: удалены `activate/deactivate_color_role`, `purchase_pet`, `open_egg_safe`, `_recover_{pet,wardrobe}_op`; dispatch recovery для kind pet/egg/wardrobe убран (старые ops → unknown kind → manual review, безопасно).
- Существующие owned-предметы удалённых типов остаются в `user_inventory` (не удаляются); в инвентаре отображаются как «в коллекции», без кнопок покупки/активации. Discord-роли не снимаются.

## Squad purpose

- Удалены фильтры: catalog `squad:cat:purpose`, player-search `squad:ps:purpose`, параметр `purpose` в `list_lfg` вызове. Поле `purpose` в PG (`team_lfg`, `squad_teams`) и отображение в карточках сохранены. Select options в LFG-профиле игрока (собственная цель) сохранены — это метаданные, не фильтр.
