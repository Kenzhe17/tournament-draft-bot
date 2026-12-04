# Wave II Integration Report — Economy 3.0 + Collection 4.0 + Entertainment 3.0

Session 08 (Wave II). База: `integration/social-experience5` после Wave I.

## 1. Source SHAs

| Session | Branch | Exact SHA | PR |
|---|---|---|---|
| Base (Wave I frozen) | `integration/social-experience5` | `da1583489db57fa1c4293dde9b5a12e59a90282f` | #87 (draft → `integration/experience4`) |
| S14 Economy 3.0 | `feat/social5-14-economy` | `41dca8f55abe1442ed0245138b9cd07b22880f9e` | #99 |
| S15 Collection 4.0 | `feat/social5-15-collection` | `ca31e51e0577af2565c98552a413c2fe28b6aa3f` | #98 |
| S17 Entertainment 3.0 | `feat/social5-17-entertainment` | `7a303f7c398d2cbd020313af4e0d44515392de3f` | — |

## 2. Merge commits (порядок S14 → S15 → S17)

- `29bbf8c7` — merge S14 `41dca8f5` (clean)
- `9f516ea9` — merge S15 `ca31e51e` (clean; `cogs/sell.py` делегирует в `collection_service`)
- `df226d82` — merge S17 `7a303f7c` (clean)

Конфликтов, требующих ручного разрешения, не было: S14 и S15
разработаны по `SESSION15_S14_CONTRACT.md`, S17 не пересекается
по shared-файлам кроме `bot.py` (регистрация persistence —
независимые обвязки сохранены).

## 3. P0 — Unified item reservation architecture

**Авторитетная модель**: `InventoryStore` — единственный
инвентарный store; `item_reservations` (PG, `economy_ledger`)
— единственный durable reservation-механизм.
`pending_item_ops`/`item_op_pending` остаются совместимым
query-интерфейсом поверх `shop_operations`, но больше не
являются самостоятельной системой резервирования.

**Multi-item reservations** (`storage/item_reservations.py` +
`economy_ledger.ITEM_RESERVATIONS_V2_*`):

- `rid` — явная identity резерва (PK); `op_id` — parent-operation
  linkage. Одна операция (bundle, gift sender+recipient, case)
  держит несколько резервов.
- Additive-миграция: `rid`/`iid` колонки `ADD COLUMN IF NOT
  EXISTS`, backfill `rid = op_id`, PK перенесён `op_id → rid`
  через `pg_constraint`-проверку (идемпотентно).
- Partial unique index `(guild_id, user_id, item_id) WHERE
  status IN ('reserved','review')` — DB-level exclusion против
  любых конфликтующих операций.

**Участники**: sell/gift (`collection_service`) захватывают
резерв после `purchase_ops_store.create` через
`_acquire_item_reservation` — атомарно с `SELECT … FOR UPDATE`
проверкой `shop_operations.status='reserved'`; синхронизация
`sync_item_reservation_for_op` в `finally` всех recovery/sweep
путей (`recover_pending`, `settle_refund_debts`,
`recover_sell_pending`). Robbery резервирует конкретный iid
внутри денежной tx (`robbery.py:598`). JSON-fallback режим
(`_use_db=False`, dev/тесты без PG) не имеет authoritative
reservation-хранилища — резервы там синтетические, что
соответствует degrade-контракту ops store.

**Fail-closed**: ошибка чтения `item_reservations` в
`pending_item_ops` пробрасывается; `item_op_pending` при
ошибке возвращает True (блокирует мутацию). Review/unknown
резервы остаются блокирующими; автоматического release нет.

## 4. P0 — Robbery item settlement

`robbery_engine` + `economy_ops` остаются единственным
robbery-движком (второй engine в shop_operations не создавался).

`_complete_item_leg` (`services/robbery.py`):

1. Re-read reservation (не result-snapshot) — `iid` берётся из
   `payload.cosmetic` (ownership generation).
2. `res_status='committed'` → только закрытие op; `'review'` →
   manual review, авто-retry запрещён.
3. Inventory mutation только по доказанной паре `(item_id, iid)`
   через tri-state `WriteOutcome`; `no_iid`/`corrupt`/`unknown`
   → review, без выводов «предмета нет».
4. Верификация по фактическому durable состоянию: экземпляр
   `(item_id,iid)` отсутствует → изъятие подтверждено; другой
   iid с тем же item_id — повторное приобретение.
