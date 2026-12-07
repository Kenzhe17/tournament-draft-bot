# I9 — Release Candidate: итоговый отчёт

Ветка: `integration/presence-social-i8`. База: `6b980385` + I8.8
(`e82053f1`). Production deploy, реальные изменения Discord-сервера
и финансовые операции НЕ выполнялись.

## 1. Единый финальный SHA

**`099198c8`** (код — `a48313aa` + docs-коммиты; код идентичен
проверенному). Вся верификация I9.2/I9.3 — на этом SHA:

- `pytest tests/`: **4048 passed, 7 skipped, 0 failed** (958s,
  real-PG pgserver). 7 skipped — только `test_economy_bridge_pg.py`
  без `TEST_DATABASE_URL`; на отдельной тестовой БД `econ_bridge_test`
  все 7 проходят (7/7).
- `npm run build` (panel): OK — tsc + vite, 65 modules.
- `tools/d8_panel_preview.py` → `docs/d8_panels_preview.html`
  регенерирован: roles-панель в fail-closed состоянии до
  `discord.role_map`; games preview — `docs/i8_7_games_preview.html`.

## 2. I8.8 — финальная графика (интегрировано)

- 44 утверждённых значка: `assets/roles/` (29 PNG + `catalog.json`),
  `assets/emoji/` (15 PNG), `assets/asset_manifest.json`.
  Никакой новой графики; имена/цвета/силуэты — точная копия бандла.
- Эмодзи: `config.ASSET_EMOJIS` + `get_asset_emoji()` — env
  `EMOJI_ASSET_*`, Unicode fallbacks, без выдуманных ID; семантические
  ключи, rank-эмблемы, GIF монеты и Unicode fallbacks сохранены.
  Карта использования — `docs/I8_8_ASSETS.md`.
- Роли: `services/role_catalog.py` (каталог, role_map, назначение,
  dry_run_plan) + `services/role_selects.py` (persistent dispatcher
  `rz3:roles:{gid}:{kind}`) + roles-панель D8 (interactive только
  при настроенном `discord.role_map`, иначе owner freeze).
  Одна цветовая роль за раз; бустер-цвета — гейт BOOSTER_ROLE_ID при
  каждом клике; уведомления и пол независимы; admin/organizer/bot/
  member не выдаются через select; ACL/иерархия/права не менялись.
- Read-only dry-run: `role_catalog.dry_run_plan(guild)` — ID,
  наличие на guild, позиции, иконки/цвета, self_assign.

## 3. I9.1 — закрытие дефектов

| Дефект | Статус |
|---|---|
| `/invites` исторический REP | Уже ledger-based: `SUM(amount)` по `reputation_transactions` (`get_source_breakdown`), count×current нигде не используется. Подтверждено кодом. |
| 7 economy_bridge PG-тестов | **7/7 passed** на отдельной тестовой БД `econ_bridge_test` (pgserver + `TEST_DATABASE_URL` + `ALLOW_LOCAL_TEST_DB=1`). Раньше skip — только из-за отсутствия DSN. |
| Вероятностный blackjack natural-тест | Детерминирован: `deal_deck` раздаёт с конца списка — deck с A+K на конце даёт guaranteed natural; assert вместо skip. Pass. |
| SerializationError concurrent writes | Retry уже был (RR tx, SerializationError/Deadlock/UniqueViolation, 3 попытки). Увеличено до **5 попыток** — под устойчивой параллельной записью полный прогон больше не падал. Атомарность: snapshot — одна RR-транзакция, openings идемпотентны (`opening:{g}:{u}:{account}`). |
| RTP blackjack | Подтверждён Monte Carlo: basic strategy ≈ **79.95%** (win 43.6%/push 0.18%/loss 56.2% ×1.83). Дегенеративные стратегии: always_stand 71.7%, always_hit 29.8% — превышения 80% нет (hit/stand-only, базовая стратегия близка к оптимуму). |
| Retired mini-games entrypoints | Аудит: живых команд/кнопок/replay нет — cogs не загружаются, view-файлы мёртвые, seed is_active=false, sync деактивирует все не-G3, Control Center 409 на реактивацию. stats.py показывает только исторические данные. |
| Item gifts | Остаются выключенными (`RIZ3_ITEM_GIFTS_SINGLE_WRITER` не включён). |

