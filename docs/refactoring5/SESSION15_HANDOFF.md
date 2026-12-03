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
        → done | charged+refund_pending (частичная выплата)
        → _recover_sell_op / settle_sell_credit
```

- Коэффициент выкупа не менялся: **50% floor** от цены каталога.
- Все проверки (catalog existence, `item_allowed`, `is_sellable`,
  владение, pending-op на тот же предмет) повторяются внутри
  per-user `_user_lock` непосредственно перед мутацией.
- **P1.3 balance cap**: частичная выплата — не «unknown для
  ручного разбора», а обязательство. `settle_sell_credit`
  пробует `sellop:{op_id}` (probe возвращает ФАКТИЧЕСКИ
  зачисленное), остаток гасится топ-апами
  `sellopp:{op_id}:{n}`; предмет НЕ удаляется до ПОЛНОГО
  кредита. Долг виден `with_refund_debt`/`settle_refund_debts`.
- `expected_price` из подтверждения сверяется с актуальной
  ценой каталога внутри lock — смена цены требует нового
  подтверждения (P1.2).
- `SellResult.ok=True` только при подтверждённой durable-мутации
  И done; pending/unknown — отдельные `state` (P0.4).
- Role-предметы: Discord-роль снимается и подтверждается
  фактически (`_role_absent_state`) до ready-маркера;
  неопределённость → unknown → recovery.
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
- Возврат комиссии идемпотентен по `giftref:{op_id}` +
  cap-aware топ-апы `giftrefp:{op_id}:{n}`; `settle_pending_refund`
  (shopref:) gift-операции не трогает — двойной возврат
  исключён по построению ключей.
- **P0.1**: reserved gift (charge не подтверждён атомарно) →
  recovery закрывает `failed`, refund ЗАПРЕЩЁН — деньги не
  списывались. Только charged/unknown проходят refund-ветку.
- **P0.5**: `_refund_incomplete` исправлен — любая
  положительная непогашенная задолженность = incomplete;
  `settle_gift_refund` хранит `gift_refund_settled`/`attempts`,
  повторный вызов возвращает только остаток по НОВЫМ ключам.
- **P1.1 provenance**: факт передачи доказывается меткой
  `origin_op="gift:{op_id}"` на предмете получателя, а не
  фактом наличия item_id. Неоднозначное состояние →
  `_mark_review` БЕЗ автоматического refund/grant.
- **P0.2 locking**: live `gift_item` и `recover_gift_op`
  используют один контракт — обе стороны в стабильном
  порядке user_id, после lock op перечитывается из
  authoritative store; терминальные статусы пропускаются.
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

## Round 3 — Financial Invariant Closure

Закрыты дефекты финансовой целостности поверх Round 2
(коммит `de77e28e` → HEAD сессии). UI, каталог, экономические
правила и scope не менялись.

### P0.1 — Sell credit: authoritative committed-grants math

- `settle_sell_credit` больше НЕ интерпретирует
  `sell_credit_settled` как «сумма дополнительных грантов»:
  outstanding = `price − Σ ФАКТИЧЕСКИ committed грантов`
  (`sellop:{op}` база + `sellopp:{op}:{n}` топ-апы) из
  `match_coin_grants` через новый `user_balance_store
  .grant_stats(gid, uid, base_key, topup_prefix)` →
  `{total, suffixes}`. Payload-счётчики
  (`sell_credit_settled/attempts`, `credited`) — только
  наблюдаемость, не доказательство выплаты.
- Базовый грант запрашивает ТОЛЬКО непокрытый остаток
  (`price − committed_до_базы`) — гипотетический топ-ап без
  базы не приводит к переплате.
- Свободный топ-ап суффикс выбирается по занятым ключам
  ledger, а не по payload-счётчику — краш «между grant и
  debt marker» не переиспользует ключ и не платит дважды.
- `sell_credit_settled` теперь = Σ committed (семантика
  исправлена; payload-формат обратно-совместим — старые
  поля игнорируются как доказательство).
- `settle_gift_refund` — та же grant-authoritative математика
  для `giftref:`/`giftrefp:`; разделены на public-обёртки
  (locks + re-read) и `_settle_*_locked` (требуют lock).

### P0.2 — Tri-state inventory write outcome

`InventoryStore._persist` классифицирует исход записи:

- `WRITE_COMMITTED` — файл подтверждённо содержит новое
  состояние (включая случай «replace выполнился, исключение
  после» — `_resolve_write_outcome` перечитывает файл и
  сверяет с intended/previous).
- `WRITE_NOT_COMMITTED` — сбой до replace либо файл
  проверенно содержит прежнее состояние.
- `WRITE_UNKNOWN` — файл нечитаем или содержит состояние,
  отличное от обоих → вызывающий обязан перечитать durable
  state под lock.

Gift live-path при `WRITE_UNKNOWN` НЕ возвращает комиссию:
re-read под locks, проверка provenance (`origin_op`) + iid;
доказанная передача → success-ветка, доказанное отсутствие →
refund-ветка, недоказуемо → op остаётся charged для recovery.

### P0.3 — Unified settlement locking

- `settle_refund_debts` — единый контракт для ВСЕХ входов:
  locks в стабильном порядке (gift — обе стороны), затем
  authoritative re-read `get()`; terminal-операции
  пропускаются; переходы только CAS `transition`.
- `settle_sell_credit`/`settle_gift_refund` — public
  обёртки (lock + re-read + kind-check); внутренние пути
  (live recovery, sweeper, debt sweep) используют
  `_settle_*_locked` под уже захваченным lock — deadlock
  исключён, stale snapshot не обрабатывается.
- `recover_pending` generic-unknown ветка — тоже lock +
  re-read + CAS.
- `_record_refund` переведён на CAS (pending→refunded).

### P0.4 — Ownership generation (`iid`)

- `PlayerCosmetic.iid` (uuid16) — durable-идентичность
  экземпляра; `to_dict`/`from_dict` сериализуют.
- `add_cosmetic` назначает iid новым записям;
  `assign_iid` durable-размечает legacy-записи;
  `move_cosmetic(iid=...)` сохраняет identity при переносе;
  `remove_cosmetic(iid=...)` удаляет только доказанный
  экземпляр.
- Sell/gift live-пути фиксируют `item_iid` в payload op ДО
  создания операции. `_recover_sell_op` без iid →
  `_mark_review` (никакого удаления «по item_id»).
- Gift-проверки факта передачи — по паре
  `(item_id, iid)` + `origin_op`, не по наличию item_id.

### P1 — Reservation contract (полный)

`pending_item_ops` теперь: фильтрует по `guild_id`
(кросс-серверная изоляция), учитывает обе стороны gift
(from_user/to_user), bundle `payload.components`, case-награды
`payload.case_reward.item_id`, review-операции
(`include_review=True` по умолчанию — владение не доказано =
блокировка), и проверяется против ops-store вызывающего
контура. Equip/unequip (`views/shop2_view._do_equip`) —
`item_op_pending` ПОД `_user_lock`. Admin/event grants идут
через тот же `add_cosmetic` tri-state контракт
(`event_rewards` сверяет факт файлом `_inventory_file_has`).

### P1 — Debt lifetime

`SETTLE_ATTEMPTS_PER_CALL = 5` — лимит за ОДИН проход settle.
`refund_pending` — durable обязательство без write-off:
топ-ап суффиксы продолжают выдаваться следующими sweep'ами,
пока долг не погашен (backoff через повторные вызовы).

### P1 — Financial JSON fallback: fail-closed

`user_balance_store.grant_stats` — PG-only: в JSON-режиме
бросает RuntimeError. Оба settle вызывают pre-probe ДО любого
начисления — без durable grant-ledger ноль грантов и долг
сохраняется (не-durable `add_balance_once` JSON-fallback не
достигается). `purchase_ops_store.pending()` при PG-сбое
бросает исключение — recovery не «не видит» операции.

### P1 — Role grants: no false success

`_grant_item` возвращает `(ok, why, WriteOutcome)`:
role назначена + `add_cosmetic` не committed →
`(False, "grant_incomplete_retry", WRITE_UNKNOWN)` —
`GrantUncertain` → op → `unknown` (reconciliation), БЕЗ
refund/revoke: роль при этом могла фактически назначиться.
`purchase()` обрабатывает `GrantUncertain` отдельно от
подтверждённых ошибок выдачи.

### Round-3 тесты

- `tests/test_shop_migration_sell_pg.py` (+9 PG-тестов
  `test_r3_*`): partial credit 200/500 → ровно 500 и done
  только после полной выплаты; multiple partial top-ups с
  уникальными ключами; crash между grant и debt marker
  (свободный суффикс по ledger); stale debt sweep после
  done; concurrent `_recover_sell_op` vs `settle_refund_debts`;
  reacquired same item_id (другой iid не удаляется); >10
  debt attempts затем полное погашение; PG-ledger
  недоступен → fail-closed ноль грантов; corrupt inventory →
  recovery stays charged.
- `tests/test_collection4_hardening.py` (+7 JSON-тестов):
  replace-then-exception → committed, комиссия не возвращена;
  corrupt inventory → gift/sell recovery charged без
  финансовых решений; cross-guild reservation isolation;
  reservation contract (case_reward/review/bundle/gift);
  reacquired item_id; legacy op без iid → review;
  role assigned + inventory write failed → op unknown без
  refund.
- `tests/test_migration_gate.py` — fake ops-store дополнен
  полями guild_id/user_id/payload + `get`/`transition`
  (контракт settlement изменился: lock + re-read + CAS).

## Data & recovery contracts

- `shop_operations`: те же статусы reserved/charged/done/
  refunded/failed/unknown; новые kind="sell" и kind="gift".
  `transition()` — CAS-переходы (UPDATE … WHERE status = ANY),
  `merge_payload` — durable jsonb-merge; оба используются
  во всех live- и recovery-путях sell/gift.
- **Item reservation (P1.1)**: `pending_item_ops` блокирует
  конфликтующие sell/gift/purchase/equip над предметом, пока
  есть pending-операция (item_id + payload.components для
  бандлов, user_id + payload.to_user для gift). Проверка идёт
  против того же ops-store, что и запись операции.
- Sell-оп хранит `cosmetic` snapshot + `role_present_before` +
  `ready` маркер + `credited`/`refund_pending`/
  `sell_credit_settled`/`sell_credit_attempts`; кредит —
  грант `sellop:{op_id}`, долг — `sellopp:{op_id}:{n}`.
- Gift-оп хранит `from_user/to_user/to_guild/fee`; предмет
  получателя несёт `origin_op="gift:{op_id}"` — durable
  идентичность мутации для recovery.
- `merge_payload` в JSON-fallback режиме `shop_purchase_ops_store`
  исправлен: merge выполняется и персистится в JSON-файл.
- `InventoryStore` — copy-on-write durable writes (P0.3):
  `_clone_state` → `_persist` (atomic write) → подмена памяти
  только при подтверждённой записи; ошибка записи возвращает
  False без изменения памяти. Повреждённый JSON → `_corrupt`,
  fail-closed, файл не затирается; `_refresh_if_changed`
  подхватывает внешние правки по mtime.
- Инвентарь остаётся JSON-backed (`player_inventory.json`) —
  single-writer contract в пределах процесса; PG используется
  для баланса/операций/грантов.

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

- `tests/test_collection4.py` (~30 тестов): sell/gift
  success+все отказы, recovery×3, `move_cosmetic`,
  rarity mapping, dynamic sections, case pool, views.
- `tests/test_collection4_hardening.py` (новый, 9 тестов,
  JSON-режим): concurrent gift/sell vs sweeper, pending-op
  блокировка повторных sell/gift, save-failure memory
  consistency, corrupt-JSON fail-closed, restart consistency,
  частичный gift-refund + settle остатка, дедупликация
  refund-путей.
- `tests/test_collection4_pg.py` (11 тестов, реальный PG
  через pgserver): durable sell/gift lifecycle, crash
  recovery по item location, reserved-gift без charge →
  failed без refund, concurrent sweeper, stale recovery после
  done, частичный gift-refund cap-aware, дедупликация
  giftref-грантов.
- `tests/test_shop_migration_sell_pg.py` — обновлён под
  credit-debt контракт: partial payout = charged +
  `refund_pending` + `sellopp:`-топ-апы (auto-settle), а не
  unknown/manual review; `payload.credited` — только маркер,
  authoritative proof кредита — грант `sellop:{op_id}`.
- `tests/test_shop2.py` — обновлён assert под новый брендинг.
- `tests/test_shop_audit_fixes.py` — `_ensure_role_removed`
  ре-экспортирован, все P0/P1 проверки проходят.
- Полный прогон: **2639 passed, 7 skipped** (~12.5 мин).

## Shared-file changes

- `cogs/sell.py` — делегирование в collection_service
  (−403 строк legacy-реализации, сохранён UX embed).
- `cogs/tournament.py` — `/gift` делегирует в `gift_item`;
  `/shop`, `/inventory` без изменений точек входа.
- `storage/shop_store.py` — `InventoryStore.move_cosmetic` +
  copy-on-write durable writes; Round 3: tri-state
  `WriteOutcome` всех мутаций, `_resolve_write_outcome`
  (replace-выполнен-затем-исключение → committed по файлу),
  `assign_iid`, `corrupt` property, iid-aware
  `remove_cosmetic`/`move_cosmetic`.
- `storage/shop_purchase_ops_store.py` — JSON merge fix +
  `transition()` CAS + `pending(include_review=...)` +
  kind-guard в `refund()` (sell/gift не получают shopref).
- `storage/user_balance_store.py` (Round 3) — `grant_stats`:
  Σ committed грантов по base+topup ключам, PG-only
  fail-closed.
- `storage/case_store.py` (Round 3) — `ItemGrantUncertain`:
  unknown inventory write награды → pending, не success/refund.
- `docs/refactoring5/SESSION15_S14_CONTRACT.md` (Round 3) —
  mutation/reservation/recovery контракт для SESSION 14.
- `services/shop_purchase_service.py` — dispatch sell/gift в
  recovery, policy re-check на grant-путях, `_recover_sell_op`
  под общим locking contract + authoritative re-read,
  `settle_sell_credit`/`settle_gift_refund` debt routing в
  `settle_refund_debts`, pending-op reservation на purchase.
- `models/shop_item.py` — `PlayerCosmetic.origin_op`
  (provenance-метка) + `PlayerCosmetic.iid` (Round 3:
  ownership generation).
- `views/shop2_view.py` / `views/inventory2_view.py` —
  `expected_price` plumbing, equip return-value/pending-op
  guards, owner-check на card actions.
- Общие storage/bot.py/settings_registry/renderer НЕ тронуты.

## Известные ограничения

- Инвентарь JSON-backed с single-writer contract в пределах
  процесса: COW + atomic write + fail-closed corrupt; при
  неоднозначном исходе записи `_refresh_if_changed` читает
  фактическое состояние с диска (reconciliation по mtime).
  Межпроцессной атомарности нет — миграция в PG не выполнялась
  (вне scope, по OWNER_DECISIONS).
- Продажа начисляет монеты ДО удаления предмета (кредит →
  charged → remove → done): крах между credit и remove
  разрешается `_recover_sell_op` без потери/дублирования;
  частичная выплата при MAX_BALANCE — долг `refund_pending`,
  предмет сохраняется до полного кредита.
- `badge_*` emoji-ключи — только presentation; PNG/GIF будут
  позже, отсутствие custom emoji не блокирует.
- Legacy `/economy gift` показывает только icon/tag-предметы в
  embed; role/service отклоняются service-уровнем до embed.
- Миграционные/исторические операции удалённых категорий не
  получают компенсаций автоматически (по OWNER_DECISIONS).
