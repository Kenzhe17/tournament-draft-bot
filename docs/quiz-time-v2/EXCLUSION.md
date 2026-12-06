# Mutual Exclusion: Quiz Time × Spontaneous Events

Guild-wide взаимоисключение между Quiz Time (V1 и V2) и
спонтанными событиями (CoinDropCog: natural trigger + /forcedrop).

## Модель

Источник истины — durable session-строки, без in-memory флагов:

- quiz активен ⇔ `quiz_sessions.state NOT IN
  ('finished','cancelled','failed')`
- событие активно ⇔ `spontaneous_events.state IN
  ('active','settling')`

Реализация — `storage/activity_exclusion.py`:

- `lock_guild_tx(conn, guild_id)` — `pg_advisory_xact_lock` на guild,
  берётся ПЕРВЫМ в транзакции создания сессии обеими сторонами.
- `check_or_raise` — durable-проверка «противника» внутри той же tx.
- Гонка «оба стартуют одновременно» невозможна: check+insert
  сериализованы lock'ом, проверка видит только committed-состояние.

## Точки интеграции

| Сторона | Место | Поведение |
|---|---|---|
| Quiz create | `quiz_time_store.create_session_tx` | lock + event-check до INSERT; `GuildBusyError('event')` → rollback всей tx (включая selection reservations) |
| Event create | `event_store.create` | lock + quiz-check до INSERT в одной tx; `GuildBusyError('quiz')` |
| `/quiz start` | ранний precheck `guild_busy_reason` | ephemeral «идёт спонтанное событие» |
| `/quiz start` V2 | catch `GuildBusyError` в `_quiz_start_v2` | ephemeral «не стартовал: идёт событие» |
| `/quiz start` V1 | catch вокруг `create_session` | то же |
| Event natural | `_try_start` precheck + catch | return `"quiz_active"` — пропуск без бэклога, переоценка на следующем сообщении |
| `/forcedrop` | статус `quiz_active` | ephemeral «Quiz Time идёт — попробуйте позже» |

## Жизненный цикл / сбои

- Анонс, вопросы, паузы, результаты — квиз держит durable-строку
  до терминального state; блокировка событий на всём протяжении.
- `/quiz stop`, `/quiz emergency_unlock`, failed/cancelled —
  state → терминальный, события разблокируются автоматически
  (проверка читает durable-строки, release не нужен).
- Событие: `active → settling → finished` или `cancelled` —
  блокирует квиз всё время, включая settling (выплаты).
- Рестарт/краш бота: durable-строки переживают; recovery/watchdog
  доводят сессии до терминальных состояний — блокировка
  соответствует реальному состоянию, stale-lock невозможен
  (lock — только advisory xact, не строка в БД).
- AutoMod rules и slowmode restoration не затронуты — независимые
  обязательства своих сессий.

## Что НЕ менялось

- Events в РАЗНЫХ каналах одного guild по-прежнему могут идти
  параллельно (channel-scoped UNIQUE сохранён; exclusion только
  quiz×event).
- Tournaments, economy, другие активности — без изменений.
- Два одновременных `/quiz start` — покрываются существующими
  per-guild локами кога + active_session_for_guild.

## Тесты

`tests/test_activity_exclusion_pg.py` (реальный PG, 10 тестов):

- event→quiz block, quiz→event block;
- **concurrent races**: два независимых соединения, quiz-tx держит
  advisory lock с незакоммиченным insert → `event_store.create`
  блокируется и после commit quiz отклоняется `GuildBusyError`;
  зеркальный сценарий event-wins→quiz-loses через реальный
  `create_session`. В обоих: у проигравшего **ноль DB-следов**
  (spontaneous_events/event_channel_state/quiz_sessions/
  quiz_restrictions/quiz_player_stats пусты по guild) — Discord
  карточка, AutoMod, slowmode и выплаты находятся downstream от
  успешного create и поэтому не создаются;
- cancel/failed/finished освобождают блокировку в обе стороны;
- «рестарт» (новые соединения) — блокировка читается из durable-
  строк; события в разных каналах сосуществуют; channel UNIQUE.

Category-фильтр (`/quiz start categories=...`) интегрирован в тот
же gate: exclusion живёт в `create_session_tx`, через который
проходит любой V2-запуск (включая selection-tx) — тест
`test_category_quiz_still_excluded` подтверждает.

Регрессия: events2 (105), qt2_selection_runtime (16),
quiz_time pg (9), quiz_categories (11) — зелёные.