## 4. I9.2 — интеграционная проверка (покрытие)

- Панели D8: `test_d8_panels.py` + `test_social_panels.py` +
  `test_social_tickets_pg.py` — publish, CAS, persistent views,
  fail-closed, ticket service gating, social.jpg banner.
- Presence + 3 REP: `INSTALL_COST_REP=3`, первая установка бесплатна —
  `presence_status_policy` + тесты presence.
- Приглашения +3 REP: `REP_INVITE_AMOUNT` default 3, registry,
  UI-тексты, info-файл; ledger не пересчитан.
- 4 мини-игры + версии правил: `game_rules` (g3.0/bj2.0.0),
  versioned `gross_payout`, legacy settlement сохранён.
- Recovery: `cogs/games/recovery.py` + `test_game_sessions_pg.py`.
- Магазин/инвентарь/кошелёк/банк: `test_shop_*_pg.py`,
  `test_economy_*_pg.py`, Inventory 2.0 (R4.6).
- Whoami/Quiz Time/ивенты/турниры/ставки: существующие PG-тесты
  (`test_whoami_v2`, `test_quiz_time_*`, `test_events2_*`,
  `test_br_*`, `test_ultimatum_*`, tournament stakes).
- Control Center: `games_api` G3 overlay + retired-409,
  React build OK.
- Репутация/отношения/дни рождения/рейтинги: `test_reputation*`,
  `test_ratings*`, `test_birthday*`.
- Persistent views: DynamicItem registrations (ratings, roles,
  tickets, hub) + `to_components()` serialization.
- Роли/эмодзи: `test_role_catalog.py` (12), `test_d8_panels.py`.

## 5. I9.3 — технические гейты

- `pytest tests/`: **4048 passed, 7 skipped, 0 failed** — финальный
  прогон на `a48313aa` (§1). Единственная правка после предыдущего
  прогона — фикстура `test_nickname_change.py` (seed service item).
- Real-PG: pgserver-фурнитура по всему набору `*_pg.py`;
  economy_bridge — отдельная тестовая БД (выше).
- React/Vite: `npm run build` OK (tsc + vite, 65 modules).
- Docker build/smoke: локального Docker нет → **CI** (как I8.6).
- Миграции: схема управляется кодом (`install_schema`,
  аддитивные `IF NOT EXISTS` при старте); I8.7/I8.8 новых таблиц
  не добавляли (`discord.role_map` — настройка, ассеты — файлы;
  `sql/social_tickets.sql` — аддитивен). Проверка на копии БД —
  покрыта pg-тестами установки схемы.
- Backup/restore: R3.6 (`tools/riz3_backup.py`, SHA-256,
  staging-restore, owner-only `/backups/status`) — интегрирован
  в I8.6, без изменений.
- RAM/CPU/PG pool/Gateway/loop latency: R3.5 диагностика
  (`runtime_diagnostics`, `admin_snapshots`) + R5.1–R5.2
  (bounded pools, timeouts, shutdown).
- Параллельные сессии/идемпотентность: PG-тесты сессий, ledger
  operation_id conflict-verification, CAS fencing.

## 6. I9.4 — Staging E2E (подготовка, не выполнено)

Требуется отдельный сервер/токен/БД (НЕ production). Чеклист —
`docs/I8_8_ASSETS.md` §Staging + ниже:

- публикация всех D8-панелей `/d8panel <slot>`;
- роли: создать 29 ролей, заполнить `discord.role_map`, проверить
  selects, взаимоисключение, бустер-гейт, рестарт;
