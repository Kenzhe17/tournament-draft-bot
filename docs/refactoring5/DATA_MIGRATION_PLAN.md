# Data Migration Plan — SESSION 10 (hardening)

Подход: **disable → drain → archive → cleanup**. На этой сессии выполнены только disable+drain+archive; DROP/массовые UPDATE не выполнялись и не будут без отдельного разрешения владельца.

## Подтверждённая схема PostgreSQL (проверено по DDL в коде)

| Объект | Ключевые колонки | Примечание |
|---|---|---|
| `shop_operations` | `op_id` PK, `guild_id`, `user_id`, `kind`, `item_id`, `price`, `status`, `payload JSONB`, `created_at`, `updated_at` | Durable-операции магазина. kind ∈ purchase/case/sell/nickname/pet/egg/wardrobe/equip |
| `shop_items` | `item_id` PK, `name`, `description`, `price`, `category`, `rarity`, `is_sellable`, `emoji`, `is_active` + `cosmetic_type`, `value`, `item_type`, `role_id`, `required_level`, `source`, `updated_by`, `updated_at`, `available_from`, `available_until`, `bundle JSONB`, `rep_price` | Каталог; PK — `item_id`, НЕ `id` |
| `user_inventory` | `(guild_id, user_id, item_id)` PK, `obtained_at` | FK → `shop_items.item_id` |
| `pets` | `pet_id` BIGSERIAL PK, `owner_1_id`, `owner_2_id`, `pet_type`, `rarity`, `pet_name`, `level`, `exp`, `fullness`, `energy`, `last_fed_at`, `last_energy_update_at`, `created_at`, `protected_item_id`, `hunger_started_at` | БЕЗ guild_id, БЕЗ coins-колонки |
| `pet_invitations` | `invitation_id` PK, `inviter_id`, `invitee_id`, `pet_type`, `created_at`, `expires_at`, `status` | |
| `mm_queues` | PK `(guild_id, channel_id, queue_type)`, `state` (НЕ `status`), `queue_type` | |
| `ready_checks` | `guild_id`, `search_channel_id`, `status` ('READY_CHECK'…) | |
| `minigames` | `id`, `is_active`, `min_bet`, `max_bet`, … | |
| `minigame_sessions` | `session_id` PK, `game_id`, `guild_id`, `player1_id`, `player1_bet`, `player2_id`, `player2_bet`, `status`, `winner_id`, `winnings`, `payout_processed` | |
| `moderation_settings/cases/reports/appeals/events` | по `moderation_store.py` | cases/reports заморожены; `voice_state` используется voice_control (сохранён) |
| Гардероб FF | **нет PG-таблицы** | Только `data/wardrobes.json` |

JSON-хранилища (read-only парсинг, не SQL): `data/wardrobes.json` (`{"guild:user": {item_id: {...}}}`), `data/shop_purchase_ops.json`, `data/mm_search.json`, `data/pets*.json` (если есть).

## Pending operations — drain уже реализован в коде

- `shop_operations` kind `pet`/`egg`/`wardrobe` в `charged` → `_recover_removed_op()` (read-only проверка `pets`/`wardrobes.json` → done или идемпотентный refund). `reserved` → failed (charge атомарен).
- `shop_operations` charged с `case_reward.item` удалённой категории → `_complete_case_reward` возвращает False → refund.
- `minigame_sessions` waiting/active для не-launchable игр → `drain_blocked_minigame_sessions()` в `on_ready` (идемпотентный возврат ставок, status='cancelled').
- `mm_queues.state='open'`, `ready_checks.status='READY_CHECK'` — код удалён; строки заморожены, drain не требуется (матчи не создавались без кода). Проверить read-only, что state не 'matched' с невыданными наградами.
- Voice-ограничения voice_control (`moderation_store.voice_state`) — часть СОХРАНЁННОЙ системы, не трогаем.

## Read-only оценка (выполнить на staging/production snapshot, НЕ в этой сессии)

