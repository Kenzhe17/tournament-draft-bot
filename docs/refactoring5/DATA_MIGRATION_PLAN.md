# Data Migration Plan — SESSION 10

Подход: **disable → drain → archive → cleanup**. На этой сессии выполнены только disable+archive; DROP/массовые UPDATE не выполнялись и не будут без отдельного разрешения.

## Сохранённые таблицы (без изменений)

- `mm_queues`, `mm_searches`, `mm_matches`, `ready_checks` — история MM; новых записей нет (код удалён).
- `pets`, `pet_invitations` — все питомцы, яйца, совместная опека, сейфы питомцев.
- `wardrobes` — нет PG-таблицы; `data/wardrobes.json` остаётся на диске.
- `moderation_*` (cases, reports, appeals, notes, voice_state) — `moderation_store` используется voice_control; cases/reports заморожены (нет writers).
- `minigames`, `minigame_stats`, `minigame_sessions` — статистика скрытых игр сохраняется.
- `user_inventory` — предметы удалённых категорий остаются у владельцев.
- `purchase_ops` — операции kind `pet`/`egg`/`wardrobe` в статусах charged/done остаются для аудита; новые не создаются.

## Read-only оценка (выполнить перед миграцией, не в этой сессии)

```sql
-- Питомцы: владельцы, активные, монеты в сейфах питомцев
SELECT COUNT(*) AS pets_total,
       COUNT(*) FILTER (WHERE status='active') AS active,
       COALESCE(SUM(coins),0) AS coins_in_pet_safe
FROM pets;

SELECT COUNT(DISTINCT owner_1_id) + COUNT(DISTINCT owner_2_id) AS owners
FROM pets;

-- Гардероб: купленные предметы и затраты
SELECT COUNT(*) AS wardrobe_rows FROM wardrobes;  -- JSON store: data/wardrobes.json

-- Удаляемые товары магазина у пользователей
SELECT cosmetic_type, COUNT(*) AS items, COUNT(DISTINCT user_id) AS owners
FROM user_inventory ui
JOIN shop_items si ON si.id = ui.item_id
WHERE si.category IN ('color_roles','frames','bundles')
   OR si.item_type IN ('pet','egg','wardrobe')
GROUP BY cosmetic_type;

-- История покупок удаляемых типов (для компенсаций)
SELECT item_id, COUNT(*) AS qty, SUM(price) AS spent_coins
FROM purchase_ops
WHERE kind IN ('pet','egg','wardrobe','purchase')
  AND item_id IN (SELECT id FROM shop_items
                  WHERE category IN ('color_roles','frames','bundles'))
GROUP BY item_id;

-- MM-очереди/матчи (должны быть пусты или завершены)
SELECT status, COUNT(*) FROM mm_queues GROUP BY status;
SELECT COUNT(*) FROM ready_checks WHERE status='READY_CHECK';

-- Устаревшие minigames rows
SELECT id, is_active FROM minigames
WHERE id NOT IN ('blackjack','guess_number','high_low','roulette','math_quiz');
```

## Рекомендуемые шаги (BLOCKED — требуют решения владельца)

1. **Компенсации питомцев/гардероба/цветов/рамок**: для каждого owned-актива — отчёт (владелец, item_id, цена приобретения если известна из purchase_ops, иначе «неизвестна — НЕ подменять текущей ценой»). Политика компенсации — решение владельца (см. COMPENSATION_REPORT).
2. **minigames cleanup**: `UPDATE minigames SET is_active=FALSE WHERE id NOT IN (...)` — идемпотентно, обратимо. Выполнять после подтверждения, что Control Center не использует эти записи.
3. **Case loot tables**: проверить `cases`/`case_items` на предметы удалённых категорий; предложение по замене — владельцу, вероятности не менять молча.
4. **Archive**: `pg_dump` таблиц pets/pet_invitations/mm_*/ready_checks/moderation_* перед любым DROP (вне этой сессии).
5. **JSON**: `data/wardrobes.json`, `data/pets*.json` — переименовать в `*.archive` после миграции.

## Идемпотентность и rollback миграций

- Все UPDATE — по `id`/`item_id`, `WHERE` с явными значениями; повторный запуск безопасен.
- Rollback: восстановление из `pg_dump`/`*.archive`; предметы в `user_inventory` не удалялись — откат кода (`git revert`) полностью восстанавливает UI.
