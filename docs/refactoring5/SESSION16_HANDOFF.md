# SESSION 16 — Social Experience 3.0 Handoff

Ветка: `feat/social5-16-social-experience`
База: `integration/social-experience5 @ 0a2128c0` (frozen SHA).

## Что сделано

Полный Soft Dark Social редизайн сохранённых социальных функций
r!z3: Marriage 3.0, Birthdays 3.0, Reputation 3.0, Invitations 3.0,
Server Tag 3.0 + общий Social UI слой. Механики, цены, награды,
лимиты и cooldown **не изменены**.

### Новый слой

- `services/social/cards.py` — единая точка сборки Social 3.0
  карточек: `social_card`/`utility_card`/`system_card`/`status_card`/
  `error_card`/`cooldown_card` поверх `response_renderer`
  (`social_result`, `utility_result`, `system_result`,
  `status_result`) и `rz_em`/`emoji_component`/`UiAction.emoji`.
  Новых emoji-ключей не добавлено — используются существующие
  104 ключа registry (`ring`, `cake`, `rep`, `invite`, `check`,
  `cross`, `sparkle`, `settings`, `info`, `warn`, `time`).
- `services/social/divorce.py` — `DivorceView`: ephemeral
  подтверждение развода с кнопками «Подтвердить развод»/«Отмена».
- `tools/social3_preview.py` — synthetic previews: собирает все
  социальные view без Discord-клиента и пишет JSON
  (`to_components`) для ревью.

### Marriage 3.0

- `services/social/proposal.py` — переписан: компактная
  social-family карточка (CardBuilder + Section+Thumbnail по
  аватару), поля «Инициатор»/«Получатель», кнопки
  «Принять»(success)/«Отклонить»(secondary) с registry-emoji.
  Без MediaGallery-баннера. Сохранены: TTL 300с, asyncio.Lock,
  проверка «только адресат», `_STATE_TEXT` (pending/accepted/
  declined/expired/failed), `try_marry` + `record_marriage`.
- Новый PG-guard `marriage_proposals` в `storage/marriage_store.py`:
  по строке на участника пары, `PRIMARY KEY (guild_id, user_id)` —
  не более одного активного предложения на участника.
  - `try_claim_proposal(guild, a, b, ttl)` — атомарно в одной
    транзакции: lazy-delete просроченных + INSERT двух строк
    `ON CONFLICT DO NOTHING`; конфликт любой стороны → rollback →
    False. Закрывает одновременные предложения A→B и C→B, а также
    встречное B→A.
  - `resolve_proposal(guild, a, b)` — снятие резерва при
    accept/decline/timeout/failed и при ошибке отправки.
  - `proposal_peer(guild, uid)` — актуальность слота на момент
    принятия; просроченные строки → None.
- `/marry` (`cogs/tournament.py`): claim до отправки карточки;
  занятый слот → system-карточка «Предложение уже активно»;
  ошибка отправки → release резерва.
- Accept flow: перепроверка `_pending_valid()` (слот в PG) →
  `_accept()` перепроверяет `spouse_id` обоих через свежие
  `player_stats` → атомарный `try_marry` → `record_marriage`
  (дедупликация уведомления). Повторный клик → «уже обработано»,
  второй брак невозможен.
- `services/social/marriages.py` — компактный список без баннера,
  пагинация «Назад»/«Далее» сохранена (только вызвавший).
- Публичное уведомление `_send_marriage_notice` — компактная
  карточка «Новый союз на r!z3», `allowed_mentions` ограничен
  двумя участниками (без @everyone/ролей).

### Divorce

- `/player divorce` теперь показывает ephemeral `DivorceView`
  (подтверждение) вместо мгновенного развода.
- Подтверждение → `player_stats_store.try_divorce(guild, a, b)` —
  новый атомарный метод: `UPDATE ... SET spouse_id=0 WHERE
  spouse_id=<peer>` для обоих в одной транзакции. Повторный клик/
  гонка/изменившееся состояние → False → карточка «changed»,
  а не ложный успех. JSON-fallback зеркалит DB-ветку.
- Кнопки доступны только инициатору; timeout 120с.

### Birthdays 3.0

- `services/social/birthdays.py` — компактный список без баннера:
  «Сегодня»/«Ближайшие», до 5+5 записей, без года рождения.
- `services/social/birthday_congrats.py` — компактное
  поздравление без баннера.
- `views/birthdays_view.py::days_until_birthday` — исправлен
  29.02: в невисокосный год ДР считается 28.02 (раньше возвращал
  None и именинник пропадал на целый год). Некорректные даты →
  None как раньше.
- `/player set birthday` — валидация года (1900..текущий) +
  utility/system карточки вместо plain-text; cooldown 7 дней
  сохранён; год не раскрывается публично.
- `bot.py::_send_birthday_greetings` — отправка без файла-баннера,
  `allowed_mentions` только имениннику. Дедупликация
  `birthday_greet_store.try_mark` без изменений — рестарт внутри
  первого часа не дублирует поздравление.
- Birthday reward flow отсутствует в коде — не добавлялся
  (новый денежный бонус запрещён ТЗ).

### Reputation 3.0

- `cogs/reputation.py` — все ответы переведены на Social 3.0
  карточки (`system_card`/`status_card`/`cooldown_card`/
  `utility_card`/`error_card`). Команды, права (`is_bot_owner`),
  формулы и лимиты без изменений.
