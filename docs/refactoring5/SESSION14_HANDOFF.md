# SESSION 14 — Economy 3.0 Handoff

Ветка: `feat/social5-14-economy`
База: `integration/social-experience5 @ da158348` (frozen SHA).

## Что сделано

Единый Economy Hub + атомарные денежные операции на реальном PG.
Финансовые правила (комиссии, минимумы, формулы, вероятности,
лимиты сейфа, cooldown-семантика) **не изменены** — изменена
только архитектура исполнения: все движения монет Economy-3.0
путей проходят через одну PG-транзакцию с durable op_id.

### Новые модули

- `storage/economy_ledger.py` — additive schema (2 таблицы,
  `CREATE TABLE IF NOT EXISTS` лениво внутри tx финансовой
  операции):
  - `economy_ops` — durable operation record. `op_id` PK →
    идемпотентность: повторное исполнение возвращает сохранённый
    `result` без второго движения баланса. `status`:
    pending → done | failed | cancelled.
  - `economy_transactions` — append-only журнал движений
    наличных (знаковый `amount`, `counterparty_id`, `meta`
    JSONB). НЕ второй баланс; исторические записи не
    реконструируются.
- `services/economy_ops.py` — атомарные операции на одном
  conn/tx: `bank_move` (deposit/withdraw, 'all', fee 5% ceil —
  как legacy), `create_transfer_op`/`execute_transfer_op`/
  `cancel_transfer_op` (pending op → confirm → settle),
  `new_op_id`. Ошибки: `EconomyError` (понятные пользователю),
  `EconomyOpDuplicate` (op уже исполнен — вернуть result),
  `EconomyOpStateError` (cancelled/failed/чужой actor).
  Без PG (`get_pool` падает) операция НЕ выполняется — fail-closed,
  JSON-fallback для денег отсутствует by design.
- `services/economy_hub.py` — `get_hub_data`: наличные, сейф,
  spendable/earned/spent REP (из авторитетного
  `rep_balance_store.get_info`), read-only `daily_status`.
  REP и монеты не смешиваются.
- `services/robbery.py` — единый robbery engine (`RobberyEngine`,
  singleton `robbery_engine`): `create_solo`/`create_group`,
  `join_group` (join_lock, повторное вступление/выход/лимит 6/
  ≥30% баланса лидера/victim-self/cooldown), `execute` (frozen
  roster → status=settling → `_settle`), `success_chance`,
  `RobberyCooldowns` (in-memory, scope solo|group — legacy
  раздельные словари сохранены). Settlement: одна PG-tx —
  `begin_op(session_id, kind='robbery')` (идемпотентность сессии),
  FOR UPDATE всех балансов в стабильном порядке user_id,
  outcome math = legacy формулы, `record_tx` на каждого
  участника, `finish_op`. `_CooldownHit` для cooldown участника,
  `_AbortRobbery` для precheck баланса >100.
- `views/economy_view.py` — Economy Hub UI + persistent
  `DynamicItem` (шаблоны `econhub:`, `econop:`, `econhist:`,
  `econbank:`, `econrob:`, `econbets:`, `econpayopen:`).
  Каждый callback проверяет `guild_id`+`user_id` владельца и
  перепроверяет состояние перед settlement. Модалки:
  `BankAmountModal` (число или 'all'), `PayModal`
  (получатель+сумма). Разделы: daily-claim, bank-карточка,
  pay-confirm, history (пагинация), rob-picker (Select цели →
  solo-сессия → карточка штурма), bets-сводка.

### Изменённые команды

- `/economy balance` → ephemeral Economy Hub (было публичное
  embed «Баланс»). Legacy-данные сохранены + REP + daily-статус +
  навигация. **Root `/balance` НЕ регистрировался** — предложение
  интегратору ниже.
- `/economy bank` (без action) → карточка Bank 3.0
  (кошелёк/сейф/лимит/% + кнопки Внести/Снять → modal).
  `/economy bank status|deposit|withdraw <amount>` — legacy
  сохранены, но deposit/withdraw теперь идут через
  `economy_ops.bank_move` (атомарно; снят non-atomic
  read-modify-write и user_lock).
- `/economy pay user amount` → карточка подтверждения
  (op_id в custom_id) → «Подтвердить»/«Отмена». Те же проверки
  (self, min 100, games≥1 обеим сторонам) + повторная проверка
  перед settlement внутри tx.
