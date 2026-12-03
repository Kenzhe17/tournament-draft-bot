# SESSION 15 — Collection 4.0 Handoff

Ветка: `feat/social5-15-collection`
База: `integration/social-experience5 @ da15834` (frozen SHA).

## Что сделано

Магазин, инвентарь, кейсы, значки, серверные теги, разрешённые
услуги/роли и продажа предметов объединены в единый Collection
опыт под рабочим названием интерфейса **little things ♡**
(Soft Dark Social, компактные CV2-карточки). Финансовая
целостность сохранена через существующий durable-контур
`shop_purchase_ops_store` (`shop_operations` PG-таблица +
JSON-fallback). Удалённые категории (frames, color_roles, pets,
eggs, wardrobe) остаются запрещёнными — `collection_policy`
остаётся единственным источником правил. Исторические записи
владения не удалялись, компенсации не начислялись, migration
gate оставлен OFF.

## Реализованные интерфейсы

### Shop 4.0 — `views/shop2_view.py`

- Единый брендинг `SHOP_NAME = "little things ♡"` во всех
  заголовках (`**little things ♡ · r!z3**`).
- Главный экран: монеты, spendable REP, категории из реального
  каталога + `filter_allowed`, избранное/покупки/инвентарь.
- Категории (без новых, только из разрешённого каталога):
  `personal` (icons/tags/bundles), `roles`, `cases`, `services`.
- Карточка товара: название, emoji, редкость, назначение,
  цена в монетах и REP (`rep_price_for_amount`), требования,
  наличие у пользователя, доступность покупки. Запрещённые
  предметы не показываются как доступные.
- Owner-only catalog management сохранён без изменений
  механизма.
- Кейсы 3.0: превью показывает **реальные** шансы из
  `drop_rates` и реально доступные награды (`_case_item_pool`
  фильтрует `filter_allowed` + `item_available_now`), стоимость
  в монетах + REP, подтверждение, результат из durable-операции.
  Drop rates / rarity weights / reward pools не менялись.

### Inventory 4.0 — `views/inventory2_view.py`

- Сводка: монеты, spendable REP, всего предметов, экипировано,
  список экипированного с rarity-бейджами.
- Разделы динамические — строятся только из реально
  принадлежащих policy-allowed предметов: `all`, `equipped`,
  `icons`, `tags`, `bundles`, `roles` (+ service-предметы не
  показываются — услуги не инвентарь). Legacy `type_filter`
  (tag/icon/frame/color/role/bundle) отображается на новые
  разделы для совместимости со старыми вызовами.
- Карточка предмета → действия через единый service: экипировать/
  снять, подарить, продать (role-предметы — без продажи без
  подтверждённого снятия Discord-роли).
- Все действия ephemeral с re-auth владельца
  (`interaction.user.id != user_id` → `inv_forbidden`).
- Кнопка «КЕЙСЫ» ведёт на `build_cases_view` (открытие кейсов
  живёт в Shop 4.0).

### Collection UI helpers — `services/collection_ui.py` (новый)

- Маппинг `CosmeticRarity → rz-ключ`: basic→`shop_basic`,
  premium→`shop_premium`, elite→`shop_elite`,
special→`shop_special`. Шесть редкостей Whoami не смешиваются.
- `badge_*` ключи emoji-реестра — только визуальные ресурсы,
  ничего не выдают.
- `category_key_of`, `category_label`, `rarity_badge` —
  единая точка presentation-логики для shop/inventory.

## State machines

### Продажа — `kind="sell"` (`services/collection_service.py`)

```
reserved → (role-check для role-предметов) → merge_payload{ready}
        → credit sellop:{op_id} (idempotent, add_balance_once)
        → charged → remove_cosmetic + подтверждение отсутствия
        → done | unknown (shortfall/role_unconfirmed) → _recover_sell_op
```

- Коэффициент выкупа не менялся: **50% floor** от цены каталога.
- Все проверки (catalog existence, `item_allowed`, `is_sellable`,
  владение, pending-op на тот же предмет) повторяются внутри
  per-user `_user_lock` непосредственно перед мутацией.
- `MAX_BALANCE` проверяется до списания предмета — продажа не
  «съедает» предмет без полной выплаты (`balance_cap` → failed).
- Role-предметы: Discord-роль снимается и подтверждается
  фактически (`_role_absent_state`: absent/present/unknown)
  до ready-маркера; неопределённость → unknown → recovery.
- `/economy sell` (`cogs/sell.py`) делегирует в тот же
  `collection_service.sell_item` — единый UX и settlement.
  Хелперы `_role_absent_state`, `_ensure_role_removed`,
  `_credit_sale_once` вынесены в collection_service и
  ре-экспортированы для совместимости.

### Подарок — `kind="gift"`

```
reserved → charge(комиссия 10%, сгорает) → move_cosmetic
        (атомарно: sender+receiver, equipped=False у получателя)
        → подтверждение факта → done | charged → recover_gift_op
```

- Двухсторонние per-user locks в стабильном порядке user_id —
  gift A→B и B→A не deadlock'ятся.
