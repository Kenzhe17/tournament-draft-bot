# Experience 4.0 — Permissions Matrix (Session 02)

Дата: 2026-12-01. Ветка `feat/exp4-02-permissions-audit`,
base `integration/experience4` @ `2a41d63e`.
Snapshot: `riz3-server-audit-1196165488565289012.json` (guild
`1196165488565289012`, 1893 members, 49 ролей, 65 объектов,
9 категорий; member assignments НЕ входят в snapshot → UNKNOWN).

Легенда: ✅ проверено в коде; ⚠️ частично/gap; ❌ отсутствует;
UNKNOWN — нельзя подтвердить без member data.

---

## 1. Модель авторизации в коде

| Слой | Механизм | Файл |
|------|----------|------|
| Discord role perms | `administrator`, `manage_*` | snapshot roles |
| Channel overwrites | @everyone deny + role/member allow | snapshot channels |
| Staff check | `is_admin_check`/`is_org_check` = owner / BOT_OWNER_ID / ADMIN_USER_IDS / Discord admin / ORG-роли | `utils/permissions.py:66-105` |
| Per-tournament | `can_manage_tournament`/`can_manage_channel_tournament` (organizer binding) | `utils/permissions.py:110-186` |
| BR | `can_manage_br` recheck per callback | `views/br_view.py:51-76` |
| Moderation | `moderation_service.require(level)` + `check_target` | `services/moderation_service.py:50-78` |
| Panel | OAuth2 + HMAC session + RBAC (`owner/admin/moderator/organizer/viewer`) + per-key setting perms | `control_center/rbac.py`, `auth.py` |
| Bot-side actions | `admin_action_requests` rows → handlers, БЕЗ re-auth актора | `services/admin_actions.py:183-218` |

Ключевой принцип, подтверждённый аудитом: **UI не является
авторизацией** — почти все persistent views пересчитывают права
на каждый interaction; найденные исключения — F-08 в
`permissions_findings.md`.

---

## 2. Матрица «действие → требуемое право → текущая проверка → пробел»

### 2.1 Slash/prefix команды (cogs)

| Действие | Команда | Требуемое | Проверка | Статус |
|----------|---------|-----------|----------|--------|
| Удалить тред | `/admin delete_thread` | staff/org/owner треда | **нет** | ❌ F-02 |
| Список VAC | `/vacs` | staff | **нет**, публичный reason | ❌ F-04 |
| Выдать VAC | `/vac` | admin+Discord administrator | `is_admin_check` + `administrator` | ✅ (но confirmation публичный — F-04) |
| Снять VAC | `/unvac` | то же | то же | ✅ (confirmation публичный) |
| Модерация | `/mod *` | level 1-3 | `ms.require` + `check_target` | ✅ |
| Server audit | `/admin server_audit` | Discord administrator + owner/guild | `default_permissions` + in-body | ✅ |
| Voice Control | `/voice`, `/voice_emergency` | owner/admin (`require_access`) per-interaction | ✅ |
| Access rotate | `/admin access_*` | `_is_server_admin` + recheck на confirm | ✅ |
| BR create/delete | `/br *` | `can_manage_br` in-body | ✅ |
| BR test cmds | `/br test*` | `_br_test_actor_ok` | ✅ |
| CashCup admin | `/cashcup create/panel/start/payout/…` | `ms.is_admin` | ✅ |
| CashCup участник | checkin/result/swap/… | membership в lineup | `_member_check` | ✅ |
| Ultimatum create/delete/fix | `/ultimatum *` | `is_org` | ✅ + recheck в dispatcher'ах |
| MM freechannel/delete/test | `/mm *` | Discord administrator | `has_permissions` | ✅ |
| MM queue join/leave | кнопки панели | VAC/tag/tournament валидность | `handle_queue_join` L1283+ | ✅ |
| Team admin panel | `/team admin` | `is_admin_check` | ✅ |
| Team delete | `/team delete` | captain | in-body | ✅ |
| Org role reset | кнопки `org_role_view` | owner/admin/MANAGER_ROLE_ID | `_can_reset` per-click | ✅ |
| Org role take/release | self-service | 'Доступ' role + own slot | per-click + audit | ✅ |
| Banner admin | preview/leaderboard/update | `is_bot_owner`/`is_admin` | ✅ |
| Card repair | scan/repair | `is_bot_owner` | ✅ |
| Isolate on/off | `/admin isolate` | owner-only, snapshot/restore, skip MM pool | ✅ |
| Server off | `/server off` | BOT_OWNER_ID in-body | ✅ |
| Info admin | `/info *` admin cmds | `is_admin` | ✅ |
| Emoji id | `/getemojiid` | Discord administrator | `default_permissions` | ✅ |
| Minigame stats | admin cmds | administrator + in-body | ✅ |
| Forcedrop | `/admin forcedrop` | `is_bot_owner` | ✅ |
| Player cmds ( elo/profile/history/gift/pay/marry/birthdays/daily/top/help/booyah/blackjack/rob/…) | user-facing | — (by design) | n/a | ✅ |
| `!elo`-подобные prefix с app-check | — | — | не найдено живых случаев | ✅ (F-13 снят) |