- `/daily` — без изменений кода: уже вызывает тот же
  `claim_daily_bonus`; хаб-кнопка «Награда дня» вызывает его же.
- `/crime rob @user` → solo-сессия engine (та же карточка
  «Совершить налёт», публичная как раньше).
- `/crime robgroup @user` → group-лобби engine (Join/Start/
  Cancel, таймаут 120с, тот же embed-формат).
- `/economy bet`, `/economy gift` — без изменений.

### Betting 3.0

- `views/bet_modal.py`: `_execute_bet` теперь под per-user
  placement-lock; на confirm повторно читается свежий tournament
  из `store` — ставка отклоняется, если рынок закрыт или фаза
  сменилась (`is_betting_open()` + `betting_phase == match_type`).
  Карточка подтверждения показывает: сторону, сумму, коэффициент,
  доступный баланс, баланс после.
- `views/bet_views.py`: `channel_id` проброшен в `BetAmountModal`.
- Settlement/refund — без изменений: `bet_store.resolve_match_bets`
  идемпотентен через `bet_settlements` (PG-tx), fallback-путь
  сохранён для no-DB.
- `storage/bet_store.py`: добавлен `get_user_pending_bets`
  (read-only, для хаба/истории).

### Economy integrity audit (money paths в scope)

| Путь | Было | Стало |
|---|---|---|
| bank deposit | subtract_balance + add_to_bank, два вызова, user_lock | одна tx: cash−actual, bank+net, журнал |
| bank withdraw | subtract_from_bank + add_balance (cap-clip мог сжечь монеты при переполнении кошелька) | одна tx: bank−credited, cash+credited (cap-aware, без сжигания) |
| /economy pay | transfer_balance (атомарно, но без подтверждения и без op_id) | pending op → confirm → одна tx debit+credit+2 journal rows |
| /rob, /robgroup | in-memory баланс-чтения + несколько subtract/add | одна tx: FOR UPDATE roster, outcome, журнал, session-id idempotency |
| /daily | claim_daily_bonus (уже атомарен) | + строка журнала в той же tx |
| bets place | subtract_balance → save_bet (неатомарно, гонка double-confirm) | placement-lock + fresh-market re-check + те же проверки; списание+save по-прежнему двумя вызовами (см. ограничения) |
| bets settle/refund | bet_settlements idempotent | без изменений |

`storage/economy.py`, `storage/bets_store.py` — dead code (нет
импортёров), не тронуты. `user_balance_store.transfer_balance`
сохранён для прочих вызовов (gift-fee и пр. — вне scope).

## Команды: новые / сохранённые / предложенные

- Новых slash-команд нет. `/economy balance` — hub; `/economy
  bank` без action — карточка; секции открываются кнопками.
- **Интегратору**: предложить root `/balance` → alias на
  `economy balance` (зарегистрировать в `bot.py`/`groups.py`,
  НЕ в этой ветке — shared file).

## API / storage контракты

- `economy_ops.bank_move(g, u, direction, amount|None,
  *, bank_limit, op_id=None) -> BankMoveResult`
- `economy_ops.create_transfer_op(*, guild_id, from_user,
  to_user, amount) -> op_id`; `execute_transfer_op(op_id, *,
  guild_id, actor_id) -> TransferResult` (duplicate →
  `EconomyOpDuplicate.result`); `cancel_transfer_op(op_id, *,
  actor_id) -> bool`.
- `robbery_engine.create_solo/create_group/join_group/execute/
  success_chance/cooldowns` — `RobberySession` (status:
  lobby|settling|done|cancelled|expired).
- `economy_ledger.user_history/user_history_count` — read-only.
- `bet_store.get_user_pending_bets(g, u)` — read-only.
- `daily_status(g, u) -> DailyStatus` — read-only (в
  `storage/daily_bonus.py`).
- `views.economy_view.all_dynamic_items()` — регистрируется в
  `TournamentCog.cog_load` через `bot.add_dynamic_items`.

## Shared-file patches (для интегратора)

- `cogs/tournament.py`: `balance` → hub; `pay` → confirm-flow;
  `cog_load` → `add_dynamic_items(*all_dynamic_items())`.
  Минимальные правки, legacy-команды на месте.
- `cogs/groups.py`, `bot.py`, `settings_registry.py`,
  `storage/db.py`, `services/response_renderer.py` — НЕ тронуты.
- `cogs/bank.py`, `cogs/rob.py` — в ownership S14, переписаны.

## PG regression evidence

