# I9.8 — Final Integration Gate: отчёт

Ветка: `integration/presence-social-i8`. Интегрирован
`feat/i9-7-badge-catalog` (коммиты `40647ef8` + merge `245bea1e`)
поверх I9.6 (`5c246edb`). Production deploy, изменения Discord-сервера,
production DB и booster strip НЕ выполнялись.

## 1. Объединение веток

`feat/i9-7-badge-catalog` ответвился от `57513784` (весь код I9.6);
пользователь закоммитил I9.7 (`40647ef8`) и влил integration
(`245bea1e`, конфликтов не было — integration добавлял только
docs/CI). В `-vc` worktree — fast-forward до `245bea1e`.

Пересечения проверены вручную по diff `57513784..HEAD`:

| Область | Результат |
|---|---|
| `config.py` | `COLLECTION_BADGE_KEYS`, `BADGE_EMOJIS` (env `EMOJI_BADGE_*`), `BADGE_EMOJI_FALLBACKS`, `get_badge_emoji`, ветка в `get_emoji` — добавлены рядом с I8.8 `ASSET_EMOJIS`, ничего не затёрто |
| `tools/discord_provision.py` | 44 → **64 назначения**: 29 ролей + 35 эмодзи (15 core + 20 `badge_*`, файлы `assets/roles/<key>.png`) |
| `tools/final_preview.py` | добавлена секция I9.7 (каталог, коллекция, 4 кейса, никнеймы); I9.6-секции сохранены |
| Каталог магазина | 21 legacy `icon_*` удалён из `default_shop_items`, seeds → `badge_shop_items()`; `bundle_shadow` → `badge_shadow` |
| Кейсы | `DEFAULT_CASE_DROP_RATES` — 4 стандартных кейса, кастомные не тронуты |
| Emoji registry | semantic keys, rank-эмблемы, GIF монеты, Unicode fallbacks — сохранены |
| Миграции | новых таблиц нет; `badge_catalog_reset` — JSON+PG, без компенсации |
| Release docs | `I9_RELEASE_CANDIDATE.md`, `I9_7_BADGE_CATALOG.md`, CI workflow — все на месте |

**Найден и исправлен дефект интеграции**: `tests/test_discord_provision.py`
ожидал 15 эмодзи (I9.6) — обновлён до 35 (15 core + 20 badge).

## 2. Финальная графика — реестр 64 назначений

- 20 цветовых ролей + 9 доп. ролей = 29 Discord-ролей
  (`assets/roles/*.png`, точные HEX из `catalog.json`).
- 15 core custom emoji (`assets/emoji/*.png`).
- 20 коллекционных custom emoji `badge_<key>` — те же
  `assets/roles/<key>.png` (15 regular + 5 booster).
- **64 назначения, 44 уникальных изображения** (20+9+15).
- Provisioning dry-run (`docs/i9_8_provision_dryrun.json`,
  snapshot `docs/i9_8_provision_snapshot_empty.json`):
  29 create + 35 create, 0 конфликтов, 0 missing files,
  warnings нет при tier 3; rollback_plan содержит все 35 имён.
- Org (Годжо) — **блокер сохранён**, замена не генерировалась.

## 3. Единое превью

`docs/riz3_final_preview.html` (3.77 MB, self-contained,
перегенерирован в `40647ef8` на этом же коде — merge не менял
код): все постоянные панели + вложенные меню, утверждённые
иллюстрации, 20 градиентов+иконок, 9 значков ролей, 15 core-эмодзи,
**новая секция I9.7** — каталог 20 значков с PNG/редкостью/ценой,
коллекция с никнеймами, 4 кейса с фактическими шансами, примеры
значков в турнирной карточке и REP-рейтинге (demo-разметка),
4 игры G2.3/G3 + GIF монеты, whoami/quiz, магазин/рейтинги.
Тёмная/светлая темы + mobile. Генератор: `tools/final_preview.py`.

Реальное отображение значков рядом с никнеймом — существующий
`utils/cosmetics.format_player_name` → `get_emoji(item.value)`
(`badge_<key>` → custom `<:badge_x:id>` или Unicode fallback);
используется в турнирных карточках/составах/рейтингах без
изменения дизайна (I9.7 новых мест отображения не добавлял).

## 4. Миграция I9.7 — верификация

`tools/badge_catalog_reset.py` (dry-run default, `--apply` по
разрешению). Проверено:

- **Полнота удаления**: dry-run на `data/` — ровно **21 legacy
  `icon_*`** найден (`docs/i9_8_badge_reset_dryrun.json`),
  `bundle_shadow` в bundle_fixes, 4 кейса к обновлению.
