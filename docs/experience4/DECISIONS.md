# Experience 4.0 — DECISIONS (Session 00)

Решения координатора + открытые вопросы. Формат: ID, статус, суть,
основание, что разблокирует.

## Принятые решения

### D-1. Base-ветка для PR сессий — `feat/classic-riz3-cv2` — ACCEPTED
Production deploy source = `feat/classic-riz3-cv2` (Railway `core`,
commit `abe1509c`). `main` не является production-линией (отстаёт,
PR #12 открыт). Все PR 01–08 → base `feat/classic-riz3-cv2`, кроме
интеграционной ветки 08 (`integration/experience4`), которая затем
идёт merge-PR в base.

### D-2. Events-expansion исключён из Experience 4.0 — ACCEPTED
PR #76/#77 и поток `integration/events-expansion` — отдельная
программа (сессии 00–26 в `.devin_sessions/`). Не rebase'ить, не
включать в integration/experience4. Общий hotspot `bot/bot.py` —
через integration patch (см. OWNERSHIP).

### D-3. Миграции — additive-only, единый стиль — PROPOSED
Формального migration registry нет (`storage/db.py` — ad-hoc
`IF NOT EXISTS` + точечный `db_migrations`). Правило для всех сессий:
новые таблицы/колонки — только `CREATE TABLE IF NOT EXISTS` /
`ADD COLUMN IF NOT EXISTS` + запись о применении по образцу
`db_migrations`. Owner общего слоя миграций — Session 04 (renderer
bindings) + Session 08 (integration review). Если 04 выберет
вариант «расширить info_store без новой таблицы» — отразить здесь
до мержа.

### D-4. Реестр custom_id — PROPOSED
Новые UI-элементы обязаны использовать `build_custom_id(kind, …)`
из renderer'а (04) с префиксами: `hub:` (tournament), `phub:` (player),
`info:` (07). Существующие public custom_id не менять. Реестр
префиксов — в UI_CONTRACT C-2; 04 добавляет parse/build helpers.

### D-5. Feature flags для новых панелей — PROPOSED
Новые панели регистрируются как `feature.<name>_enabled`,
default `False`, scope `both`. Включение — только на тестовом
guild через Control Center/SettingsService; массовое включение —
отдельное решение владельца после evidence.

### D-6. Сообщения и message bindings — PROPOSED
Единый слой `ui_message_bindings` (см. UI_CONTRACT C-4) vs расширение
`storage/info_store.py`. Решение финализирует 04 совместно с 08;
до этого сессии 05/06/07 хранят bindings через интерфейс, а не
напрямую в Discord API.

### D-7. Сессия 03 — только план — ACCEPTED
Никаких Discord-мутаций; выход — ACL-safe layout plan + вопросы
владельцу. Snapshot guild `1196165488565289012` — read-only
референс, не коммитить в Git.

### D-8. Координатор не управляет чужими ветками — ACCEPTED
PR #74/#75 — рекомендация владельцу к merge (CI green, clean);
агент не мержит. PR #40/#20/#44/#18 и старые #4–#11 → main —
вне scope, вынесены в questions.

## Открытые вопросы к владельцу (сводно, детали в BASELINE §5)

1. `hopeful-purpose`/`staging/e2e-all` — тестовый Discord-бот и guild?
   Допустимы ли live-проверки Experience 4.0 там?
2. Мержить ли #74/#75 в `feat/classic-riz3-cv2` до Phase B?
3. Подтвердить исключение events-expansion (#76/#77) из релиза 4.0.
4. Нужен ли полноценный staging-env в `riz3-classic` (по
   docs/control-center/STAGING.md) — или hopeful-purpose достаточен?
5. Старые PR в `main` (#4–#11, #40-статус, #20, #18, #44) — закрыть,
   retarget или оставить? Влияют на оценку «разрыва исправлений»
   между main и feat-линией.
6. Production deploy подтверждён как auto-deploy из
   `feat/classic-riz3-cv2` — верно?

## P0/P1/P2 реестр (требует наполнения сессиями 01/02/08)

| ID | Severity | Описание | Источник | Статус |
|----|----------|----------|----------|--------|
| P0-01 | P0? | Ошибка членства команды (наблюдалась ранее) — воспроизводимость не проверена | владелец/история | NOT VERIFIED |
| P0-02 | P1 | `feature.*` флаги с `consumers_pending` — включение без эффекта | settings_registry | OPEN → 01 |
| P0-03 | P1 | Разрыв fix-веток main↔feat (mm-vote, vote-watchdog, edit-debounce, ocr-rss, rob-pet, ultimatum-start) | git branches | OPEN → 01 |
| P1-01 | P1 | Нет staging-env в riz3-classic; hopeful-purpose stale | railway | OPEN → owner Q1/Q4 |
| P1-02 | P2 | PR #74/#75 не влиты | github | OPEN → owner Q2 |
| P2-01 | P2 | ~98 prefix-команд legacy — нет классификации active/hidden | code | OPEN → 01 |
| P2-02 | P2 | Нет единого message-binding/message-restore реестра | code | OPEN → 04/08 |