`tests/test_economy3_pg.py` — 14 тестов на реальном pgserver:
bank deposit/withdraw/'all'/space-cap/errors/duplicate-op/
concurrent-consistency; transfer full-flow/double-execute/
concurrent-execute/cancel/guards/self-transfer/insufficient;
robbery solo idempotency/group roster+duplicate/min-balance
precheck; daily ledger once; user_history. **14/14 passed.**

Существующие PG-тесты (`test_daily_bonus_pg`,
`test_economy_pg_inigration`, `test_economy_atomic`,
`test_economy_bridge_pg`) — прогон полного suite в CI/локально.

## Сравнение финансовых правил before/after

- Комиссия депозита 5% (ceil), минимум перевода 100, комиссия
  перевода 10%, лимиты сейфа по уровню, формулы daily
  (100+10·streak, cap 500, 12ч), шансы ограблений (solo 50%,
  group min(50+6·(n−1),90)%), loot 10–50%, penalty cap 70%,
  cooldown-семантика (marker+2×COOLDOWN, раздельно solo/group),
  вход в банду ≥30% баланса лидера, max 6 — **всё сохранено**.
- Усиления (не экономические изменения, а целостность):
  withdraw из сейфа больше не может «сжечь» монеты при
  cap-clip кошелька (bank списывается на фактически
  зачисленное); перевод исполняется только через confirm op;
  robbery session исполняется не более одного раза
  (durable op_id); все движения — в одной tx с журналом.

## Economy Integrity Hardening (второй проход)

Поверх Economy 3.0 — закрытие дефектов финансовой целостности
(P0.1–P0.5, P1.1–P1.3). Визуальная часть не менялась.

### P0.1 — атомарное размещение ставки

- `services/bet_ops.py::place_bet_atomic` — вся финансовая часть
  в ОДНОЙ PG-транзакции: advisory xact lock по `match_id` →
  `economy_ops.begin_op` (deterministic op_id
  `bet_{guild}_{user}_{tournament}_{match_type}` — «1 ставка за
  этап» на уровне PK) → market deadline (DB clock) →
  `bet_settlements` check → existing phase bet → `user_balance`
  FOR UPDATE + decay → `match_odds` FOR UPDATE +
  `apply_bet_shift` (алгоритм вынесен в чистую функцию,
  идентичен legacy `save_bet`) → INSERT bets (с `match_type`) →
  UPDATE balance → `record_tx` → `finish_op`.
  Market deadline проверяется `clock_timestamp()` ПОСЛЕ
  получения advisory lock (не transaction-start `now()`) —
  опоздавшая за время ожидания lock ставка отклоняется.
  Отсутствующая строка `match_odds` = fail-closed отказ
  («Рынок не найден»): устаревший confirm не создаёт рынок.
- DB-level защита: lazy `bets_phase_uniq` UNIQUE INDEX по
  `(guild_id,user_id,tournament_id,match_type)` (создаётся в
  autocommit до tx; при legacy-дубликатах не встаёт — op_id PK
  остаётся основной защитой, placement не блокируется).
- Без PG — fail-closed (`get_pool` падает → исключение →
  пользователь видит ошибку, JSON-fallback отсутствует).

### P0.2 — market lifecycle

- Placement и settlement (`bet_store.resolve_match_bets`) берут
  ОДИН `pg_advisory_xact_lock(hashtextextended(match_id,0))` —
  ставка не может вклиниться между чтением bets и фиксацией
  settlement; после settlement `bet_settlements` блокирует
  placement повторно (проверка внутри lock).
- `views/bet_modal.py::_execute_bet`: fail-closed re-check
  авторитетного состояния — `storage.json_store.store.get` по
  `(guild_id, channel_id)` (старый tournament object НЕ является
  разрешением на списание): `tournament_id`, `betting_phase`,
  `is_betting_open()`, match identity (команды из свежего
  турнира), «не против своей команды». Смена турнира в канале →
  отказ «начните ставку заново».
- Odds-drift: `expected_odds` сравнивается с фактическим внутри
  tx (epsilon 0.001); расхождение → `BetOddsChanged` → карточка
  перерисовывается с актуальными условиями и требует повторного
  подтверждения.
- Discord update (`update_tournament_message`) — ПОСЛЕ commit;
  его сбой не отменяет принятую ставку. Карточка показывает
  фактически сохранённые odds из результата. `BetDuplicate`
  показывает сохранённый результат первой операции.
