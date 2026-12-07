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
| Emoji ID коллекционных значков | 20 | env `EMOJI_BADGE_*` (`badge_<key>`) | ⬜ не заданы |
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

## 10. I9.8 — Final Integration Gate (поверх I9.7)

- `feat/i9-7-badge-catalog` интегрирован fast-forward (`245bea1e`);
  пересечения config/provision/preview/shop/emoji/migrations/docs
  проверены, потерь нет. Исправлен `test_discord_provision.py`
  (15 → 35 эмодзи).
- Итоговый графический реестр: **64 назначения, 44 уникальных
  изображения** — 29 ролей + 15 core-эмодзи + 20 коллекционных
  эмодзи `badge_<key>` (те же PNG ролей I8.8).
- Коллекционный каталог: 20 значков (`services/badge_catalog.py`),
  редкости 5/5/5/5, цены 700/1750/3500/5950, boosters=special;
  отображение через `format_player_name`/`get_emoji` в существующих
  турнирных карточках и рейтингах.
- 4 кейса: `DEFAULT_CASE_DROP_RATES` (+5 п.п. предмету, «ничего»
  50%→45%); миграция `tools/badge_catalog_reset.py` удаляет 21
  legacy-значок + экипировку + favorites + bundle-ссылки —
  JSON/PG консистентность, идемпотентность и backup верифицированы.
- Provisioning dry-run на 64 ресурса: `docs/i9_8_provision_dryrun.json`.
- Полный отчёт: `docs/I9_8_INTEGRATION.md`.

## 11. Оставшиеся блокеры

1. **Discord role/emoji IDs** — 64 сущности ждут создания владельцем
   (29 ролей + 35 эмодзи; selects/эмодзи fail-closed до настройки —
   by design, Unicode fallbacks для значков).
2. **Цены/вероятности кейсов и значков I9.7** — требуют утверждения
   владельца (`docs/I9_8_INTEGRATION.md` §5).
3. **Badge-reset production** — `tools/badge_catalog_reset.py
   --apply` только с разрешения владельца.
4. **Org-арт Годжо** — исходник/права не предоставлены (I9.6).
5. **Staging E2E** — нужна отдельная среда (сервер/токен/БД).
6. **Docker/CI smoke** — прогон после push.
7. **Gradient/role-icon поддержка** — зависит от буст-уровня
   сервера; проверяется в staging, результат зафиксировать.
8. **Booster strip** — `RIZ3_BOOSTER_STRIP_ENABLED` остаётся OFF
   до staging + разрешения владельца.