- **JSON+PG согласованность**: scratch-pgserver прогон
  `apply_pg` — удалены legacy из `shop_items`/`user_inventory`,
  20 `badge_*` досеяны (`INSERT ... ON CONFLICT DO NOTHING`),
  bundle очищен (`bundle_orphan` → `is_active=false`),
  tags/services/прочие категории не тронуты. JSON-ветка даёт
  идентичный итоговый набор иконок.
- **Идемпотентность**: повторный `apply_pg` → 0 deleted/0 seeded;
  повторный `plan_reset` → пустой план; `test_apply_json_twice_is_noop`.
- **Конкурентность/частичный сбой**: PG-удаления и bundle-апдейты —
  в одной транзакции; досев после коммита идемпотентен; JSON-запись
  атомарна (`tmp.replace`); backup в `data/backups/badge_reset_*/`
  до apply; обрыв между JSON и PG безопасен — повторный запуск
  досевает только недостающее.
- **Сохранность**: `shop_ops.json ops`-журнал, `case_history`,
  ledger, балансы, теги, рамки, услуги, color_roles — не трогаются
  (проверено в JSON-прогоне: `ops` сохранён, favorites очищены).
- **Тесты**: `tests/test_badge_catalog_i97.py` — 18/18
  (каталог, цены, реестр, миграция, идемпотентность, bundle cleanup,
  backup-restore roundtrip, dry-run).
- **Production reset НЕ выполнялся.**

## 5. Экономика — каталог и кейсы (требует утверждения владельца)

### Каталог значков (20)

| Значок | id | Редкость | Покупка | Продажа (50%) |
|---|---|---|---|---|
| Разбитое сердце | `badge_iskra` | basic | 700 | 350 |
| Тигр | `badge_yantar` | basic | 700 | 350 |
| Молния | `badge_sun` | basic | 700 | 350 |
| Кленовый лист | `badge_lime` | basic | 700 | 350 |
| Клевер | `badge_jade` | basic | 700 | 350 |
| Астрал | `badge_mint` | premium | 1750 | 875 |
| Оригами | `badge_sky` | premium | 1750 | 875 |
| Сюрикен | `badge_sapphire` | premium | 1750 | 875 |
| Лотос | `badge_iris` | premium | 1750 | 875 |
| Медуза | `badge_wisteria` | premium | 1750 | 875 |
| Поцелуй | `badge_sakura` | elite | 3500 | 1750 |
| Комета | `badge_ruby` | elite | 3500 | 1750 |
| Лапа | `badge_maple` | elite | 3500 | 1750 |
| Череп | `badge_pearl` | elite | 3500 | 1750 |
| Фантом | `badge_shadow` | elite | 3500 | 1750 |
| Лунный свет | `badge_moonlight` | special | 5950 | 2975 |
| Рассвет | `badge_dawn` | special | 5950 | 2975 |
| Ворон | `badge_cosmos` | special | 5950 | 2975 |
| Кицунэ | `badge_kitsune` | special | 5950 | 2975 |
| Эфир | `badge_ether` | special | 5950 | 2975 |

Пулы `item_<rarity>` = badges + tags той же редкости
(`shop_store.get_items_by_rarity`): basic 8 шт @700,
premium 14 @1750, elite 9 @3500, special 8 @5950 — цена внутри
редкости едина.

### P0-фиксы экономики (I9.7 Final, `f51f9876`)

- **Дубликат в кейсе = `item.sell_price` = floor(price × 0.5)**,
  а не 100%. `SELL_RATE=0.5` — единый расчёт для `/economy sell`
  и компенсации дубликата; идемпотентно (`add_balance_once`,
  ключ `caseop:{op_id}:dup`), recovery использует сохранённый
  amount.
- **Бонусы питомцев выведены** из `case_store` и `sell.py`
  (R1.3): pet_store не вызывается при открытии кейса/продаже;
  `pet_bonus` в результате — нулевой словарь. Способности в
  rob/gift/pay — утверждённая механика (`test_rob_pet_bonuses.py`).
- **Отображение шансов**: хардкод 50/20/30 в `shop_view` заменён
  расчётом из `drop_rates`.
- **badge_catalog_reset**: `post_check` после `--apply`
  (остатки legacy/badges/cases/bundles, `clean`-флаг) +
  `custom_case_warnings` — неизвестные ключи drop_rates
  кастомных кейсов (кастомные кейсы не ссылаются на id
  предметов: только `item_<rarity>`/`coins_N`/`nothing`,
  неизвестный ключ → «ничего»).

### Кейсы (точные `drop_rates`, сумма = 1.0)

