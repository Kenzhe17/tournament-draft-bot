# SESSION 04 — response_migration.md (Stage B)

Ветка `feat/exp4-04-response-migration` (поверх foundation PR).
Миграция player-facing ответов на `services/response_renderer`
(RenderResult/UiError, CV2 LayoutView). Бизнес-логика, формулы,
visibility (public/ephemeral), custom_id и пинги не изменены.

## Migration matrix — BEFORE → AFTER

| # | Сценарий | Где | BEFORE | AFTER |
|---|----------|-----|--------|-------|
| 1 | `/daily` успех | `cogs/tournament.py::daily` | Embed + compose → V2, публичный | CV2 success-card: получено, серия (plural), подтверждённый баланс, следующий `<t:R>`; публичный (visibility сохранена) |
| 2 | `/daily` кулдаун | там же | plain ephemeral text | CV2 info-card `daily_cooldown`, серверный `<t:R>` |
| 3 | `/daily` ошибка | там же | падало в global error handler | `daily_failed` error-card, retryable, без stacktrace; per-user lock против double credit |
| 4 | `/economy balance` | `cogs/tournament.py::balance` | Embed + compose | CV2 card: нал/сейф/всего через `money()`; ошибка чтения → `balance_read_failed` |
| 5 | JoinPool: не SETUP | `views/setup_view.py` | plain ephemeral | warning-card `wrong_phase` |
| 6 | JoinPool: VAC check down | там же | plain ephemeral | warning-card `vac_unavailable` |
| 7 | JoinPool: VAC blocked | там же | plain ephemeral | warning-card `vac_blocked` (текст `vac_blocked_text` сохранён) |
| 8 | JoinPool: ISOLATED | там же | plain ephemeral | warning-card `registration_isolated` |
| 9 | JoinPool: CLOSED без тега | там же | plain ephemeral | warning-card `registration_closed` |
| 10 | JoinPool: пул заполнен | там же | plain ephemeral | warning-card `tournament_full` + plural |
| 11 | JoinPool: уже в турнире | там же | plain ephemeral | info-card `already_registered` |
| 12 | JoinPool: другой турнир | там же | plain ephemeral | warning-card `other_tournament` |
| 13 | JoinPool: успех | там же | plain ephemeral | success-card «Ты в турнире!» + подтверждённая заполненность X/Y |
| 14 | JoinPool: card update fail | там же | plain ephemeral | warning-card `card_update_failed` |
| 15 | JoinPool: generic error | там же | plain ephemeral | error-card `join_failed`, retryable |
| 16 | JoinPool: double-click | там же | гонка → возможный дубль | per-user `asyncio.Lock`; занятый lock → info-card `join_busy` |
| 17 | CircleSelect: wrong phase/VAC/isolated/closed/full | там же | plain ephemeral | те же коды, что #5–#10 |
| 18 | CircleSelect: уже в круге | там же | plain ephemeral | info-card `already_in_circle` |
| 19 | CircleSelect: успех/перенос | там же | plain ephemeral | success-card «Ты в Круге N!» + fill X/Y (inf → только число) |
| 20 | CircleSelect: ошибки | там же | plain ephemeral | `other_tournament`/`card_update_failed`/`join_failed` |
| 21 | ExitButton: все ответы | там же | plain ephemeral | info/warning/success cards; `_delete_ephemeral_later` сохранён; тот же lock, что join |
| 22 | Покупка: недостаточно монет/REP | `views/shop2_view.py::_do_purchase` | текст в ERROR-card | WARNING-card + Детали (стоимость, баланс, дефицит) + кнопка «К каталогу»; сумма/атомарность не тронуты |
| 23 | Покупка: прочие отказы | там же | ERROR-card | без изменений (ERROR accent) |
| 24 | Избранное toggle | там же | plain followup | ephemeral success/info card |
| 25 | Экипировка/снятие | там же | plain followup | ephemeral card (`Экипировка`) |
| 26 | Активация цвета | там же | plain followup | ephemeral card (`Цветовая роль`), ok→success/warn→warning |
| 27 | Shop admin denied | там же | plain ephemeral «Нет прав.» | warning-card `shop_admin_denied` (и `_require_owner`) |
| 28 | Товар не найден (browse select) | там же | plain ephemeral | warning-card `item_not_found` |
| 29 | Гардероб недоступен | там же | plain ephemeral | error-card `wardrobe_unavailable`, retryable |
| 30 | Ошибка открытия кейса | там же | plain ephemeral | error-card `case_open_failed`, retryable |
| 31 | Инвентарь: предмет не найден | `views/inventory2_view.py` | plain ephemeral | warning-card `item_not_found` |