### 2.2 Views / callbacks (persistent + ephemeral)

| Поверхность | Authz-модель | Пробел |
|-------------|--------------|--------|
| `br_results_view` | guild+channel+tid+phase+`player_allowed` per-click | ✅ |
| `br_rooms.BrRoomIdBtn` | guild+channel+publication+message+phase+participant | ✅ эталон |
| `tournament_audit_view` | `_can_view` per-interaction | ✅ |
| `mm_match_view` | captain/org per-callback, DB-authoritative finalize | ⚠️ stale `self.tournament` snapshot (minor) |
| `matches_view` result flow | `can_manage_*` fresh-check per click | ⚠️ F-08 admin-stats chain |
| `setup_view` | `can_manage_channel_tournament` почти везде | ⚠️ F-08 LimitToggle/circle_callback |
| `organizer_view` | `_can_manage` на кнопках | ⚠️ F-08 Add/Transfer selects |
| `team_panel/squad_panels/team_create/team_recruit` | captain/invitee per-click | ✅ |
| `games_view`/`blackjack_view` | `interaction_check`→invoker user_id | ✅ |
| `shop2_view` | `_is_admin` per admin interaction | ✅ |
| `access_panel` | panel binding channel+message+state per-click | ✅ эталон |
| `access_academy.AccessDmView` | DM-context, orgpanel URL от guild_id | ✅ |
| `room_publisher.RoomIdBtn` | **нет** participant/guild/message check | ❌ F-03 |
| `room_view.RoomDataButton` | `_user_matches` participant | ⚠️ нет guild-id compare |
| `profile_view.ProfileStatsButton` | guild.id==gid; публичные данные by design | ✅ |
| `leaderboard_view` | author_id check (None → skip) | ⚠️ F-23 |
| `history_view` page buttons | нет author-check | ⚠️ F-08 |
| `bet_views.view_bets` | публичные данные ставок by design | ⚠️ F-24 info |
| `kd_input_view` | legacy, checks отсутствуют | ⚠️ F-08 — проверить подключение |
| `betting_view` | dead code, custom_id коллизия | ❌ F-16 |
| `ultimatum_view`+`cogs/ultimatum` dispatchers | participant/org recheck | ✅ |
| `mod_panel` | `_must` per callback | ✅ |
| `team_admin_view` | `is_admin_check` | ✅ |
| `help_view`/`match_announcer` | публичная инфо | ✅ |

### 2.3 Control Center API (все routers)

