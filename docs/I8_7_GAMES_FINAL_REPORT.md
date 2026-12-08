# I8.7 — Games Experience Final Integration: отчёт

Ветка: `integration/presence-social-i8`. Кандидат: `riz3_I8_7_G2_3_G3_candidate.zip`
(review-only, адаптирован вручную — старые G1-файлы целиком не копировались,
исправления I8.4–I8.6 сохранены).

## 1. Состав мини-игр

Остаются ровно 4 платные игры — `services/game_rules.py::ACTIVE_GAMES`:

| Игра | Gross-кэф | Max bet | RTP (теор.) |
|---|---|---|---|
| Blackjack | ×1.83 | 12 000 | ≈80% |
| coin_flip | ×1.60 | 15 000 | 80% |
| guess_number | ×2.58 | 6 000 | 79.98% |
| high_low | до ×3.80 | 3 500 | 79.956% |

Общие условия G3: `MIN_BET=100`, `MAX_NET_PROFIT=10 000` за сессию,
выплаты `bet*gross_percent//100` (floor), `RULES_VERSION="g3.0"`
фиксируется в `state["rules_version"]` при создании сессии. Сессии без
метки G3 завершаются по историческим условиям (`win_gross` → None →
legacy-расчёт). Бесплатный режим Blackjack сохранён отдельно
(`economy.blackjack_bets_enabled`, fail-closed).

### Вывод из эксплуатации

- `bot.py`: `cogs.games.dice_roll`, `cogs.games.roulette`,
  `cogs.math_quiz` не загружаются (комментарии I8.7 на месте).
- `storage/games_config.py`: `ALL_GAMES` = 4 игры с G3-значениями;
  `sync_games_to_db` деактивирует (`is_active=FALSE`) ВСЕ строки
  `minigames` вне `game_rules.RULES` — история не удаляется.
- `storage/minigame_init.py`: сид вставляет `is_active=TRUE` только для
  4 G3-игр; остальные ~40 placeholder-игр сидятся неактивными
  (`ON CONFLICT DO NOTHING` сохраняет существующие строки).
- `control_center/routers/games_api.py`: PUT отклоняет реактивацию
  (`409 game is retired`) для id вне G3; GET возвращает read-only
  оверлей `rules_version/g3_min_bet/g3_max_bet/gross_percent/rtp/retired`.
- `cogs/tournament.py`, `views/games_view.py`: тексты/help обновлены
  под 4 игры. Whoami, Quiz Time (`cogs.quiz_time`), coin_drop и
  турнирные ставки НЕ тронуты — отдельные системы.
- `games/coin_flip.py`, `views/coin_flip_view.py` — мёртвый legacy
  (не импортируется живым кодом), оставлен в истории.

### coin_flip → durable PvE

`cogs/games/coin_flip.py` полностью переписан (~600 строк):
in-memory/asyncio-lock legacy заменён на durable `minigames_sessions`
через `game_sessions.start_paid_session/apply_action/lifecycle_settle/
peek_action` — тот же паттерн, что у guess_number/high_low: debit+insert
атомарно, CAS fencing (`_gen`, `_state_version`), идемпотентность по
`action_id`, recovery через `cogs/games/recovery.py` (CoinFlipView
пересобирается из persisted state). PvP-режим не добавлялся.
Оригинальные GIF/PNG монеты (`assets/coin_flip/`) показываются только
после settlement подтверждённого результата; старые attachments
очищаются (`attachments=[]`); текстовый fallback при отсутствии файла.

## 2. G2.3 визуальный стиль

- `utils/blackjack_render.py` — адаптирован под утвержфённую палитру
  (графит/крем/нейтральные акценты), рендерит только подтверждённое
  состояние: скрытая карта дилера и недособранные значения не
  раскрываются (`reveal_dealer=False` до терминала).
- `utils/g2_board.py` — новый чистый рендерер board-изображений
  (640×300 PNG): `high_low(current, revealed=None)` и
  `guess_hint(low, high, remaining, direction)`; в рендер передаются
  только публичные поля состояния — секретное число не передаётся.
