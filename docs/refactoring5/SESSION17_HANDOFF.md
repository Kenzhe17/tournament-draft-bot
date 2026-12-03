# SESSION 17 — Entertainment 3.0 Handoff

**Base:** `integration/social-experience5` @ `da158348` (frozen SHA).
**Branch:** `feat/social5-17-entertainment`, отдельный worktree
`tdb-social17`.
**Scope:** Entertainment Hub, Blackjack 3.0 card, Whoami 2.0 port,
Spontaneous Events verification, PR #85/#86/#89 reconciliation.

## 1. Реализованные интерфейсы

### Entertainment Hub (`/games list`)

`views/games_view.py` переработан в плоское меню из **трёх разделов**:

- **Блэкджек** → `games.blackjack.start_blackjack` (прежний маршрут).
- **Whoami 2.0** → `services.whoami.run_whoami` (тот же flow, что
  `/whoami`; публичная CV2-карточка через followup для component-
  interaction — @original ephemeral-меню не затирается).
- **Внезапные события** → ephemeral info-карточка: правила участия,
  slowmode, неограниченные попытки там, где применимо, список всех
  12 типов из `services.event_games.GAME_DEFS`.

Скрытые/удалённые игры (Guess Number, High-Low, Roulette, Math Duel,
Coin Flip, Dice Roll) в навигацию не возвращены: `_launchable()`
по-прежнему требует `status in ("ready","available")`, категории без
запускаемых игр не показываются, `GameSelect` на dev-игру отвечает
корректным ephemeral «временно недоступна». Старые persistent
custom_id удалённых систем отклоняются fallback'ом в `bot.py`
(`_REMOVED_COMPONENT_PREFIXES`). Команды `/games blackjack`,
`/games list`, `/whoami` и root-group `/games` сохранены; новых
конкурирующих `/games` или root group не создано.

Hub мигрирован на дизайн-токены Social 5.0: `colors.NEUTRAL`/
`colors.SOCIAL`/`colors.CHAMPAGNE` вместо хардкод-RGB,
`rz_em('coin')` вместо legacy `get_emoji('money')`, кнопки несут
`emoji_component('rz_*')` (controller/profile/bell). Все
`interaction_check` (hub view, hub buttons, category/game-card
views) проверяют и `user_id`, и `guild_id` — interaction из чужого
сервера получает ephemeral-отказ. Авторизация сохраняется после
`compose()`: `_ComposedLayoutView` проксирует `interaction_check`
на исходный View (`utils/design/adapter.py`).

### Blackjack 3.0 (`views/blackjack_view.py`)

Полный редизайн **карточки раунда** (engine и правила не тронуты):

- `**Раунд:** идёт/завершён` — явное состояние.
- Руки дилера (скрытая карта `?` до конца) и игрока с очками,
  пометка `БЛЭКДЖЕК`.
- Статус хода / фактический результат (`REASON_TEXT`).
- `Ставка`, `Выплата (начислено на баланс)` = **фактическая**
  ledger-сумма `blackjack_ledger op='payout'` (читается через
  `get_ledger_amount` в каждом рендере — не вычисленное значение);
  при отсутствии ledger-записи UI честно показывает «не
  подтверждена», а не расчёт по правилам. `Изменение (net)` =
  credited − stake.
- `авто-Stand через N сек` только для активного раунда.
- Кнопки рендерятся **только для доступных действий**: hit/stand в
  игре; again/change/close после расчёта; ничего после `card_closed`.
  «Закрыть» доступно только для settled и только владельцу карточки
  (проверки в `_handle_close`).
- PNG-стол (`utils.blackjack_render`) и маркер `-# ref <round_id>`
  для reconcile сохранены.

### Whoami 2.0 (порт из production PR #79)

- `storage/whoami_catalog.py` — 2500 ответов, 6 редкостей,
  anti-repeat (history_limit=50), `categories` (лейблы коллекции).
- `storage/whoami_store.py` — атомарный `claim_and_record`
  (cooldown UPSERT + history insert в одной tx), `refund_claim`
  с timestamp-guard, `recent_history`.
- `storage/db.py` — `whoami_history` DDL; `whoami_cooldowns` не
  мигрируется — действующие кулдауны 3ч сохранены.
- `content/whoami/` — каталог, конфиг, валидатор (из pr-89).
- `services/whoami.py` — **новый общий модуль**: `_whoami_card`
  (CV2-карточка: «КТО Я?» → название+описание → Separator →
  редкость с emoji `whoami_*` из Emoji Registry + шанс + категория
  коллекции; accent_color = цвет редкости), publish-flow с
  подтверждённым/неоднозначным исходом Discord, squad-line.
- `cogs/tournament.py` — `/whoami` делегирует `run_whoami`;
  helpers ре-экспортированы для совместимости тестов.
- `storage/whoami_responses.py` (v1) удалён; `progress_reset`
  чистит и `whoami_history`.
