# Experience 4.0 — OWNERSHIP (Session 00, rev.2)

Согласовано по SESSION 00 §«Рабочая карта» + follow-up ревью.
Изменения — только через PR в `integration/experience4`; финальный
merge в `feat/classic-riz3-cv2` делает только владелец.

## Модель ветвления (строго)

```
session-ветки ──PR──> integration/experience4 ──единый PR──> feat/classic-riz3-cv2
                        (CI на каждый PR/push)                  (deploy source)
```

- **Baseline SHA для всех сессий: `abe1509c92fbcec0a3097a42637c22647266b616`.**
- Каждая сессия ответвляется от `integration/experience4` (HEAD
  `2a41d63e` = baseline + CI-trigger) и открывает PR с base
  `integration/experience4`.
- Никто не мержит в `feat/classic-riz3-cv2`. Merge в production-ветку
  приравнивается к production deployment (Railway auto-deploy) —
  запрещён агентам.
- Единый integration PR `integration/experience4 → feat/classic-riz3-cv2`
  открывает Session 08 в конце; до этого integration-ветка не
  является deploy source.

## Матрица сессий

| # | Сессия | Область | Владеет | Поставляет остальным |
|---|--------|---------|---------|----------------------|
| 00 | Coordinator | архитектура, контракты, docs/experience4, integration-ветка | `docs/experience4/**`, `.github/workflows/reconstruction.yml` (только coordinator), `integration/experience4` | UI_CONTRACT, DEPENDENCIES, handoff |
| 01 | Config resolver & diagnostics | конфигурация read-path | `services/capabilities.py` (новый), diagnostics в `tools/`/`docs/`, consumer-map `feature.*` | `resolve_capabilities(guild_id) -> frozenset[str]`, отчёт consumers_pending |
| 02 | Permission audit | аудит прав | read-only по `control_center/rbac.py`, `utils/permissions.py`, checks в cogs; отчёт `docs/experience4/permissions_audit.md` | матрица действие→право→пробел; код не менять |
| 03 | Discord layout plan | только план | `docs/experience4/layout_plan.md` + ACL-риски | финальный план после 01/02 |
| 04 | Design system & response renderer | `utils/design/**`, renderer, DTO, custom_id helpers, UI-контракты | `utils/design/**`, `services/response_renderer.py` (новый), fixtures-формат | RenderResult/UiAction/UiError, `build_custom_id`/`parse_custom_id`, bindings store, error mapping |
| 05 | Tournament Hub / read models | турнирные read-модели | `services/hub_tournament*` (новые), read-части поверх `storage/*` | hub views после handoff 04 |
| 06 | Player Hub / actions | player-facing hub | `views/profile_view.py` (расширение), `views/player_hub*` (новые) | player actions, link/adapter к 05 |
| 07 | Welcome / info / help | онбординг/инфо | `services/welcome_card.py`, `services/info_*`, `cogs/info.py`, `views/help_view.py` | info/help panels, default OFF |
| 08 | Integration & test evidence | integration patches, тест-матрица, evidence | **единственный**, кто правит shared files (см. SHARED_FILES.md); `tests/**` additive; `docs/experience4/evidence*`; единый integration PR | merge session-PR в integration/experience4, evidence checklist |

## Эксклюзивное владение shared-файлами (rev.2 — жёстко)

Эти файлы/точки — **только Session 08** применяет согласованные
integration patches. Сессии 01–07 предоставляют интерфейсы, тесты и
**patch requests** (diff/описание в своём PR или `docs/experience4/patches/`),
не коммитят правки напрямую.

| Shared-компонент | Файл/точка | Что патчится | Кто готовит patch request |
|------------------|-----------|--------------|---------------------------|
| Entrypoint | `bot.py` (root) — `setup_hook` L180+, `on_ready` L1248+ | регистрация новых views/cogs/flags | 04 (renderer/meta), 05/06/07 (views), 08 применяет |
| Группы команд | `cogs/groups.py` | новые команды/группы | владелец фичи + одобрение 00 |
| Реестр настроек | `services/settings_registry.py` | новые `SettingDef` | каждая сессия — additive ключи через patch request 08 (дубли запрещены: `register()` бросает) |
| CV2 meta/adapter | `utils/design/{meta,adapter}.py` | wrap_all_commands, compose | 04 единолично (не shared для 05–07) |
| Persistent view recovery | `bot.py` L540–620 + `add_dynamic_items` | новые persistent views | 05/06/07 → patch request → 08 |
| Global error handlers | `bot.py` `on_app_command_error`, `tree.on_error` | обработчики ошибок | только 08 по согласованию |
| Миграции/схема | `storage/db.py` `init_db` | новые таблицы/колонки | additive only; patch request → 08 (см. SHARED_FILES.md) |
| CI | `.github/workflows/reconstruction.yml` | триггеры/jobs | только 00/08; не ослаблять |

## Правила владения файлами

1. PR сессии перечисляет файлы; файлы вне его зоны — только после
   одобрения Session 00 (запрос в PR description).
2. Чужой файл нужен → интерфейс/patch request координатору или 08,
   не правка.
3. `views/*`, `cogs/*`, `services/*` модуля принадлежат сессии-
   владельцу сценария; 04 даёт только renderer-контракты.
4. Тесты — `tests/` с префиксом зоны (`test_hub_*`,
   `test_player_hub_*`, `test_info_*` …); 08 собирает матрицу.
5. Events-expansion (`integration/events-expansion`, PR #76/#77) —
   отдельный поток; в `integration/experience4` не входит, не
   rebase'ить, чужие worktrees не трогать.
6. Старые PR/fix-ветки не закрывать, не retarget, не cherry-pick
   автоматически — Session 01 верифицирует эквивалентность.

## Согласование PR

- PR #74/#75 — только по отдельному решению владельца в
  `feat/classic-riz3-cv2`; **не** cherry-pick в integration/experience4.
- Все PR сессий 01–08 → base `integration/experience4`.
- PR #78 (этот docs PR) → `feat/classic-riz3-cv2`; мерж — только
  владелец.
