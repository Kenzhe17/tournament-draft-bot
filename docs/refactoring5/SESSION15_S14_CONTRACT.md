# SESSION 15 → SESSION 14: Shared Mutation / Reservation / Recovery Contract

Контракт для SESSION 14 (robbery и любые новые финансовые
операции над инвентарём/балансом). Зафиксирован после Round 3
Financial Invariant Closure. Любое отклонение — дефект
целостности, не стилистика.

## 1. Инвентарь: tri-state write outcome

`storage/shop_store.InventoryStore` — ЕДИНСТВЕННЫЙ store
инвентаря. Новых inventory store создавать запрещено.

Все мутации возвращают `WriteOutcome` (`WriteOutcome(str)`):

| outcome | значение | действие вызывающего |
|---|---|---|
| `WRITE_COMMITTED` (`"committed"`) | durable-запись подтверждена | можно подтверждать успех |
| `WRITE_NOT_COMMITTED` (`"not_committed"`) | запись доказанно не выполнена | безопасно повторить или refund |
| `WRITE_UNKNOWN` (`"unknown"`) | `os.replace` мог выполниться | **запрещено** ни success, ни refund — перечитать файл под lock и проверить provenance |

`bool(outcome)` — True только для committed.

Методы: `add_cosmetic`, `remove_cosmetic(guild,user,item_id,iid=...)`,
`move_cosmetic(..., origin_op=..., iid=...)`, `equip_cosmetic`,
`unequip_cosmetic`, `assign_iid`, `save`, `purchase_item`.

Правила:

- Copy-on-write: `_clone_state` → `_persist` (atomic write) →
  подмена памяти только при подтверждённой записи. Ошибка
  записи НЕ оставляет изменённое in-memory состояние.
- `inventory_store.corrupt == True` — файл нечитаем:
  in-memory состояние НЕ является доказанным. Recovery обязан
  трактовать как «состояние неизвестно», не «пусто».
- `get_player_inventory` подхватывает внешние изменения по mtime
  (`_refresh_if_changed`) — читать ПОСЛЕ unknown-исхода безопасно.
- `add_cosmetic` дедуплицирует по `item_id` у одного владельца
  и назначает `iid` при отсутствии.

## 2. Ownership identity: `iid` + `origin_op`

`PlayerCosmetic.iid` — durable-идентичность ЭКЗЕМПЛЯРА
(ownership generation, uuid16). Переживает `move_cosmetic`
(запись у получателя наследует тот же iid). Отличает
повторно приобретённый предмет с тем же `item_id`.

- Live-пути sell/gift ОБЯЗАНЫ фиксировать `iid` в payload
  операции (`item_iid` + `cosmetic.iid`) ДО создания op;
  legacy-запись без iid размечается через `assign_iid`
  (durable, возвращает iid только при подтверждённой записи).
- `origin_op` — provenance-метка мутации
  (`"gift:{op_id}"`, `"purchase:{op_id}"`): доказывает, что
  запись создана ИМЕННО этой операцией.
- Recovery не может удалить/зачесть предмет «по item_id» —
  только по доказанной паре `(item_id, iid)` (+ `origin_op`
  для provenance). Legacy-операция без iid → `_mark_review`,
  автоматических refund/grant нет.

## 3. Reservation contract: `pending_item_ops`

```python
ops = await pending_item_ops(
    guild_id, user_ids, item_ids,
    ops_store=purchase_ops_store,   # store ВЫЗЫВАЮЩЕГО контура
    include_review=True,            # default: review тоже блокирует
)
```

- Конфликт = любая операция kind ∈ {sell, gift, purchase, case}
  в статусе pending ИЛИ review, где пересекаются item_id
  (включая `payload.components` бандла и
  `payload.case_reward.item_id`) И затронутый пользователь
  (`user_id` / `payload.from_user` / `payload.to_user`).
- **Фильтрация по guild_id обязательна** — операции другого
  сервера не блокируют даже при совпадении user_id/item_id.
- Проверка идёт против того же ops-store, в который будет
  писаться операция (тестовые биндинги могут различаться).
- `pending()` PG-режима БРОСАЕТ исключение при недоступности
  PG — вызывающий обязан fail-closed (отказ или ожидание),
  а не «считать конфликтов нет».
- Equip/unequip обязаны проверять `item_op_pending` ПОД
  `_user_lock` (см. `views/shop2_view._do_equip`).

## 4. Locking contract

