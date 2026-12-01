# Experience 4.0 — SESSION_HANDOFF (Session 00)

Инструкции запуска сессий 01–08. Общий контракт — SESSION_00.md
(обязателен для всех). Этот файл — операционные детали.

## Общие правила для всех сессий

- **Repo**: `Kenzhe17/tournament-draft-bot`. **Base branch для PR:**
  `integration/experience4` (HEAD `2a41d63e`, baseline `abe1509c`).
- **Baseline SHA**: `abe1509c92fbcec0a3097a42637c22647266b616`.
  Своя ветка — от `integration/experience4`, имя
  `feat/exp4-<session>-<topic>`.
- **Никогда не мержить** в `feat/classic-riz3-cv2` (production deploy
  source) и не в `main`. PR открывается с base
  `integration/experience4`; merge в integration — только Session 08.
- **Shared files** — только patch requests (см. SHARED_FILES.md).
- **Entrypoint — корневой `bot.py`**, НЕ `bot/bot.py` (legacy-пакет
  `bot/` не входит в runtime-образ). Класс `TournamentBot` —
  `bot.py:163`.
- Тесты: `python -m pytest -q` локально; PG-тесты через pgserver
  (`pytest.importorskip("pgserver")`, `pip install pgserver==0.1.4`).
  CI прогонится автоматически на PR → integration/experience4
  (все 4 job: python-and-postgres, panel-build, docker-smoke,
  docker-build) и на push в integration-ветку.
- Staging: hopeful-purpose изолирован (STAGING_VERIFICATION.md), но
  deployed commit stale — live-проверки только после обновления
  staging deploy владельцем/08 и только на тестовом guild
  `1568311292329074798`. До того — unit/serialization/pgserver tests.
- Отчёт сессии: DONE/PARTIAL/BLOCKED + branch/HEAD SHA/PR URL +
  команды и результаты тестов + known limitations + rollback.

## SESSION 01 — Config resolver & diagnostics

**Цель**: read-path разрешения capability/feature flags и
диагностика конфигурации. Ничего не менять в поведении.

**Вход**: `services/settings_registry.py` (~81 SettingDef, часть
`consumers_pending=True`), `services/settings_service.py`
(`get/peek/set/rollback`, PG NOTIFY+poll), `config.py`
(`guild_allowed`, env-флаги), `bot.py` setup_hook env-валидация
(L430–470), `control_center/routers/settings_api.py`.

**Задачи**:
1. `services/capabilities.py` (новый файл — твой):
   `async def resolve_capabilities(guild_id: int | None) -> frozenset[str]`
   — маппинг `feature.*` флагов + env-флагов в набор строк вида
   `"tournament_hub"`, `"player_hub"`, `"info_panel"`, …
   Реализация поверх `settings_service.get` + env; кэширование
   не дублировать — сервис уже кэширует.
2. Consumer-map: для каждого `feature.*` и env-флага — кто читает
   (`grep`), кто `consumers_pending`, где проверка отсутствует.
   Отчёт `docs/experience4/capabilities.md`.
3. Верификация fix-веток (OPEN_PR_DISPOSITION.md §метод):
   `fix/mm-vote-deadlock`, `fix/vote-deadlock-watchdog`,
   `fix/discord-edit-debounce`, `fix/ocr-worker-rss`,
   `fix/rob-pet-bonuses-404`, `fix/ultimatum-start-hang`,
   `fix/native-png-render`, PR #40, #20 — статус
   FIXED-IN-BASE / NEEDED / OBSOLETE / UNKNOWN →
   `docs/experience4/fix_verification.md`. НЕ переносить патчи.
4. Классификация команд legacy/active/hidden (BASELINE §3):
   ~98 prefix + ~91 slash — таблица в `docs/experience4/commands_inventory.md`.

**Patch requests**: новые `SettingDef` для панелей 05/06/07 —
только после согласования ключей с 00 (prefix `feature.`).

**DoD**: `resolve_capabilities` + тесты (вкл. guild без флагов,
неизвестный guild, env-only флаги); consumer-map полный;
fix_verification полный; CI зелёный.

## SESSION 02 — Permission audit

