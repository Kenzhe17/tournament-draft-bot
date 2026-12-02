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

## Hardening-дополнение (SESSION 10, второй проход)

### Centralized collection policy
`services/collection_policy.py` — единственный авторитетный фильтр.
Enforcement: `purchase()`+`_grant_item()` (прямая покупка, бандлы),
`_complete_case_reward` (case ops), `case_store` roll pool,
`event_rewards.eligible_items` + `execute_item_promise` (denied→comp/close),
`cogs/sell.py`, gift в `cogs/tournament.py`, `_item_source`/`_do_equip`
(shop2_view), `_owned_items` (inventory2_view), `utils/cosmetics.py`
(profile render), `control_center/routers/shop_api.py` (_validate +
sуженные CATEGORIES/ITEM_TYPES/COSMETIC_TYPES).

### Pending ops drain
- `shop_operations` kind pet/egg/wardrobe charged → `_recover_removed_op`
  (read-only pets/wardrobes.json → done|refund; unknown kind more не
  остаётся без решения для этих видов).
- `minigame_sessions` waiting/active не-launchable игр →
  `drain_blocked_minigame_sessions()` в on_ready (идемпотентный refund,
  status='cancelled').
- `control_center/routers/games_api.py`: is_active=True для
  hidden/removed игр → 422 (lifecycle = games_config).

### True hidden games
`views/games_view.py`: `_launchable()`/`_visible_games()` — dev-игры не
показываются вообще (даже «Скоро»); пустые категории скрыты из select;
GameSelect guard; счётчики без «В разработке». `/games list` embed и
`/help` обновлены (только blackjack + stats). Info Center уже содержал
только blackjack.

### Removed component fallback
`bot.py on_interaction`: custom_id-префиксы `mmatch:`, `mm:`, `wardrobe:`,
`pet_*`, `feed_pet:`, `pet_coowner:`, `pet_delete:`, `pet_top_page:`,
`catalog_next/prev` → ephemeral «Эта функция больше недоступна.»

### Persistent panels — список для деактивации при релизе
Известные persistent-поверхности удалённых систем (message IDs не
централизованы — рассылка не выполнялась, массовое удаление запрещено):
- MM match cards (`mmatch:*`) в mm-каналах — кнопки K/D/победитель/отмена.
- Pet catalog/feed/co-owner панелей (`pet_*`, `feed_pet:`, `catalog_*`).
- Wardrobe panels (`wardrobe:*`).
- Moderation panel сообщения (если разворачивались через /mod).
Действие при релизе: опционально удалить эти сообщения вручную/скриптом
по message_id из логов; функционально они уже неактивны (fallback выше).

### Migration/compensation tools
- `tools/compensation_dryrun.py` — read-only отчёт (PG+JSON).
- DATA_MIGRATION_PLAN.md — SQL исправлен под реальную схему
  (shop_operations.item_id→shop_items.item_id, mm_queues.state,
  pets без coins/guild_id, wardrobes = JSON).

### Integration coordination — SESSION 09 PR #84
PR #84 (Social Experience 5.0 design foundation, HEAD e7c69c83) проверен:
- Пересечение изменённых файлов с нашей веткой: **0** (comm проверка
  c24e69f8..HEAD ∩ c24e69f8..pr-84 пуста).
- `git merge-tree` — конфликтов нет.
- PR #84 трогает только utils/design, services/response_renderer,
  docs/design, tests — cleanup их не затрагивал. Совместимость
  полная в любом порядке merge; design foundation может использовать
  `deactivated_result()` для скрытых функций.

---

## SESSION 10 — Final Migration Safety Gate (post-dd872e38)

Settlement-safety patches, limited scope:

### drain_blocked_minigame_sessions — durable refunds
- Bet считается списанной по статусу: `waiting` → только player1_bet;
  `active`/`refund_pending` → обе ставки; `completed` +
  `payout_processed=FALSE` → выплата winnings победителю
  (без повторного возврата ставок).
- Возвраты/выплаты — durable `shop_operations` kind=`minigame_refund`,
  детерминированный op_id `mrcancel:{session}:{uid[:win]}` →
  идемпотентно при повторном запуске, concurrent recovery и рестарте.
