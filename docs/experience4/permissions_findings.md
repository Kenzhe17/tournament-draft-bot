# Experience 4.0 — Permissions Findings (Session 02)

Дата: 2026-12-01. Ветка: `feat/exp4-02-permissions-audit`.
Base: `integration/experience4` @ `2a41d63ea3486f1f4cee5b644e7ef74d03b02268`
(код идентичен baseline `abe1509c` — diff только `.github/workflows/reconstruction.yml`).

Источники: read-only код-аудит `integration/experience4`, snapshot
`riz3-server-audit-1196165488565289012.json` (2026-12-01 12:33 UTC,
guild `1196165488565289012`). Snapshot НЕ коммитится; member role
assignments и история сообщений в нём отсутствуют — всё, что требует
этих данных, помечено UNKNOWN. Live-проверки не выполнялись (нет
разрешения, staging stale).

Классификация: **VULN** = доказанная уязвимость в коде;
**CONFIG-RISK** = риск конфигурации Discord, требующий решения
владельца; **EXCEPTION** = допустимое исключение/ by design.

---

## P0 — подтверждённые / блокирующие для GO

### F-01 — 12 ролей с `administrator`, из них 10 managed «косметических» — CONFIG-RISK (P0-условный)

**Факт (snapshot):** 12 ролей имеют `administrator`:

| pos | role_id | name | managed | perms |
|-----|---------|------|---------|-------|
| 48 | 1418740743723421757 | `''` (пустое имя) | no | 51 (все) |
| 47 | 1454531896305254614 | `឵឵` | no | administrator only |
| 46 | 1554431369117962301 | `r!z3` | yes | administrator |
| 45 | 1570049843978567722 | `r!z3 Arcade` | yes | administrator |
| 44 | 1563599235864076300 | `Xenon` | yes | administrator |
| 43 | 1563600863002501352 | `Vetox` | yes | administrator |
| 41 | 1563227889913045026 | `․ Fibra ․` | yes | administrator + 8 |
| 40 | 1556605689915248641 | `․ TempVoice ․` | yes | administrator + 15 |
| 39 | 1561677675599233038 | `․ DJ ․` | yes | administrator + 13 |
| 38 | 1269153444904702016 | `․ Juniper ․` | yes | administrator + 21 |
| 37 | 1199406266783637668 | `․ Stat ‧` | yes | administrator + 10 |
| 36 | 1562769244142440498 | `․  Wave ‧` | yes | administrator + 19 |

**Почему P0:** `administrator` игнорирует ВСЕ channel overwrites.
Держатель любой из этих ролей видит: всю категорию `🔒 PRIVATE`
(данные-cup, данные-ульти, составы, скрины, ranked-cs-1/2 = MM pool,
4x4, тест*, старые-скрины), категорию `📝AUDIT` (join/leave/boost/
ticket/mute/manage logs), `приват-админ`, может банить/кикать, менять
роли и каналы, видит `id-пароль`. Роли вида `․ Name ․` и `TempVoice`
похожи на пользовательские/интеграционные роли, которые могут
выдаваться обычным участникам.

**UNKNOWN:** snapshot не содержит member role assignments —
неизвестно, кому эти роли назначены. Если хоть один держатель —
не owner/админ, это фактический P0 (обход всего ACL).

**Expected:** least privilege — administrator только у owner-ботов.
**Actual:** 12 ролей.
**Proposal:** владелец выгружает список держателей каждой из 12 ролей
(read-only, через Discord UI или audit-log); для каждой —
кандидат на снятие `administrator` (см. least_privilege_plan.md).
Managed-роли редактируются в Discord (Server Settings → Roles);
риск: интеграция-менеджер роли может сбросить permissions —
проверить после изменения.
**Regression test plan:** synthetic persona matrix (permissions_matrix.md)
+ live-проверка на staging-guild после обновления deploy.
**Rollback:** вернуть `administrator` обратно в role permissions —
без миграций, мгновенно.

### F-02 — `/admin delete_thread` без проверки прав — VULN (P0)