- Идентичность match проверяется по ОБЕИМ командам: множество
  `{team_a_name, team_b_name}` с карточки должно совпадать со
  свежим матчем — смена соперника между preview и confirm
  отклоняет операцию. `tournament_id`, `betting_phase`,
  `match_index` проверяются там же.
- Авторизация: `BetAmountModal` и `_BetConfirmView` принимают
  `user_id` открывшего — submit/confirm/cancel отклоняются от
  чужого пользователя и из чужого guild.
- Receipt integrity: duplicate-ответ строится полностью из
  сохранённого `economy_ops.result` (amount/team/odds/match_id);
  сбой post-commit чтения баланса или Discord API не меняет
  статус принятой ставки (`balance=None`, update — best-effort).
- Коэффициенты: динамические — ставка фиксирует odds на момент
  placement (`bet.odds`), а выплата считается по коэффициенту
  на момент закрытия рынка (`match_odds` в settlement-tx) —
  действующий контракт сохранён, в receipt это отражено.

### P0.3 — robbery item integrity (контракт с SESSION 15)

- `storage/item_reservations.py` + таблица `item_reservations`
  (additive, в `economy_ledger.ensure_schema`): `op_id` PK,
  `(guild_id,user_id,item_id)` частичный UNIQUE INDEX по
  `status IN ('reserved','review')` — один предмет не может
  одновременно участвовать в robbery/sell/gift (DB-level).
  Статусы: `reserved → committed | released | review`.
- `robbery._settle`: предметный резерв создаётся ВНУТРИ
  финансовой tx (savepoint на кандидата — гонка резерва →
  следующий кандидат, не отмена штурма). Op получает
  `status='item_pending'` при краже предмета.
- Post-commit `_complete_item_leg`: JSON `remove_item` +
  верификация отсутствия → reservation `committed` + op `done`
  (+`item_removed` в result). Неуспех → reservation `review`
  (manual review, предмет остаётся заблокированным) — деньги
  уже зафиксированы, неоднозначное состояние не «додумывается».
- `recover_pending_robberies()` — скан `economy_ops
  status='item_pending'` при `RobCog.cog_load`; идемпотентно
  доводит item-leg (вызов также при duplicate execute).
- Sell-сторона (минимальный патч `cogs/sell.py`, shared-file):
  перед созданием sale op проверяется отсутствие активного
  `item_reservations` на предмет → отказ «участвует в другой
  операции». Robbery-сторона (`_reserved_item_ids`) исключает
  предметы с активными резервами И с in-flight
  `shop_operations kind='sell'` (read-only проверка таблицы
  SESSION 15).
- Ограбление предмета не считается `done` до подтверждения
  предметной части: op остаётся `item_pending`, резерв `review`
  виден в `pending_reviews()`.

### P0.4 — collection policy

`_stealable_items` теперь требует: `collection_policy.item_allowed`
(retired categories/types — pets/wardrobe/frames/colors/bundles —
не крадутся), `item_type == 'cosmetic'` (role/service/case имеют
Discord grants, которые JSON-удаление не отзывает — кража давала
бы монеты без изъятия benefit), `is_active`, rarity-порог по
балансу грабителя (как legacy), отсутствие активной резервации
и in-flight sell. Вероятность предметного сценария
(`ITEM_STEAL_CHANCE=0.5`) не изменена.

### P0.5 — durable robbery cooldowns

- Таблица `robbery_cooldowns (guild_id,user_id,scope,marker,
  updated_at)` PK `(guild,user,scope)` — scope `solo|group`
  (раздельные buckets legacy сохранены; owner exemption —
  `BOT_OWNER_ID` пропускается).
- Settlement-tx: `INSERT epoch ON CONFLICT DO NOTHING` +
  `SELECT marker ... FOR UPDATE` для каждого участника
  (sorted order) → проверка `marker + COOLDOWN > now` → при
  провале UPSERT marker в ТОЙ ЖЕ tx. Сериализовано row-lock'ами
  между конкурентными сессиями/лобби; переживает рестарт;
  «старые неизвестные cooldown» не реконструируются (fail-open
  для истории — как legacy in-memory).
- `RobberyCooldowns.check/remaining_until/mark/clear` — async,
  PG-first с in-memory fallback только для UX-precheck
  (settlement от него не зависит). Все call-sites обновлены
  (`cogs/rob.py`, `views/economy_view.py`, `join_group`).