- эмодзи: загрузить 15 PNG, прописать `EMOJI_ASSET_*`, проверить
  читаемость 16–20px на темах;
- градиенты/role icons — реальный клиент desktop+mobile, зафиксировать
  ограничения буст-уровня (НЕ подменять молча);
- ephemeral-флоу, кнопки после рестарта, все сценарии.

## 7. Необходимые ID (таблица для владельца)

| Сущность | Кол-во | Где задаётся | Статус |
|---|---|---|---|
| Discord role ID каталога | 29 | `discord.role_map` json | ⬜ не заданы |
| Emoji ID core-набора | 15 | env `EMOJI_ASSET_*` | ⬜ не заданы |
| BOOSTER_ROLE_ID | 1 | env | ✅ `1207709399016013887` |
| ACCESS_ROLE_ID | 1 | env | ✅ `1566949895078940672` |
| Channel IDs панелей | 7+3 | `discord.*_panel_channel_id`, rules/chat/ticket | задаются при публикации |

## 8. Планы

**Реконструкция сервера:** роли создаются вручную владельцем
(точные HEX-пары — `assets/roles/catalog.json`), иконки —
`assets/roles/*.png`, затем `discord.role_map`. Эмодзи —
`assets/emoji/*.png` под ключевыми именами + `EMOJI_ASSET_*`.

**Миграции:** нет новых таблиц; `install_schema` аддитивен;
`discord.role_map` — новая настройка (default `{}`); retired
мини-игры `is_active=false` (обратимо через CC, команды нет).

**Релиз:** merge в целевую ветку → CI (pytest + React + Docker
build/smoke) → staging E2E → owner approval → production deploy.

**Rollback:** git revert до пред-релизного SHA; `discord.role_map`
очистить → selects вернутся в freeze; retired-игры остаются
неактивными (история нетронута); таблицы не удаляются.

## 9. I9.6 — Final Visual Integration (поверх I9.5)

- Утверждённые иллюстрации подключены: `assets/panels/info.webp`,
  `roles_top/bottom.webp` → `attachment://` в info/roles карточках
  + File при publish/edit (`services/d8_panels.py PANEL_ART`).
- Org (Годжо): исходник не предоставлен, права не подтверждены →
  **блокер**, панель без изображения.
- `docs/riz3_final_preview.html` — единый self-contained preview
  (темы, mobile, REAL/DEMO/FAIL-CLOSED теги); генератор
  `tools/final_preview.py`.
- Booster lifecycle: `services/booster_role_lifecycle.py` +
  `cogs/booster_roles.py` — только managed booster-роли, двойная
  перепроверка, rate limit, аудит, sweep; **флаг выключен**.
- Provisioning: `tools/discord_provision.py` — dry-run 44 ресурсов,
  идемпотентность, журнал, rollback; `--apply` default OFF.
- CI: workflow triggers += `integration/presence-social-i8`
  (pytest + panel + docker smoke).
- Подробности: `docs/I9_6_RELEASE_READINESS.md`.

## 9a. I9.7 — Badge Catalog Reset (поверх интеграции I8/I9.6)

Ветка `feat/i9-7-badge-catalog`, финальный SHA **`f51f9876`**
(merge `245bea1e` с `integration/presence-social-i8` + фиксы
`5cd43a8c`, `f51f9876`). Полная регрессия `pytest tests/` на
этом SHA: **4089 passed, 7 skipped, 0 failed** (998s,
real-PG pgserver) — §11.

- **Каталог**: 20 коллекционных значков `badge_<key>` из 20 PNG
  цветовых ролей I8.8 (`services/badge_catalog.py`,
  `assets/roles/catalog.json`), rarity 5/5/5/5, цены
  700/1750/3500/5950. Старые `icon_*` удаляются миграцией.
- **Эмодзи**: 20 `EMOJI_BADGE_*` env + Unicode fallbacks;
  provisioning — 35 эмодзи (15 core + 20 badge); реестр
  64 назначения / 44 уникальных изображения.