**Файл:** `cogs/thread.py:29-51`. Команда привязана к `admin_group`,
но в теле нет ни `is_admin_check`, ни `is_org_check`, ни проверки
владельца треда — импорт `is_org` (L11) не используется.

**Факт:** любой участник, находящийся внутри любого треда
(включая приватные треды турниров/журнала, куда его добавили),
может выполнить `/admin delete_thread` — бот удалит тред
(`await thread.delete()`, L51) и сотрёт `clear_user_games`.

**Expected:** удаление тредов — только staff/organizer или владелец
треда. **Actual:** любой.
**Воспроизведение:** локальная модель — interaction в thread-канале,
`isinstance(interaction.channel, discord.Thread)` → True → delete.
**Proposal:** patch request для SESSION 08: добавить
`is_org_check(interaction)` (или owner-of-thread проверку через
`thread.owner_id`) до `clear_user_games`; ответ ephemeral.
**Regression tests:** member без прав → отказ; org → успех;
не-тред канал → корректный отказ (уже есть).
**Rollback:** revert одной строки проверки; поведение до фикса —
текущее.

### F-03 — Пароли/ID комнат турниров читаемы всеми участниками — CONFIG-RISK + VULN (P0-условный)

**Факт (snapshot + bindings):**
- `ROOM_DATA_CHANNEL_ID` = `BR_TEAM_CHANNEL_ID` = `└🔑︱id-пароль`
  (`1561683314480255057`), @everyone `read_messages=true`,
  `send_messages=false` — канал читают ВСЕ 1893 участника.
- `services/room_publisher.py:~120` — карточка комнаты содержит
  `password` открытым текстом.
- `services/room_publisher.py:390-408` `RoomIdBtn.callback` —
  ephemeral-ответ с `room_id` ЛЮБОМУ нажавшему: нет guild-check,
  нет participant-check, нет message-binding (в отличие от
  `BrRoomIdBtn` в `services/br_rooms.py:1880-1945`, где всё это есть).
- `services/br_rooms.py:~150-181` — BR-карточка публикует
  `Пароль: {password}` публично + пинг `BR_NOTIFY_ROLE_ID`.
- `views/room_view.py:510-540` `RoomDataButton` — participant-check
  `_user_matches` есть, но нет сравнения `interaction.guild.id` с
  gid из custom_id (defense-in-depth).

**Expected:** credentials комнаты — только участникам матча и
организаторам (как сделано в Ultimatum: пароль только в DM,
`cogs/ultimatum.py:147-160`). **Actual:** ID+пароль доступны всем
участникам сервера.
**Воспроизведение:** синтетическая модель — any member → read
`id-пароль` → видит пароль в карточке; нажимает ID → ephemeral room_id.
**Proposal:**
1. Владелец решает политику: если пароли секретны — закрыть канал
   (deny @everyone view + allow ролям участников/оргов) ИЛИ убрать
   пароль из публичной карточки (перенести за ephemeral-кнопку по
   образцу `BrRoomIdBtn`).
2. Patch request: `RoomIdBtn.callback` — добавить guild-check,
   `is_room_participant`/`can_manage_*` и message-binding
   (скопировать проверки из `BrRoomIdBtn`).
3. `RoomDataButton` — добавить `interaction.guild.id == gid`.
**Regression tests:** non-participant click → отказ; participant →
успех; stale publication → отказ; cross-guild custom_id → отказ.
**Rollback:** вернуть публичную карточку/поведение кнопки; ACL
канала откатывается одним overwrite.
**Статус:** intent неизвестен → до решения владельца считать
P0 для целей GO (RELEASE_GATES N2: обход private data path).

---

## P1 — серьёзные риски

### F-04 — `/vacs` публичный список VAC с причинами — VULN

**Файл:** `cogs/vac.py:383-418`. `/vacs` не имеет permission check;
`VacsView` рендерит `reason` каждого активного VAC
(`cogs/vac.py:74-82`), ответ публичный (не ephemeral).
`/vac` и `/unvac` confirmations тоже публичные (`cogs/vac.py:312-325`,
`368-376`) — reason уходит всему каналу.