5. Confirmation tx: `item_reservations.set_status` +
   `UPDATE economy_ops … WHERE status='item_pending'` —
   терминальные статусы не перезаписываются.
6. `remove_cosmetic` исключение → `WRITE_UNKNOWN` → review.

`recover_pending_robberies` перечитывает op/reservation,
не повторяет терминальные операции, не мутирует review.
Конверсия в монеты сохранена (30% sale_price, escrow —
см. §18.1); предметы в коллекцию не передаются.
Pet-бонусов в коде нет (система удалена в SESSION 10) —
прежняя формулировка «+ pet bonuses» была неверна.

## 5. P0 — Inventory durability

- `WriteOutcome` tri-state (`committed`/`not_committed`/
  `unknown`) — `InventoryStore.remove_cosmetic`,
  `add_cosmetic`, `move_cosmetic`, `assign_iid`.
- `iid` — стабильная ownership generation: назначается при
  `add_cosmetic`, наследуется при `move_cosmetic`, новые
  приобретения получают новые iid; `remove_cosmetic(iid=…)`
  не задевает повторно приобретённый экземпляр.
- JSON single-writer contract: `_writable()`/`_persist`
  copy-on-write + `atomic_write_json`; per-user `asyncio.Lock`
  + mtime-refresh защищают in-process, но НЕ cross-process.
  **Release requirement**: один writer на `player_inventory.json`
  (один инстанс бота / один процесс-владелец файла); файл входит
  в backup contract. PG-миграция инвентаря — отдельное
  решение, здесь не выполнялась.

## 6. P0 — Unified financial settlement

- `user_balance`/`user_bank`/`player_stats` — единственные
  балансы; `economy_ops`+`economy_transactions`,
  `shop_operations`, `match_coin_grants`,
  `blackjack_ledger` — задокументированные отдельные
  ответственности, второго баланса нет.
- `grant_stats` — authoritative debt (PG-only; JSON-режим →
  RuntimeError → fail-closed).
- `_credit_sale_once` — pre-probe `grant_stats` ДО начисления;
  PG недоступен → исключение, op остаётся charged, долг живёт.
- `_settle_sell_credit_locked` — outstanding = price − Σ
  committed грантов (`sellop:`/`sellopp:` суффиксы из
  match_coin_grants), под `_user_lock`; write-off отсутствует.
- `_mark_review` — CAS `transition` из PENDING_STATUSES;
  failed transition не считается успехом, фактический статус
  возвращается/логируется.
- `settle_refund_debts` — cursor-пагинация + `_sweep_lock` +
  per-op `finally` sync резервов; `rep_pending` в generic
  refunded ops сохраняется.
- `shop_purchase_ops_store.transition` — CAS `UPDATE … WHERE
  status = ANY(from)`; при потере ответа PG перечитывает op.
- Lock ordering: per-user `_user_lock` → balance rows → op rows
  → reservations; inversion не выявлен.

## 7. P0 — Market lifecycle closure

- `place_bet_atomic` (S14): advisory lock(match_id),
  `clock_timestamp()` deadline, `bet_settlements` check,
  `match_odds FOR UPDATE`, duplicate `op_id` PK, dynamic-odds
  shift в той же tx.
- **Wave II additions**:
  - Tournament-level advisory lock `t:{tournament_id}` ПЕРЕД
    match lock (единый порядок, deadlock-free) — сериализует
    placement против `set_market_state`.
  - `bet_market_state` (additive PG-таблица): durable
    closed/open маркер на tournament/match scope;
    `place_bet_atomic` проверяет внутри tx — in-memory
    `store.delete`/`betting_open` не авторитетны.
  - Верификация сторон рынка: `team_a_name`/`team_b_name`
    сверяются с `match_odds` row (пустая строка = legacy,
    не сверяется) — stale confirm с чужими именами отклонён.
  - `set_market_state` вызывается из `ToggleBettingButton`
    (open/closed), `store.delete` и `deleteall` (closed,
    reason=`tournament_deleted`/`deleteall`).
- Duplicate receipt: `BetDuplicate` возвращает фактически
  сохранённый `result` первой операции (amount/team/match/
  odds из committed result).
- `BetAmountModal`/`BetConfirmView` — `user_id` binding
  обязателен на live-путях (`bet_views.py:160,185`);
  `_owner_ok` + guild check на всех callbacks.
