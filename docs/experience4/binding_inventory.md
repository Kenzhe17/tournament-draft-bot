# Experience 4.0 — Binding inventory & diagnostics (Session 01)

Baseline: `integration/experience4` @ `2a41d63e`.
Реализация: `services/binding_diagnostics.py` (новый, read-only).
Живой снапшот: `riz3-server-audit-1196165488565289012.json`
(guild `1196165488565289012`, owner-provided, НЕ коммитится).

## 1. Модель статусов

`diagnose_bindings(guild, fetch=True)` → JSON-safe отчёт. На каждый
ID выполняется `guild.fetch_channel`/`fetch_role` (timeout 8s,
семафор 4, TTL-кэш 120s). Статусы:

| Статус | Значение |
|--------|----------|
| `ok` | ресурс найден, тип совпадает |
| `wrong_type` | найден, тип не тот (напр. text вместо voice) |
| `missing` | Discord 404 — ресурса точно нет |
| `forbidden` | 403 — бот не может прочитать |
| `unknown` | сеть/429/timeout — состояние НЕИЗВЕСТНО, никогда не считается missing |
| `unset` | ID не сконфигурирован (0/пусто) — сеть не дёргается |

Severity: `required`+`missing`/`wrong_type` → **critical**;
`optional`+`missing`/`forbidden` → **warning**; `dead` → **info**;
`unknown` → **unknown** (отдельно, не маскируется под missing).

`fetch=False` — только разрешение эффективных ID (без сети), для
быстрого inventory/тестов.

## 2. Источники эффективных ID

- **config/env** — `getattr(config, ATTR)` (env на старте).
- **discord_setting** — `discord_cfg.*` peek в `settings_service`
  (PG runtime, Control Center) с fallback на config-attr — в точности
  как consumers (`discord_cfg.channel_id(s)/role_ids`).

## 3. Матрица bindings × live snapshot

Snapshot-статусы из `configured_channel_bindings` /
`configured_role_bindings` (тот же guild). «Класс» — classification
из `BINDING_SPECS`. Потребители — по коду HEAD.

### Каналы (config)

| Binding | Класс | Consumers | Snapshot | Severity |
|---------|-------|-----------|----------|----------|
| `ROOM_DATA_CHANNEL_ID` | required | cogs/tournament.py, tournament_journal | found | ok |
| `TOURNAMENT_CHANNELS` (3) | required | cogs/tournament.py, tournament_channels | все found | ok |
| `MM_MATCH_CHANNEL_POOL` (2) | required | match_channel_pool, cogs/mm | оба found | ok |
| `ROOM_OPEN_NOTIFY_CHANNEL_ID` | optional | cogs/tournament.py | found | ok |
| `TOURNAMENT_AUDIT_CHANNEL_ID` | optional | tournament_audit_service, journal | found | ok |
| `MOD_LOG_CHANNEL_ID` | optional | voice_control, moderation_service | found | ok |
| `BR_ROOM_CHANNEL_ID` | optional | cogs/br* | found | ok |
| `BR_TEAM_CHANNEL_ID` | optional | cogs/br | found | ok |
| `ULT_ROOM_CHANNEL_ID` | optional | cogs/ultimatum, ultimatum/ | found | ok |
| `GAMES_CHANNEL_ID` | optional | cogs/games, minigames | **unset (null)** | unset |
| `PET_HUNGER_CHANNEL_ID` | optional | cogs/pet, pet_service | **unset (null)** | unset |
| `REP_LOG_CHANNEL_ID` | optional | rep_log (auto-create fallback) | found | ok |
| `INFO_CHANNEL_ID` | optional | cogs/info | **unset (null)** | unset |
| `WELCOME_CHANNEL_ID` | optional | welcome_card, events | found | ok |
| `ACCESS_ROTATION_CHANNEL_ID` | required | access_rotation | **нет в audit-allowlist — статус unknown до probe** | unknown |
| `VOICE_CONTROL_LOG_CHANNEL_ID` | optional | voice_control | нет в allowlist | unknown |
| `VOICE_CONTROL_PROTECTED_CHANNEL_IDS` | optional | voice_control | нет в allowlist | unknown |
| `CASHCUP_BRACKET_CHANNEL_ID` | optional | cashcup | нет в allowlist | unknown |
| `CASHCUP_MATCH_CHANNEL_ID` | optional | cashcup | нет в allowlist | unknown |
| `MATCH_FOUND_CHANNEL_ID` | legacy | — (нет consumers) | **missing (404)** | info |
| `BR_DATA_CHANNEL_ID` | dead | — | found | info |