**Expected:** moderation data — staff-only/ephemeral.
**Proposal:** patch request — `is_admin_check`/`ms.require(1)` на
`/vacs` + ephemeral; reason только в mod-log; confirmations ephemeral.
**Tests:** member → отказ; admin → ephemeral список; VAC'd user
не видит свой reason публично.

### F-05 — Control Center: обход guild-изоляции при `guild_id=0` — VULN

**Файлы:** `control_center/routers/ops_api.py:36,107`;
`control_center/routers/settings_api.py:46-52` (`_scoped_gid`);
`control_center/routers/admin_modules.py:24-28` (`_gid`).

**Факт:** «force own guild» срабатывает только `if user.guild_id`
truthy. Panel-пользователь с DB-grants, но без совпадения с
`PANEL_GUILD_ID` (`auth.py:143-151` — grants для guild 0), может
передать произвольный `guild_id` в audit/settings/economy reads и
`POST /api/actions`.

**Blast radius:** single-guild prod смягчает, но actions
(`economy.adjust`, `vac.issue`, `tournament.cancel`) исполняются
ботом без повторной проверки guild (`services/admin_actions.py:183-218`
— actor/gid берутся из row). Цепочка: grant-only panel user →
action с чужим guild_id → бот выполнит.

**Proposal:** patch request — fail-closed: `guild_id=0`/missing →
deny для non-owner; `POST /api/actions` требует валидный guild_id
из сессии, не из body.

### F-06 — Control Center: read-эндпоинты отдают sensitive data роли `viewer` — VULN

**Файлы:** `admin_modules.py:61,84` (economy balances + grant
history), `:104,114` (VAC active+history), `:189,203` (moderation
cases/reports с PII репортеров), `players_api.py:78-104` (birthday,
spouse_id, earnings, ELO history), `settings_api.py:85,112`
(ВСЕ значения настроек включая `economy.*`, `vac.*`, `discord.*` —
per-key `permission` проверяется только на запись), `games_api.py:44`
(бет-параметры).

**Expected:** чтение финансов/модерации/PII — по module permission.
**Actual:** `panel.view` (низшая роль, выдаётся при любых DB-grants).

### F-07 — `services/admin_actions.py` — нет bot-side re-verification актора — VULN

**Файл:** `services/admin_actions.py:183-218`. Бот исполняет любые
`admin_action_requests` rows: `vac.issue`, `economy.adjust`,
`tournament.cancel`, `moderation.case_status`, `design.publish` и др.
Авторизация целиком на стороне панели; bot-side проверки
`ms.is_admin`/`can_manage_*` для `actor_id` нет; `guild_allowed`
для `gid` из row не проверяется.

**Proposal:** patch request — перед handler: проверить
`guild_allowed(gid)` и re-resolve прав `actor_id` (или allowlist
actor_ids для destructive actions). Дёшево, defense-in-depth.

### F-08 — Ephemeral-as-authz: мутации без recheck при устаревших правах — VULN (P2→P1)

Большинство admin-потоков проверяют права при ОТКРЫТИИ ephemeral
сообщения, но не при сабмите/клике. Если права отозваны между
открытием и кликом — мутация пройдёт. Найденные места:

| Место | Что мутирует | Проверка при открытии |
|---|---|---|
| `views/setup_view.py:2908-2944` `LimitToggleButton` | лимиты турнира | `LimitButton` L2849 |
| `views/setup_view.py:1511-1558` `circle_callback` | circle/captains | `MovePlayerButton` L1434 |
| `views/organizer_view.py:483-523,795-835` Add/TransferOrganizerSelect | ростер организаторов | кнопки-открыватели |
| `views/matches_view.py:709,756,820-876` AdminEditStats/AdminStatsTeam/AdminStatsModal | K/D → ELO/history | select-цепочка |
| `views/room_view.py:510-540` `RoomDataButton` | показ данных комнаты | `_user_matches` есть; нет guild-check |
| `views/history_view.py:69-107` Prev/Next | пагинация истории (bet amounts) | нет author-check (если сообщение публичное) |
| `views/kd_input_view.py:55-144` | legacy K/D → ELO | не подключён? — верифицировать |