- Closing-time dynamic odds payout contract сохранён
  (`resolve_match_bets` читает финальные odds);
  placement odds ≠ settlement odds — задокументировано.
- Исторические unresolved bets: не удаляются и не
  рефондируются автоматически; `delete_bets_by_*` не
  вызывается вне settlement.

## 8. P0/P1 — Wave I residuals

**Info Hub** (`services/info_panel.py`): реальный CAS —
`ui_bindings_store.snapshot()` возвращает (binding,
kind_version) из ОДНОГО read — stale binding не может
спариться с более новой версией (Targeted Closure P1-4);
`expected_version` на всех `upsert`/`remove`; `BindingsConflictError` → конфликт-статус
без дубля сообщения; intent (`state=pending`, nonce) →
send → bind (`published`) → remove placeholder; send-ошибка →
`unknown` для repair; только подтверждённый NotFound разрешает
recreate; fetch timeout/Forbidden → abort; `info_panel_enabled`
+ guild auth на callbacks.

**FF Profile** (`storage/ff_links_store.py`): `rev` теперь
строго монотонен через отдельный `ff_links_rev.json` счётчик —
никогда не повторяется после unlink/relink (fallback-счётчик
не ниже rev существующих записей); `set_link`/`remove_link`
бампят счётчик; stale API-ответ старой привязки отклоняется
`update_snapshot(expected_rev)`; corrupt JSON fail-closed;
`atomic_write_json` saves; partial API failure пишет только
успешные поля; `_next_rev` персистентен между инстансами.
Targeted Closure P1-5: `set_link`/`remove_link`/
`update_snapshot` — copy-on-write + durable rollback
(in-memory состояние откатывается при неудачной записи,
`_save_revs` fail-loud); `refresh_ff_snapshot` маркирует
`refresh_failed`/`refresh_partial`, view показывает
правдивый статус вместо «обновлены».
Privacy/invoker/guild authz из Wave I сохранены.

## 9. P1 — Entertainment (S17)

Сохранено без изменений: Blackjack 3.0 (1vdealer,
`blackjack_ledger` payout), Whoami 2.0 (2500 entries, 6
rarities, 3h cooldown, anti-repeat 50), 12 spontaneous
event types, chat-answer unlimited attempts, slowmode 5s +
restore, `history_kz`, winner-only mentions. Тесты:
`test_blackjack_*`, `test_whoami_v2`, `test_events2_*`,
`test_entertainment_hub`. Quiz Time V2 не мержился.
Скрытые игры/удалённые системы не реактивированы.
Discord E2E — pending (нет изолированного окружения;
mocks не заменяют evidence).

## 10. Production reconciliation (PR #79/#86/#89/#97)

Актуальное состояние на момент интеграции:
`feat/classic-riz3-cv2` = `01aa32c6` — **PR #97 СМЕРЖЕН**
(merge commit поверх `093bf9bc`). PR #97 (`fix/bank-rob-atomic`)
меняет `cogs/bank.py`, `cogs/rob.py`, `user_balance_store.py`
(+550), `user_bank_store.py` (+307), `storage/db.py`,
`tests/test_bank_rob_atomic_pg.py` (+612).

| Guarantee | PR #97 (prod) | Wave II (integration) | Результат |
|---|---|---|---|
| Atomic debit/credit | `balance_ops`/`bank_ops` single tx, sorted `(guild,user)` locks | `economy_ops` begin/finish + `record_tx`, `_cash_balance`/`_set_cash` | Эквивалент+ : S14 покрывает rob/bank/transfer/bet/sell/gift единым ledger |
| Idempotency | `op_id` replay в balance_ops/bank_ops | `economy_ops` PK + `match_coin_grants` + `sellop:`/`giftref:` ключи | Разные неймспейсы, конфликтов нет |
| Cap-aware accounting | MAX_BALANCE conservation, actual credited | `_settle_sell_credit_locked`, grant-authoritative debt | S14 строже (debt до полного погашения) |
| Zero-value ops | outcome без exception | `amount<=0` reject + zero-safe пути | Совместимо |
| Strict amount validation | rev4 strict validation | `BetPlaceError`, economy validation | Совместимо |
| Payout obligations | actual paid/credited reported | `settle_refund_debts`, no write-off, rep_pending | S14 сохраняет обязательства durable |
| **Item theft atomicity** | **НЕ исправлено** (задокументированный gap: JSON inventory + PG credit, 2 tx) | `item_reservations` + iid + `item_pending` recovery + WriteOutcome | **S14 закрывает gap PR #97** |
| Robbery engine | coin legs atomic | `robbery_engine` + economy_ops + item leg settlement | S14 superset |

