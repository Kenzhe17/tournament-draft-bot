# SESSION 10 — Feature Inventory (post-cleanup)

Lifecycle: ACTIVE / HIDDEN / DEPRECATED / REMOVED.

## Удалено (REMOVED)

| Функция | Что удалено |
|---|---|
| Ranked Matchmaking | `cogs/mm.py`, `models/mm_search.py`, `models/ready_check.py`, `storage/mm_search_store.py`, `storage/ready_check_store.py`, `views/mm_search_view.py`, `views/mm_match_view.py`, `services/match_channel_pool.py`, `utils/smart_balance.py`, MM-команды `/mm*`, `/mmsquad`, ready-check, MM-каналы пул, `MM_BALANCE_*`/`MM_MATCH_CHANNEL_POOL`/`MM_ENABLED` env, feature-flag `feature.matchmaking_enabled`, capability `matchmaking`, RBAC `matchmaking.manage`, audit-actions `mm.*`, perf-gauge `ranked_matches`, поле `Tournament.mm_search_channel_id`, раздел «Ranked Matchmaking» инфо-центра |
| OCR | PNG-пайплайн удалён ранее (212a23a0); в этой сессии удалены feature-flag `feature.ocr_enabled` и RBAC `ocr.manage`. Скриншоты-доказательства сохраняются (ручной ввод результатов не зависит от OCR) |
| Питомцы | `cogs/pet.py`, `models/pet.py`, `models/pets_catalog.py`, `services/pet_ability_service.py`, `services/pet_effects.py`, `storage/pet_store.py`, `bot.py` `pet_hunger_check_loop`/`_pets_for_members`, pet-bonus в rob/sell/pay/gift/case_store/shop_view, pet/egg покупка в `shop_purchase_service`, вкладки питомцев в shop2/inventory/dashboard (`dashboard/app/api/pet/*`, `PetCard.tsx`), `PET_HUNGER_CHANNEL_ID`, feature-flag `feature.pet_enabled`. Таблицы `pets`, `pet_invitations` в PG НЕ удалены (archive) |
| Гардероб Free Fire | `cogs/wardrobe.py`, `storage/wardrobe_store.py` (`data/wardrobes.json`), wardrobe-вкладки shop2/inventory, `_recover_wardrobe_op`. Free Fire API (`services/ff_catalog.py`, `cogs/freefire.py`) сохранён |
| Модерация | `cogs/mod.py`, `cogs/moderation.py`, `services/moderation_service.py`, `views/mod_panel.py`, admin-actions `moderation.*`, API `/api/admin/moderation/cases|reports`, panel-страница cases/reports (VAC-часть сохранена). `storage/moderation_store.py` СОХРАНЁН — используется `services/voice_control.py` (voice_state) |
| Монетка / Кубик | `cogs/games/coin_flip.py`, `cogs/games/dice_roll.py`, `views/coin_flip_view.py`, `views/dice_roll_view.py`, записи в `games_config`/`minigame_init`, `game_state._user_locks` зависимость |
| Старые game-модули | весь пакет `games/` (44 модуля) кроме `blackjack.py`, `blackjack_engine.py`, `__init__.py`; ~30 мёртвых `views/*_view.py`; `views/shop_view.py` (дубликат магазина; `show_roles_list` заменён переходом в shop2); `utils/locks.py`; `models/question.py`, `storage/question_store.py` |
| Legacy `bot/` | весь пакет `bot/` (17 файлов) — runtime-импортёров не было |
| Каталог магазина | `color_roles` (env `SHOP_COLOR_ROLES`), `frames`, `bundles` (SHADOW COLLECTION), pet/egg товары; функции `activate/deactivate_color_role`, `purchase_pet`, `open_egg_safe` в purchase service |

## Скрыто (HIDDEN, реализация сохранена)

| Функция | Механизм |
|---|---|
| Guess Number | cog не загружается (`load_extension` убран); `games_config.status="dev"`, `minigames.is_active=FALSE` при сиде |
| High-Low | то же |
| Roulette | то же |
| Math Duel (`/mathquiz`) | то же; `cogs/math_quiz.py`, `views/math_quiz_view.py` сохранены |
| Cash Cup | уже env-gated: `CASHCUP_ENABLED`/`CASHCUP_TEST_ENABLED` (по умолчанию выкл); organizer-инструменты, регистрация, сетка, история сохранены; `cashcup_public` — фоновый publisher |

Включение скрытых игр: вернуть `load_extension` в `bot.py` + `status="ready"` в `games_config` (+ `is_active` в панели для minigames-таблицы).

## Сохранено (ACTIVE)

Classic 4×4, BR, Ultimatum Solo/Duo, Без-руин (очередь единственная), Squad Hub (без purpose-фильтров), ELO/SR/XP/ранги, статистика/история, репутация, серверный тег, приглашения, монеты, daily/серии, переводы, подарки, магазин/инвентарь (значки, теги, роли, кейсы, услуги), Blackjack (единственная видимая мини-игра), Whoami 2.0, все спонтанные ивенты (`coin_drop`, включая «Счастливый кубик», «Угадай число», «Быстрый счёт» — это event-игры, не удалённые мини-игры), Welcome, браки, ДР, Free Fire API, зал славы, баннер, VAC, Voice Control, Access Rotation, Control Center, инфо-центр (7 разделов), админ-инструменты.