### P1.1 — financial result accuracy

- `execute_transfer_op`: журнал получателя пишет
  `receiver_credit = receiver_new - receiver_balance` (фактический
  кредит после cap-clip), `meta.cap_clipped`; `TransferResult`
  и receipt показывают actual credit. Sender journal — фактический
  debit `-(amount+fee)`.
- `robbery._settle`: `record_tx` пишет ФАКТИЧЕСКИЕ дельты после
  cap-клампа (`actual_deltas` в result); cap-политика и комиссии
  не изменены.

### P1.2 — transfer authorization

- `games >= 1` (player_stats) проверяется ВНУТРИ execution tx
  для обеих сторон — недоступность таблицы → rollback → op
  остаётся pending (fail-closed).
- `cancel_transfer_op` проверяет `guild_id` + `actor_id` +
  `status='pending'` под `FOR UPDATE`.
- Replay не раскрывает чужой receipt: `execute` требует
  `actor_id` == payload.from_user и guild совпадение.
- TTL неподтверждённых переводов — открытое решение владельца;
  pending-операции не удаляются (by design).

### P1.3 — shared money contract

- `economy_transactions` — журнал (append-only), не второй
  баланс; `user_balance`/`user_bank` — единственные балансы;
  `shop_operations` (S15) — durable ops продаж/покупок;
  `item_reservations` — общий reservation-контракт;
  `blackjack_ledger`, REP — вне scope, не тронуты.
- Lock order (стабильный, во всех путях): advisory/xact lock
  match_id → economy_ops row → robbery_cooldowns rows (sorted
  user_id) → user_balance rows (sorted user_id) → match_odds /
  item_reservations / bets. Пересечений, способных дать deadlock
  при соблюдении порядка, нет; `economy_ops`/`bets`/`match_odds`
  row-locks всегда берутся ПОСЛЕ balance-locks или в
  детерминированном порядке внутри своего контура.
- Журнал Economy 3.0 — НЕ полная историческая выписка всех
  систем (shop/blackjack имеют собственные ledgers).

### Final betting closure (третий проход)

- **Empty market marker**: `resolve_match_bets` пишет durable
  `bet_settlements`-маркер ДАЖЕ при нуле ставок (внутри того же
  advisory-lock + tx). Без этого ставка, пришедшая после расчёта
  пустого рынка, но до истечения betting-окна, проходила бы
  placement — закрыто.
- **Сериализация**: placement и ОБА пути закрытия рынка
  (`matches_view` confirm winner, `match_stats_view` resolve)
  используют один контракт — `pg_advisory_xact_lock(match_id)` +
  `bet_settlements` + `clock_timestamp()` deadline. Ставка не
  может вклиниться между чтением bets и фиксацией settlement.
- **Досрочное закрытие / отмена турнира / смена фазы**:
  - resolve до deadline → settlement marker блокирует любые
    дальнейшие ставки на этот match_id (проверено PG-тестом
    `test_early_close_settlement_blocks_other_bettor`).
  - `store.delete` (отмена/завершение турнира) →
    `_fresh_tournament` возвращает None → placement fail-closed
    («Турнир не найден»). Старый confirm на новом турнире в том
    же канале отклоняется по `tournament_id`.
  - Смена фазы (`start_betting_phase`) → `betting_phase !=
    match_type` → отказ; bets прошлого этапа недоступны для
    новой фазы (phase-scoped op_id + phase check).
  - Refund: механизма возврата ставок не существовало и не
    введено — ставки финальны после подтверждения (действующие
    правила без OWNER_DECISION не менялись); зависшие bets
    удалённого турнира остаются в `bets` — исторический
    артефакт, на балансы не влияет.
- **PG regressions добавлены** (всего 26 в файле): lock-wait
  past deadline, empty-market settlement → stale placement,
  early close vs other bettor, missing market not auto-created,
  duplicate confirm different amount/team → first receipt,
  changed opponent reject, post-commit balance failure,
  owner-binding confirm view.

### Контракт item_reservations для SESSION 08 (integration handoff)

`storage/item_reservations.py` + таблица `item_reservations`
(additive schema через `economy_ledger.ensure_schema`) —
единый authoritative mechanism резервирования предметов.
Требования к интеграции (для S15 sell/gift/cases и S08):

