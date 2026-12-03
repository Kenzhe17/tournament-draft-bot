# Compensation Report — SESSION 10

**Статус: BLOCKED.** Компенсации НЕ начислены. Пользовательские активы НЕ уничтожены. Все удаляемые активы остаются в БД/инвентаре.

## Категории активов к оценке

| Актив | Где хранится | Что известно |
|---|---|---|
| Питомцы (питомец, уровень, EXP, сейф с монетами, защита предметов, совместная опека) | `pets`, `pet_invitations` (PG), `data/pets*.json` | Количество монет в сейфах питомцев оценивается запросом из DATA_MIGRATION_PLAN. Историческая цена покупки — в `shop_operations` kind='pet' (если операция логировалась). |
| Яйца загадки | pet ops kind='egg' | Результат яйца (полученный питомец) в payload операции. |
| Предметы гардероба FF | `data/wardrobes.json` | Затраты — в `shop_operations` kind='wardrobe' payload `ff_item`+price. |
| Цветные роли | `user_inventory` + Discord-роли | Цена — в `shop_operations`/истории покупок; Discord-роли НЕ снимаются автоматически. |
| Рамки профиля | `user_inventory` category='frames' | Цена приобретения — из истории; текущая цена магазина НЕ подменяет историческую. |
| Цветовая косметика | `user_inventory` cosmetic_type='color' | Аналогично. |
| Наборы (SHADOW и др.) | `user_inventory` category='bundles' | bundle_shadow удалён из каталога; owned-копии остаются. |

## Правила отчёта (для будущей миграции)

- Для каждого актива: владелец (guild_id+user_id), item_id/pet_id, количество, **зарегистрированная стоимость приобретения** (из shop_operations/journal), связанная валюта (coins + REP), активные ограничения (экипировано/роль назначена).
- Если стоимость неизвестна — явно «неизвестна»; НЕ использовать текущую цену магазина как замену.
- Предлагаемые способы: (a) разовая выплата coins+REP по зафиксированной цене; (b) конвертация в разрешённый предмет; (c) ничего (политика «активы сгорают без компенсации») — решение владельца.
- Все начисления — только через транзакционные сервисы (`user_balance_store`, `rep_balance_store`) идемпотентно, с journal-записью.

## Что уже НЕ является компенсационным риском

- Активные баны/тайм-ауты/роли модерации — не тронуты (moderation_store сохранён, VAC работает).
- Discord-роли цветовых ролей — остаются у пользователей (не снимаются).
- История матчей, ELO/SR, статистика — не изменены.

## Dry-run instrument (SESSION 10 hardening)

`tools/compensation_dryrun.py` — проверенный read-only сборщик отчёта.
Запуск на контуре с данными:

```
DATABASE_URL=<staging-or-snapshot> python tools/compensation_dryrun.py --out report.json
python tools/compensation_dryrun.py --json-only   # только JSON-хранилища
```

Секции: pets/owners/protected items; wardrobe JSON; removed-category
inventory; purchase history (единственный источник исторических цен);
pending ops; pet-safe items; mm/ready/minigame/moderation counts.

## Разделение компенсационных категорий (требование hardening)

1. **Возврат собственных монет из сейфов питомцев** — в схеме `pets`
   колонки coins НЕТ (проверено по DDL): отдельного баланса монет у
   питомца не существует; `protected_item_id` — ссылка на предмет
   инвентаря, а не монеты. Категория = 0, зафиксировано.
2. **Компенсация покупки** — `shop_operations` kind pet/egg/wardrobe/
   purchase(done) по удалённым item_id: SUM(price) — исторические
   coins; REP — `rep_amount` не хранится в shop_operations (только
   payload), оценивать по op.payload.
3. **Бесплатные награды** — egg_result='won' питомцы, подарки/gift
   операций, event item marks — без цены покупки: отдельный список,
   компенсация НЕ суммируется с ценой яйца (не дублировать).
4. **Неизвестные исторические цены** — owned-активы без строки в
   shop_operations: помечать `price_unknown`, НЕ подменять текущей
   ценой каталога.
5. **Незавершённые покупки** — status charged/reserved/unknown:
   НЕ компенсировать вручную — их закрывает `_recover_removed_op`
   (done при подтверждённой выдаче / идемпотентный refund).
6. **Уже выполненные возвраты** — status refunded/failed/unknown с
   погашенным refund_pending: исключить из compensation totals.

Политика начисления — отдельное решение владельца. Production writes
запрещены.