**Proposal:** единый patch request — recheck `can_manage_*`/
`is_captain`/`is_org_check` внутри финальных callback/on_submit.

### F-09 — `├🔒・доступ`/`├📊・логи` доступны 'доступ орг', но ORG-1..3 не имеют доступа к журналу — CONFIG-RISK

**Факт:** `доступ орг` (ORG_ROLE_ID) имеет read только на 2 канала;
`ORG-1..3` — только на свои 4v4-каналы (причём их overwrites
избыточны: read+send+app_commands уже есть у @everyone).
Журналы турниров (`├📊・логи` = TOURNAMENT_AUDIT_CHANNEL_ID) и
`├🔒・доступ` — только 'доступ орг' + 1 member overwrite
(`1262313020772585546`).

**Риск:** ORG-1..3 — организаторы конкретных каналов по коду
(`is_org` включает ORG-роли), но Discord-уровень им закрыт:
они не видят `составы`, `логи`, `доступ`, данные комнат.
Если задумано, что ORG-N курирует свой 4v4-канал — им нужен
доступ к карточкам/логам своих турниров. **Owner decision.**

### F-10 — Третьи стороны: боты и member overwrites — UNKNOWN

- `․ Bots ‧` role (pos 4, 0 perms, НЕТ ни одного overwrite) —
  видимо задуман для ограничения ботов, но не используется.
  Фактические боты на сервере не видны в snapshot → UNKNOWN.
  **Proposal:** владелец перечисляет ботов; каждому — proposed
  least-privilege set (см. least_privilege_plan.md §bots).
- 21 member overwrite на voice-каналах и 3 на текстовых
  (`репутация` manage_messages, `доступ` read) — персональные
  allowlist'ы, назначения неизвестны → UNKNOWN, не трогать.
- Managed role `Railway Agent` (pos 42, 7 perms) — интеграция
  Railway; perms минимальны, но проверить необходимость.

### F-11 — `TempVoice` роль: administrator + deny-overwrites — CONFIG-RISK

**Факт:** `․ TempVoice ‧` имеет administrator И deny `read_messages`
на 11 каналах (вся категория VOICES + все temp-каналы). Deny
бессмысленен при administrator — но сигнализирует о конфликте
намерений: либо роль должна быть «только temp-voice», либо deny
пережиток. Также `@everyone` имеет `connect=true` на большинстве
temp-каналов → посторонние могут заходить в чужие голосовые
комнаты (кроме `Only k<3` — там member-allowlist).

**Proposal:** owner decision — либо убрать administrator у TempVoice
(риск: сломать temp-voice бота, если он управляет каналами —
проверить какому integration принадлежит managed role), либо
убрать бессмысленные deny-overwrites и закрыть connect для
@everyone на персональных temp-каналах.

---

## P2 — гигиена / hardening

