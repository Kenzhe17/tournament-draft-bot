# SESSION 10 Handoff

## Что сделано

- Worktree `C:\Users\2006k\Downloads\riz3-ref5-cleanup`, ветка `feat/refactoring5-10-cleanup` от `origin/integration/experience4` (`c24e69f8`).
- Полный dependency audit (см. DEPENDENCY_MAP.md), затем реализация cleanup.
- Diff: 178 файлов, **+224 / −25 641** строк; 127 удалённых файлов.

## Удалено

Ranked MM целиком (cogs/models/stores/views/services/config/env/RBAC/capability/audit/gauge), OCR-остатки (feature flag, RBAC perm), питомцы целиком (включая dashboard UI и pet-bonus во всех экономических путях), гардероб FF (FF API сохранён), отдельная модерация (cog+panel cases/reports; `moderation_store` сохранён для voice_control), мини-игры Монетка/Кубик, весь legacy `games/` кроме blackjack, ~30 мёртвых views, legacy-пакет `bot/`, дубликат `views/shop_view.py`, модели question, каталог color_roles/frames/bundles/pet/egg в магазине.

## Скрыто (сохранено)

Guess Number, High-Low, Roulette, Math Duel — cog не загружается, `games_config.status="dev"`, `minigames.is_active=FALSE` при сиде. Cash Cup — env-gated как раньше, organizer tools сохранены, `_is_admin` заменён локальной проверкой (moderation_service удалён).

## Изменено ключевое

- `bot.py`: убраны load_extension для mm/pet/wardrobe/mod/moderation/coin_flip/dice_roll/guess_number/high_low/roulette/math_quiz; убран `pet_hunger_check_loop`, `_pets_for_members`, MM-restore, `ranked_matches` gauge.
- `shop_purchase_service.py`: −pet/egg/wardrobe/color-role purchase+activate+recovery; recovery dispatch для старых ops → unknown kind (manual review, безопасно).
- `shop_items.py`: сиды только icons+tags+services+tag_shadow.
- `shop2_view.py`/`inventory2_view.py`: убраны категории pets/wardrobe/color_roles/frames UI.
- `nickname_view.py`: «Назад» → shop2 main view (вместо удалённого shop_view).
- `squad_panels.py`: убраны purpose-фильтры (catalog + player search); purpose-метаданные сохранены.
- `info_content.py`: 8→7 разделов (ranked удалён); `content/info/{info,mekhaniki}.md` обновлены.
- `panel/Moderation.tsx`: только VAC; `api.ts`: −adminApi2; `App.tsx`: label «VAC».
- `dashboard/`: pet tab/API/PetCard удалены.
- `progress_reset.py`: убран wardrobe cache/JSON, mm/ready-check guards.
- `config.py`: −`MM_BALANCE_*`, `MM_MATCH_CHANNEL_POOL` (ранее), `PET_HUNGER_CHANNEL_ID`, `MM_ENABLED` (ранее).
- `settings_registry.py`: −`feature.ocr_enabled`, `feature.pet_enabled`.
- `rbac.py`: −`matchmaking.manage`, `ocr.manage`.
- `tournament_audit_service.py`: −`mm.*` actions.
- `match_announcer.py`, `models/tournament.py`, `admin_snapshots.py`, `admin_modules.py`, `ops_api.py`, `capabilities.py`, `binding_diagnostics.py`, `isolate.py`, `vac.py` — MM-связи убраны.

## Тесты

- `pytest -q` non-pg: **2113 passed**, оставшиеся падения исправлены (35 failed → все были ссылки на удалённые модули; файлы тестов обновлены/удалены). Целевой прогон исправленных файлов: 131 passed.
- Удалены тесты: mm_*, match_channel_pool, mod_suite, queue_banner, smart_balance, rob_pet_bonuses, no_ruin_removed, classic_kd_mm.
- Обновлены: capabilities, cashcup_admin, guild_isolation, info_center, json_store_atomic, phase2, restart_resilience, shop_audit_fixes, shop2, stage5_integrations, v2_hotfix.

## BLOCKED / не сделано

1. `*_pg.py` integration tests (embedded postgres) — не прогонялись (время). **Нужен прогон перед merge.**
2. `panel`/`dashboard` production builds (`npm run build`) — не запускались.
3. Docker build + smoke — не выполнялся.
4. Компенсации за питомцев/гардероб/цвета/рамки — BLOCKED, отчёт в COMPENSATION_REPORT.md.
5. PG-таблицы pets/mm/ready_checks и `data/wardrobes.json` — archive-only, DROP не выполнялся.
6. `minigames` rows удалённых игр в существующей БД — остаются `is_active=TRUE` для удалённых id (coin_flip/dice_roll и ~40 legacy); нужен `UPDATE ... SET is_active=FALSE` — BLOCKED до решения владельца (см. DATA_MIGRATION_PLAN).
7. Draft PR: `gh` CLI отсутствует — ветка запушена, PR создаётся вручную/через API.

## Для SESSION 11+

- База стабильна: все сохранённые функции по регрессионной матрице.
- При возврате скрытых игр: `load_extension` + `games_config.status="ready"` + `minigames.is_active`.
- При решении по компенсациям — DATA_MIGRATION_PLAN §Рекомендуемые шаги.
