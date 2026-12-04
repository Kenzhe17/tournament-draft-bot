# SESSION 19 HANDOFF — Administration & Control Center 5.0

**Foundation:** `integration/social-experience5 @
1fef4022af0486acd5b8426fbfc3f818c61888db` (Wave III freeze, CI 4/4,
suite 2823 passed / 7 skipped).
**Branch:** `feat/social5-19-administration`
**Scope:** Discord Administration Hub — единая компактная точка
входа поверх существующих authoritative-сервисов. Никаких новых
админ-фреймворков, вторых БД, дублирующих settings-авторитетов
или мутаций в обход бизнес-сервисов.

## 1. Что реализовано

### Новые файлы

| Файл | Назначение |
|---|---|
| `services/admin_hub.py` | tier-модель (owner/admin/organizer/none, fail-closed), 8 разделов, read-only коллекторы поверх существующих store/service |
| `views/admin_hub_view.py` | persistent view `ahub:pick`, per-callback авторизация, ephemeral section-карточки, audit denials/views |
| `cogs/admin_hub.py` | `/admin hub [channel]` — ephemeral меню или публикация neutral public card (ui_bindings kind=`admin_hub`, CAS-протокол) |
| `tests/test_admin_hub.py` | 21 тест: permission matrix, guild isolation, fail-closed, component limits, custom_id |
| `docs/refactoring5/ADMINISTRATION_INVENTORY.md` | полная инвентаризация admin-поверхностей |
| `docs/refactoring5/ADMINISTRATION_PERMISSION_MATRIX.md` | 3 слоя authZ + матрица разделов |
| `docs/refactoring5/ADMINISTRATION_UI_PREVIEWS.md` | текстовые превью UI |

### Изменённые файлы

- `bot.py` — `load_extension("cogs.admin_hub")` после card_repair.

## 2. Архитектурные решения

- **Read-only Hub.** Все 8 разделов — диагностика из существующих
  authoritative источников (vac_service, admin_snapshots,
  purchase_ops_store, item_reservations, minigame_store,
  event_store, voice_control_store, ui_bindings_store,
  settings_service, admin_config_store, binding_diagnostics,
  card_repair intents). Мутаций в Hub нет вообще — действия
  остаются в существующих командах, Control Center
  `/api/actions` → `admin_action_requests` и card_repair
  контрактах.
- **Tier-модель** `resolve_tier`: owner(BOT_OWNER_ID) >
  admin(guild owner|administrator|ADMIN_USER_IDS) >
  organizer(org-роли) > none. Любой exception → none.
  Синхронизирована с control_center/rbac.py (admin ≠ owner:
  economy.finance/rbac.manage остаются owner-only в панели).
- **Авторизация на каждый callback**: `authorize()` →
  fetch_member → resolve_tier → tier_at_least(section.min_tier).
  Отказы → ephemeral + `admin_audit_log` (`admin_hub.*`).
- **Public card без sensitive-данных**: нейтральный текст +
  select; права проверяются при нажатии, не при просмотре.
- **Private interactions не трогают shared panel**: section
  карточки — новые ephemeral сообщения; edit panel — только
  через `_publish` (admin+).
- **Persistent callbacks**: `AdminHubPersistentView(timeout=None)`,
  custom_id `ahub:pick` через register_prefix("ahub"); рестарт
  не требует перепубликации.
- **Публикация**: snapshot(kind,version) → edit existing /
  send → upsert(expected_version=CAS); конфликт → 1 retry;
  unknown channel → отказ без recreate (fail-closed).
- **Guild-изоляция**: все коллекторы фильтруют по
  `interaction.guild.id`; `shop_operations.guild_id NOT NULL`
  — строгий фильтр, чужие pending не попадают в счётчики
  (покрыто тестом).
- **Fail-closed коллекторы**: каждый источник в `_safe()` —
  ошибка → «⛔ источник недоступен», секция не падает.
- **Pending ≠ completed**: economy-раздел явно маркирует
  pending/review; repair-интенты показывают state/claimed_at;
  migration gate отображается с предупреждением.

## 3. Разделы и минимальные tier

| Раздел | min_tier | Источники |
|---|---|---|
| Участники | organizer | vac_service, access_rotation, ORG_ROLE_MAP |
| Турниры | organizer | admin_snapshots.collect_snapshot |
| Экономика | admin | purchase_ops_store.pending, item_reservations.pending_reviews, admin_audit_log |
| Развлечения | organizer | minigame_store, games_config, event_store, whoami_catalog |
| Голосовые | organizer | config.VOICE_CONTROL_ENABLED, voice_control_store |
| Карточки | admin | ui_bindings_store (info_panel/squad_hub/admin_hub), json_store.card_repair, ult2 repair_state |
| Настройки | admin | settings_registry + feature-флаги + migration gate |
| Система | admin | admin_service_status, admin_audit_log, binding_diagnostics(fetch=False) |