| Endpoint-группа | Perm | Пробелы |
|-----------------|------|---------|
| `/api/health` | **none** | F-18 env-имена+DB status |
| `/api/docs`, `/openapi.json` | **none** | F-18 карта API |
| `/api/me`, `/api/dashboard` | current_user / panel.view | dashboard `extra` blobs — проверить содержимое |
| `/api/settings` GET | settings.view | F-06 все значения без per-key perm |
| `/api/settings` PUT/rollback | settings.manage + per-key + CSRF | ✅ + optimistic locking |
| `/api/settings/{key}/history` | settings.view | F-06 |
| `/api/shop/*` | owner-only (BOT_OWNER_ID) + guild bind | ✅ самый строгий |
| `/api/games/minigames` GET | settings.view | F-22-ish betting params |
| `/api/games/minigames` PUT | games.manage + CSRF | ✅ (admin-only bundle) |
| `/api/audit`, `/api/actions/{id}` | audit.view | F-05 guild_id=0 bypass |
| `/api/actions` POST | actions.execute + `_action_perm` | F-05, F-21 default allow, F-07 no bot re-auth |
| `/api/players/*` | panel.view | F-06 PII/financials |
| `/api/admin/snapshot`, templates | panel.view / design.manage | F-06 reads |
| `/api/admin/economy/*` | panel.view | F-06 balances/grants |
| `/api/admin/moderation/vac/*` | panel.view | F-06 VAC history |
| `/api/admin/moderation/cases|reports` | panel.view | F-06 reporter PII |
| `/api/blackjack/disputed*` | audit.view read; mutate = `economy.finance` (owner-only de facto) | ✅ строгость |
| `/api/event-content/*` reads | owner-only (`_require_owner`) | ✅ |
| `/api/event-content/{game}/state` | settings.view | F-22 нет guild scoping |

### 2.4 Discord ACL (snapshot → effective view)

Полная таблица — в `least_privilege_plan.md` §channels. Сводка
«кто что видит» (read_messages; connect для voice отдельно):

| Канал/категория | @everyone | +доступ орг | +ORG-N | +без-руин | +voice-космет. роли | +admin-роль | member-overwrite |
|---|---|---|---|---|---|---|---|
| Welcome/MAIN (инфо, новости, роли, репутация, уведомления, файлы, чат, мини-игры, хайлайты, музыка, мусорка, скрины-форум, доступ-ротация) | V | V | V | V | V | V | V |
| `└🔑︱id-пароль` | **V** | V | V | V | V | V | V |
| `⚙️・настроить` | V | V | V | V | V | V | V |
| Temp voice (q, хиджи, wizard, Www, asq, nt, Minecraft, Спатьки, Перекинуть, Создать) | V(view), connect varies | V | V | V | V | V | V |
| `Only k<3` | V(view), connect=H | V | V | V | V | V | member-only connect |
| `👑 Say` / `🎀 Girls` / `⚔️ r!z3` | H | H | H | H | V (своя роль + `឵឵`) | V | member allowlist |
| `├🔒・доступ` | H | **V** | H | H | H | V | V(member) |
| `├📊・логи` (=TOURNAMENT_AUDIT_CHANNEL_ID) | H | **V** | H | H | H | V | H |
| `├🏅・без-руин` | H | H | H | **V** | H | V | H |
| `├🎯︱4v4-0N` | V | V | V(+ redundantly) | V | V | V | V |
| `├👑・составы`, `├🔑・данные-cup/ульт`, `старые-скрины`, `тест*`, `├🕐・4x4`, `├🏆・скрины`, `├🟣・ranked-cs-1/2` (MM pool), все AUDIT-логи, `приват-админ` | H | H | H | H | H | **V** | H |

Примечания:
- `H` = deny @everyone без role/member allow → видят только
  administrator-обход (12 ролей F-01) и guild owner.
- `мьют` role: deny send/speak/connect на всех каналах, allow read —
  корректная модель mute; на новых каналах overwrite надо
  копировать (MM pool `resting_overwrites` — проверить в коде).