`services/shop_purchase_service._user_lock(guild_id, user_id)`
— единственный per-user lock финансовых операций.

- Одна сторона: `async with await _user_lock(gid, uid)`.
- Две стороны (gift/robbery victim↔robber): locks в
  **стабильном порядке user_id** (`sorted`), через
  `AsyncExitStack`. A→B и B→A не deadlock'ятся.
- После захвата lock операция ОБЯЗАТЕЛЬНО перечитывается из
  authoritative store (`purchase_ops_store.get`) — snapshot
  из `pending()`/`with_refund_debt()` мог устареть.
- Терминальные статусы (done/refunded/failed/review) не
  обрабатываются повторно — проверка ВНУТРИ lock.
- Переходы статусов — только CAS `transition(op_id,
  from_statuses, to_status, payload=...)`; безусловный
  `set_status` для завершения запрещён. Неподтверждённый
  переход (`False`) = неопределённый исход, не «успех».

## 5. Recovery contract

- `recover_pending` / `recover_sell_pending` / `settle_refund_debts`
  — единственные recovery-входы; все переиспользуют те же
  locks и re-read (settle_*_locked helpers ТРЕБУЮТ уже
  захваченный lock; публичные `settle_sell_credit`/
  `settle_gift_refund` сами берут locks + re-read).
- Recovery не доверяет in-memory инвентарю: после
  unknown-исхода записи читает durable файл, проверяет
  provenance/iid.
- Неоднозначная история предмета (нет iid/provenance) →
  `_mark_review`, БЕЗ автоматического refund/grant.

## 6. Финансовый контракт (PG-authoritative)

- Деньги — только через `shop_operations` durable ops +
  `match_coin_grants` idempotency keys. Имена ключей
  namespaced по типу операции:
  `sellop:{op}` база, `sellopp:{op}:{n}` топ-апы;
  `giftref:{op}` база, `giftrefp:{op}:{n}` топ-апы;
  `shopref:{op}`/`shoprefp:{op}:{n}` покупка/кейс/прочее;
  `caseop:{op}` кейс-награды. Чужие ключи не переиспользовать.
- `add_balance_once` в JSON-режиме — НЕ durable idempotency.
  Финансовый settle обязан вызывать `grant_stats` (PG-only,
  fail-closed) ДО любого начисления; без рабочего PG-ledger —
  ноль грантов и долг сохраняется.
- `settle_*` считают outstanding = promised − Σ committed
  грантов из ledger; payload-счётчики — только наблюдаемость.
  Топ-ап суффикс выбирается по ЗАНЯТЫМ ключам ledger, не по
  счётчику — краш «между grant и marker» не даёт двойной
  выплаты.
- Частичная выплата (MAX_BALANCE) — обязательство
  `refund_pending`, живущее до полного погашения; лимит
  попыток — за один sweep, не за жизнь долга; write-off
  запрещён.
- `settle_refund_debts` маршрутизирует kind: sell →
  sellop/sellopp, gift → giftref/giftrefp (locks обеих
  сторон), прочее → shopref/shoprefp. Sell-долг — недоплата
  ВЫРУЧКИ: после обнуления op возвращается в
  `_recover_sell_op` до done, НЕ закрывается refunded.

## 7. Что делать SESSION 14 (robbery)

При переводе ограбления на durable-контур:

1. Создавать `kind="rob"` (или переиспользовать purchase)
   операцию через `purchase_ops_store.create` → `charge` —
   списание/возврат только через durable ops, не через
   `add_balance`/`subtract_balance` напрямую (сейчас rob.py
   использует их — это legacy, не образец).
2. Перед мутацией предмета жертвы: `_user_lock` обеих сторон
   (robber, victim — sorted), re-read op, `pending_item_ops`
   по item_id + обоим user_id.
3. Украденный предмет: `remove_cosmetic(gid, victim, item_id,
   iid=<victim iid>)` + `add_cosmetic`/`move_cosmetic` с
   `origin_op="rob:{op_id}"` и ТЕМ ЖЕ iid; проверять
   WriteOutcome tri-state; unknown → перечитать файл, не
   возвращать/не завершать до доказательства.
4. Sell-цена краденого — через `sellop:{op}`-подобный
   namespaced ключ, outstanding по `grant_stats`.
5. Все recovery-пути — через `recover_pending` dispatch
   (добавить kind в `_REMOVED_OP_KINDS`-подобный routing или
   свой `_recover_rob_op` с тем же контрактом).
6. Role/service-предметы не крадутся (как gift).