**Цель**: read-only аудит прав. Отчёт, не код.

**Вход**: `control_center/rbac.py`, `control_center/auth.py`,
`utils/permissions.py`, `bot.py` checks, decorators в cogs
(`@commands.has_permissions`, `check()` в app-командах),
`services/admin_actions.py`, views с `interaction_check`.

**Задачи**:
1. Матрица «действие → требуемое право → текущая проверта →
   пробел» для: admin-команды, Control Center API, panel actions,
   tournament organizer actions, player actions, hidden MM.
2. Проверить: UI не является авторизацией — каждый callback
   перепроверяет права в авторитетном слое; guild-изоляция во всех
   handlers (custom_id парсинг, guild_id проверки).
3. Отчёт `docs/experience4/permissions_audit.md` + P0/P1 список
   в DECISIONS-стиле (напр. `docs/experience4/permissions_findings.md`).

**DoD**: отчёт полон (все routers + все app-команды + views);
каждый пробел имеет severity и file:line; ноль изменений кода.

## SESSION 03 — Discord layout plan

**Цель**: план реструктуризации каналов/ролей сервера. Только план.

**Вход**: snapshot `riz3-server-audit-1196165488565289012(1).json`
(1893 members, 65 объектов, 49 ролей, explicit overwrites) —
предоставлен владельцем, НЕ коммитить; `docs/SERVER_AUDIT.md`;
результаты 01 (config) и 02 (permissions).

**Задачи**:
1. ACL-safe план: какие каналы/категории под hubs (tournament,
   player, info), минимальные overwrites, что нельзя трогать
   (existing bindings, MM hidden каналы).
2. Риски: 65 explicit overwrites — ломать нельзя; news/forum
   специфика; voice-каналы.
3. Отчёт `docs/experience4/layout_plan.md` + список вопросов
   владельцу (точные имена каналов, текущее использование).

**DoD**: план с конкретными channel/category предложениями,
обоснованием по snapshot, rollback-заметками; старт финализации
только после handoff 01/02.

## SESSION 04 — Design system & response renderer

**Цель**: реализовать UI-контракты C-1..C-5 (UI_CONTRACT.md) —
фундамент для 05/06/07. Стартует сразу, handoff до их старта.

**Вход**: `utils/design/**` (colors, containers, components,
layouts, formatters, meta, adapter), `services/cv2_templates.py`
(прецедент CV2-рендера для Control Center),
`services/settings_service.py`.

**Задачи**:
1. `services/response_renderer.py` (новый): `RenderResult`,
   `UiAction`, `UiError` dataclasses; маппинг UiError →
   `error_view`/`warning_view`; `render_result()` helper.
2. `utils/design/custom_ids.py` (или внутри renderer):
   `build_custom_id(kind, *parts)` / `parse_custom_id` с
   валидацией длины (≤100), префиксы `hub:`/`phub:`/`info:`/`cfg:`.
   Обратная совместимость: существующие custom_id не менять.
3. Capability integration: renderer принимает
   `capabilities: frozenset[str]`, disabled+reason для
   `UiAction.requires` (см. UI_CONTRACT §3 C-3).
4. Message bindings store (C-4): `ui_message_bindings` таблица
   ИЛИ расширение `info_store` — решение зафиксировать в
   DECISIONS (D-6); миграция — patch request в `storage/db.py`
   (S5) для 08.
5. Flag/rollback mechanics (UI_CONTRACT §5): проверка флага в
   КАЖДОМ callback; деактивация опубликованных карточек
   (рендер «панель отключена» без удаления сообщения);
   сохранение message_id/custom_id; идемпотентность.
6. Fixtures-формат C-5 + 2–3 эталонные карточки (empty/loading/
   error/permission-denied) как образец для 05/06/07.
7. `docs/experience4/renderer_handoff.md` — финальные имена API,
   примеры сериализации, версия контракта.

**Patch requests**: `meta.py`/`adapter.py` правки (S6 — твоя зона,
коммитишь сам в своей ветке, 08 только мержит); `storage/db.py`
миграция (S5 → patch request); `settings_registry.py` новые
`feature.*` ключи (S3 → patch request, согласовать имена с 01).