```sql
-- ===== Питомцы =====
SELECT COUNT(*) AS pets_total,
       COUNT(DISTINCT owner_1_id) AS owners_p1,
       COUNT(DISTINCT owner_2_id) AS owners_p2,
       COUNT(*) FILTER (WHERE protected_item_id IS NOT NULL) AS protected_items
FROM pets;

SELECT pet_id, owner_1_id, owner_2_id, pet_type, rarity, level,
       protected_item_id, created_at
FROM pets ORDER BY created_at;

SELECT COUNT(*) AS pending_invites FROM pet_invitations
WHERE status = 'pending' AND expires_at > now();

-- ===== Гардероб (JSON, не SQL) =====
-- Парсер: python tools/compensation_dryrun.py --wardrobes-only
-- data/wardrobes.json: {"<guild>:<user>": {"<ff_item_id>": {...}}}

-- ===== Удаляемые товары у пользователей =====
SELECT ui.guild_id, ui.user_id, ui.item_id, si.category,
       si.cosmetic_type, si.item_type, si.price AS current_price
FROM user_inventory ui
JOIN shop_items si ON si.item_id = ui.item_id
WHERE si.category IN ('color_roles','frames','bundles','pets','wardrobe','eggs')
   OR si.item_type IN ('pet','egg','wardrobe','pet_safe')
   OR si.cosmetic_type IN ('color','frame')
ORDER BY si.category, ui.user_id;

-- ===== История покупок (исторические цены — ТОЛЬКО отсюда) =====
SELECT so.kind, so.item_id, si.category, si.cosmetic_type,
       COUNT(*) AS ops, SUM(so.price) AS spent_coins,
       COUNT(*) FILTER (WHERE so.status='done') AS done_ops
FROM shop_operations so
LEFT JOIN shop_items si ON si.item_id = so.item_id
WHERE so.kind IN ('pet','egg','wardrobe','purchase','case')
GROUP BY so.kind, so.item_id, si.category, si.cosmetic_type
ORDER BY spent_coins DESC;

-- Незавершённые операции удалённых систем
SELECT kind, status, COUNT(*) FROM shop_operations
WHERE kind IN ('pet','egg','wardrobe')
  AND status IN ('reserved','charged','unknown')
GROUP BY kind, status;

-- Все pending-операции (контроль drain)
SELECT kind, status, COUNT(*) FROM shop_operations
WHERE status IN ('reserved','charged','unknown')
GROUP BY kind, status;

-- ===== Кейсы =====
-- drop_rates — JSON с бакетами редкости (item_basic/item_premium/...),
-- конкретные предметы выбираются динамически из shop_items по
-- редкости. Аудит = проверка, что после policy-фильтра в каждом
-- бакете остаются разрешённые товары:
SELECT case_id, drop_rates FROM cases WHERE is_active = TRUE;
-- SELECT rarity, item_id, category FROM shop_items
-- WHERE is_active AND cosmetic_type IN ('icon','tag')
--   AND category IN ('icons','tags');  -- ожидаемый пул дропа
-- ВНИМАНИЕ: вероятности НЕ менять молча — только отчёт владельцу.
-- Если бакет редкости опустел → case_store fallback на coins
-- (case.price // 2), что уже реализовано.

-- ===== MM / ready checks =====
SELECT state, queue_type, COUNT(*) FROM mm_queues GROUP BY state, queue_type;
SELECT status, COUNT(*) FROM ready_checks GROUP BY status;

-- ===== Minigames =====
SELECT id, name, is_active, status FROM minigames ORDER BY id;
SELECT game_id, status, COUNT(*) FROM minigame_sessions
WHERE status IN ('waiting','active') GROUP BY game_id, status;

-- ===== Модерация (архив) =====
SELECT COUNT(*) AS cases_total FROM moderation_cases;
SELECT COUNT(*) AS reports_total FROM moderation_reports;
SELECT COUNT(*) AS appeals_open FROM moderation_appeals WHERE status='open';
```

## Миграция: dry-run → snapshot → apply → reconcile → journal → rollback

1. **Dry-run**: все SELECT выше через `psql -c` / `tools/migration_dryrun.sql`; зафиксировать вывод в `docs/refactoring5/evidence/`.
2. **Snapshot**: `pg_dump --data-only` затрагиваемых таблиц (`pets`, `pet_invitations`, `mm_queues`, `ready_checks`, `moderation_*`, `shop_operations`, `user_inventory`, `minigame_sessions`) в файл с timestamp. JSON: копия `data/*.json`.
3. **Apply** (только после решения владельца, идемпотентно):
   - `UPDATE minigames SET is_active=FALSE WHERE id IN ('coin_flip','dice_roll') OR id NOT IN (<launchable>)` — с предварительным `SELECT` старых значений в journal (rollback = restore is_active).
   - `UPDATE shop_items SET is_active=FALSE WHERE <removed categories/types>` — опционально; policy-слой уже блокирует независимо от флага.
   - Никаких DELETE/DROP в этой фазе.
4. **Reconciliation**: повторить SELECT-сводки; сравнить `shop_operations` pending counts до/после deploy (drain в on_ready должен обнулить pet/egg/wardrobe charged).
5. **Журнал**: каждая миграция — отдельный `.sql` файл с заголовком `-- SESSION10-<name>`, выполненным на конкретной БД, с выводом counts.
6. **Rollback**: `pg_dump` restore / `UPDATE ... SET is_active=<old>` из journal; код-откат `git revert` (policy-слой не блокирует чтение inventory).

## BLOCKED

- Компенсации (см. COMPENSATION_REPORT.md) — решение владельца.
- UPDATE/DELETE/DROP — запрещены без разрешения.
- Discord-каналы/роли модерации и MM — не трогаем.
