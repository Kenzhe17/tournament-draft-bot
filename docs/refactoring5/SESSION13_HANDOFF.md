# SESSION 13 — Squad Hub 3.0: HANDOFF

**Branch:** `feat/social5-13-squad-hub`
**Base:** `integration/social-experience5` @ `5e3ada768cc88308990ceb37de9174067db61578`
**Scope:** squads as social identities on top of existing PG-authoritative
team mechanics. No second team system, no team economy/levels/achievements,
no new capacity rules.

---

## 1. Что изменено в этой сессии

| Область | Изменение |
|---------|-----------|
| Публичная карточка Squad Hub | Переведена на `ui_bindings_store` (kind=`squad_hub`): intent-first publish, CAS-сериализация, reconcile «unknown» доставки, усыновление legacy `squad_hub_state`. |
| Refresh карточки | `_do_hub_refresh` редактирует только реально привязанное сообщение; удалённое → привязка снимается, `ensure_hub_card` публикует заново. |
| Restore после рестарта | `restore_hub_views` регистрирует `SquadHubView` только для живых bound-сообщений из bindings. |
| LFG-каталог капитана | Исключение «уже в команде» — через новый авторитетный `team_store.guild_member_ids(guild_id)` (PG `unnest(members)`), а не по in-memory кэшу. |
| Тесты | Новый `tests/test_squad_hub_bindings_pg.py` — 12 PG-тестов контракта публикации и membership-множества. |

Файлы: `services/squad_service.py`, `storage/team_store.py`,
`views/squad_panels.py`, `tests/test_squad_hub_bindings_pg.py` (new),
этот документ. Shared-файлы (`bot.py`, `storage/db.py`,
`settings_registry.py`, `response_renderer.py`, `cogs/tournament.py`)
**не изменялись**.

---

## 2. Новые интерфейсы

### `services/squad_service.py`

- `HUB_KIND = "squad_hub"` — kind привязки в `ui_bindings_store`.
- `render_hub_card(stats, nonce="")` — `nonce` попадает в скрытый
  футер `-# squad-hub:<nonce>`; используется только для доказанного
  reconcile доставки, при редактировании nonce сохраняется из
  binding payload.
- `ensure_hub_card(bot, guild)` — единственная точка гарантии
  карточки. Per-guild `asyncio.Lock` (`_hub_lock`) + CAS
  `expected_version` на версии kind'а → конкурентные издатели
  (в т.ч. разные процессы) не создают дубликатов.
- `_publish_hub_card(guild, channel)` — протокол §2.6:
  1. `upsert(kind, channel, message_id=0, payload={state:pending,
     nonce, ts}, expected_version=current_version)` — CAS-claim
     intent-слота; `BindingsConflictError` → другой издатель
     владеет слотом, выходим без send.
  2. Одна попытка `channel.send`. Успех → `upsert` published +
     `remove` intent-слота. Исключение → intent переведён в
     `state="unknown"`; blind retry запрещён.
  3. `state="unknown"`/stale `pending` → `_reconcile_intent`:
     скан последних 50 сообщений канала по маркеру
     `squad-hub:<nonce>`; найдено → published (`reconciled:true`),
     не найдено → слот очищается и публикация повторяется
     обычным путём (доказанное отсутствие, не blind retry).
- `_adopt_legacy_hub_state(guild)` — если bindings пусты, а живая
  карточка есть в legacy `squad_hub_state` — создаётся binding
  `payload={state:published, adopted:"legacy"}` без новой отправки.
  Legacy-строка не удаляется (no automatic reset).
- `_binding_items(items)` → `(published, intent)` — разделение
  записей kind'а; published = свежее `message_id>0` со state
  `published`.
- `_do_hub_refresh` / `restore_hub_views` — работают по bindings;
  при мёртвом сообщении привязка снимается (`remove`), восстановление
  — только через `ensure_hub_card`.

### `storage/team_store.py`

- `TeamStore.guild_member_ids(guild_id) -> set[int]` —
  авторитетное (PG `SELECT DISTINCT unnest(members)`) множество
  user_id, состоящих в любой команде guild'а. JSON-режим —
  объединение кэша. Ошибка PG → `TeamStoreError("membership_unknown")`
  (fail-closed, никогда не «пустое множество»).

---

