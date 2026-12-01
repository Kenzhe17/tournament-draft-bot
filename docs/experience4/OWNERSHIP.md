# Experience 4.0 — OWNERSHIP (Session 00)

Согласовано по SESSION 00 §«Рабочая карта». Изменения — только через
PR координатору/владельцу; пересечения запрещены.

## Матрица сессий

| # | Сессия | Область | Разрешённые файлы/зоны | Запрещено |
|---|--------|---------|------------------------|-----------|
| 00 | Coordinator (эта) | архитектура, контракты, интеграция | `docs/experience4/*`, реестр решений | бизнес-логика модулей |
| 01 | Config resolver & diagnostics | чтение/диагностика конфигурации | `services/settings_service.py` (read-path), `services/settings_registry.py` (только additive SettingDef), `services/discord_cfg.py`, `tools/*audit*`, `config.py` (read) | изменение дефолтов/формул, запись prod-конфигов |
| 02 | Permission audit | аудит прав, ACL-модель | read-only по `control_center/rbac.py`, `utils/permissions.py`, `bot/checks.py`, views permissions; отчёты в `docs/` | изменение ACL/прав без решения владельца |
| 03 | Discord layout plan | только план реструктуризации каналов/ролей | `docs/experience4/layout*` и snapshot-анализ | любые мутации Discord, код бота |
| 04 | Design system & response renderer | `utils/design/*`, общий renderer ответов | `utils/design/**`, новый `services/response_renderer.py` (имя уточнить по коду), миграция ответов **вне** tournament hub/onboarding | бизнес-логика 05/06/07; palette/themes вне colors.py |
| 05 | Tournament Hub / read models | турнирные read-модели и hub | `services/tournament_*` read-части, новые `services/hub_*`/`views/tournament_hub*` — после handoff 04 | дублирование state в новой БД; изменение правил драфта |
| 06 | Player Hub / actions | player-facing hub и действия | `views/profile_view.py` (расширение), новые player hub views/actions, link/adapter к Tournament Hub | собственный турнирный движок; изменение ELO/экономики |
| 07 | Welcome / info / help | онбординг и инфо-панели | `services/welcome_card.py`, `services/info_*`, `cogs/info.py`, `views/help_view.py` | welcome_enabled дефолт, массовые миграции сообщений |
| 08 | Integration & test evidence | тест-матрица, интеграция, evidence | `tests/**` (additive), `docs/experience4/evidence*`, integration-ветка `integration/experience4` | merge в production-ветку, deploy |

## Shared extension points — единый владелец

Следующие места — **не** свободны для параллельных правок:

| Компонент | Файл | Владелец изменений |
|-----------|------|--------------------|
| Загрузка cogs / `setup_hook` | `bot/bot.py` (`setup_hook`, ~L160–660) | Session 04 (renderer/meta) + integration patch 08; остальные — запросом |
| Регистрация групп команд | `cogs/groups.py` | только через согласование (новые команды — владелец фичи + одобрение 00) |
| Reестр настроек | `services/settings_registry.py` | additive `SettingDef` разрешён всем; дубли ключей запрещены (register() бросает) |
| CV2 adapter/meta | `utils/design/{adapter,meta,containers}.py` | Session 04 единолично |
| Persistent view recovery | `bot/bot.py` блок L540–660 | Session 08 integration patch |
| `db_migrations`/schema | `storage/db.py` | additive only; новый формат миграций — DECISIONS.md D-3 |

## Правила владения файлами

1. Каждая сессия открывает PR с явным списком файлов; файлы вне
   таблицы — только после одобрения Session 00.
2. Если нужен чужой файл — запрос интерфейса координатору, не правка.
3. `views/*`, `cogs/*`, `services/*`, `storage/*` конкретного модуля
   принадлежат сессии-владельцу сценария (05/06/07) — 04 даёт только
   renderer-контракты.
4. Тесты сессии лежат в `tests/` с префиксом зоны (`test_hub_*`,
   `test_player_hub_*` …) — конкретные имена в DEPENDENCIES.md.
5. Events-expansion (`integration/events-expansion`, PR #76/#77 и далее)
   — отдельный поток; в Experience 4.0 не входит, не rebase'ить.

## Согласование PR

- #74 (backup rules) и #75 (whoami) — кандидаты на немедленный merge
  владельцем в `feat/classic-riz3-cv2`; от Experience 4.0 не зависят.
- #76/#77 — не включать автоматически (events-expansion base).
- Все PR сессий 01–08 → base `feat/classic-riz3-cv2` (или согласованная
  integration-ветка `integration/experience4` для 05–07 после handoff 04).