**Решение**: PR #97 НЕ мержится в integration — его
гарантии покрыты S14/S15 в более сильной форме; item-theft
gap, который PR #97 явно оставил открытым, закрыт
reservation/iid/recovery архитектурой. `balance_ops`/
`bank_ops` таблицы в prod DB — additive, безвредны.
Production merge — отдельное решение владельца; при будущем
merge потребуется reconcile `user_balance_store`/
`user_bank_store` (prod-версии содержат atomic helpers,
интеграционные — grant_stats/debt contract).

PR #79/#86/#89 — проверены ранее (Wave I отчёт); удалённые
системы (pets, ranked MM, OCR, mini-games) не возвращались.

**PR #100** (merge `884c174f`, поверх PR #97): fix
`HighLowView.clear()→clear_items()` + post-debit card
protection в `cogs/games/{high_low,guess_number}.py` +
`tests/test_game_sessions.py` (+207). Аудит: production-версия
этих игр построена на `game_sessions`/`start_paid_session`/
`refund_if_uncommitted` — инфраструктуры, которой в
integration-ветке НЕТ (наши `cogs/games/*` — legacy
неатомарные `add/subtract_balance`, 367/385 строк, без
`sync_buttons`/`game_sessions`). Дефект `self.clear()`
отсутствует в нашей версии (метода нет). Гарантия PR #100
«card-create failure → idempotent refund» для наших legacy
minigames НЕ покрыта — это задокументированный residual
(§17, legacy non-atomic balance ops), а не скрытый регресс.
Ничего из PR #100 не портировано: перенос потребовал бы
восстановления hidden-game инфраструктуры, что запрещено
объёмом задачи. Обе ветки diverged — production merge
требует отдельной reconcile-процедуры владельца.

## 11. Shared-file merge resolution

- `cogs/tournament.py` — все merge'и clean; Wave II добавил
  `set_market_state` в delete/deleteall paths.
- `cogs/sell.py` — делегирует в `collection_service` (S15).
- `cogs/bank.py`, `cogs/rob.py` — S14 economy_ops paths;
  legacy commands делегируют authoritative services.
- `storage/db.py` — additive `bet_market_state` + Wave I
  таблицы; существующие DDL не изменены.
- `storage/user_balance_store.py` — `grant_stats` PG-only
  debt contract (S15) поверх Wave I.
- `services/shop_purchase_service.py` — recovery + CAS
  transitions + reservation sync.
- `services/event_rewards.py` — без конфликтов (S17).
- Тесты не удалялись; изменённые assertions документированы
  (token-API marriage, iid-в-reservation-payload, review-blocks
  auto-retry, bet_market_state lifecycle).

## 12. Data/schema contracts

Additive only:

- `item_reservations`: `+rid PK`, `+iid`, `+op_idx`;
  PK `op_id → rid` (pg_constraint-guarded).
- `bet_market_state` (new): `market_key PK, guild_id, state,
  reason, updated_at`.
- `shop_operations`, `economy_ops`, `economy_transactions`,
  `robbery_cooldowns`, `match_coin_grants`,
  `blackjack_ledger`, `marriage` proposal_id (Wave I) —
  без изменений.
- `ff_links_rev.json` — новый sidecar файл (rev counters);
  `ff_links.json` формат не изменён.

Fresh DB: все таблицы `CREATE TABLE IF NOT EXISTS` + lazy
`ensure_schema`; upgrade: additive ALTER'ы идемпотентны.
Migration gate `MIGRATION_OPERATIONS_ENABLED` — default OFF.

## 13. Joint PG regression results

`tests/test_wave2_integration_pg.py` (NEW, real PostgreSQL):

1. ✅ Multi-item reservation same op (bundle, partial commit).
2. ✅ DB-level exclusion: второй reserve на (guild,user,item)
   → UniqueViolation из другой операции.
3. ✅ Review-резерв блокирует новый op; resolve → reserve OK.
4. ✅ Cross-guild isolation резервов.
5. ✅ `set_market_state('closed')` блокирует placement;
   reopen разрешает; durable (PG, не in-memory).