1. **Все операции резервируют предмет через item_reservations**,
   а не check-then-act: `itemres.reserve(conn, op_id=..., kind=...,
   ...)` ВНУТРИ финансовой транзакции. Частичный UNIQUE INDEX
   `(guild_id,user_id,item_id) WHERE status IN
   ('reserved','review')` — DB-level гарантия «один предмет —
   одна операция» (robbery/sell/gift/equip не пересекаются).
2. **Ownership generation / durable mutation receipt**: snapshot
   предмета в `payload` при reserve; `committed` — только после
   подтверждённой мутации инвентаря; `review` — неоднозначное
   состояние → manual review, автоматический retry запрещён.
3. **Общие locks и CAS**: резерв вставляется под row-lock'ами
   финансовой tx; статусные переходы — `set_status` под tx;
   сравнение payload/ownership generation перед мутацией.
4. **Fail-closed при невозможности проверить резервы**: если PG
   недоступен — операция отклоняется, JSON-fallback для
   денежных/предметных мутаций отсутствует.
5. **Recovery перечитывает актуальный op/reservation перед
   мутацией**: `recover_pending_robberies()` (и аналог у S15)
   читает `economy_ops`/`item_reservations` заново — никогда не
   действует по устаревшему snapshot.
6. **Запоздалый recovery не удаляет новый экземпляр предмета**:
   удаление только при совпадении `item_id` + ownership
   generation из payload; повторно купленный/выданный предмет
   с тем же item_id не трогается без подтверждения generation.
7. **Robbery не считается done до подтверждения item-leg**:
   `economy_ops.status='item_pending'` → 'done' только после
   reservation 'committed'.
8. **Предметный payout зависит от подтверждённого изъятия**
   либо от эквивалентного защищённого escrow-контракта.
9. **Manual review не разрешает автоматически повторять
   неоднозначную мутацию** — статус `review` требует решения
   оператора.

Реализация на стороне robbery — `services/robbery.py`
(`_settle`/`_complete_item_leg`/`recover_pending_robberies`),
образец для S15/S08. Инвентарь остаётся JSON-backed
(`InventoryStore`, owner SESSION 15) — второго inventory engine
не создаётся; `item_reservations` — единственный новый контур.

### PG regression evidence (hardening)

`tests/test_economy_hardening_pg.py` — 26 тестов на реальном
pgserver: bet atomic commit-all / duplicate op / concurrent
placement single-debit / market closed / settled market /
odds-drift re-confirm / one-per-phase / insufficient-funds
rollback; cooldown restart-persistence / settle-blocked /
two-sessions-same-member; _stealable_items policy+reservation /
in-flight sell exclusion; item-leg recovery→committed /
removal-failure→review→recovery; transfer near-cap actual
credit / games-in-tx / cancel-wrong-guild; lock-wait past
deadline / empty-market settlement / early close / missing
market / duplicate-first-receipt / changed opponent /
post-commit balance failure / owner binding.
**26/26 passed.**

Fresh DB: все таблицы `CREATE TABLE IF NOT EXISTS` (additive) —
проверено pgserver-кластером с нуля. Legacy upgrade: колонки
`bets.match_type`, `match_odds.*` уже имели db.py-миграции;
новые таблицы не требуют backfill.

## Известные ограничения

- `economy_transactions` начинается с Economy 3.0 — истории
  до введения нет (явно обозначено в UI истории).
- `economy_ops` pending-операции не имеют TTL: неподтверждённый
  перевод остаётся pending до cancel/confirm (by design —
  пользователь может вернуться позже).
- Robbery cooldowns — durable PG (`robbery_cooldowns`),
  рестарт-safe; активные lobby-сессии по-прежнему in-memory:
  рестарт обрывает набор в лобби, но завершённое ограбление не
  повторится — op_id=session_id в PG.
- Bet placement — атомарен в одной PG-tx (см. hardening P0.1);
  остаточный риск — crash между commit и Discord-рендером
  карточки (финансово безопасно: op done, результат сохранён).
- `item_reservations` — контракт готов и работает для robbery +
  sell-guard; полноценная интеграция gift/equip-путей SESSION 15
  — на стороне S15 (здесь только read-side exclusion).
- `views/economy_view.py` соло-карточка ограбления — in-memory
  view (как legacy): после рестарта кнопка мертва, но повторного
  списания не будет (сессия не сохранена → execute не вызвать).
- REP в хабе — read-only отображение; трата REP — существующие
  команды (вне scope).
- `/economy bank status` показывает legacy-embed (сохранён);
  новая карточка — `/economy bank` без action и секция хаба.