- Проверки до списания комиссии: обе стороны сыграли ≥1 игру,
  владение отправителя, **отсутствие предмета у получателя**
  (нет двух экземпляров уникального предмета), policy.
- Возврат комиссии идемпотентен по `giftref:{op_id}` —
  `settle_pending_refund` (shopref:) gift-операции не трогает;
  `recover_pending` маршрутизирует kind="gift" в
  `recover_gift_op`, который различает «у получателя»→done,
  «у отправителя»→refunded, «нигде/у обоих»→refunded+review.
- Роли и услуги не передаются.
- `/economy gift` (`cogs/tournament.py`) и инвентарь используют
  один `gift_item`.

### Покупка/кейс — без изменений engine

`services/shop_purchase_service.py` — существующий durable
контур сохранён: per-op charge, grant, refund/review, recovery
contracts. Добавлена повторная проверка `item_allowed` и
policy-фильтрация компонентов бандлов на пути выдачи. Кейсы:
результат выбирается сервером в durable-операции; повторный
клик/timeout/reconnect не дают reroll или двойного открытия;
награды удалённых категорий не выдаются (case_store фильтрует
пул `filter_allowed`, denied-награда → review, не денежная
компенсация).

## Data & recovery contracts

- `shop_operations`: те же статусы reserved/charged/done/
  refunded/failed/unknown; новые kind="sell" и kind="gift".
- Sell-оп хранит `cosmetic` snapshot + `role_present_before` +
  `ready` маркер; `_recover_sell_op` (существующий) разрешает
  все ветки, `recover_sell_pending` sweeper покрывает sell/gift.
- Gift-оп хранит `from_user/to_user/to_guild/fee`; refund-ключ
  `giftref:{op_id}` отделён от `shopref:{op_id}` покупок.
- `merge_payload` в JSON-fallback режиме `shop_purchase_ops_store`
  исправлен: раньше всегда возвращал False (ломал sell/case без
  PG), теперь merge выполняется и персистится в JSON-файл.
- `InventoryStore.move_cosmetic` — новый атомарный
  (в пределах процесса) двухсторонний перенос с одним save():
  проверка владения отправителя и отсутствия у получателя ДО
  мутации; экипировка не переносится.
- Инвентарь остаётся JSON-backed (`player_inventory.json`) —
  тот же durability-контракт, что и раньше; PG используется для
  баланса/операций/грантов.

## Retired items — enforcement

`collection_policy` (`item_allowed`/`filter_allowed`) проверяется
на всех путях: purchase (shop_purchase_service), case reward
pool (case_store + preview), equip (inventory2_view),
sell/gift (collection_service), event rewards (review:
removed_item — существующий контракт), public display
(`utils/cosmetics.py` фильтрует экипировку, profile_hub
read-contract не тронут), admin grant (shop2_view owner view).
Записи владения retired-предметами сохраняются, но не
отображаются и не участвуют в действиях.

## Тесты

- `tests/test_collection4.py` (новый, ~20 тестов): sell
  success/not-owned/policy-denied/not-sellable/concurrent,
  gift success/self/duplicate/role/insufficient/recovery×3,
  `move_cosmetic` atomicity, rarity mapping, dynamic sections,
  case pool без removed-наград, inventory views.
- `tests/test_collection4_pg.py` (новый, 5 тестов, реальный
  PG через pgserver): sell durable done + идемпотентная выплата,
  crash-between-charge-and-remove recovery, gift durable done +
  идемпотентная комиссия, gift recovery по положению предмета
  (done у получателя / refunded у отправителя).
- `tests/test_shop2.py` — обновлён assert под новый брендинг.
- `tests/test_shop_audit_fixes.py` — `_ensure_role_removed`
  ре-экспортирован, все P0/P1 проверки проходят.
- Полный прогон: **2616 passed, 7 skipped** (~14 мин).

## Shared-file changes

- `cogs/sell.py` — делегирование в collection_service
  (−403 строк legacy-реализации, сохранён UX embed).
- `cogs/tournament.py` — `/gift` делегирует в `gift_item`;
  `/shop`, `/inventory` без изменений точек входа.
- `storage/shop_store.py` — `InventoryStore.move_cosmetic`.
- `storage/shop_purchase_ops_store.py` — JSON merge fix.
- `services/shop_purchase_service.py` — dispatch sell/gift в
  recovery, policy re-check на grant-путях.
- Общие storage/bot.py/settings_registry/renderer НЕ тронуты.

## Известные ограничения

- Инвентарь JSON-backed: `move_cosmetic` атомарен в пределах
  процесса + один save(); межпроцессной атомарности нет — тот
  же контракт, что у существующего инвентаря.
- Продажа начисляет монеты ДО удаления предмета (кредит →
  charged → remove → done): крах между credit и remove
  разрешается `_recover_sell_op` без потери/дублирования.
- `badge_*` emoji-ключи — только presentation; PNG/GIF будут
  позже, отсутствие custom emoji не блокирует.
- Legacy `/economy gift` показывает только icon/tag-предметы в
  embed; role/service отклоняются service-уровнем до embed.
- Миграционные/исторические операции удалённых категорий не
  получают компенсаций автоматически (по OWNER_DECISIONS).