| Кейс | Цена | Предмет | Монеты (100–5000) | Ничего | EV* | RTP* |
|---|---|---|---|---|---|---|
| Basic | 200 | 15% (12% basic + 3% premium) | 55% | 45% | 168.25 | **84.1%** |
| Premium | 500 | 15% (13% premium + 2% elite) | 55% | 45% | 398.75 | **79.8%** |
| Elite | 1000 | 15% (13% elite + 2% special) | 55% | 45% | 787.0 | **78.7%** |
| Special | 2000 | 15% special | 55% | 45% | 1446.25 | **72.3%** |

\* EV/RTP — точный монетный расчёт при `SELL_RATE=0.5`:
любой исход «предмет» (новый или дубликат) конвертируется в
0.5 × цены редкости; монетные исходы — номинал. EV **не зависит**
от заполненности коллекции и бонусов питомцев (выведены).
Скидок на кейсы нет (цена фиксирована + REP-комиссия
`rep_price_for_amount` — отдельная валюта). Все четыре кейса
ниже 100% RTP → отрицательное EV для игрока. Бандл
`bundle_shadow` (8000) vs сумма sell-цены компонентов (6500) —
арбитража нет. Цены/вероятности — из кода
(`DEFAULT_CASE_DROP_RATES`, `BADGE_PRICE`, `SELL_RATE`),
**утверждение владельца требуется** до production-миграции.

## 6. Release Gate

| Проверка | Результат |
|---|---|
| Полный pytest на едином SHA | **4086 passed, 7 skipped, 0 failed** (§7) |
| economy_bridge PG | **7/7** на отдельной disposable БД `econ_bridge_test` (pgserver, `TEST_DATABASE_URL` + `ALLOW_LOCAL_TEST_DB=1`) |
| React build | `npm run build` OK (tsc + vite, 65 modules, 1.6s) |
| Docker build/smoke | через CI (workflow triggers += ветка; локального Docker нет) |
| Миграции | аддитивны, новых таблиц нет; badge-reset верифицирован (§4) |
| Backup/restore | rehearsal выполнен: `riz3_backup.py create --writers-stopped` → `verify` (checksums + archive list + pg inspect) → `stage-data` в отдельный каталог (31 файл, live DATA_DIR не тронут); badge-reset backup перед apply; JSON backup→restore roundtrip в тестах |
| Staging readiness | чеклист I9.4 + provisioning dry-run на 64 ресурса готов |
| Restart recovery | persistent views, game sessions recovery, `sweep_guild` booster lifecycle — покрыто тестами |
| Retired entrypoints | аудит I9.1 актуален: команды/кнопки/replay отсутствуют, item gifts выключены |

## 7. Финальный SHA и регрессия

- Интеграционный SHA: **`b8ae6fe4`** (код — `d5e73d14`;
  merge `7b639b5a` feat/i9-7-badge-catalog с P0-фиксами
  `f51f9876`, поверх — docs).
- `pytest tests/`: **4089 passed, 7 skipped, 0 failed**
  (1120s, real-PG pgserver) на объединённом дереве.
  7 skipped — только `test_economy_bridge_pg.py` без
  `TEST_DATABASE_URL`; на отдельной disposable БД — 7/7 (§6).
- `tests/test_badge_catalog_i97.py`: 21/21 (включая P0-тесты
  dup=sell_price и pet_store); `test_discord_provision.py`: 8/8.
- Push: `integration/presence-social-i8` → `b8ae6fe4`;
  CI reconstruction workflow (pytest+PG, panel-build,
  docker-smoke, docker-build) запущен на ветке.
- Staging E2E подготовлен: `docs/I9_8_STAGING.md`.

## 8. Deliverables

- `docs/riz3_final_preview.html` — единый preview (этот SHA).
- `docs/i9_8_provision_dryrun.json` + `i9_8_provision_snapshot_empty.json`
  — provisioning plan 64 ресурсов.
- `docs/i9_8_badge_reset_dryrun.json` — migration dry-run (21 legacy).
- `docs/I9_7_BADGE_CATALOG.md` — каталог значков I9.7.
- Этот отчёт + обновлённый `I9_RELEASE_CANDIDATE.md`.

## 9. Оставшиеся блокеры

1. **20 `EMOJI_BADGE_*` Discord ID** — ждут загрузки эмодзи
   (provisioning tool готов; до ID — Unicode fallback).
2. **Цены/вероятности кейсов и значков** — требуют утверждения
   владельца (§5).
3. **Org-арт Годжо** — исходник/права не предоставлены.
4. **Staging E2E** — изолированная среда.
5. **Docker/CI smoke** — прогон после push.
6. **Production badge-reset** — только с разрешения владельца
   (`--apply` не выполнялся).
7. **Booster strip** — `RIZ3_BOOSTER_STRIP_ENABLED` OFF.
