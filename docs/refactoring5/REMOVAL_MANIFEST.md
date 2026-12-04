# Removal Manifest — SESSION 10

База: `origin/integration/experience4` @ `c24e69f8`. Ветка: `feat/refactoring5-10-cleanup`.
Итог diff: 178 файлов, +224 / −25 641 строк. 127 файлов удалено, ~50 изменено.

## REMOVE — Ranked Matchmaking (полностью)

| Файл | Назначение | Доказательство отсутствия зависимостей |
|---|---|---|
| `cogs/mm.py` | MM-команды, очереди, ready-check, таймеры | Единственный importer — `bot.py load_extension` (убран); `/mm*` более нигде не вызывается |
| `models/mm_search.py` | MMSearch, MMFormat | Только `cogs/mm`, удалённые views/tests |
| `models/ready_check.py` | ReadyCheck | Только `cogs/mm`, `storage/ready_check_store` (оба удалены) |
| `storage/mm_search_store.py` | PG/JSON store очередей | Только `cogs/mm` |
| `storage/ready_check_store.py` | PG store ready-check | Только `cogs/mm` |
| `views/mm_search_view.py` | persistent панель очереди | Только `cogs/mm`, `bot.py` restore (убран) |
| `views/mm_match_view.py` | persistent карточка MM-матча | Только `cogs/mm` |
| `services/match_channel_pool.py` | пул каналов MM | Только `cogs/mm`, `cogs/isolate.py` (импорт убран) |
| `utils/smart_balance.py` | balance_score для MM-команд | Только `cogs/mm` (grep по repo — других consumers нет) |
| `utils/locks.py` | asyncio-локи (OCR doc) | 0 импортёров после удаления mm/pet |
| `tests/test_mm_*.py`, `test_match_channel_pool.py`, `test_mm_pool_pg.py`, `test_queue_banner.py`, `test_smart_balance.py` | тесты удалённых модулей | — |

Изменено: `bot.py` (load_extension, restore, perf gauge), `models/tournament.py` (поле `mm_search_channel_id`), `services/match_announcer.py`, `services/admin_snapshots.py`, `services/capabilities.py`, `services/binding_diagnostics.py`, `services/tournament_audit_service.py`, `services/progress_reset.py`, `services/settings_registry.py`, `control_center/rbac.py`, `control_center/routers/admin_modules.py`, `config.py` (`MM_*`), `cogs/{tournament,vac,isolate}.py`.

## REMOVE — OCR

PNG-пайплайн удалён ранее (`212a23a0`). В этой сессии: `feature.ocr_enabled` (settings_registry), `ocr.manage` (rbac). Поле `Tournament.ocr_sessions` — KEEP как data-compat (исторические JSON/PG). Скриншот-доказательство — KEEP (attachment flow).

## REMOVE — Pets

| Файл | Назначение |
|---|---|
| `cogs/pet.py` | `/pet` — профиль, кормление, магазин питомцев |
| `models/pet.py`, `models/pets_catalog.py` | модели и каталог питомцев/яиц |
| `services/pet_ability_service.py`, `services/pet_effects.py` | способности/защита/совместная опека |
| `storage/pet_store.py` | PG+JSON store |
| `dashboard/app/api/pet/{route,feed/route}.ts`, `dashboard/components/PetCard.tsx` | dashboard UI |
| `tests/test_rob_pet_bonuses.py` | pet-bonus тесты |

Изменено: `bot.py` (`pet_hunger_check_loop`, `_pets_for_members`), `cogs/rob.py`, `cogs/sell.py`, `cogs/tournament.py` (pay/gift bonus), `storage/case_store.py`, `views/shop2_view.py`, `views/shop_view.py` (удалён), `views/inventory2_view.py`, `services/shop_purchase_service.py`, `services/progress_reset.py`, `config.py` (`PET_HUNGER_CHANNEL_ID`), `dashboard/app/page.tsx`, `dashboard/components/Header.tsx`.

PG-таблицы `pets`, `pet_invitations` — **не удалены** (archive-only, BLOCKED для DROP).

## REMOVE — Wardrobe