- Веса редкостей проверены против `whoami_config.json`:
  Common 50% / Uncommon 25% / Rare 15% / Epic 7% / Legendary 2.5% /
  Mythic 0.5% — **точное совпадение со spec**, не менялись.
- Отсутствующий custom emoji → Unicode-fallback реестра
  (`rz_em`), карточка не ломается.
- **Пастельная палитра** Soft Dark Social применена к accent
  редкостей (`whoami_config.json`): common=MIST `#A8B8D0`,
  uncommon=SAGE `#AAC6B3`, rare=SIGNATURE `#B9A2DB`,
  epic=BLUSH `#D6B2C8`, legendary=CHAMPAGNE `#D4C19F`,
  mythic=ROSE `#CF9EA8`. Веса/вероятности/кулдаун/anti-repeat
  не изменены (parity зафиксирован в §3).

### Spontaneous Events

Реестр `GAME_DEFS` содержит ровно **12 типов** (speed, raffle,
chests, quick_math, minority, dice, growing, word, last_click,
guess_number, krokodil, history_kz) — совпадает со spec.
Контент-пак и механики не изменялись; `history_kz` остаётся на
казахском. Event UI уже на едином CV2-стандарте
(`services/event_card_ui.py`): название, задание, правила ответа,
приз, дедлайн/состояние, кнопки; секреты не публикуются.
Chat-answer механика (неограниченные попытки, slowmode 5с,
результат отдельным embed, AllowedMentions только победителям)
сохранена без изменений.

## 2. Blackjack state/settlement contract

Существующий durable engine **сохранён без второго движка** —
эквивалентные гарантии PR #89 уже были внутри
`storage/blackjack_store.py` + `games/blackjack.py`:

- Atomic charge: `_debit_in_tx` + `PayoutNotGuaranteed` — ставка
  списывается только если баланс гарантирует выплату 2×.
- Authoritative round state: `blackjack_rounds` в PG, version CAS,
  row-lock на `apply_action` (`expected_version`).
- Owner/guild authz: `_owned_round` (user+guild), channel pin
  `GAMES_CHANNEL_ID`, `feature.minigames_enabled` fail-closed.
- Action dedup: `StaleVersion`/`RoundNotActive`, version в custom_id.
- Hit/stand concurrency: CAS `version` — один победитель.
- Timeout vs action: `expire_due` под row-lock; `auto_stand` после
  deadline отклонён до deadline.
- Restart между действиями: `recover_active` → `sync_round_card`
  по `list_needing_sync` (card_rendered < version).
- Restart после settlement до обновления сообщения: ledger
  `payout` UNIQUE(round_id,'payout') — выплата не дублируется;
  карточка догоняется sweeper'ом.
- Discord delivery uncertainty: state machine
  `pending→sending→delivered|unknown|failed|disputed`,
  `claim_delivery` CAS, refund **только** при доказанной
  недоставке (`pending`/`failed`), `unknown` никогда не рефандится.
- Cap-aware payout: `_settle_in_tx` → `_credit_in_tx(cap_exempt=True)`
  — обещанная выплата исполняется полностью.
- Повторный recovery идемпотентен; `disputed` для админа после
  MAX_RECONCILE_ATTEMPTS.
- Закрытие/отмена/рестарт не превращают проигрышный раунд в refund:
  refund возможен только до `message_id` (недоставка первой карты).

## 3. Whoami parity