- `utils/render_budget.py` — generic `render_image` + `render_blackjack`
  поверх `RenderBudget`: semaphore(1), queue_timeout 0.4s,
  render_timeout 2.0s, off-loop executor, поздние исключения
  потребляются, `None` → текстовый fallback без картинки.
- `cogs/games/guess_number.py`, `high_low.py` — board PNG через
  `compose(..., top_media="attachment://…")`; attachments=[] снимает
  устаревшие файлы; кэш Pillow — ограничен размерами изображений
  (≤ ~13KB на кадр по бенчмарку кандидата).
- Runtime GIF-генерации нет; ассеты монеты — статика.
- Шрифт `assets_ds_server/fonts/DejaVuSans.ttf` в репозитории
  (Docker-safe), fallback `ImageFont.load_default()`.

Локальный бенчмарк кандидата (НЕ Railway-замер): blackjack median
7.95ms / p95 9.62ms; high_low 7.10/9.32ms; guess 6.52/7.45ms;
max payload ≤14KB.

## 3. G3 коэффициенты и лимиты

- `services/game_rules.py` — единый read-only источник: `RULES`,
  `validate_new_bet` (type-int, не bool, 100..max_bet), `settlement`
  (только `win|loss|push`-blackjack, floor-деление, проверка
  `amount-bet <= MAX_NET_PROFIT`), `session_is_g3`, `bet_bounds`.
- `games/blackjack_engine.py` — `PAYOUT_PERCENT={"bj2.0.0":200,
  "g3.0":183}`; версия правил едет в `Round.rules_version`;
  `BET_MAX=12000`. `gross_payout(outcome, bet, rules_version)`.
- `storage/blackjack_store.py` — `_settle_in_tx` передаёт
  `rules_version`; технический cap `stake > BET_MAX` → 12 000
  (defense in depth); исторические bj2.0.0-выплаты 2×bet сохранены.
- `views/blackjack_view.py` — RULES_TEXT обновлён под G3, вызовы
  `gross_payout` с версией; BetModal-валидация по G3-границам.
- `games/blackjack.py` — `_bet_limits`: настройки Control Center ∩
  G3 (lo ≥100, hi ≤12000 — админ может только ужесточить), fallback
  = G3-дефолт; registry `economy.blackjack_min/max_bet` →
  default 100/12000, границы 100–12000.
- `services/game_sessions.py` — `SESSION_GAMES` включает coin_flip;
  `GAME_VIEW_TIMEOUT` для coin_flip.
- guess_number: 5 попыток, диапазон 1..100, gross 258%.
- high_low: лесенка 100/130/170/220/290/380% по числу выигранных
  раундов, выплата только после 5, равное число — верный ответ,
  досрочного cashout нет.

### RTP — расчёт

- coin_flip: `0.5 × 1.60 = 0.80` → **80%**.
- guess_number: оптимальный бинарный поиск, P(win)=31/100 →
  `0.31 × 2.58 = 0.7998` → **79.98%** (кандидат, exact).
- high_low: exact DP по 5 раундам `65753493/312500000 ≈ 0.210507` →
  `×3.80 ≈ 0.79956` → **79.956%** (кандидат, exact).
- blackjack: Monte Carlo 300 000 раздач на финальном коде движка
  (dealer hits soft 17, equal non-natural = loss, both-natural push,
  hit/stand only), базовая стратегия по открытой карте дилера:
  win 43.60%, push 0.18%, loss 56.22% →
  `0.4360×1.83 + 0.0018×1.00 ≈ 0.7997` → **≈79.97% ≈ 80%**.
  Отклонение от цели в пределах согласованного округления
  коэффициента; правила игры не менялись. Наивная стратегия
  (stand на любых 17+) даёт ~75.6% — RTP справедлив только при
  осмысленной игре, что и предполагает «при оптимальной стратегии».

## 4. Invite REP +5 → +3

- `config.py`: `REP_INVITE_AMOUNT` default "5"→"3".
- `services/settings_registry.py`: `reputation.invite_amount` default 5→3
  (env override `REP_INVITE_AMOUNT` проверен — читается через registry).
- `cogs/reputation.py`: текст приглашения "+3 REP"; статистика
  `/invites` считается по `REP_INVITE_AMOUNT` × подтверждённые
  приглашения — исторические транзакции НЕ пересчитываются
  (начисленное остаётся в ledger; исторический заработок —
  по подтверждённым транзакциям).