- Категории `🔒 PRIVATE`, `📝AUDIT`, `💤 AFK`, `🎧 VOICES` сами
  deny @everyone; дети имеют свои overwrites — наследование не
  используется (permissions_synced=false везде, но у каждого
  канала explicit overwrites).

---

## 3. Persona matrix (сводка)

| Персона | Discord ACL | Приложение |
|---------|-------------|------------|
| Newcomer (только @everyone) | public каналы; НЕ видит private/MM/AUDIT/id-ролей; может читать `id-пароль` (!) | user-команды; MM queue join после валидации |
| Verified member | = newcomer (verified-роли с perms нет) | + профиль/магазин/команды |
| Muted (`мьют`) | read-only везде, нет voice | app-level VAC/mute отдельно |
| VAC-ограниченный | Discord ACL не меняется | `check_vac` fail-closed блокирует participation |
| Участник CS/BR/CashCup/Ultimatum | публичные турнирные каналы | membership-checks per flow |
| Капитан | +captain powers в team/mm | `is_captain` per-click |
| Organizer канала (ORG-1..3, `доступ орг`) | `доступ орг`: +2 канала; ORG-N: только свои 4v4 (избыточно) | `is_org` = tournament/org powers БЕЗ Discord-видимости логов → F-09 |
| Admin (Discord administrator) | **всё** | staff команды |
| Owner (BOT_OWNER_ID/guild owner) | всё + bypass panel scoping | всё |
| Bots | UNKNOWN (не в snapshot); `Bots` role не используется | bot perms — review needed F-10 |
| Multi-role конфликт (admin-role + `мьют`) | administrator bypass → mute overwrite НЕ действует на view, но voice_control/mute может отдельным механизмом | ⚠️ проверить: держатель admin-роли + мьют — мьют обходится? |

**Критично:** Discord `administrator` обходит ВСЕ overwrites,
включая `мьют` deny — участник с admin-ролью фактически не
«замучен» на уровне каналов (app-level ограничения — отдельно).

---

## 4. Приёмочные проверки (acceptance tests)

Все live-проверки — **NOT RUN** (нет разрешения; staging stale,
нужен owner deploy). Выполнено локально: синтетическая ACL-модель
поверх snapshot (скрипт, не коммитился), полное чтение кода.

| Проверка | Статус |
|----------|--------|
| Effective ACL таблица для synthetic personas | ✅ DONE (модель выше) |
| Discord role-permission bypass и иерархия | ✅ подтверждено: administrator видит всё private |
| Cross-guild custom_id | ✅ в основном закрыто (gid в custom_id + store lookups); слабые места F-08/room_view |
| Forged custom_id | ✅ custom_id не дают подделать чужой guild — store keyed by gid:cid:tid |
| Stale participant after removal | ⚠️ F-08 ephemeral-as-authz; tournament_audit/mm финализируют через DB recheck |
| Private links | ⚠️ F-03 room credentials public |
| Bot missing permissions | ⚠️ role_manager silent-False F-14; иерархия проверяется в voice_control |
| Missing role / role revoked after click | ⚠️ F-08; в основном recheck per-click |
| `/vac`, `/unvac`, BR all-admin, owner-only cmds, Voice Control | ✅ регрессий не найдено; /vacs — F-04 |
| Production mutations | ✅ отсутствуют — только чтение |

## 5. Ограничения аудита

- Member role assignments, темы/threads, история сообщений,
  onboarding-настройки, runtime DB settings — вне snapshot →
  все выводы об effective per-user ACL носят условный характер.
- Оверрайды интерпретированы как allow(true)/deny(false) по
  `read_messages`/`connect`/`send_messages`; точная семантика
  allow-vs-neutral для прочих permissions не критична для вывода.
- `Railway Agent`, боты, сторонние интеграции (temp-voice,
  role-bot для `․`-ролей) — UNKNOWN.
- Код Control Center аудирован по `integration/experience4`
  (идентичен `abe1509c`); panel frontend (`panel/`) не проверен.