**DoD**: renderer + тесты (serialization fixtures, custom_id
round-trip, flag-off в callback, deactivated card); handoff-док
в PR; CI зелёный. **Блокер для 05/06/07** — они стартуют реализацию
после мержа твоего PR в integration/experience4.

## SESSION 05 — Tournament Hub / read models

**Старт**: после мержа PR 04 в `integration/experience4`.

**Цель**: турнирный hub — read-модели поверх существующих
store'ов (`storage/team_store`, `tournament_*`, `br_store`,
`mm_search_store`), hub view по UI_CONTRACT.

**Вход**: `cogs/tournament.py`, `views/{draft,final,matches,
leaderboard}_view.py`, `services/tournament_lifecycle.py`,
`services/tournament_journal.py`, `storage/room_store.py`.

**Задачи**:
1. Read-модели (DTO) активного турнира/этапа/команд — только
   чтение; источники истины не дублировать.
2. Tournament Hub view (CV2): навигация по этапам, ссылки на
   существующие панели (link/adapter), статусы текстом.
3. Feature flag `feature.tournament_hub_enabled` default OFF;
   capability check в каждом callback; guild-изоляция.
4. Binding хранения — через интерфейс 04.
5. Тесты: serialization fixtures + negative (нет прав, чужой
   guild, неактивный турнир) + restart recovery.

**Patch requests**: `bot.py` persistent views (S1), `groups.py`
если новая команда (S2), `settings_registry.py` (S3), `db.py`
если нужна таблица (S5).

## SESSION 06 — Player Hub / actions

**Старт**: после мержа PR 04.

**Цель**: player-facing hub — расширение профиля/действий.

**Вход**: `views/profile_view.py` (Profile 3.0), `views/squad_*`,
`services/squad_service.py`, `cogs/team.py`, `storage/player_stats_store.py`.

**Задачи**:
1. Player Hub view: профиль + ссылки на Tournament Hub (link,
   не зависимость от 05), inventory/shop shortcuts — через
   существующие сервисы.
2. Действия: только чтение/навигация; мутации — через существующие
   команды/сервисы, не дублировать бизнес-логику.
3. Flag `feature.player_hub_enabled` default OFF; проверки в
   callback; `interaction_check` guild+user.
4. Тесты аналогично 05.

## SESSION 07 — Welcome / info / help

**Старт**: после мержа PR 04 (может идти параллельно 05/06).

**Цель**: онбординг и информационные панели.

**Вход**: `services/welcome_card.py`, `services/info_content.py`,
`services/info_renderer.py`, `cogs/info.py`, `views/help_view.py`,
`storage/info_store.py`, `cogs/bot_settings.py` (welcome_enabled).

**Задачи**:
1. Info Hub panels (CV2) поверх `info_content` секций; help_view
   обновление под новые панели.
2. Welcome card — только визуальная миграция на CV2 renderer,
   логика welcome_enabled НЕ меняется.
3. Flags default OFF; существующие сообщения не перезаписывать
   без version-check.
4. Тесты serialization + flag-off.

## SESSION 08 — Integration & test evidence

**Старт**: готовит тест-матрицу сразу; интеграция — по мере PR.

**Цель**: единственный редактор shared files; integration PR.

**Задачи**:
1. Тест-матрица `docs/experience4/test_matrix.md` (черновик —
   DEPENDENCIES.md §фазы) — расширять по мере PR сессий.
2. Применять patch requests на `integration/experience4`
   (SHARED_FILES.md формат); сериализовать конфликты.
3. Evidence `docs/experience4/evidence/`: результаты CI на
   integration HEAD, serialization fixtures, список NOT RUN.
4. Финальный единый PR `integration/experience4 →
   feat/classic-riz3-cv2` — открывает только когда GO-критерии
   RELEASE_GATES.md выполнены; merge — владелец.
5. При наличии обновлённого staging — координировать live-
   проверки (не выполняет сам без разрешения).

**DoD**: все session-PR влиты или отклонены с причиной; CI зелёный
на integration HEAD; evidence полный; GO/NO-GO отчёт владельцу.