## 3. Инварианты членства (без изменений, зафиксированы)

- **PG — единственный авторитет** текущего членства:
  `get_membership` / `resolve_by_name` / `get_captain_team` /
  `guild_member_ids` читают `teams` напрямую; in-memory `_teams` —
  только кэш, обновляемый после COMMIT.
- **Однокомандность**: `pg_advisory_xact_lock(squad-member:{gid}:{uid})`
  + `FOR UPDATE` на строке `teams` внутри `_join_tx`/`create`/
  `remove_member`/`transfer_captain`/`confirm_captain_transfer`/
  `disband`/`admin_disband`/`disband_many`.
- **Атомарное принятие**: invite/application резолвится внутри той же
  транзакции, что и `UPDATE teams.members`
  (`resolve_invite_on`/`resolve_application_on` с
  `require_unexpired`); `close_user_membership_on` гасит остальные
  заявки/приглашения и LFG в той же транзакции.
- **Ёмкость**: `is_full()` проверяется под блокировкой строки;
  `mark_team_full_applications_on` закрывает pending-заявки.
- **Полномочия**: `actor_id` проверяется по актуальному
  `captain_id` под `FOR UPDATE` (`update_team`, `remove_member`,
  `transfer_captain`, `disband`, `admin_disband`,
  `resolve_*_as_captain`, `cancel_invite_as_captain`,
  `_captain_gate_on`).
- **Турнирная граница**: `_tournament_blocked_on` (fail-closed,
  внутри транзакции) блокирует roster-операции для команд в
  активных BR/Cash Cup; `locked_team_on`/`team_registration_lock`
  дают согласованный снимок состава для регистрации.
- **Никаких JSON-fallback для членства при сбое PG**:
  `membership_unknown`/`membership_conflict` — явные ошибки,
  `membership_error_text` — единый player-facing текст.
- **Read-only диагностика**: `diagnose_membership` +
  `_render_membership_diagnostics` (admin) — отчёт о
  duplicate_names / oversized / captain_not_member /
  multi_team_members / cache_ghosts; ничего не удаляет.

---

## 4. Recruitment state machine

- `join_mode`: `open | applications | closed | password`
  (password — самостоятельное согласие капитана, `recruiting`
  не требуется для password-входа; PBKDF2-хеш, legacy plaintext
  мигрируется при load).
- `recruiting` — публичный флаг «идёт набор»; каталог
  (`catalog_teams`) показывает только `recruiting AND
  join_mode<>'closed' AND members<4`.