6. ✅ Close↔placement сериализация общим advisory lock
   (gather, детерминированный исход).
7. ✅ iid-targeted removal: повторное приобретение с новым
   iid не удаляется старой recovery.

Обновлённые PG-тесты: `test_economy_hardening_pg.py`
(26/26 — item-leg committed/review с iid+WriteOutcome,
review блокирует auto-retry, operator resolve → done;
bet odds drift, market lifecycle), `test_marriage_pg.py`
(11), `test_collection4_pg.py`, `test_shop_purchase_ops_pg.py`,
`test_economy3_pg.py`, `test_economy_bridge*_pg.py` — все
зелёные.

Полный suite: см. §15 (результат ниже после прогона).

## 14. Regression checklist (§14 brief)

| # | Сценарий | Покрытие |
|---|---|---|
| 1 | Robbery vs sell same iid | unique index item_reservations + iid pair |
| 2 | Robbery vs gift | общий exclusion index + pending_item_ops |
| 3 | Robbery vs equip | reservation блокирует pending_item_ops |
| 4 | Bundle/case conflicts | multi-rid reserve + index |
| 5 | Admin/event grant vs pending | pending_item_ops включает review |
| 6 | Two simultaneous reservations | DB unique index |
| 7 | Review blocks mutations | index `status IN (reserved,review)` |
| 8 | Crash after reserve, before mutation | item_pending → recovery re-read |
| 9 | Crash after mutation, before credit | settle_sell_credit debt contract |
| 10 | Crash after credit, before confirm | grant ledger authoritative |
| 11 | Unknown JSON write | WriteOutcome.unknown → review |
| 12 | Corrupt inventory recovery | `corrupt` flag → review, no inference |
| 13 | Old recovery after reacquire | iid-targeted removal (test 7) |
| 14 | Partial sale + top-ups | sellopp:{n} suffix ledger |
| 15 | Concurrent sweeper+recovery | _user_lock + _sweep_lock + CAS |
| 16 | No PG: zero unauthorized finance | grant_stats RuntimeError fail-closed |
| 17 | Refund debt after restart | durable match_coin_grants |
| 18 | Bet vs deadline/close/delete/settle | bet_market_state + advisory locks |
| 19 | Duplicate bet receipt | BetDuplicate stored result |
| 20 | Concurrent daily/bank/transfer/shop/rob/blackjack | economy_ops PK + locks (S14 tests) |
| 21 | Balance/ledger consistency | economy_transactions record_tx |
| 22 | Role grant unknown outcome | transition CAS + re-read |
| 23 | Cross-guild/owner authz | guild_id в ключах + _owner_ok |
| 24 | Migration gate OFF | env-gated, default off, no auto-settle |
| 25 | Info Hub concurrent publish | expected_version CAS + pending intent |
| 26 | FF unlink/relink stale response | monotonic rev (ff_links_rev.json) |

## 15. Test results

- Full pytest suite on closure HEAD: **2760 passed, 7 skipped**
  (817s, real PostgreSQL via pgserver fixtures) — includes
  +8 new joint regressions (§18.3).
- Fresh DB: pgserver-фикстуры создают чистый кластер;
  `ensure_schema` покрывает все additive DDL.
- Upgrade: representative legacy schema — `ADD COLUMN IF NOT
  EXISTS`, `pg_constraint`-guarded PK switch, backfill.

## 16. CI

Verified code HEAD: **`f7642dc778a86e16200615ba2d3bfa69f09af15a`**
— CI **4/4 green** (GitHub check-runs):

- python-and-postgres: success
- panel-build: success
- docker-build: success
- docker-smoke: success

Code changes in this closure: `f5ebc40e` (escrow +
reservations + FF/info hardening) + `12b9bbea`
(ops-store-mode fix); subsequent commits are report/docs
only. Local full suite on this code: **2760 passed,
7 skipped** (817s, real PostgreSQL via pgserver fixtures).

## 16a. Freeze record

Docs-only freeze commits may follow; the verified code HEAD is
`f7642dc778a86e16200615ba2d3bfa69f09af15a`. Final frozen SHA
of `integration/social-experience5` = HEAD after the freeze
commit (CI re-verified on it before handoff).

## 16a. Freeze record

