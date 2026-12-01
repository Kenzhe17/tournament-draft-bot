# Experience 4.0 — BASELINE (Session 00)

Дата среза: 2026-12-01. Все данные получены read-only: GitHub API (публичный
доступ, без токена), `railway status --json`, `git fetch`. Мутаций в
production не выполнялось.

## 1. Git / GitHub

- Репозиторий: `Kenzhe17/tournament-draft-bot`.
- Целевая рабочая ветка: `feat/classic-riz3-cv2`, remote HEAD
  `abe1509c92fbcec0a3097a42637c22647266b616` (2026-11-30, merge PR #68).
- `main` сильно отстаёт (`658f2c22`, 2026-11-13) — production-линией
  является `feat/classic-riz3-cv2` через PR #12 → `main` (PR #12 всё ещё
  открыт, head = `abe1509c`).
- Локальная рабочая копия владельца занята веткой `feat/event-freefire-quiz`
  (events-expansion, сессия 10) — координатор работает в отдельном worktree
  `docs/experience-4-coordinator` от `origin/feat/classic-riz3-cv2`.
  Чужие untracked-файлы в основной копии не тронуты.

### Открытые PR (16), релевантные Experience 4.0

| PR | head → base | Название | mergeable | CI |
|----|-------------|----------|-----------|----|
| #77 | feat/event-game-guess → integration/events-expansion | events: game_guess | clean | n/a (вне workflow) |
| #76 | feat/event-character-guess → integration/events-expansion | events: character_guess | clean | n/a |
| #75 | fix/whoami-squad-hub-removal → feat/classic-riz3-cv2 | whoami без Squad Hub | clean | success (2026-12-01) |
| #74 | chore/backup-rotation-rules → feat/classic-riz3-cv2 | backup volume rules | clean | success (2026-11-30) |
| #12 | feat/classic-riz3-cv2 → main | r!z3 CLASSIC в main | clean | — |
| #40 | fix/classic-tournament-nickname-cleanup → feat/classic-riz3-cv2 | очистка ников | — | старый, требует ревью |
| #20 | feat/banner-remove-voice-cap → feat/classic-riz3-cv2 | баннер без voice-cap | — | старый |
| #44, #18 | → main / feat/classic-riz3-cv2 | blackjack draft, club reconstruction draft | draft | — |
| #4–#11 | → main | старые fix/perf PR (ноябрь) | — | вероятно устарели |

Недавно влитые (проверено `merged_at`): #65 Profile 3.0, #66/#71 Squad Hub
3.0, #67 CV2 separators profile, #68 journal hotfix, #69 BR Results 2.0,
#70 Notify hotfix, #72 BR Room System 2.0, #73 control-center JSONB hotfix.

CI: `.github/workflows/reconstruction.yml` срабатывает только на PR в
`feat/classic-riz3-cv2`: pytest полный suite + реальные PostgreSQL-тесты
(pgserver + service postgres:16) + build Control Center panel. На самом
`abe1509c` check-runs нет — CI evidence существует только per-PR.

## 2. Railway (read-only)

Два проекта в workspace «Nota Bene's Projects»:

- **`riz3-classic`** (project `1775e7b0-…`), env `production`
  (`62cbbdb6-…`) — единственный env, **staging-env в этом проекте нет**
  (docs/control-center/STAGING.md описывает план, не реализованный).
  Сервисы:
  - `core` — бот, repo Kenzhe17/tournament-draft-bot, deployed
    2026-11-30T14:43Z, commit `abe1509c` (= текущий HEAD feat/classic-riz3-cv2),
    RUNNING, volume `core-volume` 112/500 MB.
  - `Postgres` (postgres-ssl:18), `Redis` (8.2).
- **`hopeful-purpose`** (`6c79a98d-…`), env `production` — de-facto staging:
  сервис `tournament-draft-bot-bot` + `Postgres`, deployed 2026-11-29,
  commit `3b50191a` ветки `staging/e2e-all` (предок `abe1509c`, отстаёт
  на ~2 дня). Какой Discord-токен/guild использует — по read-only API
  не проверить (секреты не читались). **Вопрос к владельцу:** это
  тестовый бот на отдельном сервере или тот же токен?

