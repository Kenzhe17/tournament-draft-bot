# Experience 4.0 — BASELINE (Session 00, rev.2)

Дата среза: 2026-12-01. Все данные получены read-only: GitHub API,
`railway status --json`, `railway variable list --json` (только
сравнение хэшей/несекретные ключи; значения секретов не выводились
и не сохранялись), `git fetch`. Мутаций в production не выполнялось.

## 1. Git / GitHub

- Репозиторий: `Kenzhe17/tournament-draft-bot`.
- Production-ветка (Railway deploy source): `feat/classic-riz3-cv2`,
  remote HEAD `abe1509c92fbcec0a3097a42637c22647266b616`
  (2026-11-30, merge PR #68).
- **Integration-ветка Experience 4.0:** `integration/experience4`,
  создана от проверенного baseline `abe1509c`, HEAD `2a41d63e`
  (единственное отличие — CI-trigger коммит, см. §5). **Baseline SHA
  для всех сессий: `abe1509c92fbcec0a3097a42637c22647266b616`.**
- `main` — не production-линия (HEAD `658f2c22`, 2026-11-13; PR #12
  `feat/classic-riz3-cv2 → main` открыт).
- Локальная рабочая копия владельца занята `feat/event-freefire-quiz`
  (events-expansion). Координатор работает в worktree
  `docs/experience-4-coordinator`; integration — в `../tdb-int`.
  Чужие worktrees/untracked-файлы не тронуты.

### Открытые PR (16), релевантные

| PR | head → base | Название | mergeable | CI | Диспозиция |
|----|-------------|----------|-----------|----|-----------|
| #78 | docs/experience-4-coordinator → feat/classic-riz3-cv2 | Session 00 docs + CI trigger | — | — | этот PR; НЕ мержить агентом |
| #77 | feat/event-game-guess → integration/events-expansion | events game_guess | clean | n/a | events-expansion, ВНЕ 4.0 |
| #76 | feat/event-character-guess → integration/events-expansion | events character_guess | clean | n/a | events-expansion, ВНЕ 4.0 |
| #75 | fix/whoami-squad-hub-removal → feat/classic-riz3-cv2 | whoami без Squad Hub | clean | success | кандидат владельцу; не включать в 4.0 автоматически |
| #74 | chore/backup-rotation-rules → feat/classic-riz3-cv2 | backup volume rules | clean | success | кандидат владельцу; не включать в 4.0 автоматически |
| #12 | feat/classic-riz3-cv2 → main | classic → main | clean | — | вне scope |
| #40 | fix/classic-tournament-nickname-cleanup → feat/classic-riz3-cv2 | очистка ников | — | — | Session 01 верифицирует актуальность |
| #20 | feat/banner-remove-voice-cap → feat/classic-riz3-cv2 | баннер без voice-cap | — | — | Session 01 верифицирует |
| #44, #18 | drafts | blackjack, club reconstruction | draft | — | не трогать |
| #4–#11 | → main | старые fix/perf | — | — | не закрывать/не retarget автоматически; Session 01 проверяет patch-equivalence |

Влитые (проверено `merged_at`): #65 Profile 3.0, #66/#71 Squad Hub 3.0,
#67 CV2 separators, #68 journal hotfix, #69 BR Results 2.0, #70 Notify,
#72 BR Room System 2.0, #73 control-center JSONB.

Детальная карта — `OPEN_PR_DISPOSITION.md`.

## 2. Runtime entrypoint и состав образа (P0-исправление)

**Production entrypoint — корневой `bot.py`** (`python bot.py`,
`Dockerfile` CMD и `nixpacks.toml [start] cmd`). Класс
`TournamentBot` определён в корневом `bot.py` (L163), `setup_hook`
L180, persistent views L540–620, `_register_view` L642,
`build_view_for_tournament` L653, `on_ready` L1248.

**Пакет `bot/` — LEGACY, в runtime-образ НЕ входит.** Dockerfile
копирует только: `bot.py`, `config.py`, `cogs/`, `games/`,
`services/`, `models/`, `storage/`, `utils/`, `views/`, `ultimatum/`,
`control_center/`, `assets/`, `assets_ds_server/`, `content/`,
`panel/dist` (сборка). Не копируются: `bot/` (legacy-пакет со своими
cogs/models/storage), `dashboard/` (Next.js, vercel), `panel/` source,
`tests/`, `tools/`, `scripts/`, `screens/`, `docs/`, `data/`,
`deploy_backups/`, `logs/`, `calibration_output/`, `debug_output/`,
корневые `test_*.py`, `requirements-dev.txt`, `docker-compose.yml`,
`fly.toml`, `E2E_*.md` и пр.

Следствия:
- `bot/bot.py`, `bot/cogs/*`, `bot/models.py`, `bot/storage.py`,
  `bot/draft_engine.py`, `bot/checks.py`, `bot/message_manager.py`,
  `bot/embeds.py`, `bot/utils.py`, `bot/views/` — **не runtime**.
  Реальные аналоги: `cogs/tournament.py` (+`views/draft_view.py`),
  `utils/permissions.py`, `bot.py` (message_manager-функции внутри).
- `import bot` в рантайме резолвится в legacy-пакет `bot/`
  (пакет имеет приоритет над `bot.py`); `services/tournament_lifecycle.py:173`
  `import bot as bot_module; bot_module.bot` → пакет не экспортирует
  `bot` → fallback возвращает None (вероятно dead path — client всегда
  передаётся). Зафиксировано как P2-находка, код не меняем.
- TYPE_CHECKING-импорты `from bot import TournamentBot` в cogs —
  безвредны (type-check only).

## 3. Инвентаризация кода (runtime-слой, feat/classic-riz3-cv2 @ abe1509c)

### Команды
- Slash: ~91 `@app_commands.command`/tree-декоратор в `cogs/` +
  группы `cogs/groups.py`: `/player`, `/set`, `/economy`, `/games`,
  `/crime`, `/admin`, `/server`, `/reputation`, `/tag`, `/info`,
  `/banner` (~183 подкоманд суммарно). `tree.sync()` глобально +
  per-guild (`bot.py` L481–511).
- Prefix `!`: ~98 `@commands.command` — legacy-слой, работает
  (`command_prefix="!"`, `bot.py:173`).
- Классификация legacy/active/hidden — задача Session 01.

### Persistent views / кнопки
Регистрация в `setup_hook` (`bot.py` L540–620): views активных
турниров (`build_view_for_tournament`), BR card views (active+archive),
`MmMatchTemplateView`, `MatchRulesView`, `RoomCardTemplateView`,
`BrRoomTemplateView`, dynamic items `BRMapResultsBtn/NavBtn/SelBtn`
(L603), `BlackjackActionButton` (L391), `ProfileStatsButton` (L399),
`AccessPanelView`, `AccessDmView`. Динамические `add_view` в cogs:
cashcup, cashcup_public, cashcup_test, coin_drop
(EventCardTemplateView), mm queue, team (SquadHubView,
RecruitmentCardView), voice_control. После рестарта — восстановление
через `custom_id` dispatch и перечитывание store'ов; единого реестра
message bindings нет — `message_id` разрознен в ~19 storage-модулях.

### Настройки и флаги
- `services/settings_registry.py` — ~81 `SettingDef`, feature-флаги
  `feature.*` (tournaments, matchmaking, minigames, shop, ocr,
  welcome, coin_drop, pet, betting, betting_odds) + блоки
  elo/rating/mm/economy. Часть `consumers_pending=True`.
- `services/settings_service.py` — runtime-кэш (PG NOTIFY + poll),
  `get/peek/set/rollback/history`.
- Env-флаги: `VOICE_CONTROL_ENABLED`, `ENABLE_PERF_METRICS`,
  `ECONOMY_BRIDGE_*`, `MM_ENABLED`, `ALLOWED_GUILD_IDS`, `GUILD_ID`.
- Control Center: FastAPI (`control_center/main.py`), routers:
  auth, system, settings, shop, games, ops, players, admin_modules,
  blackjack, event_content. RBAC — `control_center/rbac.py`.

### UI-слой
- `utils/design/` — дизайн-система CV2 (colors `#090516/#A83FFF…`,
  containers, components, layouts, formatters, meta, adapter).
- `meta.wrap_all_commands` оборачивает все app-команды (вызов в
  `setup_hook`); `adapter.compose/smart_view` мигрирует legacy
  embeds → CV2 LayoutView. ~88 файлов используют utils.design.
- Нативные CV2 separators — стандарт после PR #67/#71.

### Хранилище
- `storage/` — ~55 модулей; PG через asyncpg (`storage/db.py`,
  `init_db` со множеством `IF NOT EXISTS`; точечный `db_migrations`
  для reset_betting_stats_2024). Формального migration registry нет.
- JSON-сторы с `.bak`/`.corrupt-*` recovery; health-check в
  `setup_hook`.

### Тесты и CI
- `tests/` — 136 файлов; PG-тесты на реальном pgserver-кластере,
  Discord-объекты — serialization fixtures, без живого токена.
- CI `.github/workflows/reconstruction.yml`: `python-and-postgres`
  (pytest + postgres:16 service), `panel-build`, `docker-smoke`,
  `docker-build`. Триггеры: PR → `feat/classic-riz3-cv2` или
  `integration/experience4`, push → `integration/experience4`,
  `workflow_dispatch`. (Trigger-расширение — коммит `2a41d63e` на
  integration-ветке и в PR #78.)

## 4. Критические сценарии — baseline

| Сценарий | Код (runtime) | Состояние |
|---|---|---|
| Classic 8/16/32 | `cogs/tournament.py`, `views/draft_view.py`, `views/final_view.py`, `storage/*tournament*` | active, JSON+PG гибрид; PR #40 (ники) открыт |
| BR + Rooms + Results | `cogs/br.py`, `services/br_rooms.py`, `views/br_view.py`, `br_results_view.py` | active (#72/#69 влиты) |
| Cash Cup | `cogs/cashcup*.py`, `services/cashcup_*` | active; test-версия отдельная |
| Ultimatum | `cogs/ultimatum.py`, `ultimatum/`, `storage/ultimatum_schema.sql` | active |
| MM hidden | `cogs/mm.py`, `views/mm_*`, `storage/mm_search_store.py` | active; fix-ветки → main, эквивалентность не сверена |
| VAC | `cogs/vac.py`, `services/vac_service.py`, `storage/vac_store.py` | active; hotfix `fix/vac-event-key-migration` существует |
| Профили/команды | `views/profile_view.py`, `views/squad_*`, `services/squad_service.py`, `storage/team_store.py` | Profile 3.0 (#65), Squad Hub 3.0 (#66) влиты; PR #75 whoami открыт |
| Магазин/daily | `cogs/shop*`, `sell`, `views/shop*_view.py`, `storage/shop_*` | active |
| События (spontaneous) | `cogs/coin_drop.py`, `services/event_*` | active; expansion — отдельный поток |
| Voice | `cogs/voice_control.py`, `services/voice_control.py` | env-gated `VOICE_CONTROL_ENABLED` |

Известные дефекты/риски (не подтверждены live-тестом):
- Ошибка членства команды — воспроизводимость не проверена.
- Fix-ветки `fix/mm-vote-deadlock`, `fix/vote-deadlock-watchdog`,
  `fix/discord-edit-debounce`, `fix/ocr-worker-rss`,
  `fix/rob-pet-bonuses-404`, `fix/ultimatum-start-hang`,
  `fix/native-png-render` нацелены в `main`, не в
  `feat/classic-riz3-cv2` — возможный разрыв исправлений;
  Session 01 проверяет patch-equivalence, НЕ переносит автоматически.
- `services/tournament_lifecycle.py` fallback `import bot` резолвится
  в legacy-пакет → вероятно dead path (P2).

## 5. Staging / Railway (сводка; детали — STAGING_VERIFICATION.md)

- **Production**: `riz3-classic`/production/`core` @ `abe1509c`,
  RUNNING, volume `core-volume` `/app/data` (112/500MB),
  Postgres + Redis сервисы.
- **Staging (de-facto)**: проект `hopeful-purpose`/production/
  `tournament-draft-bot-bot` @ `3b50191a` (`staging/e2e-all`,
  deployed 2026-11-29 — stale ~2 дня), Postgres сервис,
  volume `…-volume` `/data`.
- **Изоляция ПОДТВЕРЖДЕНА read-only**: DISCORD_TOKEN ≠ prod
  (sha256-префиксы различны), DATABASE_URL ≠ prod (project-internal
  `postgres.railway.internal`), GUILD_ID/ALLOWED_GUILD_IDS =
  `1568311292329074798` (тестовый guild) vs prod
  `1196165488565289012`, DATA_DIR `/data` + dedicated volume,
  REDIS_URL отсутствует, channel/role IDs — тестового сервера.
  Оговорки: bot username не запрашивался (требует токен); staging
  ветка stale; набор env vars меньше (32 vs 131), часть фич off
  (`MM_ENABLED=0`, `ECONOMY_BRIDGE_WRITES_ENABLED=0`).
- Вывод: hopeful-purpose **допустим для live-проверок** после
  обновления staging-ветки до проверенного SHA — при решении
  владельца/Session 08. Новый staging env НЕ создаётся.

## 6. Открытые вопросы к владельцу

1. Обновить `staging/e2e-all` (или deploy integration-ветки) на
   staging-сервисе перед live-проверками? Кто выполняет deploy —
   только владелец.
2. PR #74/#75 — мержить в `feat/classic-riz3-cv2` отдельным
   решением? (не включать в integration/experience4 автоматически)
3. Подтвердить: события-expansion (#76/#77) полностью вне 4.0.
4. Старые PR в `main` (#4–#11, #40, #20, #18, #44) — оставить как
   есть; Session 01 проверит эквивалентность патчей.
5. Подтвердить auto-deploy: merge в `feat/classic-riz3-cv2` =
   production deployment (Railway source branch).