- **Кейсы**: 4 стандартных кейса — новые `drop_rates`
  (`DEFAULT_CASE_DROP_RATES`): 45% ничего / 40% монеты /
  15% предмет; пулы `item_<rarity>` = значки+теги своей
  редкости. Цена 200/500/1000/2000.
- **P0 duplicate payout**: компенсация дубликата =
  `item.sell_price` = `floor(price*0.5)` — единый расчёт с
  `/economy sell` (`ShopItem.sell_price`, `SELL_RATE=0.5`).
  Атомарно: `case_reward` фиксируется до выдачи, грант —
  `add_balance_once` (`caseop:{op}:dup`), recovery не
  дублирует. RTP: 84.1% / 79.8% / 78.7% / 72.3% — все <100%
  независимо от коллекции.
- **P0 legacy pets**: бонусы «Золотая лапа»/«Мимик» убраны из
  продажи и кейсов (включая dup-компенсацию) — питомцы
  выведены в R1.3. Способности в rob/gift — отдельная
  механика на уже существующих питомцах (вне scope, покрыта
  `test_rob_pet_bonuses.py`).
- **Миграция** `tools/badge_catalog_reset.py`: dry-run по
  умолчанию, `--apply` с backup в `data/backups/`, чистит
  каталог/инвентарь(вкл. equipped)/favorites/bundle-списки,
  досеивает `badge_*`, обновляет 4 кейса. Идемпотентна;
  post-apply `post_check` показывает остатки; кастомные кейсы
  не могут ссылаться на id значков (только rarity-корзины).
  PG-ветка — одна транзакция. Production-сброс — только в окне
  обслуживания, с разрешения владельца.
- **Отображение**: без новых мест — `format_player_name` /
  `get_emoji(item.value)`; устаревший хардкод шансов кейсов
  (50/20/30) заменён расчётом из `drop_rates`.
- **Тесты**: `tests/test_badge_catalog_i97.py` — 21 тест
  (каталог, эмодзи, миграция JSON apply/idempotency/bundle/
  backup-restore, dup=50%, pet_store не вызывается).
- **Документация**: `docs/I9_7_BADGE_CATALOG.md`;
  превью — секция I9.7 в `docs/riz3_final_preview.html`
  (реальные PNG, каталог, коллекция, кейсы, примеры ников).
- **Не выполнено (по ограничениям)**: production-сброс, создание
  Discord-эмодзи, деплой — ждут разрешения владельца; цены и
  вероятности кейсов — предложения, требуют утверждения.

## 10. Оставшиеся блокеры

1. **Discord role/emoji IDs** — 44 сущности ждут создания владельцем
   (селекты/эмодзи fail-closed до настройки — by design).
2. **Staging E2E** — нужна отдельная среда (сервер/токен/БД).
3. **Docker smoke** — только CI.
4. **Gradient/role-icon поддержка** — зависит от буст-уровня
   сервера; проверяется в staging, результат зафиксировать.
5. **Auto-strip booster-цвета при потере буст-статуса** — сейчас
   блокируется выбор; автоматическое снятие выданной роли требует
   отдельного согласованного плана (member_update listener).

## 11. I9.7 — финальный gate

- `pytest tests/` на `f51f9876`: **4089 passed, 7 skipped,
  0 failed** — полный прогон на едином итоговом SHA
  (заменяет прогоны на `245bea1e`/`5cd43a8c`).
- CI/Docker: workflow `reconstruction.yml` срабатывает на push в
  `integration/presence-social-i8` (pytest + panel build +
  docker build/smoke) — сработает при финальном merge;
  локального Docker нет, как и в I9.6.
- Превью: `docs/riz3_final_preview.html` регенерирован
  (`tools/final_preview.py`), секция I9.7 с реальными PNG.
- Экономика кейсов пересчитана под dup=50%: RTP
  84.1/79.8/78.7/72.3% — все ниже 100% при любой коллекции.
