# Experience 4.0 — PHASE_B_HANDOFF (Session 08, integrator)

**Integration branch:** `integration/experience4`
**Integration HEAD (code):** `3148c2ad86552703b36415d55194c9fffc498198`
(поверх — только test-expectation + этот документ; точный HEAD ветки:
`git rev-parse integration/experience4`)
**Production baseline:** `abe1509c92fbcec0a3097a42637c22647266b616`
(`feat/classic-riz3-cv2`). **No merges to production were made.**

Этот документ — единая точка входа для SESSION 05/06/07. Все
фундаментальные компоненты уже в integration: renderer, capability
resolver, bindings store, feature flags, persistent-view правила.
Сессии 05/06/07 могут стартовать параллельно, не перепроектируя их.

---

## 1. Что интегрировано (порядок коммитов)

| # | Коммит | Содержание |
|---|--------|-----------|
| 1 | `413a8195` | Session 00 coordinator docs (PR #78 content, без CI-коммита) |
| 2 | `b1cb1d53` | Session 01: `services/capabilities.py`, `services/binding_diagnostics.py` + отчёты |
| 3 | `ab7cc358` | Session 02: permissions audit docs (`permissions_findings.md` и др.) |
| 4 | `efe1b539` | Session 03: layout plan + manifest (PR #81, docs-only) |
| 5 | `b71b66dc` | Session 04 Foundation: response renderer C-1..C-5, F-1..F-6 |
| 6 | `8d710e78` | Feature flags `feature.*_enabled` в `settings_registry.py` (default OFF) |
| 7 | `7c3a35ef` | Session 04 Migration: player-facing responses → renderer (31 сценарий) |
| 8 | `517bc7f7` | **P0-01**: team membership — PG-authoritative reads |
| 9 | `16a1e854` | **P0**: daily bonus — атомарная PG-транзакция |
| 10 | `f5663e35` + `3148c2ad` | **P0**: permissions remediation (F-02/F-03/F-05/F-07/F-08) |

Foundation-коммиты migration-ветки дедуплицированы при merge —
дубликатов нет (`git log` подтверждает).

---

## 2. Renderer API v1 (стабильный контракт)

Файл: `services/response_renderer.py`. Контракты C-1..C-5, F-1..F-6
из `docs/experience4/UI_CONTRACT.md` реализованы и покрыты тестами
`tests/test_response_renderer.py` (serialization fixtures, flag-off,
deactivated, restart recovery).

### Ключевые типы

```python
RenderResult(view, ephemeral, allowed_mentions, flags, hints)
UiAction(label, custom_id, url, style, disabled, requires,
         confirm, reason)
UiError(code, text, severity, retryable, admin_hint)
```

### Функции

- `render_result(*, title, body, kind, fields, actions, footer,
  ephemeral, capabilities, timeout, accent) -> RenderResult`
  — сборка CV2-карточки через `utils/design` примитивы.
  `kind`: `success|error|warning|info|neutral`.
- `error_result(UiError, ...)` / `deactivated_result(feature_key)`.
- `respond(interaction, result)` — корректная отправка с учётом
  уже сделанного defer (response → followup).
- `actions_to_rows(actions, capabilities=...)` — `UiAction.requires`
  сверяется с capabilities; недоступное действие → disabled +
  причина в `hints` (не скрывается молча).
- `capabilities_for(guild_id)` — обёртка над capability resolver.
- `panel_enabled(guild_id, feature_key, allowed_guild_ids=None)` —
  **fail-closed**: незарегистрированный/недоступный флаг → False.
- `ensure_panel_enabled(interaction, feature_key, mode="ephemeral"|
  "edit") -> bool` — авторитетная проверка в КАЖДОМ callback;
  при False отправляет deactivated-ответ (edit-mode для публичных
  карточек, F-4).
- `serialize_layout_view` / `serialize_result` — JSON-stable dict
  для golden-fixtures.
- `md_escape`, `safe_label` — экранирование пользовательского текста.

Полный пример использования — `docs/experience4/renderer_handoff.md` §2.

---

## 3. Capability resolver API

Файл: `services/capabilities.py` (Session 01).

- `resolve_capabilities(guild_id: int | None) -> frozenset[str]` —
  единый resolver: env-флаги + feature flags + guild allowlist.
- `registered_capabilities() -> frozenset[str]`.
- `diagnose_capabilities(guild_id) -> CapabilitiesDiagnostics` —
  owner-only диагностика (какой источник что дал).
- `capability_status_map(...)`.

`UiAction.requires` принимает capability-ключи из этого множества.

---

## 4. Feature flags (зарегистрированы, default OFF)

В `services/settings_registry.py` (коммит `8d710e78`):

| Ключ | Назначение | Consumer |
|------|-----------|----------|
| `feature.tournament_hub_enabled` | Tournament Hub (Session 05) | `FLAG_TOURNAMENT_HUB` в response_renderer |
| `feature.player_hub_enabled` | Player Hub (Session 06) | `FLAG_PLAYER_HUB` |
| `feature.info_panel_enabled` | Info Hub (Session 07) | `FLAG_INFO_PANEL` |

Все три уже имеют реальных consumers через `panel_enabled()` /
`ensure_panel_enabled()` — до регистрации resolver fail-closed.
**Не создавать новых `feature.*` ключей без SettingDef и consumer.**

---

## 5. Message bindings API

Файл: `storage/ui_bindings_store.py` — `ui_bindings_store`.

- Backend: `bot_settings` JSON (ключ `ui_bindings`), per-guild lock,
  memory+file fallback при DB-сбое; **не** per-process lock как
  единственная гарантия — PG — авторитет, fallback только для
  чтения/диагностики.
- `upsert(guild_id, kind, channel_id, message_id, payload)` —
  привязка сообщения к панели; `version` per kind для stale-check.
- `get(guild_id, kind)`, `latest(guild_id, kind)`,
  `get_by_message(guild_id, kind, message_id)`,
  `current_version(guild_id, kind)`, `remove(...)`.
- Stale message binding: сравнивать `current_version` с версией,
  записанной при публикации; чужой/старый message_id → reject.
- `services/binding_diagnostics.py` — owner-only диагностика
  расхождений bindings ↔ реальных сообщений.

---

## 6. Правила регистрации persistent views

- `custom_id` — ТОЛЬКО через `utils/design/custom_ids.build_custom_id`
  (≤100 chars); namespaces: `hub:`/`phub:`/`info:`/`cfg:` для новых
  панелей. Парсинг — `parse_custom_id`/`is_managed_custom_id`.
- Каждый callback обязан: (a) guild-binding проверку
  (`interaction.guild_id` против guild из custom_id/контекста),
  (b) `ensure_panel_enabled` или эквивалентный capability/perm
  recheck — **права перепроверяются на момент нажатия**, отзыв
  роли после публикации панели должен блокировать действие.
- DynamicItem-шаблоны регистрируются один раз в `setup_hook`
  (образец: `RoomCardTemplateView`, `BrRoomTemplateView`).
- Пример после P0-фиксов: `services/room_publisher.py::RoomIdBtn`,
  `views/setup_view.py::LimitToggleButton` — обязательный минимум
  guild+channel binding + authorisation recheck.

---

## 7. File ownership (для 05/06/07)

См. `docs/experience4/OWNERSHIP.md` + `SHARED_FILES.md`. Кратко:

- **Session 05** (Tournament Hub): `views/tournament_hub*`,
  read-модели поверх `storage/team_store`, `tournament_*`,
  `br_store`, `mm_search_store`. НЕ менять `storage/json_store`
  write-path.
- **Session 06** (Player Hub): `views/player_hub*`, `views/profile_view.py`
  (Profile 3.0 — не ломать), squad services read-only.
- **Session 07** (Welcome/Info): `services/info_renderer.py`,
  `cogs/info.py`, `views/help_view.py`, `services/welcome_card.py`
  (только CV2-визуал, `welcome_enabled` не трогать).
- **Shared files** (`bot.py`, `groups.py`, `settings_registry.py`,
  `storage/db.py`) — только через patch requests Session 08.
  В integration уже применён PR-04-1 (feature flags).

---

## 8. Panel channels (предложение, требует owner-решения)

Layout plan SESSION 03 (`docs/experience4/layout_plan.md`,
manifest `layout_manifest.json`, 65 объектов) — **не применён** к
Discord. Предлагаемые каналы для новых панелей:

- **Tournament Hub** — отдельный read-only/info канал либо
  закреплённая панель в существующем турнирном канале (решение
  владельца; MM-каналы остаются скрытыми).
- **Player Hub** — личный ephemeral-ответ или закреп в профиле/
  витрине; не публичный канал.
- **Info Hub** — существующий info/help канал.

Все publish-операции в Discord — только после отдельного разрешения
(RELEASE_GATES, STAGING_VERIFICATION).

---

## 9. Открытые дефекты и OWNER DECISIONS

### Подтверждённые и исправленные (P0)

- **P0-01 team membership** (`517bc7f7`): PG — авторитетный источник;
  `team_store.get_membership/resolve_by_name` (async, PG);
  все call-sites конвертированы; `_audit_legacy_teams` включает
  конфликты в отчёт; owner-only диагностика конфликтов в
  team admin panel; автоматического удаления конфликтов нет.
  Тесты: `tests/test_team_membership_consistency_pg.py` — 11 PG-тестов.
- **P0 daily atomicity** (`16a1e854`): `storage/daily_bonus.py` —
  один PG-транзакция (SELECT FOR UPDATE `bonus_cooldowns` →
  streak+reward+`add_balance`+INSERT cooldown атомарно); per-user
  asyncio.Lock убран — PG авторитетен межпроцессно; публичность
  ответа сохранена. Тесты: `tests/test_daily_bonus_pg.py` — 5 PG-тестов.
- **Permissions remediation** (`f5663e35`, `3148c2ad`):
  - `/admin delete_thread` — authz ДО `clear_user_games` (F-02);
  - Control Center guild isolation fail-closed для `guild_id=0`
    (F-05: ops_api, settings_api, admin_modules, players_api);
  - `admin_actions` — bot-side guild allowlist + перепроверка
    actor в Discord для guild-scoped действий, admin-право для
    деструктивных (F-07);
  - `RoomIdBtn`/`RoomDataButton` — guild+channel binding,
    participant/admin check для ID приватных комнат (F-03);
    **BR password/ID политика не менялась** (by design);
  - `LimitToggleButton`, `circle_callback`, `HistoryView` nav —
    recheck прав (F-08). `matches_view`/`organizer_view` уже имели
    `can_manage_*`/`_can_manage` rechecks после migration.

### OWNER DECISION REQUIRED (не исправлено — требует решения)

- **F-01**: 12 ролей с `administrator` — CONFIG-RISK; нужно решение
  владельца по member-assignments (неизвестна политика).
- **F-03 остаток**: `RoomIdBtn` теперь требует participant/admin;
  BR Room System 2.0 публично публикует пароль/время старта —
  политика сохранена по требованию задачи.
- **F-04**: `/vacs` публичный список VAC с причинами — VULN P1;
  приватность требует согласования (не менялось).
- **F-21..F-25**: прочие findings — см. `permissions_findings.md`.
- **TempVoice**: операции BLOCKED до подтверждённой совместимости.
- **PR #74/#75**: статус не проверялся в этой сессии — требуется
  решение владельца (OPEN_PR_DISPOSITION).
- **`мусорка` channel naming** и guild ACL вопросы — из layout plan.

### Известные ограничения

- Два теста обновлены под новую (исправленную) семантику:
  `test_id_button_returns_room_id` (mock interaction с guild binding),
  `test_settings_scoped_gid` (403 вместо silent-scope). Оба падения
  были на старом коде до фикса тестов; production-код не менялся
  после прогона suite.
- Live Discord / staging — NOT RUN (нет разрешения).
- Per-process locks не являются гарантией атомарности — для новых
  мутаций требовать PG-транзакции (как `daily_bonus.py`).

---

## 10. Тесты и CI

- Локальный полный `pytest tests/`: **2654 passed, 7 skipped,
  2 failed** → оба failure исправлены обновлением тестов под
  fail-closed семантику; повторный прогон затронутых файлов —
  23 passed. Skipped: PG-зависимые тесты без локального PG +
  env-gated (см. отчёт прогона).
- PG-тесты (pgserver, синтетические данные): team membership 11,
  daily bonus 5, squad/team regression 192 — все passed.
- CI (4 jobs: python-and-postgres, panel-build, docker-smoke,
  docker-build) — проверяется на push integration HEAD; статус
  фиксируется в финальном отчёте Session 08.

---

## 11. GO/NO-GO для SESSION 05/06/07

**GO** — при условии:

1. Работа только в `integration/experience4` (или ветках от него).
2. Все новые панели — через renderer + `ensure_panel_enabled` +
   capability checks; feature flags уже зарегистрированы.
3. Persistent views — по правилам §6; guild-binding обязателен.
4. Никаких мутаций вне собственных файлов; shared files — через
   patch request.
5. PG — авторитет для membership/economy; per-process locks
   недостаточны.
