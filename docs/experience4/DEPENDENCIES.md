# Experience 4.0 — DEPENDENCIES (Session 00)

Порядок работ и интерфейсы передачи. Источник: OWNERSHIP.md +
UI_CONTRACT.md.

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
  интегрирует одобренные PR в `integration/experience4`, собирает
  evidence. Не мержит в `feat/classic-riz3-cv2` — это решает владелец.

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

- **Staging**: hopeful-purpose (staging/e2e-all, stale) — live-проверки
  только после подтверждения изоляции (вопрос владельцу №1).
- **PR #74/#75**: независимы; мерж желателен до B-фазы, не блокер.
- **Events-expansion**: параллельный поток, конфликты маловероятны
  (другие файлы), но `bot/bot.py` setup_hook — общий hotspot;
  integration patch только через 08.
- **Railway deploy source**: подтверждено — `core` service привязан к
  `feat/classic-riz3-cv2`; любая другая ветка в source = запрещена.

## Риски

- R1: `setup_hook`/`groups.py` — contention между сессиями → митигируется
  integration-patch моделью (OWNERSHIP §shared).
- R2: отсутствие формального migration registry → риск неаддитивных
  правок `db.py` → правило D-3 (additive + db_migrations-style запись).
- R3: `feature.*` consumers_pending — флаг может «включаться» без эффекта
  → 01 обязан составить consumer-map до GO.
- R4: two Railway projects — риск тестов на prod guild → NO-GO без
  подтверждения test guild.
