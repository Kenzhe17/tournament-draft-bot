# Experience 4.0 — DECISIONS (Session 00, rev.2)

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
включать в integration/experience4. Общий hotspot `bot.py` (root
entrypoint, setup_hook) — через integration patch (см. OWNERSHIP).

### D-3. Миграции — additive-only, единый стиль — ACCEPTED (rev.2)
Формального migration registry нет (`storage/db.py` — ad-hoc
`IF NOT EXISTS` + точечный `db_migrations`). Правило для всех сессий:
новые таблицы/колонки — только `CREATE TABLE IF NOT EXISTS` /
`ADD COLUMN IF NOT EXISTS` + запись о применении по образцу
`db_migrations`. `storage/db.py` — shared file: правки только через
patch request → Session 08 (SHARED_FILES.md S5). DROP в rollback
запрещён (UI_CONTRACT F-6).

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
PR #74/#75 — только отдельное решение владельца в
`feat/classic-riz3-cv2`; **не** включать в `integration/experience4`.
PR #76/#77 и events-expansion — полностью вне 4.0.
Старые PR/fix-ветки не закрывать/не retarget/не cherry-pick
автоматически — Session 01 верифицирует patch-equivalence.

### D-9. Integration branch и baseline — ACCEPTED (rev.2)
`integration/experience4` создана от `abe1509c` (проверенный
baseline), HEAD `2a41d63e` (baseline + CI-trigger). Все сессии
ветвятся от неё; PR base = `integration/experience4`. Единый
PR в `feat/classic-riz3-cv2` открывает только Session 08.
**Никто не мержит в production-ветку** — merge = deploy.

### D-10. Production entrypoint — ACCEPTED (rev.2)
Runtime entrypoint — корневой `bot.py` (`python bot.py`;
Dockerfile CMD, nixpacks `[start]`). Пакет `bot/` — legacy,
в Docker-образ не входит. Все ссылки в документации исправлены;
legacy-код не изменяется.

### D-11. Staging = hopeful-purpose — ACCEPTED с оговорками (rev.2)
Изоляция подтверждена read-only (STAGING_VERIFICATION.md):
другой токен/БД/guild/volume. Оговорки: deployed commit stale,
bot-username не подтверждён (требует токен — владельцу),
env-набор меньше prod. Live-проверки — только после обновления
deploy до проверяемого SHA. Новый staging env НЕ создавать.

### D-12. CI на integration без merge/deploy — ACCEPTED (rev.2)
`reconstruction.yml` расширен аддитивно: `pull_request` base
`integration/experience4` + `push` на `integration/experience4`.
Все 4 job (python-and-postgres, panel-build, docker-smoke,
docker-build) бегут на точный integration HEAD. Существующий CI
не ослаблен. Изменение — коммит `2a41d63e` на integration-ветке
и в PR #78.

### D-13. Exclusive shared-file ownership — ACCEPTED (rev.2)
Shared файлы (bot.py root, cogs/groups.py, settings_registry.py,
storage/db.py, persistent view registration, global error
handlers, CI, config.py, control_center RBAC/routers) —
правит только Session 08 через patch requests (SHARED_FILES.md).
Session 04 — renderer/CV2 helpers/DTO/UI contracts;
Session 01 — capability resolver + config diagnostics.

### D-14. Strict release gate — ACCEPTED (rev.2)
Отсутствие staging/E2E evidence = NO-GO; обхода критических
проверок через принятие риска владельцем нет. P0/ACL/потеря
данных/поломка активных турниров/неподтверждённый rollback —
абсолютные стоп-факторы.

## Открытые вопросы к владельцу (rev.2 — обновлено)

1. Подтвердить bot-identity staging-сервиса вручную (отдельное
   приложение по токену — почти наверняка, но username не
   проверялся). Опционально `/whoami` на тестовом сервере.
2. Кто и когда обновляет staging deploy (`staging/e2e-all` или
   `integration/experience4`) до проверяемого SHA перед live-
   проверками Phase B/C? Deploy staging — действие владельца.
3. PR #74/#75 — мержить в `feat/classic-riz3-cv2` отдельным
   решением? Не включать в integration/experience4 без решения.
4. Подтвердить: events-expansion (#76/#77) полностью вне 4.0.
5. Старые PR в `main` (#4–#11) и в feat (#40, #20) — оставить;
   Session 01 проверит patch-equivalence, решение о судьбе PR —
   за владельцем.
6. Подтвердить auto-deploy: merge в `feat/classic-riz3-cv2` =
   production deployment (Railway source branch `core`).
7. Мержить ли PR #78 (docs rev.2) — docs-only, безопасно.

## P0/P1/P2 реестр (требует наполнения сессиями 01/02/08)

| ID | Severity | Описание | Источник | Статус |
|----|----------|----------|----------|--------|
| P0-01 | P0? | Ошибка членства команды (наблюдалась ранее) — воспроизводимость не проверена; до проверки live на staging — блокер GO | владелец/история | NOT VERIFIED |
| P0-02 | P1 | `feature.*` флаги с `consumers_pending` — включение без эффекта | settings_registry | OPEN → 01 |
| P0-03 | P1 | Разрыв fix-веток main↔feat (mm-vote, vote-watchdog, edit-debounce, ocr-rss, rob-pet, ultimatum-start) | git branches | OPEN → 01 (verification only) |
| P1-01 | P1 | Staging deploy stale (`3b50191a`) — live-проверки 4.0 невозможны до обновления | railway | OPEN → owner Q2 |
| P1-02 | P2 | PR #74/#75 не влиты — независимы от 4.0 | github | OPEN → owner Q3 |
| P2-01 | P2 | ~98 prefix-команд legacy — нет классификации active/hidden | code | OPEN → 01 |
| P2-02 | P2 | Нет единого message-binding/message-restore реестра | code | OPEN → 04/08 |
| P2-03 | P2 | `services/tournament_lifecycle.py` fallback `import bot` резолвится в legacy-пакет `bot/` → вероятно dead path | code review | OPEN → 02/05 (report only) |
| P2-04 | P2 | CI на integration HEAD появился только с `2a41d63e`; до него проверки — per-PR | github actions | RESOLVED (rev.2) |
