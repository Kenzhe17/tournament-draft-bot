# SESSION 21 — Social Experience 5.0 / r!z3 Server Makeover

Branch: `feat/social5-21-server-makeover`
Foundation: `integration/social5-final-candidate` @ `e7cd0288`
(CI 4/4, baseline 2950 passed / 8 skipped).

Ограничения соблюдены: без merge в production, без deploy, без
live-изменений Discord/БД, без миграций (migration gate OFF),
без изменения финансовых формул SESSION 20 — только контрактные
точки (set_status bool, coin-event tracking).

## 1. Emoji Registry 2.0 — 77 канонических ключей

- `utils/design/emojis.py`: `RZ_EMOJI_SPECS` сокращён до **77
  логических ключей**. Снятые ключи каталога 104 перенесены в
  `_RZ_COMPAT` — compat-перенаправление на канонический ключ,
  не члены реестра (проверяется `test_rz_registry_final_catalog_77`
  и compat-тестами).
- `docs/design/EMOJI_REGISTRY.md` §4 перегенерирован из реестра:
  11 категорий, таблицы Key/Discord/Fallback/Aliases.
- Профили production/staging/generic и env-overrides
  `RZ3_EMOJI_*` сохранены.

## 2. Hall of Fame 5.0

- `services/hall_of_fame/leaderboard.py` (NEW): исправлен дефект
  money-лидерборда — страница выбирается по отсортированной
  метрике (фактический wallet balance, `user_balance`), а не по
  `total_earnings` + пересортировке страницы. `balance_rank`,
  `ult_rank` — own-position.
- `services/hall_of_fame/weekly.py` (NEW): недельные периоды
  (пн 00:00 Asia/Almaty), 5 категорий (elo, ult_elo, coins, rep,
  xp) из committed-источников; `finalize_period` идемпотентна
  (PK `hof_weekly_results`), winner требует metric > 0,
  детерминированный tie-break.
- `storage/hof_weekly_store.py` (NEW): `hof_weekly_results`,
  `hof_weekly_wins` (durable winner history/бейджи),
  `hof_coin_events` (forward-tracking нетто-выигрыша). Добавлен
  `list_category_winners` для winner history.
- `bot.py`: `hof_weekly_loop` — hourly catch-up финализации
  предыдущего периода + `deliver_prestige` (временные роли из
  `hof.roles.<category>`, ротация, fail-soft delivery states).
- `settings_registry.py`: `hof.roles.{elo,ult_elo,coins,rep,xp}`
  (int, default 0 = unconfigured).
- `views/top_view.py` переписан: периоды «За всё время» /
  «За неделю» (live-метрики) / «Титулы недель» (winner history),
  podium/own-position, исправленный money-рейтинг; `/top`
  обновлён в `cogs/tournament.py`.
- Coin-event tracking: `bet_store._resolve_match_bets_db` и
  `blackjack_store._settle_in_tx` пишут нетто-выигрыш в
  `hof_coin_events` В ТОЙ ЖЕ транзакции внутри savepoint —
  сбой tracking не отравляет финансовую tx.

## 3. Cases 2.0

- `storage/case_store.py`: durable история `case_openings`
  (PG, additive DDL), запись ТОЛЬКО подтверждённых открытий;
  legacy JSON-история сохранена как fallback.
- `views/shop2_view.py`: `_case_result_view` — `type=="pending"`
  больше не рендерится как «ничего»: отдельный статус
  «операция сохраняется» без выигрыша. Result card: цена,
  редкость, статус «выдача подтверждена». Добавлены «История»
  (пагинированная приватная) и «В коллекцию».
- `services/shop_purchase_service.py::open_case_safe`:
  потребляет bool `set_status("done")` — неподтверждённый
  переход → `pending`, результат не показывается как завершённый.

## 4. Постоянные панели (SESSION 21 §12)

Новые binding kinds через ЕДИНЫЙ `PanelPublisher`
(`services/panel_publish.py`) — второго пути публикации нет:

| Kind | Канал | Содержимое |
|---|---|---|
| `world_panel` | `#мой-мир` (`discord.world_channel_id`) | select → Профиль/Экономика/Социальное/Развлечения (ephemeral существующих hub'ов) |
| `shop_panel` | `#магазин` (`discord.shop_channel_id`) | select → Каталог/Кейсы/Инвентарь/Коллекция (ephemeral SHOP 2.0) |
| `role_panel` | `#роли` (`discord.roles_channel_id`) | select → read-only навигация (роли магазина / орг-роли / доступ) |

- `services/social_panels.py` (NEW): specs, hub-cards с nonce,
  persistent views, `sync_panel`/`sync_all_panels`.
- `cogs/social_panels.py` (NEW): `/admin socialpanels
  publish|update|status [panel]` — admin-gated.
- `bot.py`: persistent views при старте + `sync_all_panels`
  на on_ready (fail-closed по feature-флагам).
- Feature-флаги (default OFF): `feature.world_panel_enabled`,
  `feature.shop_panel_enabled`, `feature.role_panel_enabled`.
- Info Hub и Squad Hub — уже IMPLEMENTED (SESSION 18/19),
  без изменений.
- Все мутации остаются ephemeral/command-gated — панели
  read-only навигация по контракту.

## 5. Unified message style — audit (21E)

- Все новые/переписанные renderers используют `DesignView`/
  `LayoutView` + `utils/design` (colors, containers, muted,
  `rz_em`/`emoji_component`) — единого визуального контура.
- Панели SESSION 21 (`social_panels`, `top_view`, case cards)
  построены на DesignView с nonce-футером публикации.
- Legacy-исключения (V1 `discord.Embed`, 11 файлов, в основном
  ephemeral command views): `br_view`, `economy_view`,
  `games_view`, `history_view`, `matches_view`,
  `match_stats_view`, `math_quiz_view`, `nickname_view`,
  `organizer_view`, `setup_view`, `tournament_audit_view`.
  Миграция этих карточек — отдельный объём; они не входят в
  публичные постоянные панели и не нарушают publication
  contract. Новые правки в них должны использовать
  `utils.design.adapter.compose`.
- Emoji: весь новый UI идёт через registry `rz_*` (77 ключей);
  снятые ключи резолвятся через `_RZ_COMPAT`.

## 6. Тесты

- `tests/test_social_design_foundation.py`: каталог 77 ключей +
  compat-слой.
- `tests/test_profile_hub.py`: TopView import fix.
- Полный прогон `pytest tests/` — см. CI.

## 7. Известные ограничения / открытые решения владельца

- Feature-флаги новых панелей и `hof.roles.*` не включены —
  включение через Control Center на тестовом guild.
- Каналы `#мой-мир`/`#магазин` должны существовать или быть
  созданы владельцем; авто-создание каналов не выполнялось.
- `#роли` — навигационная панель; самовыдача ролей не
  реализована (нет существующего self-assign flow — роли
  магазина/оргролей остаются в своих потоках).
- Social-секция #мой-мир маршрутизирована на profile hub
  `stats` — при появлении отдельного social-view переключить
  в `social_panels._world_section`.
- `hof_coin_events` — forward-tracking: покрывает bet/blackjack
  net; исторические периоды до введения tracking не содержат
  этих данных (задокументировано в HALL_OF_FAME_DATA_CONTRACT).

## 8. Financial UI contract — исправления по ревью (foundation 849c91f3)

База обновлена до `integration/social5-final-candidate` @
`849c91f3` (merge `f33e67e2`; конфликт в `shop_purchase_service`
разрешён в пользу foundation `set_status_verified`).

### 8.1 PurchaseResult — структурный state

- `services/shop_purchase_service.py`: `PurchaseResult` получил
  поля `state` (`confirmed|pending|refunded|failed|""`) и `op_id`.
  `ok=True` возвращается ТОЛЬКО при `state="confirmed"`;
  неподтверждённый done → `ok=False, state="pending", op_id`.
  Ранее pending возвращал `ok=True` — renderer читал это как
  успех. Message-строки не парсятся.
- `views/shop2_view.py::_do_purchase`: ветвление по `state`
  (fallback на legacy ok/refunded только при пустом state).
  Pending → «ПОКУПКА · ОБРАБАТЫВАЕТСЯ» + `op:` reference;
  refunded → «ПОКУПКА · ВОЗВРАТ»; confirmed → «ПОКУПКА УСПЕШНА».

### 8.2 Cases 2.0 — pending + durable history

- `open_case_safe`: все pending-исходы несут `op_id`; новый
  `_pending_case_op` блокирует повторное открытие того же кейса
  при незавершённой операции (PENDING+review) — исключено
  двойное списание/duplicate grant. Подтверждённый результат
  тоже возвращает `op_id`.
- `_case_result_view`: `type=="pending"` — отдельная карточка
  «КЕЙС · ОПЕРАЦИЯ СОХРАНЯЕТСЯ» (warning), op reference,
  без «открыт/пусто/потеряно/возврат», без кнопки reroll.
- `storage/case_store.py`: история теперь merged evidence —
  `case_openings` журнал + `shop_operations` kind='case'
  status='done' с обязательным `payload.case_reward`
  (закоммиченное доказательство награды; совпадение статуса
  без case_reward НЕ считается открытием). Recovery-
  завершённые открытия без live-path журнала включаются.
  Дедупликация по op identity (op_ref/op_id); журнальные
  строки с op_ref требуют авторитетного done+case_reward.
  pending/refunded/failed/review исключены.

### 8.3 Аудит остальных финансовых renderer'ов

- Sell (`_do_sell`, `cogs/sell.py`): pending/unknown обрабатываются
  до `ok` — честные статусы, ложного успеха нет.
- Gift (`_GiftModal`, `cogs/tournament.py::gift`): pending теперь
  показывается отдельным заголовком «Подарок · обработка»;
  service возвращает ok=False на pending — успеха нет.
- Nickname (`nickname_view`/`nickname_service`): "success"
  возвращается только после подтверждённого `member.edit` или
  верифицированного фактического ника — исход правдив;
  shop-op `done`-подтверждение best-effort, доделывает recovery.
  Зарегистрировано как audited-OK (без переписывания).
- Refund-пути: возвращают pending/unknown через те же
  SellResult/GiftResult/PurchaseResult state-поля.

### 8.4 Регрессионные тесты — `tests/test_financial_ui_21.py`

20 e2e тестов (pgserver, реальные Discord payloads через
`LayoutView.to_components()`): confirmed purchase, pending
purchase (unconfirmed done + legacy ok=True regression),
pending case render, confirmed case reward, lost DB response
(oper stays charged → pending), reopen-block/no-double-charge,
recovery-completed history, dedup by op identity, исключение
pending/refunded/failed/review, done-без-case_reward исключён,
journal-row без авторитетного op исключена, ephemeral shop card.

Локально: 20/20 новых + 120/120 связанных financial suites.