### Роли (config)

| Binding | Класс | Consumers | Snapshot | Severity |
|---------|-------|-----------|----------|----------|
| `ORG_ROLE_ID` | required | permissions, access_rotation | found | ok |
| `ORG_1/2/3_ROLE_ID` | required | permissions | все found | ok |
| `ORG_ROLE_MAP` (3 пары) | required | access_rotation, permissions | все channel+role found | ok |
| `MANAGER_ROLE_ID` | required | permissions, moderation, mm, access_academy | **unset (null)** | warning |
| `NOTIFICATION_ROLE_ID` | optional | notifications | found | ok |
| `BR_ROLE_ID` | optional | br | **missing (404)** | warning |
| `ACCESS_ROLE_ID` | required | access_rotation, access_academy | нет в allowlist (default = ORG_ROLE_ID?) | unknown |
| `VOICE_CONTROL_ALLOWED_ROLE_IDS` | dead | **нет — не импортируется voice_control.py** | нет в allowlist | info+bug? |
| `ULT_ROLE_ID` | dead | — | **missing (404)** | info |
| `MUTE_ROLE_ID` | dead | — (mute через timeout/флаги) | unset | info |

### discord.* (PG runtime, Control Center)

Не покрываются `server_audit` вообще (нет в CHANNEL/ROLE_CONFIG_KEYS)
→ статусы только через `binding_diagnostics`:

| Ключ | Класс | Consumers |
|------|-------|-----------|
| `discord.tournament_channels` | required | cogs/tournament.py |
| `discord.notification_channel_id` | optional | notifications, admin_config |
| `discord.log_channel_id` | optional | admin_config |
| `discord.rep_log_channel_id` | optional | rep_log |
| `discord.welcome_channel_id` | optional | welcome_card |
| `discord.squad_hub_channel_id` | optional | squad_service (0=выкл) |
| `discord.recruitment_channel_id` | optional | squad_service (0=выкл) |
| `discord.organizer_role_ids` | required | permissions |
| `discord.notification_role_id` | optional | notifications |

## 4. Findings

1. **`MANAGER_ROLE_ID` не сконфигурирован** (snapshot: null).
   Потребители: только `moderation_service.py:17,93` — входит в
   `protected`-набор проверок иерархии наказаний. `level()`
   (staff-уровни 1/2) читается из moderation DB-настроек
   (`moderator_role_id`/`head_role_id`), а не из этого env →
   значение 0 — no-op, модерация НЕ ломается. Однако если на
   сервере есть роль «менеджер» вне ORG_* набора, наказания над
   её носителями для actor_level<3 не блокируются — потенциальный
   permission-gap (→ Session 02). Severity: warning/info.
2. **`BR_ROLE_ID` → 404**: роль удалена/пересоздана; BR-функции,
   проверяющие роль, будут давать сбой. Severity: warning.
3. **Мёртвые bindings** (config-атрибут есть, consumers нет):
   `MATCH_FOUND_CHANNEL_ID` (ещё и 404), `BR_DATA_CHANNEL_ID`,
   `ULT_ROLE_ID` (ещё и 404), `MUTE_ROLE_ID`,
   `VOICE_CONTROL_ALLOWED_ROLE_IDS`. Два последних — подозрительны:
   ALLOWED_ROLE_IDS определён, но `voice_control.py` его НЕ
   импортирует → доступ к voice control может определяться иначе
   (проверить в Session 02). Severity: info, решение владельца.
4. **Audit-слепая зона**: `server_audit` видит только
   CHANNEL/ROLE_CONFIG_KEYS — 15+ bindings (ACCESS_*, VOICE_CONTROL_*,
   CASHCUP_*, все discord.* PG-настройки) в снапшот не попадают.
   `binding_diagnostics.py` закрывает пробел; интеграция —
   patch request `patches/01_server_audit_bindings.md`.
5. **`ACCESS_ROLE_ID` default == `ORG_ROLE_ID` value** в snapshot
   (1566949895078940672): либо осознанное переиспользование роли,
   либо дефолт config попал в прод. Требует подтверждения владельца.
6. Все required bindings, видимые в snapshot, — found; явных
   critical-проблем в покрытой области нет.

## 5. Предложения по изменению конфигурации (НЕ применены)

См. `binding_change_proposal.md` — до/после варианты для
владельца. Авто-исправлений нет: модуль строго read-only, любой
rebind — решение владельца через env/Control Center.
