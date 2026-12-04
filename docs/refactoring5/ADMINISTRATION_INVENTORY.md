# SESSION 19 — Administration Inventory

База: `integration/social-experience5 @ 1fef4022` (Wave III freeze).
Ветка: `feat/social5-19-administration`.

Инвентаризация существующих административных поверхностей перед
внедрением Administration Hub. Ничего не дублируется и не
переписывается — Hub только читает authoritative-источники.

## 1. Discord-поверхности (bot-side)

### 1.1 Slash-команды `/admin` (cogs/groups.py → admin_group)

| Команда | Файл | AuthZ | Назначение |
|---|---|---|---|
| `/admin edit` | cogs/tournament.py | can_manage_tournament | ELO/монеты игрока в турнире |
| `/admin fix_userid` | cogs/tournament.py | admin | Исправить user_id игрока |
| `/admin fix` | cogs/tournament.py | admin | Сброс статистики ботов cap1/cap2 |
| `/admin debug_emoji` | cogs/tournament.py | admin | Диагностика эмодзи |
| `/admin reset` | cogs/tournament.py | BOT_OWNER_ID | Сброс статистики игрока |
| `/admin resetprogress` | cogs/tournament.py | BOT_OWNER_ID | Сброс прогресса всех |
| `/admin isolate` | cogs/isolate.py | admin | Экстренная изоляция сервера |
| `/admin delete_thread` | cogs/thread.py | admin | Удаление игрового треда |
| `/admin forcedrop` | cogs/coin_drop.py | BOT_OWNER_ID | Принудительное событие |
| `/admin access_status` | cogs/access.py | `_require_admin` (server admin only) | Access Academy статус |
| `/admin access_rotate` | cogs/access.py | server admin | Ручная ротация доступа |
| `/admin access_exempt` | cogs/access.py | server admin | Временная защита от ротации |
| `/admin server_audit` | cogs/server_audit.py | administrator + `audit_allowed` | Экспорт структуры в JSON |
| `/admin hub` | **cogs/admin_hub.py (NEW)** | is_admin + tier | **Admin Hub (SESSION 19)** |

### 1.2 Прочие административные команды

| Команда/группа | Файл | AuthZ |
|---|---|---|
| `/vac`, `/unvac` | cogs/vac.py | is_admin_check + Administrator |
| `/cardrepair scan|repair` | cogs/card_repair.py | BOT_OWNER_ID |
| `/server off` | cogs/bot_settings.py | BOT_OWNER_ID |
| `/banner preview|update|status|leaderboard|style|auto` | cogs/banner_admin.py | admin |
| `/voice` | cogs/voice_control.py | BOT_OWNER_ID (публикация); операции — по VC-правам |
| `/voice_emergency` | cogs/voice_control.py | BOT_OWNER_ID |
| `/team admin` | cogs/team.py | team admin |
| `/cashcup create|panel`, тестовые | cogs/cashcup*.py | organizer / ADMIN |
| `/br create|delete|test_*` | cogs/br.py | organizer / admin (BR admin access — frozen) |
| `/ultimatum*` | cogs/ultimatum.py | organizer |
| `/info publish|update|status|validate|panel` | cogs/info.py | is_admin |
| tournament organizer-команды | cogs/tournament.py | can_manage_tournament (organizer_id, organizer_store, ORG_ROLE_MAP, is_org_check) |

### 1.3 Persistent views / панели

| Панель | Kind (ui_bindings) | Файл | Примечание |
|---|---|---|---|
| Info Hub | `info_panel` | services/info_panel.py | feature.info_panel_enabled, CAS-протокол |
| Squad Hub | `squad_hub` | services/squad_service.py | Wave III contracts (nonce, orphan rejection) |
| **Admin Hub** | `admin_hub` | views/admin_hub_view.py | **NEW** — neutral public card + `ahub:pick` select |
| Voice Control Center | — (voice_control_store.panel) | services/voice_control.py | owner-opened, dynamic dashboard |
| Access panel | — | views/access_panel.py | закреплённый канал ACCESS_ROTATION_CHANNEL_ID |
| Tournament/BR/Ultimatum cards | tournament.card_repair / ult2 repair_state | services/message_repair.py | repair-intent протокол |