- Публичная карточка: одна привязанная `(recruitment_channel_id,
  recruitment_message_id)` на команду; `publish_recruitment_card`
  (PR #57 contract): настроенный `discord.recruitment_channel_id`
  имеет приоритет; новая привязка сохраняется ДО удаления
  старого сообщения; `create_if_missing=False` — только
  синхронизация состава на месте; `close_recruitment_card` /
  `_archive_card` — «расформирована» без кнопок.
- Кнопки `squad:rec:{join,view,leave}:<team_id>` — persistent
  DynamicItem; обработчики перечитывают команду из PG
  (`refresh_from_db`) и проверяют guild/captain/membership
  на момент нажатия; права — только «Управление» для капитана,
  «Выйти»/выход для участника, отказ посторонним.

## 5. LFG flow

- `team_lfg` (PK guild_id+user_id): device/play_role/purpose/
  description, `active`, `expires_at` (72ч TTL).
- `open_lfg`: блокируется, если `get_membership` находит команду.
- Browse (`_render_player_search`): `list_lfg` + исключение
  `guild_member_ids` (авторитетно) → вступившие не видны как
  «свободные» даже при протухшем кэше.
- Join → `close_user_membership_on` ставит `active=FALSE` в той же
  транзакции; `deactivate_lfg` — ручное отключение.
- Privacy: публично видны только device/role/purpose/description +
  SR/ELO-бриф; внешние идентификаторы не требуются и не
  запрашиваются.

## 6. Invitations / applications

- TTL: invite 24ч, application 48ч; lazy-expire при чтении +
  `require_unexpired` в accept-транзакции.
- Partial unique indexes: один pending invite/application на
  (team,user); `create_*` сначала протухает старые pending.
- Accept invite: проверка invited_user/team/guild/expiry внутри
  `_join_tx`; DM-best-effort (`set_invite_dm` фиксирует канал —
  durable invitation не теряется при закрытых ЛС; повторная
  доставка через Squad Hub → «Приглашения»).
- Captain decisions: `resolve_application_as_captain` /
  `cancel_invite_as_captain` — `_captain_gate_on` под FOR UPDATE.
- Withdraw: `withdraw_application` проверяет user_id+pending.
- Expiry/concurrency/last-slot — покрыто `_join_tx` атомарностью.

## 7. Tournament roster contract

- Squad membership ≠ tournament roster. Регистрируемый состав
  фиксируется снимком через `locked_team_on` /
  `team_registration_lock` (FOR UPDATE на teams-строке до
  commit регистрации — BR/Cash Cup).
- После регистрации roster-операции команды блокируются
  (`_tournament_blocked_on`) → вступление/выход squad не может
  ретроактивно изменить матч-ростер; автозамены нет.
- Join/leave squad во время турнира другой команды — разрешено
  (блокируется только затронутая команда).

## 8. Profile / Whoami совместимость

- `services/profile_hub.py` — team summary через
  `team_store.get_membership` (PG-авторитет, Wave I сохранён).
- `services/whoami.py::_whoami_squad_line` — та же строка
  членства + активный LFG (Wave II сохранён).
- Социальные privacy-контракты не менялись; второго
  profile/statistics store нет.

## 9. Visual contract

- Hub card: один компактный Container, 5 действий
  (Найти/Создать/Ищу/Моя/Приглашения) — labels и стили без
  изменений; новых emoji-ключей нет.
- Recruit card / панели — существующие `DesignView` +
  `btn/option/select`; нет баннеров на каждое действие.
- `-# squad-hub:<nonce>` — muted-футер только при публикации;
  при refresh nonce сохраняется. Это технический маркер
  доставки, не diagnostics.
- Отсутствующие значения — «Не указан»/«—», не 0
  (`fmt_sr`, `fmt_elo`, `fmt_sr(avg_sr=None)`).

## 10. Shared-file changes

Нет. `bot.py` (startup уже вызывает `restore_hub_views` +
`ensure_hub_card` per guild), `storage/db.py`,
`settings_registry.py` (`discord.squad_hub_channel_id`,
`discord.recruitment_channel_id` без изменений),
`response_renderer.py`, `cogs/tournament.py` — не трогались.

## 11. Regression evidence

- `tests/test_squad_hub_bindings_pg.py` — **12 passed**
  (pgserver): single publish, idempotent ensure, concurrent
  ensure → 1 send, dead-binding republish, fresh-pending dedup,
  unknown→nonce reconcile (no blind retry), unknown→republish,
  stale-pending reconcile, legacy adopt, refresh edits only
  bound message, `guild_member_ids` authoritative + join/leave
  tracking.
- `tests/test_squad_hub_pg.py`, `test_squad_compact_ui_30.py`,
  `test_squad_ui_21.py`, `test_ui_bindings_pg.py`,
  `test_team_panel_hotfix.py` — **119 passed**.
- `tests/test_team_membership_consistency_pg.py` — **11 passed**.
- Полный `pytest tests/` — **2764 passed, 7 skipped**
  (~13m47s, real pgserver). Warnings — pre-existing
  deprecation/unhandled-asyncio notices, не от этого diff'а.

## 12. Known limitations

- `squad_hub_state` (legacy) больше не пишется сервисом, но
  строки и store-функции сохранены для adopt-path и совместимости
  тестов; удаление — только явным решением владельца.
- Reconcile сканирует последние 50 сообщений канала — при очень
  активном канале теоретически возможно >50 сообщений между
  send и reconcile; nonce-коллизия невозможна (random 48-bit),
  false-negative приводит к честной републикации (не дублю —
  исходное сообщение в этом случае не будет привязано, но и не
  будет удалено).
- `guild_member_ids` — один PG-запрос на открытие каталога
  поиска; кэш не используется (осознанно, ради авторитетности).
- `_PENDING_TRANSFERS`/`_PENDING_EXITS`/`_UI_STATE` —
  per-process (как и раньше); persistent callbacks после
  рестарта восстанавливаются через bindings + повторное
  открытие панели, не через сохранённый UI-state.
- Live Discord/staging E2E — NOT RUN (нет разрешения).
