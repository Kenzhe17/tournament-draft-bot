# SESSION 19 — Administration Permission Matrix

Три независимых слоя авторизации — не смешивать:

1. **Discord tier** (Hub, `services/admin_hub.resolve_tier`) —
   для `/admin hub` и всех `ahub:*` callbacks.
2. **Panel RBAC** (`control_center/rbac.py`) — для FastAPI Control
   Center; отдельная ролевая модель, гранты в
   `admin_role_permissions`.
3. **Командные проверки** (`utils/permissions.py`) — для
   существующих slash-команд и bot-side action handlers.

## 1. Discord tier (Admin Hub)

| Tier | Условие | Приоритет |
|---|---|---|
| `owner` | `user.id == BOT_OWNER_ID` | видит всё |
| `admin` | guild owner \| `administrator` perm \| `ADMIN_USER_IDS` | все разделы |
| `organizer` | роль `org` \| `ORG-1/2/3` (is_org_check) | ограниченный набор |
| `none` | всё остальное / сбой проверки | отказ (fail-closed) |

Замечания:

- `owner` — Discord-ID владельца бота, НЕ guild-owner и НЕ
  admin-perm. Owner видит все разделы, но это не даёт ему
  Discord-admin прав на мутации (те проверяются отдельно).
- `is_org_check` включает admin-проверки — organizer tier
  назначается только когда admin-проверки уже провалились.
- Любой exception в resolve_tier → `none`.

## 2. Видимость разделов Hub

| Раздел | min_tier | Содержимое |
|---|---|---|
| Участники | organizer | VAC count, access-панель, ORG_ROLE_MAP count |
| Турниры | organizer | bot_state snapshot по guild |
| Экономика | admin | pending/review счётчики shop ops, резервы, аудит |
| Развлечения | organizer | мини-игры, события, Whoami каталог |
| Голосовые | organizer | VC env-флаг, настройки, ограничения, pending |
| Карточки | admin | ui_bindings, repair-интенты Classic/Ultimatum |
| Настройки | admin | реестр (счётчики + feature-флаги), migration gate |
| Система | admin | service status, аудит, binding health (без fetch) |

Проверка — на КАЖДОМ `ahub:pick` callback: `authorize()` →
`resolve_tier` → `tier_at_least`. Отозванные права действуют
немедленно (нет кэша tier).

## 3. Discord callback security

| Угроза | Механизм |
|---|---|
| Неавторизованный callback | `authorize()` → ephemeral отказ + audit `admin_hub.access_denied` |
| Organizers → admin-разделы | `tier_at_least` per section + audit `admin_hub.section_denied` |
| DM-вызов | `guild is None` → отказ |
| Не-участник guild | `fetch_member` fails → отказ |
| Cross-guild данные | все коллекторы фильтруют по `interaction.guild.id`; shop ops `guild_id NOT NULL` фильтр строгий |
| Stale interaction | `response.is_done()` → followup; исключения → debug log |
| Подделка custom_id | `ahub:` namespace, `parse_custom_id` валидация сегментов; чужие id не перехватываются |
| Прямой вызов `/admin hub publish` | требуется tier ≥ admin поверх `@is_admin()` |
| Перезапись shared panel | private interactions всегда ephemeral; panel edit — только через `_publish` |

## 4. Panel RBAC vs Discord tier (несоответствия — by design)

| Действие | Discord tier | Panel perm |
|---|---|---|
| Открыть Hub | organizer+ | panel.view (viewer+) |
| Economy reads | admin | economy.manage |
| Finance mutation | — (нет в Hub) | economy.finance (owner/grant) |
| Settings mutation | — (нет в Hub) | settings.manage |
| RBAC управление | — | rbac.manage (owner) |
| VAC issue/revoke | admin+Administrator (cmd) / admin_check (action) | vac.manage |
| Tournament cancel | admin_check (action) / can_manage_tournament (cmd) | tournament.manage |

Admin-роль НЕ становится owner-level: `economy.finance`,
`rbac.manage` в панели — только owner/явный грант; в Discord —
нет финансовых мутаций вообще.

## 5. Существующие проверки (без изменений)

| Проверка | Файл | Уровень |
|---|---|---|
| `is_admin()` / `is_org()` decorators | utils/permissions.py | commands |
| `is_admin_check` / `is_org_check` | utils/permissions.py | callbacks, action handlers |
| `can_manage_tournament` | utils/permissions.py | tournament ops |
| `is_bot_owner()` | utils/permissions.py | owner-only cmds |
| `_verify_actor` (action requests) | services/admin_actions.py | bot-side defense-in-depth |
| `_gid` guild-scoping | control_center/routers/admin_modules.py | API |
| `require_perm` + `verify_csrf` | control_center/auth.py | API |
| `ensure_panel_enabled` re-auth | services/response_renderer.py | persistent panels |

## 6. Тесты

`tests/test_admin_hub.py` (21 тест): tier matrix ×6,
ordering, visible sections, custom_id roundtrip/foreign,
authorize DM/member-fetch/fail-closed, section-card gating
(organizer denied economy, allowed tournaments), unknown key,
collector fail-closed, economy guild isolation,
settings no-secret-values, component limits, persistent ids.