`cogs/wardrobe.py`, `storage/wardrobe_store.py`, `data/wardrobes.json` (runtime-файл, не трекается), wardrobe-ветки shop2/inventory, `_recover_wardrobe_op`. KEEP: `services/ff_catalog.py`, `cogs/freefire.py`.

## REMOVE — Moderation (кроме voice_state store)

| Файл | Назначение |
|---|---|
| `cogs/mod.py` | `/mod` панель модератора |
| `cogs/moderation.py` | GIF-триггеры/варны |
| `services/moderation_service.py` | warn/ban/appeal логика |
| `views/mod_panel.py` | persistent панель |
| `tests/test_mod_suite.py` | тесты |

Изменено: `services/admin_actions.py` (−`moderation.case_status`, −`moderation.report_action`), `control_center/routers/admin_modules.py` (−cases/reports endpoints), `control_center/routers/ops_api.py` (−perm mapping), `control_center/rbac.py` (perm оставлен — используется VAC-настройками), `panel/src/pages/Moderation.tsx` (оставлена только VAC-секция), `panel/src/api.ts`, `panel/src/App.tsx` (label «VAC»), `cogs/cashcup{,_test}.py` (локальный `_is_admin`), `services/binding_diagnostics.py`, `tests/test_cashcup_admin.py`, `tests/test_shop_audit_fixes.py`.

KEEP: `storage/moderation_store.py` (voice_control + admin voice actions), `services/voice_control.py`, VAC-стек, `/api/admin/moderation/vac/*`.

## REMOVE — Mini-games coin/dice + legacy

- `cogs/games/{coin_flip,dice_roll}.py`, `views/{coin_flip,dice_roll}_view.py`, `games/coin_flip.py`, `games/dice_roll.py`.
- Весь legacy-пакет `games/` кроме `blackjack.py`, `blackjack_engine.py`, `__init__.py` (42 файла).
- Мёртвые views (~30): `anagrams, betting, case, flag_quiz, guess_color, guess_emoji, guess_number, hangman, logic_puzzle, memory, millionaire, movie_quiz, quiz, reaction_time, reflex_test, riddles, sequence_memory, shop, song_quiz, tictactoe, trivia, word_chain, word_guess, wordle` `_view.py`.
- `models/question.py`, `storage/question_store.py`.
- `views/shop_view.py` — дубликат магазина (0 импортёров после замены `show_roles_list` → shop2 main view в `nickname_view.py`).

## REMOVE — Legacy `bot/` package

17 файлов (`bot/bot.py`, `bot/cogs/*`, `bot/views/*`, `bot/storage.py` и пр.). 0 runtime-импортёров; Dockerfile копирует только root `bot.py`. `.github/workflows/reconstruction.yml` ссылался на пакет — workflow помечен legacy (см. риски).

## Collection catalog

`storage/shop_items.py`: удалены `_color_role_items()` (env `SHOP_COLOR_ROLES`), `frames`, `bundle_shadow`+`tag_shadow`→`tag_shadow` standalone. KEEP: icons, tags, services (nickname), `tag_shadow`.

## HIDDEN (не удалено)

- `cogs/games/{guess_number,high_low,roulette}.py`, `cogs/math_quiz.py`, `views/math_quiz_view.py` — файлы сохранены, cog не загружается, `games_config.status="dev"`, `minigame_init` seed `is_active=FALSE`.
- `cogs/cashcup{,_public,_test}.py` + `services/cashcup_*` — env-gated (`CASHCUP_ENABLED`, `CASHCUP_TEST_ENABLED`), публичной навигации нет.
- `storage/minigame_store.py`, `storage/games_config.py`, `views/games_view.py` — KEEP (blackjack + каталог).

## Архивируемые данные (read-only, без DROP)

`mm_queues`, `mm_searches`, `mm_matches`, `ready_checks`, `pets`, `pet_invitations`, `wardrobes` (JSON), `moderation cases/reports/appeals` (moderation_store), `minigames` rows удалённых игр, `user_inventory` предметы удалённых категорий (frames/color_roles/pets/wardrobe), `purchase_ops` kind pet/egg/wardrobe.