| ID | Finding | File:line |
|----|---------|-----------|
| F-12 | `guild_allowed` не проверяется в slash-командах — только `on_guild_join` auto-leave и фоновые циклы (`bot.py:1461-1475`, проверки в циклах L498/948/986/1091/1166). Если бот окажется в неразрешённой гильдии (напр. ALLOWED_GUILD_IDS изменён), команды там работают. | `bot.py` |
| F-13 | `is_org()` на самом деле = admins+owner+bot-owner+org — имя вводит в заблуждение; org-only семантики нет. | `utils/permissions.py:38-64` |
| F-14 | `utils/role_manager.py` возвращает False молча при любой ошибке — call sites не замечают сбой выдачи роли (shop, access rotation). | `utils/role_manager.py:29-115` |
| F-15 | `_FORBIDDEN_KEY` в `tournament_audit_service` не покрывает кириллический `парол` — только english password/passwd/pwd. | `services/tournament_audit_service.py:42-44` |
| F-16 | `views/betting_view.py` — dead code, custom_id `match_select:` коллидирует с `matches_view.py`; при регистрации перехватит чужие кнопки. | `views/betting_view.py` |
| F-17 | `bot/bot.py` — legacy-дубликат entrypoint со своим `_restore_views`; не должен деплоиться рядом с root `bot.py`. | `bot/bot.py` |
| F-18 | `/api/health` без auth отдаёт имена недостающих env-переменных и статус БД; `/api/docs`+openapi публичны. | `control_center/routers/system_api.py:18`, `main.py:40-41` |
| F-19 | Session role в Control Center запечён в подписанный токен на 12ч — понижение Discord-прав не замечается до re-login; grants из PG обновляются, role — нет. | `control_center/auth.py:163-176` |
| F-20 | `resolve_role` fallback `guilds[0]` — admin панели для ЛЮБОЙ гильдии, где юзер owner/Administrator, если `CONTROL_CENTER_GUILD_ID` не задан. | `control_center/auth.py:88-105` |
| F-21 | `_action_perm` default: action с неизвестным префиксом требует только `actions.execute` (есть у moderator/organizer/viewer-grants). Сейчас спасает bot-side whitelist, но fail-open при расширении. | `control_center/routers/ops_api.py:56-69` |
| F-22 | `event_content_api` `GET /{game}/state` читает draw-state для произвольного guild_id без scoping. | `control_center/routers/event_content_api.py:367` |
| F-23 | `views/leaderboard_view.py` author-check пропускается при `author_id=None` — проверить все construction sites. | `views/leaderboard_view.py:173-179` |
| F-24 | `views/bet_views.py` `view_bets` — публичная кнопка показывает bettor user_ids+amounts; вероятно by design (прозрачность ставок), зафиксировать. | `views/bet_views.py:201-255` |
| F-25 | `@everyone` имеет `create_instant_invite` — любой может создавать инвайты; обычная практика, но для приватного сервера можно пересмотреть. | snapshot @everyone |

## Опровергнутые/уточнённые гипотезы

- **`!elo` / `@is_org` на prefix-команде** — НЕ подтверждено:
  `cogs/elo.py` содержит только app-команды (`@player_group.command`),
  `is_org` там отсутствует. Finding снят.
- **`cogs/tournament.py` мёртвые `# @is_org()`** — подтверждено:
  закомментированные блоки L1844/2245/2344, live-экспозиции нет (F-13).
- **`permissions_synced=false` на всех каналах** — НЕ означает
  рассинхрон: у каждого канала explicit overwrites (65/65);
  категория-овerrides применяются только к каналам без своих —
  таких нет. Риска «наследования лишнего» нет.
- **ORG-1..3 доступ к 4v4** — overwrite избыточен (права уже есть у
  @everyone); реальная сила ORG — на уровне приложения (`is_org`),
  не Discord ACL.

## Что проверено и чисто

- `control_center` auth: OAuth2 + HMAC-сессия, CSRF на мутациях,
  per-request PG grants; owner/shop/event-content — строго
  owner-only; secrets не отдаются (кроме F-18/F-06 нюансов).
- MM hidden queues: `match_channel_pool` строит @everyone-deny
  overwrites, канал освобождается с purge, match IDs не
  экспонируются (только aliases); K/D — captain/org per-callback.
- Voice Control: owner/admin-only, recheck на каждый interaction,
  panel↔message binding, foreign-mute protection, hierarchy checks.
- Access rotation: fail-closed panel binding, admin recheck на
  confirm, ephemeral везде.
- Ultimatum: пароли только в DM, public пост — ID без пароля,
  participant/org recheck на всех dispatcher'ах.
- Tournament audit view: `_can_view` пересчитывается на каждый
  interaction, sanitize вырезает password/token/secret-ключи.
- BR room ID button — эталонная реализация (guild+channel+
  publication+message+phase+participant checks).
- CashCup admin — `ms.is_admin`; participant команды — membership.
- `/admin server_audit` — `default_permissions(administrator)` +
  in-body owner+guild check, ephemeral JSON, no mutation.
- `cogs/mod.py` — все staff-команды через `ms.require` levels;
  `check_target` защищает админов/оргов/owner от наказания.

---

## Phase B recheck (Session 08 followup, integration HEAD)