## 2. Control Center (FastAPI, control_center/)

Отдельный процесс; мутации — через `admin_action_requests` →
bot-side `services/admin_actions.py` handlers.

### 2.1 Роутеры

| Роутер | Префикс | Основное |
|---|---|---|
| system_api | /api/system | health, me, dashboard |
| settings_api | /api/settings | реестр, values, history, rollback |
| admin_modules | /api/admin | snapshot, economy reads, VAC reads, templates |
| ops_api | /api/ops | audit log, POST /actions, action status |
| players_api | /api/players | search, leaderboard, player detail |
| games_api | /api/games | minigames list/put |
| shop_api | /api/shop | items CRUD, hide/show |
| event_content_api | /api/event-content | каталоги word/krokodil/history |
| blackjack_api | /api/blackjack | disputed rounds, recheck/resync/resolve/compensate |

### 2.2 RBAC (control_center/rbac.py)

- owner → `*`; admin → все модульные разрешения КРОМЕ
  `rbac.manage` и `economy.finance`; moderator/organizer/viewer —
  по грантам `admin_role_permissions`.
- Guild-scoping: `_gid()` в admin_modules — owner любой guild,
  остальные только свой (F-05).
- CSRF: `verify_csrf` на мутациях; `require_perm` на каждом роуте.

### 2.3 Bot-side action handlers (services/admin_actions.py)

`settings.notify`, `shop.resync_catalog`, `games.resync`,
`service.ping`, `vac.issue`, `vac.revoke`, `economy.adjust`,
`tournament.cancel`, `tournament.set_registration`,
`player.adjust_elo`, `design.publish`,
`moderation.case_status`, `moderation.report_action`.

Defense-in-depth `_verify_actor`: guild allowlist + membership +
`is_admin_check` для `_ADMIN_ACTIONS` — перепроверка прав на
момент исполнения (F-07).

## 3. Authoritative services (переиспользованы Hub'ом)

| Данные | Сервис/Store |
|---|---|
| VAC | services/vac_service.py → storage/vac_store.py |
| Снапшот турниров | services/admin_snapshots.py → json_store + vac |
| Shop-операции | storage/shop_purchase_ops_store.py (`purchase_ops_store`) |
| Резервы предметов | storage/item_reservations.py |
| Финансовый аудит | storage/admin_config_store.py (`admin_audit_log`) |
| Мини-игры | storage/minigame_store.py + storage/games_config.py |
| События | storage/event_store.py |
| Whoami | storage/whoami_catalog.py |
| Voice Control | storage/voice_control_store.py + config.VOICE_CONTROL_ENABLED |
| UI bindings | storage/ui_bindings_store.py |
| Repair-интенты | models/tournament.card_repair (JsonStore) + ultimatum/store.repair_state |
| Настройки | services/settings_service.py + settings_registry.py |
| Service status | admin_config_store.list_service_status / report_service_status |
| Привязки каналов/ролей | services/binding_diagnostics.py (BINDING_SPECS) |
| Аудит панели | admin_config_store.insert_audit / list_audit |

## 4. Permissions / роли

- **Discord-уровень** (utils/permissions.py):
  `is_admin_check` = administrator | BOT_OWNER_ID | ADMIN_USER_IDS |
  роль `org` | ORG-1/2/3. `is_org_check` — то же множество
  (организаторы приравнены к admin для org-операций).
  `can_manage_tournament` — + organizer_id, organizer_store,
  ORG_ROLE_MAP per-channel.
  `is_bot_owner` — только BOT_OWNER_ID.
- **Hub tier** (services/admin_hub.py::resolve_tier):
  owner (BOT_OWNER_ID) > admin (guild owner | administrator |
  ADMIN_USER_IDS) > organizer (org-роли) > none. Fail-closed.
- **Панель RBAC** — отдельная модель, НЕ переиспользует
  is_admin/is_org_check (организаторы панели ≠ организаторы Discord).

