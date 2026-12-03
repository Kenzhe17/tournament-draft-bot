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

## Известные ограничения

- `economy_transactions` начинается с Economy 3.0 — истории
  до введения нет (явно обозначено в UI истории).
- `economy_ops` pending-операции не имеют TTL: неподтверждённый
  перевод остаётся pending до cancel/confirm (by design —
  пользователь может вернуться позже).
- Robbery cooldowns и lobby-сессии — in-memory (single-process,
  как legacy): рестарт обнуляет cooldown и активные лобби;
  завершённое ограбление не повторится — op_id=session_id в PG.
- Bet placement: списание и `save_bet` — два вызова под
  placement-lock (single-process защита от гонки; межпроцессной
  транзакционной связки bet↔balance нет — как и раньше, отдельный
  follow-up для интегратора при желании).
- `views/economy_view.py` соло-карточка ограбления — in-memory
  view (как legacy): после рестарта кнопка мертва, но повторного
  списания не будет (сессия не сохранена → execute не вызвать).
- REP в хабе — read-only отображение; трата REP — существующие
  команды (вне scope).
- `/economy bank status` показывает legacy-embed (сохранён);
  новая карточка — `/economy bank` без action и секция хаба.
