# Experience 4.0 — SHARED_FILES (Session 00)

Эксклюзивный реестр общих файлов. Правило: **только Session 08**
коммитит изменения в эти файлы — как интеграционные patches по
запросам сессий. Все остальные сессии работают в своих файлах и
поставляют patch requests.

Baseline для patches: `integration/experience4` @ `2a41d63e`
(= `abe1509c` + CI-trigger).

## Реестр

| # | Файл | Точки | Типичные patches | Patch requests от |
|---|------|-------|------------------|-------------------|
| S1 | `bot.py` (root entrypoint) | `setup_hook` (L180–660): `load_extension`, `add_dynamic_items`, `add_view`, `wrap_all_commands`; `on_ready` (L1248+); `on_app_command_error`; `_register_view`; `build_view_for_tournament` | регистрация новых persistent views, dynamic items, error handlers, restore-логика | 04 (meta/renderer wiring), 05/06/07 (views), 08 применяет |
| S2 | `cogs/groups.py` | `ROOT_GROUPS` кортеж | новые slash-группы/команды | владелец фичи + approve 00 |
| S3 | `services/settings_registry.py` | `_REGISTRY`, `register()` | новые `SettingDef` (feature flags, настройки панелей) | каждая сессия — additive; 08 мержит, проверяет дубли |
| S4 | `services/settings_service.py` | `get/peek/set` consumers | read-path helpers (если 01 расширяет) | 01 |
| S5 | `storage/db.py` | `init_db()` | новые `CREATE TABLE/INDEX IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS` | 04 (bindings), 05/06/07 (stores) → 08 |
| S6 | `utils/design/meta.py`, `utils/design/adapter.py` | `wrap_all_commands`, `compose`, `smart_view` | renderer-улучшения | **04 единолично**, 08 только merge |
| S7 | `.github/workflows/reconstruction.yml` | `on:` triggers, jobs | CI-покрытие | только 00/08; ослабление запрещено |
| S8 | `config.py` | env parsing, `guild_allowed` | новые env-флаги | владелец фичи → patch request |
| S9 | `control_center/routers/*`, `control_center/rbac.py` | API endpoints, permissions | admin-API для новых настроек | владелец фичи → patch request; RBAC-изменения только после 02 audit |
| S10 | `cogs/__init__.py` / extension loading | `load_extension` calls в `setup_hook` | новые cogs | владелец фичи → patch request |

## Patch request — формат

Сессия прикладывает к PR (или файл `docs/experience4/patches/<session>_<topic>.md`):

```
Target: S<n> <file> @ <symbol/lines>
Change: <что добавить/изменить, точный diff или описание>
Reason: <зачем>
Tests: <какие тесты покрывают>
Rollback: <как откатывается>
```

Session 08 проверяет: отсутствие конфликтов с другими patch requests,
additive-only для S3/S5, соответствие UI_CONTRACT, затем применяет
одним integration-коммитом на `integration/experience4`.

## Запреты

- Два PR с правками одного shared-файла не мержатся параллельно —
  08 сериализует.
- `DROP TABLE`/`DROP COLUMN`/`ALTER … DROP` в migrations — запрещены
  (см. UI_CONTRACT §5, RELEASE_GATES).
- Изменение публичных `custom_id` существующих элементов — запрещено
  (DECISIONS D-4).
- Удаление/изменение чужих persistent views, сообщений, данных —
  запрещено.