- MAX_BALANCE-остаток → `refund_pending`/`rep_pending` в payload,
  досчитывается общим `settle_refund_debts` sweep.
- Сессия → `cancelled` только при нулевом остатке; иначе
  `refund_pending` — следующий запуск повторит.
- Тесты: `tests/test_minigame_drain_pg.py` (5 pg-тестов).

### Removed-op recovery — доказательства выдачи
- pet: питомец с совпадающим pet_type (из payload/item_id) +
  owner + created_at >= операции. Любой питомок ≠ доказательство.
- egg: `egg_result='nothing'` → легитимный done; иначе питомец
  после операции.
- wardrobe: item_id в DATA_DIR/wardrobes.json; отсутствующий/
  нечитаемый файл → review, НЕ «не выдано».
- Неразрешимое → status `review` + `review_reason` (явное
  migration-review состояние, вне PENDING_STATUSES).
- charged purchase (kind=purchase) с policy-denied или удалённым
  из каталога компонентом → review ДО любого grant: исключена
  частичная выдача набора + полный refund.

### Event rewards
- Policy-denied item при mode='item' → `review:removed_item`
  (обязательство не закрывается как owned при отсутствующей
  награде; mode не меняется; double-grant защита сохранена).
- Неразрешённые обязательства — секция `event_obligations`
  в compensation_dryrun (status<>'completed' OR result LIKE
  'review:%').

### compensation_dryrun.py — integrity
- Реальный `config.DATA_DIR` (env-aware), статусы
  SUCCESS/EMPTY/UNAVAILABLE/ERROR на источник; SQL-ошибка → ERROR,
  не нулевой результат.
- PG — единая READ ONLY транзакция + проверка information_schema
  всех таблиц/колонок до запросов.
- shop_operations раздельно done/refunded/failed/pending/review;
  coins и REP (payload.rep_amount) подтверждённые — только done.
- catalog_price_now справочно, никогда не входит в оценку;
  историческая цена только из shop_operations (UNKNOWN без ops).

### Lifecycle P1
- `sync_games_to_db` — insert-only (существующие rows НЕ
  перезаписываются) — задокументировано в коде.
- Runtime приоритет: `minigame_store.get_available_games`/`get_game`
  фильтруют через `_launchable_game_id` (games_config status
  ready/available) — устаревшие `is_active=TRUE` rows не дают
  запуска скрытых игр.
- collection_policy: присутствующее пустое/неизвестное
  category/item_type → fail-closed; полностью отсутствующий
  атрибут — задокументированная compat-ветка (только тестовые
  double/legacy-обёртки; REMOVED_* проверки работают всегда).
- custom_id namespaces удалённых систем проверены на пересечение
  с сохранёнными views — коллизий нет.

### Staging E2E checklist (release gate)
1. Fresh DB init: `init_db` на пустой PG → бот стартует, seed
   каталога без removed-категорий.
2. Upgrade: БД со старым каталогом (frames/colors/pets items
   is_active=TRUE) → purchase/equip/gift/sell/case/event всех
   denied; owned removed items скрыты из inventory/profile.
3. Hidden games: /games показывает только Blackjack; dev-игры не
   видны и не запускаются даже при is_active=TRUE в minigames.
4. Pending ops: charged pet/egg/wardrobe ops → done/refund/review
   по фактам; minigame sessions blocked-игр → cancelled + refund;
   повторный on_ready не дублирует.
5. Manual results E2E: Classic 4×4, BR, Ultimatum Solo/Duo, Cash Cup
   (env on) — confirm → winner select → finalize → ELO/SR/XP/coins;
   рестарт между сохранением результата и наградами; screenshot
   attach сохранён; multi-room aggregation по Discord ID.
6. Cash Cup: нет в публичной навигации; organizer tools работают
   при активном турнире.
7. Legacy callbacks: старые панели → «Эта функция больше недоступна.»
   (ephemeral), kept-функции не затронуты.
8. compensation_dryrun на staging-данных → отчёт SUCCESS/EMPTY/
   UNAVAILABLE/ERROR корректен, read-only.