- `content/info/reputatsiya.md`: "+5"→"+3".
- `/tag claim` +5 REP — отдельная награда (server tag), не тронута.
- Условия подтверждения (72ч), анти-накрутка, guild isolation,
  идемпотентность — без изменений.

## 5. Control Center

- `games_api.py`: GET `/api/games/minigames` — G3 overlay
  (`rules_version`, `g3_min_bet`, `g3_max_bet`, `gross_percent`,
  `rtp`, `retired`); `include_inactive` сохраняет историю.
- PUT — только `is_active`; реактивация вне G3 → 409.
- `panel/src/api.ts` + `pages/Games.tsx`: колонки «Ставки»
  (G3 min–max), «Кэф (RTP)» (`gross_percent/100` + rtp), статус
  «выведена» для retired, кнопка переключения скрыта для retired.
- `npm run build` (tsc+vite): OK.

## 6. Верификация

- `python -m pytest tests/` на финальном SHA `95cfaa5f`
  (после интеграции `d6bd8ee0`: ticket-система + social.jpg баннер):
  **4034 passed, 8 skipped, 0 failed** (15m04s, real-PG pgserver).
  Skipped — все окружение/условия, не дефекты:
  7× `test_economy_bridge_pg.py` — `TEST_DATABASE_URL not set`
  (нужен внешний DSN; pgserver-покрытие остальных PG-тестов есть);
  1× `test_blackjack_store_pg.py:1062` — вероятностный guard
  («deal не дал natural — тест не показателен»).
  Промежуточный прогон ловил флейк
  `test_snapshot_concurrent_with_financial_writes` (SerializationError
  под параллельной PG-нагрузкой; в изоляции и в финальном прогоне
  проходит; `economy_ledger` не изменялся — к I8.7 не относится).
- Real-PG (`pgserver`): сессии/settlement/идемпотентность покрыты
  существующими `test_*_pg.py` (blackjack_store, game_sessions,
  coin_flip через общий session-контракт).
- Все целочисленные ставки: `validate_new_bet` + `settlement` проверены
  тестами кандидата (`test_caps_every_integer`, `test_limits`,
  `test_payouts`) — портированы в `services/game_rules.py`.
- Старые/новые версии правил: `PAYOUT_PERCENT` по `rules_version`,
  `session_is_g3`-гейтинг, legacy-сессии по исходным условиям.
- Native Discord serialization: `compose()` V2 + `to_components()`
  проверялись в I8.5/I8.6 регрессии; новые view — тот же механизм.
- Скрытые данные: board-рендереры получают только публичные поля;
  `render_round(reveal_dealer=False)` до терминала.
- Кеш/CPU/RAM/latency: `RenderBudget` (sem=1, timeouts), ассеты —
  статика, бенчмарк выше.
- React build: OK. Docker build/smoke: локального Docker нет —
  через CI (как в I8.6).
- Превью: `docs/i8_7_games_preview.html` +
  `docs/i8_7_games_preview_assets/` — фактический вывод
  `g2_board`/`blackjack_render` и оригинальные GIF монеты.

## 7. P0 — статус незакрытых проверок I8.6

- `test_presence_rep_cost_pg.py`: 19 тестов — ранее падали на
  collection (нет `cryptography`); зависимость установлена,
  все проходят. Тесты не удалялись, skip не добавлялся.
- Presence REP-стоимость (`3a00b71e`, `07cd00fd`) и кнопка
  «Инвентарь» (`8c81965b`) — сохранены.
- Item gifts — остаются выключенными (`RIZ3_ITEM_GIFTS_SINGLE_WRITER`
  не включён) до подтверждения транзакционной защиты.

## 8. Оставшиеся блокеры / заметки

- Docker smoke — только через CI (нет локального Docker).
- `test_snapshot_concurrent_with_financial_writes` — флейк
  SerializationError под нагрузкой полного прогона (pre-existing,
  не I8.7).
- Blackjack RTP ≈79.97% при базовой стратегии — в пределах округления
  до 1.83; правил игры не меняли.
- Реальные выплаты/деплой/публикация панелей — не выполнялись
  (требуется разрешение владельца).