Вывод: staging-инфраструктура существует, но stale и с неподтверждённой
изоляцией от production guild/токена. До GO любой live-проверки нужно
подтверждение окружения.

## 3. Инвентаризация кода (feat/classic-riz3-cv2 @ abe1509c)

### Команды

- Slash: ~91 `@app_commands.command`/tree-декоратор в `cogs/` (tournament,
  vac, voice_control, mod, reputation, emoji, cashcup, cashcup_test) +
  группы `cogs/groups.py`: `/player`, `/set`, `/economy`, `/games`,
  `/crime`, `/admin`, `/server`, `/reputation`, `/tag`, `/info`, `/banner`
  (подкоманд суммарно ~183). Глобальный `tree.sync()` + per-guild sync
  для guild'ов из `player_stats` и `GUILD_ID`
  (`bot.py` setup_hook, ~L481–511).
- Prefix `!`: ~98 `@commands.command` — legacy-слой, продолжает
  работать (`command_prefix="!"`, `bot.py:173`).
- Классификация legacy/active/hidden не завершена — требуется Session 01.

### Persistent views / кнопки

Регистрация в `setup_hook` (`bot.py:540–620`): views активных турниров
(`build_view_for_tournament`), BR card views (active+archive),
`MmMatchTemplateView`, `MatchRulesView`, `RoomCardTemplateView`,
`BrRoomTemplateView`, dynamic items `BRMapResultsBtn/NavBtn/SelBtn`,
`BlackjackActionButton`, `ProfileStatsButton`, `AccessPanelView`,
`AccessDmView`. Динамические `add_view` в cogs: cashcup, cashcup_public,
cashcup_test, coin_drop (EventCardTemplateView), mm queue, team
(SquadHubView, RecruitmentCardView), voice_control. После рестарта
восстановление — через `custom_id` dispatch и перечитывание store'ов;
единого реестра «message bindings» нет — `message_id` хранится
разрозненно в ~19 storage-модулях.

### Настройки и флаги

- `services/settings_registry.py` — ~81 `SettingDef`, в т.ч. feature-флаги
  `feature.*` (tournaments, matchmaking, minigames, shop, ocr, welcome,
  coin_drop, pet, betting, betting_odds) и блоки elo/rating/mm/economy.
- `services/settings_service.py` — runtime-кэш с PG NOTIFY + poll,
  `get/peek/set/rollback/history`. Потребители флагов
  (`feature.*`) частично `consumers_pending` — флаг хранится, но
  не все модули его читают. **Требуется аудит Session 01/02.**
- Env-флаги: `VOICE_CONTROL_ENABLED`, `ENABLE_PERF_METRICS`,
  `ECONOMY_BRIDGE_TOKEN/PORT`, `ALLOWED_GUILD_IDS` (пусто = все гильдии),
  `GUILD_ID`.
- Control Center: FastAPI (`control_center/main.py`), routers:
  auth, system, settings, shop, games, ops, players, admin_modules,
  blackjack, event_content. RBAC в `control_center/rbac.py`.

### UI-слой

- `utils/design/` — дизайн-система CV2 (colors/palette `#090516/#A83FFF…`,
  containers, components, layouts, formatters, meta, adapter).
- `utils/design/meta.py::wrap_all_commands` оборачивает все app-команды;
  `adapter.compose/smart_view` мигрирует legacy embeds → CV2 LayoutView.
  ~88 файлов используют utils.design.
- Нативные CV2 separators — принятый стандарт после PR #67/#71.

### Хранилище

- `storage/` — ~55 модулей; PG через asyncpg (`storage/db.py`,
  `init_db` со множеством `CREATE TABLE IF NOT EXISTS` /
  `ADD COLUMN IF NOT EXISTS`). Формального migration registry нет —
  точечные миграции внутри `init_db` + `db_migrations` для одного
  кейса (reset_betting_stats_2024). Per-store `ensure_schema()`.