## 5. Audit механизмы

- `admin_audit_log` (PG): settings changes, action requests,
  economy.adjust — insert_audit/list_audit.
- `admin_action_requests`: очередь мутаций бот↔панель.
- `admin_service_status`: heartbeat + bot_state snapshot.
- `tournament_audit_store`, `voice_control_store.events`,
  `rep_log`, `MOD_LOG_CHANNEL_ID` — доменные логи.
- **NEW**: `admin_hub.*` actions в admin_audit_log —
  access_denied / section_denied / view (best-effort).

## 6. Дубликаты / устаревшие интерфейсы

- `/server off` (bot_settings.py) пишет settings.json + settings_service —
  legacy-путь, оставлен (welcome/coin_drop флаги); не дублирует Hub.
- `BR_DATA_CHANNEL_ID`, `ULT_ROLE_ID`, `MUTE_ROLE_ID`,
  `VOICE_CONTROL_ALLOWED_ROLE_IDS` — dead bindings
  (binding_diagnostics classification="dead") — кандидаты на
  решение владельца, НЕ удалены в этой сессии.
- `admin_snapshots` ключ `matchmaking` — legacy-совместимость
  (MM удалён), всегда {}.
- Economy Center (см. §8) — НЕ влит; риск дублирования ledger —
  отдельное решение владельца.

## 7. Отсутствующие возможности (не реализованы — by design)

- Прямой просмотр баланса игрока из Discord Hub (только счётчики;
  per-player — Control Center `/api/admin/economy/player/{id}` с
  economy.manage).
- Мутации из Hub отсутствуют полностью — все действия через
  существующие команды/панель.
- Channel routing (#общение/#моменты/…) — SESSION 21.
- Quiz Time — отдельный проект, в Hub не включён.

## 8. Economy Control Center — compatibility report

Ветка `origin/econ/control-center` (коммиты ace5c5e0…b164211e,
~33k строк diff к integration-ветке) содержит:

- `services/economy_reports.py`, `services/game_sessions.py`,
  `storage/economy_cases.py`, расширенный `storage/economy_ledger.py`,
  `storage/whoami_catalog.py`/`whoami_store.py` (Whoami 2.0),
  изменённые `user_balance_store`, `user_bank_store`, `bet_store`,
  `blackjack_store`, `shop_purchase_ops_store`, `db.py`;
- тесты `test_economy_center_pg.py`, `test_economy_ledger_pg.py`,
  `test_atomic_ledger_pg.py`, `test_bank_rob_atomic_pg.py`,
  `test_game_sessions*.py`, `test_whoami_v2.py`.

**Статус:** ветка форкнута ДО Wave II/III и содержит конкурирующие
изменения тех же store-файлов (user_balance_store +963 строк,
economy_ledger +849). Прямой merge в `integration/social-experience5`
создаст конфликты с замороженными финансовыми контрактами
(Wave II reservation contract, robbery escrow PG-only, FF revision
fencing, bet_market_state).

**Решение:** НЕ интегрировано. Требуется owner decision:
rebase econ-работы поверх Wave III freeze с регрессионным прогоном
финансовых PG-тестов, либо явный отказ. Hub спроектирован так,
чтобы позже читать economy-ledger метрики без изменения Discord-слоя.

## 9. Authoritative service per operation (сводка)

| Операция | Единственный authoritative путь |
|---|---|
| Изменение настройки | settings_service.set → admin_config_store (values+history+audit) |
| VAC issue/revoke | vac_service → vac_store |
| Отмена турнира | cogs.tournament._perform_tournament_delete / admin_actions tournament.cancel |
| Финансовая корректировка | user_balance_store.admin_adjust (op_id idempotency) + admin_finance_ops |
| Покупка/кейс/продажа/подарок | shop_purchase_service durable-ops (kind dispatch + recover_pending) |
| Card repair | services/card_repair.py + message_repair.py протоколы |
| Публикация панелей | ui_bindings_store CAS + send + bind |
| Voice-ограничения | services/voice_control.py → voice_control_store |