## 4. Security evidence

- Discord path: per-callback `resolve_tier` + `tier_at_least`;
  DM/non-member/exception → deny; stale interaction →
  is_done/followup; audit denials+views в admin_audit_log.
- Guild-scoped queries: все коллекторы по `guild.id`;
  cross-guild ops тестом исключены.
- Web path: не изменялся — существующие `require_perm`,
  `_gid`, `verify_csrf`, `_verify_actor` сохранены.
- Секреты: settings collector показывает только module counts +
  feature-флаги + migration gate; значения не-флаг ключей не
  выгружаются (тест `test_collect_settings_no_secret_values`).
- Component limits: ≤25 options, ≤5 ActionRow (тесты).
- Migration gate OFF — не трогался; отображается read-only.

## 5. Тесты

`tests/test_admin_hub.py` — 21 passed:
- tier matrix: owner/admin(perm|guild-owner|admin-ids)/
  organizer(org-role)/none/error → 7 тестов
- ordering + visible_sections matrix
- custom_id roundtrip + foreign-id rejection
- authorize: DM deny, fetch_member path, fail-closed
- section card: organizer denied economy, allowed tournaments,
  unknown key
- collectors: fail-closed, economy guild isolation (pending
  чужого guild исключён), settings без секретов
- component limits + persistent view ids

Полный suite: см. §7 (run на финальном SHA).

## 6. Экономика / Economy Control Center

`origin/econ/control-center` (~33k строк, форк до Wave II/III)
инвентаризирован в ADMINISTRATION_INVENTORY §8. Конкурирует за
`user_balance_store`, `economy_ledger`, `user_bank_store`,
`shop_purchase_ops_store`, `db.py`, `whoami_*`. **НЕ влит** —
owner decision required (rebase на Wave III + PG-регрессия
финансовых контрактов). Hub не создаёт дублирующий ledger —
читает только существующие stores.

## 7. Residuals → SESSION 20 (незакрытые)

Независимый review residuals (из брифа) — перенесены без
закрытия:

- **R1.** Classic/Ultimatum publication identity — payload hashes.
- **R2.** History reconciliation — single found match до
  scan-exhaustion.
- **R3.** Ultimatum stale-claim takeover / Squad Hub recovery
  TTL — нет доказательства завершения ранней отправки.
- **R4.** Classic — stale state после authoritative store-read
  failure.
- **R5.** JSON recovery — verified non-commit vs unknown durable.
- **R6.** Financial UI — фактически credited amount после caps.
- **R7.** PR #97/#100 reconciliation + rollback plan vs durable
  intents.

Wave III blockers B1–B10 остаются в силе (см.
WAVE3_INTEGRATION_REPORT); B9 (live E2E) и B10 (squad_hub_state
adopt) — без изменений.

**SESSION 19 добавляет:**
- S19-1: Admin Hub — read-only; per-player balance lookup и
  финансовые мутации осознанно не вынесены в Discord (owner
  decision для будущего).
- S19-2: `admin_hub` ui_bindings kind добавлен в `_BINDING_KINDS`
  диагностики; legacy `squad_hub_state` adopt path (B10) не
  затронут.
- S19-3: Channel routing (#общение/#моменты/…) — SESSION 21;
  Hub не содержит routing-логики.
- S19-4: Quiz Time — не интегрирован (отдельный проект);
  compatibility requirements для #общение coexistence —
  SESSION 21/22.

## 8. Changed files (итого)

```
M  bot.py
A  cogs/admin_hub.py
A  services/admin_hub.py
A  views/admin_hub_view.py
A  tests/test_admin_hub.py
A  docs/refactoring5/ADMINISTRATION_INVENTORY.md
A  docs/refactoring5/ADMINISTRATION_PERMISSION_MATRIX.md
A  docs/refactoring5/ADMINISTRATION_UI_PREVIEWS.md
A  docs/refactoring5/SESSION19_HANDOFF.md
```

## 9. Verification

- `pytest tests/test_admin_hub.py` → 21 passed.
- `ruff check` на новых файлах → clean.
- Импорты `services.admin_hub`, `views.admin_hub_view`,
  `cogs.admin_hub` — OK.
- Live Discord/staging E2E — НЕ выполнялся (hard restriction:
  no live Discord mutations). Относится к SESSION 21 staging.

## 10. Remaining integration requirements

- SESSION 20: residuals R1–R7 + Wave III B1–B10.
- SESSION 21: channel routing/migration, public panels,
  staging E2E (включая `/admin hub` publish + callbacks,
  restart recovery persistent view).
- Owner decisions pending: Economy Control Center integration;
  `squad_hub_state` adopt removal (B10); welcome destination;
  dead bindings (`BR_DATA_CHANNEL_ID`, `ULT_ROLE_ID`,
  `MUTE_ROLE_ID`, `VOICE_CONTROL_ALLOWED_ROLE_IDS`).