- `/reputation profile`: +доступный cooldown выдачи `/rep`
  (`rep_svc.manual_rep_availability` — read-only, та же формула
  `rep_giver_state.last_rep_at + manual_cooldown_hours`),
  +последние 8 собственных операций из фактического журнала
  `reputation_transactions`, явная пометка «полная история — у
  администратора», список соц-действий (`/rep`, `/invites`,
  `/tag claim`).
- `/reputation history` — admin-only, сохранено; исправлен
  вывод знака для отрицательных сумм (`-5 REP` вместо `+-5 REP`).
- `/reputation stats`, `/reputation adjust` — те же операции,
  system-family карточки; аудит (`logger.info` + outbox rep_log)
  без изменений.
- `/tag claim` — три исхода как system-карточки с tone
  success/info/warning; при успехе показывает применённый тег из
  `primary_guild_info` (фактический Discord-тег, не текст).
  Проверка тега — `rep_svc.award_server_tag` без изменений
  (PrimaryGuild identity_enabled), награда один раз через
  `event_key server_tag:{guild}:{user}`.
- `/invites` — компактная карточка: явные состояния «нет
  приглашённых» / «ожидают проверки 72ч» / «подтверждено X из Y»,
  статистика invited/rewarded/pending/rejected + REP-на награды.
  Кнопка «Моя ссылка» сохранена (тот же custom_id
  `rep_my_invite_link:{owner_id}`, +registry emoji); весь invite
  flow (`claim_user_invite`/`replace_user_invite_code`/
  `set_invite_owner`, PG-слот, дедупликация) без изменений.
- `services/rep_log.py` — публичный журнал REP: компактные
  карточки без баннера, title с registry emoji по источнику
  (manual/invite/boost/server_tag/admin). Outbox-механика
  (`get_pending_rep_logs`/`mark_rep_log_sent`/`failed`) без
  изменений — рестарт не дублирует публикации.
- `storage/reputation_store.py` — добавлен read-only метод
  `get_giver_state` (для cooldown в UI). Остальное не тронуто.
- `services/reputation.py` — добавлен `manual_rep_availability`
  (read-only проекция cooldown для UI).

### Read-contract для SESSION 12 (профиль)

Публичные интерфейсы и поля без изменений:

- `player_stats.spouse_id`, `.birthday`, `.reputation` — те же.
- `reputation_store.get_source_breakdown`,
  `get_user_invite_stats`, `get_transactions`,
  `rep_balance_store.get_info` — без изменений.
- `marriage_store.list_active`, `get_marriage` — без изменений.
- Новые методы (`try_claim_proposal`, `resolve_proposal`,
  `proposal_peer`, `try_divorce`, `get_giver_state`,
  `manual_rep_availability`) — аддитивны, обратно совместимы.

`services/profile_card.py` не редактировался. Социальных данных
в альтернативных таблицах не создано.

## Shared-file patches (минимальные)

- `cogs/tournament.py` — только обработчики `/marry`,
  `/player divorce`, `/player set birthday`, `/birthdays`,
  `/браки`, `/birthdaytest`, `/rep`, `_check_profile_field_cooldown`:
  вызовы новых social-модулей вместо inline embed/plain text.
- `bot.py` — `_send_birthday_greetings`: убран `file=congrats_file()`,
  добавлен `allowed_mentions`.
- `storage/player_stats_store.py` — аддитивный `try_divorce`
  (+`_DivorceRejected`).
- `storage/reputation_store.py` — аддитивный `get_giver_state`.
- `views/birthdays_view.py` — фикс 29.02 в `days_until_birthday`.
- `services/rep_log.py` — Social 3.0 карточки (в зоне ответственности
  REP-домена).

Feature flags не добавлялись (новые механики не вводились) —
миграционный gate остаётся OFF. Legacy commands и существующие
callback-контракты сохранены.

## Тесты

- `tests/test_social_views.py` — переписан под Social 3.0:
  birthdays (включая 29.02 и «без года»), proposal (кнопки,
  disabled-состояния, чужой пользователь, double-click),
  divorce (confirm/done/cancelled/changed, try_divorce mock,
  чужой пользователь), marriages (пагинация, границы, чужой).
- `tests/test_rep_log.py` — обновлён helper `_view_texts` под
  LayoutView и новые заголовки карточек.
- `pytest tests` — полный suite green (PG-тесты skip без DSN,
  как на базе).

## Ограничения / что НЕ сделано

- Persistent callbacks: социальные view не persistent (как и
  раньше); после рестарта кнопки на старых сообщениях мертвы —
  поведение не изменено, миграция на ui_bindings — отдельная
  задача интегратора.
- `marriage_proposals` — TTL через `expires_at`; просроченные
  строки удаляются лениво при следующем claim этой пары
  (фоновый sweeper не добавлялся — таблица ограничена парой
  пользователей и не растёт неконтролируемо).
- `/reputation history` осталась admin-only (`is_bot_owner`) —
  пользователь видит последние 8 операций в profile; полная
  история явно помечена как admin-only.
- Rep log channel создаётся как раньше; карточки без баннера.
- Synthetic previews: `python tools/social3_preview.py <dir>` →
  `social3_previews.json` (JSON components всех ключевых view).
- Discord/E2E не проверялся (нет токена) — только unit/structure
  тесты и component JSON.
