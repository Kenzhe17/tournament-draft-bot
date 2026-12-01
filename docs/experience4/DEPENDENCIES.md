# Experience 4.0 — DEPENDENCIES (Session 00, rev.2)

Порядок работ и интерфейсы передачи. Источник: OWNERSHIP.md +
UI_CONTRACT.md + SHARED_FILES.md.

## Модель ветвления (rev.2)

- **Baseline SHA (все сессии):** `abe1509c92fbcec0a3097a42637c22647266b616`.
- **Integration branch:** `integration/experience4` @ `2a41d63e`
  (= baseline + CI-trigger коммит). Сессии ответвляются от неё.
- **PR target для сессий 01–08:** `integration/experience4`.
- **Production deploy source:** `feat/classic-riz3-cv2` — merge в
  неё = production deployment; агентам запрещён. Единый PR
  integration→production открывает только Session 08 в конце.
- **CI:** reconstruction.yml запускается на PR →
  `integration/experience4` и на push в неё — проверки всегда на
  точный HEAD кандидата, без merge и без deploy.

## Граф зависимостей

```
01 (config read-path) ──┐
02 (permission audit) ──┼──> 03 (layout plan, финал после 01/02)
                        │
04 (design/renderer) ───┴──> handoff контрактов ──> 05, 06, 07 (параллельно)
                                                        │
08 (integration/tests) <───────────────────────────────┘
        │
        └──> integration/experience4 → PR → owner review → (владелец) deploy
```

## Фазы

### Фаза A — параллельно, без блокеров (старт сразу)

- **01**: read-path `resolve_capabilities(guild_id)`, diagnostics-отчёт
  по `feature.*` consumers (`consumers_pending=True` список), инвентаризация
  env-флагов. Выход: `docs/experience4/capabilities.md` + API-сигнатура.
- **02**: permission audit-report: кто может что в control_center/rbac,
  checks.py, views; матрица «действие → требуемое право → текущая
  проверка → пробел». Выход: `docs/experience4/permissions_audit.md`.
  Только read-only + отчёт; код не менять.
- **03**: черновик Discord layout-плана по snapshot'у
  `riz3-server-audit-…json` (1893 members, 65 объектов, 49 ролей,
  65 explicit overwrites). Финал — после 01/02. Выход:
  `docs/experience4/layout_plan.md` + ACL-риски. Без live-мутаций.
- **04**: реализация renderer-контрактов C-1..C-4 (DTO, custom_id
  helpers, error mapping, bindings store), fixtures-формат C-5.
  Зависит только от существующего `utils/design` — можно стартовать
  сразу; handoff зафиксировать тегом/PR до начала 05/06/07.

### Фаза B — после handoff 04

- **05** Tournament Hub: read-модели поверх `storage/team_store`,
  `tournament_*`, `br_store` (только чтение state; источник истины —
  существующие сторы). Player Hub ссылается через link/adapter, без
  зависимости от нового движка.
- **06** Player Hub/actions: расширение `views/profile_view.py` +
  новые действия; использует capabilities из 01 и renderer из 04.
- **07** Welcome/info/help: `services/welcome_card.py`, `info_*`,
  `help_view.py`; default OFF, включение по guild.

### Фаза C — интеграция

- **08**: тест-матрица готовится заранее (список сценариев ниже),
  применяет patch requests на shared files, интегрирует одобренные
  PR сессий в `integration/experience4` (merge session-PR —
  прерогатива 08), собирает evidence. Финальный единый PR
  `integration/experience4 → feat/classic-riz3-cv2` открывает
  только при выполнении RELEASE_GATES; merge — владелец.

## Тест-матрица (черновик для 08, уточняется по ходу)

| Зона | Позитив | Негатив | Конкурентность/restart |
|------|---------|---------|------------------------|
| Tournament Hub | рендер 8/16/32, empty-state | нет прав, неактивный турнир | double-click, stale message_id |
| Player Hub | профиль/статистика/навигация | чужой guild, deleted user | повторный вход, рестарт бота |
| Info/Welcome | рендер панелей, help | guild без welcome_enabled | повторная отправка панели |
| Renderer | compose/smart_view round-trip | V1-сообщение + V2 view | edit после timeout |
| Flags | feature OFF → disabled UI | capabilities пусто | смена флага на лету (poll/NOTIFY) |
| Bindings | upsert/idempotent | чужой guild_id в custom_id | рестарт → recover views |

## Внешние зависимости / блокеры

- **Staging**: hopeful-purpose — изоляция ПОДТВЕРЖДЕНА
  (STAGING_VERIFICATION.md), но deployed commit `3b50191a` stale;
  live-проверки только после обновления deploy владельцем/08.
- **PR #74/#75**: независимы; только отдельное решение владельца в
  `feat/classic-riz3-cv2`; в integration/experience4 не включать.
- **Events-expansion**: полностью вне 4.0 (DECISIONS D-2);
  `bot.py`(root) setup_hook — общий hotspot → patch requests через 08.
- **Railway deploy source**: подтверждено — `core` service привязан к
  `feat/classic-riz3-cv2`; любая другая ветка в source = запрещена.
  Merge в `feat/classic-riz3-cv2` = production deployment.

## Риски

- R1: `setup_hook`/`groups.py` — contention между сессиями → митигируется
  integration-patch моделью (OWNERSHIP §shared).
- R2: отсутствие формального migration registry → риск неаддитивных
  правок `db.py` → правило D-3 (additive + db_migrations-style запись).
- R3: `feature.*` consumers_pending — флаг может «включаться» без эффекта
  → 01 обязан составить consumer-map до GO.
- R4: staging deployed commit stale (`3b50191a` vs baseline `abe1509c`)
  → live-проверки нового функционала невозможны до обновления
  deploy; unit/pgserver тесты не блокируются.
