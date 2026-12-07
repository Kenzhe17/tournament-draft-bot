# I9.7 — Коллекционный каталог значков (Badge Catalog Reset)

Старые коллекционные значки (`icon_*`) заменены на 20 утверждённых
графических ресурсов цветовых ролей I8.8. Механика значков не
перерабатывалась: значок — обычный `ShopItem(category="icons",
cosmetic_type=ICON)`, покупка/продажа/экипировка/кейсы/отображение
рядом с никнеймом работают через существующие потоки.

## Источник графики и имён

- PNG: `assets/roles/<key>.png` — те же 20 файлов, что у цветовых
  ролей I8.8 (15 regular + 5 booster).
- Имена: `assets/roles/catalog.json` через `services/role_catalog`
  (`RoleAsset.name`).
- Каталог значков: `services/badge_catalog.py` → `badge_shop_items()`
  (id = value = `badge_<key>`, category `icons`).

## Эмодзи-реестр

`config.py`: `COLLECTION_BADGE_KEYS` (20 ключей),
`BADGE_EMOJIS` (env `EMOJI_BADGE_<KEY>` = Discord emoji ID),
`BADGE_EMOJI_FALLBACKS` (Unicode), `get_badge_emoji(name)`;
`get_emoji("badge_<key>")` резолвит custom `<:badge_x:id>` или
fallback. PNG загружаются на сервер как custom emoji
`badge_<key>` — см. `tools/discord_provision.py` (35 эмодзи:
15 core + 20 badge).

Итоговый графический реестр: 29 значков Discord-ролей,
15 core custom emoji, 20 коллекционных custom emoji =
64 назначения, 44 уникальных изображения. Коллекционные значки
и цветовые Discord-роли полностью независимы.

## Редкости и цены

Распределение 5/5/5/5; цены по тирам прежних иконок:
basic 700 / premium 1750 / elite 3500 / special 5950 монет.
Booster-серия (moonlight, dawn, cosmos, kitsune, ether) —
special и падает только из Special-кейса.

## Кейсы

Четыре стандартных кейса (`basic/premium/elite/special`) —
новые `drop_rates` из `storage/case_store.py::
DEFAULT_CASE_DROP_RATES`: предметные пулы `item_<rarity>`
привязаны к значкам той же редкости (теги редкости сохраняются),
шансы перебалансированы (+5 п.п. к предмету в младших кейсах,
«ничего» 50% → 45%). Кастомные кейсы не затрагиваются.

## Финальная экономика (P0-фиксы)

- **Дубликат в кейсе = 50% цены предмета** (`item.sell_price`),
  а не 100%. Единый расчёт продажи: `ShopItem.sell_price` =
  `floor(price * SELL_RATE)` (`SELL_RATE = 0.5`), используется и
  `/economy sell` (`cogs/sell.py`), и компенсацией дубликата
  (`storage/case_store.py`).
- **Атомарность/идемпотентность**: награда фиксируется в
  `case_reward` payload ДО выдачи; грант — `add_balance_once`
  с ключом `caseop:{op_id}:dup` (и `:fb` для fallback). Recovery
  `_complete_case_reward` использует сохранённый `amount` и тот
  же ключ — повторная доставка не дублирует начисление.
- **RTP кейсов** (монетная EV, дубликат = продажа по 50% —
  EV не зависит от заполненности коллекции):
  Basic 200 → 168.25 (84.1%), Premium 500 → 398.75 (79.8%),
  Elite 1000 → 787.0 (78.7%), Special 2000 → 1446.25 (72.3%).
  Все четыре кейса ниже 100% RTP.
- **Legacy pets**: бонусы «Золотая лапа»/«Мимик» убраны из
  `cogs/sell.py` и `storage/case_store.py` (питомцы выведены
  в R1.3). `pet_bonus` в результате кейса — нулевой словарь для
  совместимости отображения. Способности питомцев в rob/gift
  (не sell/case/dup) — отдельная утверждённая механика,
  покрыта `tests/test_rob_pet_bonuses.py`.
- **Отображение шансов**: хардкод «Монеты 50% / Предмет 20% /
  Ничего 30%» в `views/shop_view.py` заменён расчётом из
  `case.drop_rates` (`_case_odds`).

## Миграция `tools/badge_catalog_reset.py`

```
python tools/badge_catalog_reset.py            # dry-run отчёт
python tools/badge_catalog_reset.py --apply    # применение
python tools/badge_catalog_reset.py --apply --data-dir PATH
```

Без компенсации; финансовая история, балансы, теги, рамки,
услуги и color_roles сохраняются:

- `shop_items.json` / PG `shop_items`: удаляются ВСЕ предметы
  `category="icons"`, кроме 20 `badge_*`; отсутствующие
  `badge_*` досеиваются (существующие строки не перезаписываются).
- `player_inventory.json` / PG `user_inventory`: записи старых
  значков удаляются (экипированные — тоже; отдельного хранилища
  экипировки нет).
- `shop_ops.json` → `favorites`: id старых значков вычищаются;
  журнал `ops` не трогается.
- `cases.json`: четырём стандартным кейсам проставляются новые
  `drop_rates`. PG-ветка кейсы не покрывает (таблица не
  используется в проде).

Перед `--apply` файлы копируются в
`data/backups/badge_reset_<utc-ts>/` (+ `manifest.json`).
PG-ветка (`DATABASE_URL`) чистит `shop_items`/`user_inventory`
в одной транзакции и досеивает `badge_*` через
`shop_catalog.seed_defaults`.

**Целостность**: кастомные кейсы не могут ссылаться на id
значков — `drop_rates` адресуют только корзины
`coins_N`/`item_<rarity>`/`nothing`; неизвестный ключ трактуется
как `nothing`. Прерывание между файловыми операциями безопасно:
каждый `--apply` идемпотентен, post-apply `post_check`
пересчитывает план по фактическому состоянию и показывает
остатки (`legacy_remaining`, `badges_missing`, `cases_pending`,
`bundles_pending`, `clean`). Реальный сброс — только в окне
обслуживания при остановленных экономических операциях
(план строится по snapshot; конкурентные правки между plan и
apply не учитываются).

**Production-сброс, создание эмодзи и деплой — только с
отдельного разрешения владельца.**

## Отображение (без изменений механики)

- `utils/cosmetics.py` (`format_player_name`, `display_name_for`)
  — единая точка ника+значок; используется турнирными карточками,
  составами, рейтингами и прочими местами.
- Legacy `icon_map` в `cogs/tournament.py` (gift) и
  `views/shop_view.py` (результат кейса) заменены на
  `get_emoji(item.value)` / резолв через `item_id`.
- `views/shop2_view.py` — результат кейса показывает эмодзи
  предмета; карточка предмета — `_icon_emoji(item.value)`.
- `bundle_shadow` теперь ссылается на `badge_shadow` вместо
  удалённого `icon_black_rose`.

## Превью

`tools/final_preview.py` → `docs/riz3_final_preview.html`,
секция «I9.7 · Коллекционные значки (20)»: каталог с реальными
PNG, коллекция, 4 кейса с фактическими шансами, примеры
значков рядом с никнеймом в турнирной карточке и рейтинге REP.

## Тесты

`tests/test_badge_catalog_i97.py` — каталог (20 шт., имена/
редкости/цены/emoji-резолв), миграция (dry-run без записей,
apply: удаление/досев/инвентарь/favorites/кейсы, сохранность
остального), кейсы (новые drop_rates суммируются в 1.0).