Docs-only freeze commits may follow; the verified code HEAD is
`fe919dd4716374fcd96cd84e9b0709d0f1921f6d`. Final frozen SHA
of `integration/social-experience5` = HEAD after the freeze
commit (CI re-verified on it before handoff).

## 17. Known limitations / remaining blockers

1. **JSON inventory single-writer** — cross-process
   сериализация не доказана; release requirement = один
   writer (зафиксировано в §5).
2. **Unconditional `set_status` в shop_purchase_service
   recovery** — non-item пути (purchase/case/drain)
   перечитывают op под `_user_lock` перед записью;
   полный перевод на CAS — задокументированный residual,
   не блокер (денежные переходы sell/gift уже на
   `transition`).
3. **Per-match market close** — реализован tournament-scope;
   match-scope `market_key` поддержан схемой, writers не
   создают per-match закрытий (нет такого UX-потока).
4. **Discord E2E** — pending isolated environment.
5. **PR #97 reconciliation** — prod `user_balance_store`/
   `user_bank_store` atomic helpers vs integration
   grant_stats/debt — reconcile при будущем production merge.

## 17a. Post-merge architectural audit (дополнение)

Независимый аудит сборки после push `fe919dd4`:

**Найдено и исправлено:**
- `recover_pending_robberies` вызывался только на cog_load —
  транзиентный сбой item-leg в работающем процессе оставлял
  предмет зарезервированным до рестарта. Добавлен в
  `shop_refund_sweeper_loop` (5 мин, идемпотентно,
  review-резервы не мутируются).

**Проверено чисто:**
- Reservation participation: sell/gift/purchase/case/robbery/
  equip — все через `pending_item_ops`+`item_reservations`;
  purchase проверяет все компоненты бандла; gift — обе стороны
  под sorted `_user_lock`; case-награды dedup-safe через
  `add_cosmetic` item_id uniqueness + owned-checks.
- `cogs/sell.py::remove_user_item` — мёртвый helper без
  вызывающих (legacy /sell делегирует collection_service).
- `user_bank_store` write-методы — ноль production callers;
  все bank-мутации через `economy_ops.bank_move` single-tx.
- Question packs: `words_ru` 1000, `krokodil_ru` 1000,
  `history_kz` 234 entries — все проходят валидаторы;
  word/QA/history типы совместимы с dispatch
  `bundled_catalog(game)`; `ff_catalog` msgpack — 34 176
  предметов, схема полей соответствует.
- Robbery: durable cooldown `FOR UPDATE` в sorted order,
  balance locks sorted, `begin_op` идемпотентен, item
  reservation внутри money-tx, `_stealable_items` исключает
  reserved+policy-denied+non-cosmetic.
- Bet lifecycle: place/settle делят advisory lock на match_id;
  `bet_market_state` durable; team-name сверка с PG внутри tx.
- Slash-команды: economy_group разделён tournament/bank/sell
  без пересечений; DynamicItems регистрируются один раз;
  whoami/events — внутри tournament games_group.

**Residuals (задокументированы, не блокеры):**
- Bet phase-skip: переход `betting_phase` в модели синхронный,
  durable close не пишется; окно — только уже начатый
  place_bet_atomic, ограничено deadline+settlement+pre-check.
- Legacy minigames (guess_number/high_low/roulette/math_quiz)
  — неатомарные add/subtract_balance, PG-backed, pre-existing
  контракт, вне scope Wave II.
- `set_status` без CAS в non-item recovery paths — под
  `_user_lock` + fresh re-read; sell/gift на `transition`.

## 17b. Migration / activation / rollback

**Activation**: деплой новой версии бота — единственный шаг.
Вся Wave II-схема additive и создаётся лениво
(`ensure_schema`/`init_db`/`CREATE TABLE IF NOT EXISTS`);
миграция данных не требуется. `ff_links_rev.json` создаётся
при первом `set_link`/`remove_link`. Migration gate
(`MIGRATION_OPERATIONS_ENABLED`) остаётся OFF — исторические
операции не компенсируются.

**Rollback**: `git revert` merge/commit'ов Wave II или откат
образа. Все изменения additive, КРОМЕ одного тонкого места:

- `item_reservations` PK перенесён `op_id → rid`, колонки
  `rid`/`iid` NOT NULL-безопасны для нового кода, но откат к
  pre-Wave-II коду (S14-версия `reserve()` без `rid`) на
  мигрированной БД сломает INSERT резервов. Варианты отката:
  (a) сначала откатить схему — `ALTER TABLE item_reservations
  DROP CONSTRAINT …pkey; ALTER COLUMN rid DROP NOT NULL;
  ADD PRIMARY KEY (op_id)` + drop `iid`/`rid` (обратная
  миграция тривиальна, данные в `rid=op_id` для legacy);
  (b) принять degraded-режим: reserve() падает → robbery
  пропускает предметных кандидатов → кража только монетами
  (fail-safe, деньги целы). Полный откат кода БЕЗ отката БД
  допустим только с вариантом (b).
- `bet_market_state` — новая таблица, старый код её игнорирует;
  закрытые рынки при откате просто не проверяются (поведение
  = Wave I baseline).
- `ff_links_rev.json` — sidecar, старый код игнорирует;
  `ff_links.json` формат не изменён.
- `shop_operations`/`economy_ops` — формат не менялся.
- JSON inventory — формат записей не менялся (iid —
  опциональное поле с default "").

Опасных миграций нет; `pg_dump` snapshot перед деплоем —
стандартная практика, отдельный план не требуется.

## 18. GO/NO-GO

| Gate | Status |
|---|---|
| Development | **GO** — shared contracts stable, blockers closed |
| Integration | **GO** — Wave II base ready |
| Staging | Conditional — requires isolated Discord env |
| Migration | **NO-GO** — gate OFF |
| Production | **NO-GO** — no merge/deploy/PG writes |

Production: untouched. No merge, no deploy, no Discord
mutations, no compensations, no migration-gate activation.

---

# Wave II Targeted Closure (P0/P1 defects from independent review)

## 18. P0 closures

### 18.1 Robbery payout escrow (P0-1)

Дефект: item-derived sale (30% `ITEM_SALE_RATE`, solo — robber,
group — `sale//n` каждому члену ростера) зачислялся в money-tx
до подтверждённого удаления предмета.

Исправление (`services/robbery.py`):

- В money-tx item-sale дельты ВЫЧИТАЮТСЯ из `outcome["deltas"]`
  до применения — spendable payout не создаётся до durable
  изъятия. Журнал `actual_deltas` отражает только реально
  зачисленное.
- Обязательство `result.item_reward = {sale, payouts{uid:amt},
  settled:false}` персистится в `economy_ops.result` ДО
  мутации инвентаря — recovery не переролливает (формула и
  состав ростера зафиксированы).
- `_complete_item_leg`: op остаётся `item_pending` до
  подтверждённого settlement; confirmation tx пишет только
  `item_removed` + reservation status. Затем
  `_settle_item_reward` — `add_balance_once` с grant-ключами
  `robitem:{session_id}:{uid}` (match_coin_grants: durable,
  cap-clamped, PG-only fail-closed, идемпотентно). Все
  обязательства подтверждены → op `done` +
  `item_reward_settled:true`.
- Review-резерв → payout НЕ выплачивается (изъятие не
  подтверждено). Частичный сбой grant → op остаётся
  `item_pending`, sweeper/recovery повторяет (grant-ключи
  дедуплицируют). Reservation `committed` ветка recovery
  тоже проходит через settle — crash между confirm и payout
  закрывается.

### 18.2 Reservation acquisition audit (P0-2)

- `purchase()` — `_acquire_item_reservation` на КАЖДЫЙ
  компонент (bundle включительно) после `create`, ДО
  `charge`; конфликт → op `failed` + release, денег нет.
  `sync_item_reservation_for_op` на всех терминальных
  переходах (done→committed, refunded/failed→released,
  charge-fail пути → немедленный release — исправлена
  утечка 'reserved' при insufficient).
- `open_case_safe`/`_complete_case_reward` — детерминированный
  rid `{op_id}:reward:{item_id}`, резерв в `_persist_reward`
  (primary) и в recovery-ветке; конфликт/сбой →
  RewardPersistUncertain/not_committed → charged-resolve.
- `sell_item`/`gift_item` — уже на контракте (Wave II).
- `equip/unequip` — flag-only мутация под `_user_lock` +
  `item_op_pending` под той же блокировкой; собственный
  резерв не требуется (не удаляет/не переносит экземпляр).