- Механика и каталог — production Whoami 2.0 (PR #79).
  PR #86/#89 — game-session durability для скрытых игр,
  к Whoami отношения не имеют.
- Вероятности: веса из конфига, `pick_rarity` по `weight_total=10000`,
  размер пула на вероятность не влияет — parity тест
  `test_rarity_weights_distribution` проходит.
- Cooldown 3ч — та же `whoami_cooldowns`, атомарный UPSERT;
  `refund_claim` только при подтверждённом отказе публикации.
- Anti-repeat: `whoami_history` окно 50, fallback «наименее
  недавняя» при исчерпании пула.
- Новых reroll/денежных наград/изменения drop rates нет.
- Squad Hub строка (команда/LFG) сохранена в карточке.

## 4. Сохранённые события (12)

speed, raffle, chests, quick_math, minority, dice, growing, word,
last_click, guess_number, krokodil, history_kz — все mechanics
event-specific сохранены; удаление standalone mini-games
(guess_number/high_low/roulette/math_quiz) **не** затронуло
одноимённые типы внутри событий.

## 5. PR reconciliation matrix

| PR | Содержание | Решение |
|---|---|---|
| #85 (`16d92fa6`, quiz_time) | Quiz Time V2 draft: foundation + assets + automod, 1000+ файлов, draft | **Не интегрирован.** Отдельная фича вне scope Entertainment 3.0; архитектура не завершена. Применимые гарантии (session locks, atomic settlement, recovery) уже имеют эквивалент в `event_store`/`blackjack_store`. Скрытые игры не воскрешены. |
| #79 | Whoami 2.0 (catalog/store/content/command) | **Портирован** — единственный источник Whoami 2.0. #86/#89 Whoami не содержали. |
| #86 (`9738b000`) | game_sessions durability для guess_number/high_low | **Не интегрирован.** `services/game_sessions.py` не портирован — целевые игры скрыты/удалены; дублирование движка запрещено spec'ом. Blackjack durable-гарантии проверены отдельно, см. §2. |
| #89 (`21ec5d40`) | Post-release hardening game_sessions + smoke fixes | То же: гарантии для blackjack проверены — эквивалентны, см. §2. Никаких удалённых игр не возвращено. |
| production `b3d968d8..093bf9bc` | = merge #86 + #89 | Изучено: весь diff — whoami v2 + game_sessions; post-merge production изменений сверх PR #89 нет. |

## 6. Shared-file patches (минимальные)

- `cogs/tournament.py`: `/games list` embed → `main_embed`;
  `/whoami` → `run_whoami`; helpers whoami ре-экспортированы.
- `storage/db.py`: +`whoami_history` DDL (additive).
- `services/progress_reset.py`: +`whoami_history` в DELETE_TABLES.
- `services/help_guide.py`: `/games list` и `/whoami` в справке.
- `storage/games_config.py`: только текст `description` игры
  (нэйминг Blackjack 3.0); lifecycle policy/status/bets не тронуты.
- `storage/minigame_init.py`: только seed-`description` (нэйминг).
- Финансовые/коллекционные контракты SESSION 14/15 не затронуты:
  `user_balance_store`, `event_rewards`, collection-grant сервисы
  не изменялись; Blackjack settlement по-прежнему использует
  `_credit_in_tx(cap_exempt=True)` — добавлен только read-only
  `get_ledger_amount`.
- `bot.py`, `settings_registry`, renderer, recovery dispatch —
  только комментарии/нэйминг (BLACKJACK 3.0), логика не менялась.

## 7. Regression evidence

- `tests/test_entertainment_hub.py` (новый, 20 тестов): только
  blackjack launchable; dev/removed denial ephemeral; hub = 3
  кнопки без select; events info = 12 типов; **guild_id mismatch
  → ephemeral-отказ** (view + button); whoami card
  (rarity emoji, категория, accent_color); component vs slash
  flow (ephemeral defer + public followup vs thinking defer +
  edit_original); cooldown ephemeral; foreign-user reject.
- `tests/test_whoami_v2.py` (из pr-89, 28+PG): probability parity,
  cooldown atomicity, refund, card structure.
- `tests/test_blackjack_store_pg.py` (69 PG): atomic charge,
  concurrent CAS, settlement amounts, cap-exempt payout,
  delivery state machine, reconcile UNKNOWN→disputed,
  restart recovery, card render lease.
- `tests/test_events2_*.py`: atomic winner (must_absent),
  timeout race, duplicate reward, slowmode snapshot/pending/
  restore, settling recovery, unlimited chat attempts,
  winner-only mentions.
- `tests/test_migration_gate.py`: gate OFF — без изменений.
- Полный `pytest tests` на HEAD — см. CI/локальный прогон
  (результат в git log/PR).

§13 checklist: double-click ✅, concurrent hit/stand ✅,
action vs timeout ✅, durable settlement/replay ✅,
actual credited ✅, restart recovery ✅, failed/unknown
delivery ✅, hidden launch denied ✅ (новый тест),
whoami parity ✅, whoami cooldown ✅, simultaneous answers ✅,
timeout race ✅, duplicate reward ✅, slowmode restore ✅,
unlimited attempts ✅, safe mentions ✅, guild/owner authz ✅,
missing custom emoji ✅, migration gate OFF ✅.

## 8. Synthetic previews

- Hub: embed «РАЗВЛЕЧЕНИЯ» + 3 кнопки (primary/success/secondary).
- Blackjack card: `**Раунд:** идёт` → Дилер `A♠ ?` · `?` /
  Игрок `10♥ 7♣` · 17 → «Ваш ход» → Ставка/Возможная выплата →
  `-# авто-Stand` → кнопки Взять/Стоп; после расчёта — результат,
  `Выплата (начислено)`, `Изменение (net)`, кнопки
  Ещё/Ставка/Закрыть.
- Whoami card: Container accent=rarity color; «### КТО Я?» →
  `**title**\ndescription` → Separator → `emoji Редкость · шанс X%`
  → `-# коллекция: <категория>` (+ squad line при наличии).

## 9. Известные ограничения

- `gh` CLI недоступен — draft PR создаётся вручную/через API;
  ветка запушена.
- PG-тесты прогонялись локально через pgserver (embedded);
  staging Discord E2E не выполнялся (нет изолированного env).
- Quiz Time V2 не интегрирован — требуется отдельное решение
  интегратора (своя фича, draft).
- `services/game_sessions.py` из PR #86/#89 не портирован —
  целевые игры скрыты; если Guess Number/High-Low когда-либо
  вернут, durable engine нужно брать оттуда, не из legacy кода.
- `/games stats` по-прежнему показывает исторические имена
  удалённых игр — только для уже существующих записей статистики.