- JSON-сторы (tournaments.json и др.) с `.bak`/`.corrupt-*` recovery —
  критический health-check в setup_hook.

### Тесты

- `tests/` — 136 файлов; PG-тесты на реальном pgserver-кластере
  (`pytest.importorskip("pgserver")`), Discord-объекты — serialization
  fixtures, без живого токена. `conftest.py` изолирует DATA_DIR.
- CI: `python -m pytest -q` + panel build на PR → feat/classic-riz3-cv2.

## 4. Критические сценарии — baseline

| Сценарий | Код | Состояние |
|---|---|---|
| Classic 8/16/32 | `cogs/tournament.py`, `bot/draft_engine.py`, `storage/*tournament*` | active, JSON+PG гибрид; PR #40 (ники) открыт |
| BR + BR Rooms + Results | `cogs/br.py`, `services/br_rooms.py`, `views/br_view.py`, `br_results_view.py` | active (#72/#69 влиты) |
| Cash Cup | `cogs/cashcup*.py`, `services/cashcup_*` | active; test-версия отдельная |
| Ultimatum | `cogs/ultimatum.py`, `ultimatum/`, `storage/ultimatum_schema.sql` | active; hotfix #4 в main-линию |
| MM hidden | `cogs/mm.py`, `views/mm_*`, `storage/mm_search_store.py` | active; deadlock-фиксы #6/#9/#11 в main-линию, на feat-ветке статус не сверен |
| VAC | `cogs/vac.py`, `services/vac_service.py`, `storage/vac_store.py` | active; hotfix `fix/vac-event-key-migration` существует |
| Профили/команды | `views/profile_view.py`, `views/squad_*`, `services/squad_service.py`, `storage/team_store.py` | Profile 3.0 (#65), Squad Hub 3.0 (#66) влиты; PR #75 whoami открыт |
| Магазин/daily | `cogs/shop*`, `sell`, `views/shop*_view.py`, `storage/shop_*` | active; hotfix `fix/shop-catalog-restore` существует |
| События (spontaneous) | `cogs/coin_drop.py`, `services/event_*` | active; expansion идёт в `integration/events-expansion` |
| Voice | `cogs/voice_control.py`, `services/voice_control.py` | env-gated `VOICE_CONTROL_ENABLED` |

Известные дефекты/риски (не подтверждены live-тестом):
- Ошибка членства команды, наблюдавшаяся ранее — статус
  воспроизводимости не проверен (нет staging-данных).
- PR #75 whoami — открытый фикс, CI зелёный.
- Ветки `fix/mm-vote-deadlock`, `fix/vote-deadlock-watchdog`,
  `fix/discord-edit-debounce`, `fix/ocr-worker-rss`, `fix/rob-pet-bonuses-404`,
  `fix/ultimatum-start-hang`, `fix/native-png-render` нацелены в `main`,
  а не в `feat/classic-riz3-cv2` — **возможный разрыв исправлений** между
  линиями, требует Session 01 сверки cherry-pick/эквивалентов.

## 5. Открытые вопросы к владельцу

1. `hopeful-purpose` (staging/e2e-all) — отдельный Discord-бот/тестовый
   guild? Можно ли использовать для live-проверок Experience 4.0?
2. PR #74/#75 — мержить в `feat/classic-riz3-cv2` до старта сессий 05–07?
   (рекомендация: да, они чистые и CI-green.)
3. PR #76/#77 и весь events-expansion — исключены из Experience 4.0
   по SESSION 00; подтвердить.
4. Нужен ли единый Control Center staging (env `staging` в riz3-classic)
   или достаточно hopeful-purpose?
5. Production deploy сейчас = push/merge в `feat/classic-riz3-cv2`
   (Railway следит за веткой) — подтвердить, что integration-ветка
   Experience 4.0 ни в коем случае не должна быть source.
