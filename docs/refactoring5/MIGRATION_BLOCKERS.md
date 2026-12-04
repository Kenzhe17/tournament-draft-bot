# Social Experience 5.0 — MIGRATION BLOCKERS

Неоднозначные исторические операции, которые НЕ должны
автоматически закрываться до утверждённой владельцем миграции.
Составлено на integration HEAD после P0 migration gate.

## 1. Ambiguous completed minigame payouts — HELD

`minigame_sessions.status='completed' AND payout_processed=FALSE`.

Legacy `process_payout` выполнял `add_balance(winnings)` ДО
`update_session(payout_processed=True)` — неатомарно. Crash между
ними неотличим от «не выплачено». `payout_processed=FALSE` —
недостаточное доказательство отсутствия выплаты.

**Действие gate:** drain больше НЕ выплачивает winnings —
сессии остаются в БД, попадают в `compensation_dryrun` →
`minigame_ambiguous_payouts`. Решение — за владельцем после
проверки балансовых следов.

## 2. Deducted bets without session record — UNDETECTABLE

`create_session`/`join_session` списывали ставку
(`add_balance(-bet)`) ДО записи/обновления строки сессии.
Crash между ними → деньги списаны, записи в
`minigame_sessions` нет → обязательство невидимо для drain
и dryrun. Доказательств в БД не существует.

**Статус:** не восстанавливается ретроспективно. Полный учёт
возможен только по внешним логам/выпискам баланса. Задокументировано
как известное ограничение legacy economy; переработка legacy
economy вне scope.

## 3. Removed-system charged ops — PRESERVED

`shop_operations` kind ∈ {pet, egg, wardrobe} со статусом
charged/reserved/unknown: при выключенном gate остаются нетронутыми
(`recover_pending` пропускает). Drain при включённом gate
разрешает их read-only проверкой факта выдачи → done/refund/review.

`kind='minigame_refund'` (создаются drain'ом): settle_refund_debts
пропускает их при выключенном gate — долги остаются pending.

## 4. Policy-denied purchases — REVIEW

Charged purchase/bundle с удалёнными компонентами (frames,
colors, pets-экономика) → `_mark_review` до любого grant:
частичная выдача + полный refund исключены. Решение — в
`all_pending_ops` (status='review') compensation_dryrun.

## 5. Event reward obligations — REVIEW

`event_rewards` со status<>'completed' или result LIKE
'review:%' (напр. `review:removed_item`) — секция
`event_obligations` в compensation_dryrun.

## 6. Removed inventory assets — REPORT ONLY

`removed_inventory` в dryrun: owned-предметы удалённых категорий.
Политика (сохранить/скрыть/компенсировать) — решение владельца.
Никаких автоматических действий.

## 7. JSON catalog leftovers — REPORT ONLY

`json_stores` секция dryrun: legacy JSON-хранилища удалённых
систем (wardrobes.json и пр.). Читаются read-only; нечитаемый
файл → UNAVAILABLE/ERROR, не «пусто».

## Правило

Ни один пункт не закрывается автоматически. Все суммы и
количества — в отчёте `compensation_dryrun` (read-only,
READ ONLY транзакция). Политика компенсаций — решение владельца.