## Что НЕ мигрировано (backlog)

- Admin-facing ответы в `setup_view.py` (DeletePlayer/Swap/Move/
  AdminAdd/AutoDistribute/Start/Toggle*/Org*/Notify/Limit — ~20
  callback'ов, plain text + edit_message карточки) — приоритет
  P2, owner-facing, не player UX.
- Admin-ответы каталога в `shop2_view.py` (~6 send_message) — P2.
- `/whoami`, `/top`, `/help`, `/games list` — уже compose(embed, view)
  → CV2 через adapter; `/whoami` — отдельная пасхалка, PR #75 открыт
  (не дублируем).
- BR/Cash Cup/Ultimatum/MM views — вне scope этой сессии (другие
  владельцы/PR).
- Legacy `!`-команды — отдельный backlog.

## Анти-double-submit

- `/daily`: per-user `asyncio.Lock` (`_action_lock`) — второй клик
  сериализуется и попадает в cooldown-ветку. Формулы не тронуты.
- Join/Exit: per-(guild,channel,user) `_join_lock`; занятый lock →
  `join_busy` info-card. Покрывает join+exit гонку.
- Покупки: уже имели per-user lock в `shop_purchase_service`
  (не менялось); idempotent op_id/refund сохранены.

## Discord API calls (representative scenarios)

| Сценарий | BEFORE | AFTER |
|---|---|---|
| `/daily` success | 1 (`send_message`) | 2 (`defer` + `followup.send`) — defer защищает от 10062 на медленном PG; +1 PG read (post-credit balance) |
| `/daily` cooldown | 1 | 2 (defer + ephemeral followup) |
| `/economy balance` | 2 (defer + followup) | 2 — без изменений |
| Join/Exit кнопки | 1 (`send_message`) | 1 — без изменений |
| Покупка/избранное/экипировка | edit + 1 followup | edit + 1 followup — без изменений |

Рост API-вызовов только у `/daily` (+1 defer) — осознанно ради
устранения риска Unknown interaction; спама нет (followup
заменяет send_message, а не добавляется к нему).

## Тесты

- `tests/test_response_renderer.py` — 26 тестов (из foundation PR).
- `tests/test_registration_identity.py` — обновлён под CV2-ответы
  (mock `is_done`, сериализованные тексты LayoutView); 15 тестов
  identity-регрессий зелёные.
- Targeted suite: `pytest tests/ -k "setup or shop or inventory or
  daily or balance or tournament"` → **330 passed**.
- Связанные: shop2/shop_audit/admin_add_user/notify/cosmetic/
  nickname/no_ruin/startup_smoke/tournament_create_10062/
  stage5/ranks/classic_elo/economy_* → **229 passed**.
- Serialization fixtures: `tests/fixtures/renderer/*.json`.
- NOT RUN: live Discord rendering, реальные клики (нет разрешения);
  полный pytest suite — на CI (запущен на PR).

## Замечания по рискам

- `respond()` после `defer()` → `followup.send` — для `/daily`
  cooldown теперь ephemeral-followup после public defer; финальная
  видимость сообщений сохранена (success public, cooldown ephemeral).
- `ExitButton` success ephemeral удаляется через 4с
  (`_delete_ephemeral_later`) — поведение сохранено.
- `vac_blocked_text` формат не менялся (генерируется vac_service).
- Кастомные эмодзи: `money()` использует `em('coin')` с unicode
  fallback 🪙 — соответствует design system.