- Event rewards (`event_rewards.apply_reward`) и admin grants —
  grant-only, новый iid, file-verified durability +
  grant_key идемпотентность; removal-стороны проверяют
  `pending_item_ops` → конфликт исключён по iid.
- Legacy entrypoints — делегируют тем же services.

### 18.3 Joint service-level PG regressions (P0-3)

`tests/test_wave2_integration_pg.py` (+5):
- `test_robbery_item_escrow_payout_after_confirmed_removal` —
  полный execute: payout только после committed removal,
  grant-ключ `robitem:{sid}:{uid}`, повторный recovery — no-op.
- `test_robbery_item_payout_blocked_until_removal` — review →
  НЕТ выплаты; operator resolve → изъятие + ровно один grant.
- `test_robbery_item_payout_failure_keeps_op_pending` — grant
  fail после committed removal → op item_pending, retry
  идемпотентен.
- `test_purchase_blocked_by_inflight_sell_reservation` —
  pending_item_ops видит item_reservations (authoritative).
- `test_reservation_blocks_second_op_same_item` — DB exclusion
  между purchase/case kind.

`tests/test_collection4_pg.py` (+3):
- `test_purchase_pg_acquires_and_commits_reservations` —
  purchase создаёт rid `{op}:{item}` kind='purchase',
  committed после done.
- `test_sell_blocked_by_purchase_reservation` — sell vs
  purchase-kind reservation → отказ, предмет/деньги целы.
- `test_gift_blocked_by_active_reservation` — gift vs robbery
  reservation → отказ.

## 19. P1 closures

- **P1-4 Info Hub snapshot**: `ui_bindings_store.snapshot()`
  — атомарная пара (binding, kind_version); `sync_info_panel`
  использует её вместо раздельных `latest()`+`current_version()`.
- **P1-5 FF store**: copy-on-write/durable rollback для
  `set_link`/`remove_link`/`update_snapshot`; `_save_revs`
  fail-loud (rev-мonoтонность — часть fencing-контракта);
  `refresh_ff_snapshot` → `refresh_failed`/`refresh_partial`,
  view показывает правдивый статус.
- **P1-6 PR #100**: аудит в §10 — фикс не портируется
  (diverged game_sessions-инфраструктура отсутствует в
  integration); legacy non-atomic minigames остаются
  задокументированным residual, hidden games не реактивированы.
- **P1-7 handoff accuracy**: «+ pet bonuses» убрано (кода
  нет); REP authority проверен — spendable REP =
  `rep_balance`+`rep_balance_grants` (sync через
  `rep_balance_store.sync_after_rep_change` из
  `reputation_store`); `player_stats.reputation` —
  earned-total статистика, не spendable. Второго spendable
  баланса не найдено.

## 20. Integration blocker register (явный, с evidence)

| # | Блокер | Статус | Evidence |
|---|---|---|---|
| B1 | JSON inventory single-writer (cross-process) | OPEN — release requirement | §5; нет multi-process file lock; mitigations: iid+reservation+WriteOutcome |
| B2 | `set_status` без CAS в non-item recovery paths | OPEN — residual | §17.2; денежные переходы sell/gift/purchase-charge на `transition`/single-tx |
| B3 | Legacy minigames non-atomic balance ops | OPEN — pre-existing, out of scope | §17; PR #100 fix не применим (нет game_sessions infra) |
| B4 | Per-match market close writers | OPEN — нет UX-потока | §17.3; schema поддерживает, tournament-scope покрыт |
| B5 | Discord E2E (Whoami publish, panel flows) | OPEN — нет isolated env | mocks не заменяют evidence; §9 |
| B6 | item_reservations PK rollback caveat | OPEN — documented | §12; revert на pre-Wave-II код на migrated DB сломает S14 INSERT'ы (rid NOT NULL) |
| B7 | PR #97/#100 production reconcile | OPEN — owner decision | §10 matrix; production merge не выполнялся |

## 21. Test results (closure)

- Targeted PG: `test_wave2_integration_pg.py` 12/12,
  `test_collection4_pg.py` 14/14, `test_economy_hardening_pg.py`
  + `test_profile_hub.py` + `test_shop_purchase_ops_pg.py` +
  `test_shop_migration_sell_pg.py` + `test_economy3_pg.py` +
  `test_v2_hotfix.py` — все зелёные (real PostgreSQL).
- Полный suite + CI на финальном HEAD — см. §15/§16
  (обновляется после прогона).