Независимая перепроверка каждого finding по коду integration
`18b41099`+followup. Статусы: FIXED / NOT APPLICABLE / OWNER
DECISION / OPEN.

| ID | Статус | Комментарий |
|----|--------|-------------|
| F-01 | OWNER DECISION | 12 ролей administrator — member assignments неизвестны; Discord ACL не менялись. |
| F-02 | FIXED | `/admin delete_thread` — authz до `clear_user_games` (`cogs/thread.py`, `f5663e35`). |
| F-03 | FIXED (partial) | `RoomIdBtn`/`RoomDataButton` — guild+channel binding, participant/admin check. BR password/ID публичность — by design, не тронута. |
| F-04 | OWNER DECISION | `/vacs` публичный список — приватность требует согласования владельца; не менялось. |
| F-05 | FIXED | Guild isolation fail-closed при guild_id=0: ops_api, settings_api, admin_modules, players_api (`f5663e35`). |
| F-06 | FIXED (partial) | Read-эндпоинты economy/vac/moderation → module perms (`economy.manage`/`vac.manage`/`moderation.manage`); `players_api /{user_id}` → `players.manage`. Остаток: `settings_api` values читаются по `settings.view` — per-key redaction sensitive keys = OPEN (требует классификации ключей). |
| F-07 | FIXED | `admin_actions._verify_actor`: guild allowlist + membership + admin recheck для guild-scoped действий (`f5663e35`,`3148c2ad`). |
| F-08 | FIXED | Recheck добавлен: `LimitToggleButton`, `circle_callback`, `HistoryView` nav; `matches_view`/`organizer_view` уже имели `can_manage_*`. `kd_input_view` — legacy, не подключён (NOT APPLICABLE). |
| F-09 | OWNER DECISION | Discord channel ACL для ORG-1..3 — не трогали. |
| F-10 | UNKNOWN | Third-party bots/overwrites — требует Discord-side аудита владельцем. |
| F-11 | OWNER DECISION | TempVoice administrator+deny — BLOCKED до подтверждения совместимости. |
| F-12 | FIXED | `CommandTree.interaction_check` guild-gate для всех app-команд (`bot.py`). |
| F-13 | NOT APPLICABLE | Naming note `is_org` — семантика задокументирована; переименование = breaking change, отложено. |
| F-14 | OPEN | `role_manager` silent False — нужен owner-visible error reporting; не P0. |
| F-15 | FIXED | `_FORBIDDEN_KEY` дополнен кириллическими ключами (парол/токен/секрет/куки). |
| F-16 | NOT APPLICABLE | `betting_view` не зарегистрирован в bot.py/cogs — dead code, коллизии нет. Рекомендация: удалить отдельным cleanup PR. |
| F-17 | NOT APPLICABLE | `bot/bot.py` legacy — не деплоится; пометить deprecated в docs. |
| F-18 | OWNER DECISION | `/api/health` без auth — отдаёт имена env; sanitize против monitoring-контракта — решение владельца. |
| F-19 | OPEN (design) | Session role в токене 12ч — понижение прав не замечается до re-login; TTL/re-check = design change. |
| F-20 | FIXED | `_find_panel_guild` fallback `guilds[0]` только при single-guild; иначе None → deny. |
| F-21 | FIXED | `_action_perm` unknown prefix → `rbac.manage` (fail-closed). |
| F-22 | FIXED | `event_content_api /{game}/state` — guild scoping для non-owner. |
| F-23 | NOT APPLICABLE | `author_id=None` только у deprecated `LeaderboardView` — публичный leaderboard, author-check не требуется. `UniversalLeaderboardView` всегда с author_id. |
| F-24 | NOT APPLICABLE | Публичные bettor ids — by design (прозрачность ставок). |
| F-25 | OWNER DECISION | `@everyone` create_instant_invite — вопрос приватности сервера, не кода. |

**Итог:** все подтверждённые P0/P1 код-дефекты закрыты или явно
эскалированы владельцу. Открытые код-пункты: F-06 residual
(settings values redaction), F-14, F-19 — P2/design, не блокируют
Phase B.
