# Reservation & History Lifecycle (Agent 09)

## Состояния

### Reservation (`quiz_v2_question_reservations.state`)

| State | Значение | Блокирует выбор? |
|---|---|---|
| `reserved` | план зарезервирован на старте, публикация не подтверждена | да (active) |
| `uncertain` | исход публикации неизвестен (timeout/crash посреди publish) | да (active) — до reconcile |
| `published` | подтверждённый publish, history row записана атомарно | нет (блокирует history) |
| `released` | резерв снят безопасно (cancel до publish / recovery доказал non-publish) | нет |

Lease: `lease_owner` + `lease_expires_at` + `fencing_token`
(один token на весь plan — `reserve_plan`). Lease expiry САМ ПО
СЕБЕ ничего не освобождает: stale ownership recovery требует
явного reconcile (см. ниже). Fencing token передаётся в
publish- seam; операции с чужим/протухшим token отклоняются.

### Publication → History (`quiz_v2_question_history`)

History row создаётся ТОЛЬКО по подтверждённой публикации
(question-phase publish receipt / reconcile publish_events →
`published`). Никогда: selected, prepared, failed, aborted до
publish. "Published then aborted" — остаётся в history
(publication fact состоялся).

`published_at` — UTC confirmed publication timestamp
(`PublishReceipt.published_at_ms` / `publish_events` confirmed
timestamp), не record-time.

## Атомарные seam'ы (требуют wiring Agent 00 — НЕ активировано)

1. **`reserve_plan`** — на start, внутри одной tx:
   - `pg_advisory_xact_lock(hashtextextended('qt2sel:{guild_id}',0))`
     — per-guild serialization; consistent single lock → deadlock-
     free (нет второй блокировки в другом порядке; кросс-гильдия
     независима).
   - Проверка всех fingerprints против active reservations +
     history window + duplicates → all-or-nothing: либо все rows
     `reserved`, либо ни одной + явный `blocked` отчёт.
   - Bounded retry (3) на serialization/unique violations.
   - Резервируется ДО create_session/публикаций; preview —
     read-only, без reservations.
2. **`confirm_publication`** — внутри существующей tx
   подтверждения publish (seam с `quiz_v2_publish_events`
   reconciliation / `record_publish_receipt`):
   `reservation → published` + INSERT history
   (`ON CONFLICT DO NOTHING` по `(session_id, question_key,
   publication_seq)`) + upsert fingerprint registry — атомарно.
   Caller обязан передать fencing token reservation'а.
3. **`release_plan` / `reconcile_session`** — cancel/recovery:
   - `release`: только `state='reserved'` (и опционально
     `uncertain` по explicit resolve). Никогда не трогает
     `published`.
   - `resolve_uncertain(reservation_id, outcome, evidence)`:
     outcome=`published` → confirm_publication path;
     outcome=`never_published` → release с audit reason.
     Evidence обязателен (message id / journal state /
     session terminal state).
   - `reconcile_session_reservations(session_id)`: читает
     `quiz_sessions.state`; terminal (finished/cancelled/failed)
     → `reserved` rows → `released`; `uncertain` rows → остаются
     до explicit resolve. Никогда не release по timeout alone.

## Идемпотентность

- History: `UNIQUE (session_id, question_key, publication_seq)`;
  повторный confirm того же publication → no-op (`recorded=False`).
- Reservation: `UNIQUE (session_id, seq)`; повторный reserve_plan с
  тем же `plan_id` → возвращает существующий receipt (idempotent
  start-retry), не дублирует rows.
- `publication_seq` — порядковый номер публикации вопроса в
  сессии (обычно 0; retry/repost может дать >0 — каждый confirmed
  publish = отдельная history row, что корректно: вопрос
  публиковался N раз).

## Окно history

Per-guild, rolling `history_days` (default 30), `published_at >
now() - interval`. Не глобально: fingerprint блокируется только
в guild, где публиковался. Разные каналы/паки внутри guild —
одна история. Отдельные guilds — полностью независимы
(и reservations, и history).

## Гонки (гарантии)

- Два `reserve_plan` в одном guild (даже из разных процессов):
  advisory xact lock сериализует; второй видит reservations
  первого → blocked либо ждёт до commit. Unique partial index
  `(guild_id, fingerprint_version, question_fingerprint) WHERE
  state IN ('reserved','uncertain')` — defense-in-depth.
- `confirm_publication` vs `release_plan`: reservation row lock
  (`SELECT … FOR UPDATE`) внутри tx; переходы state валидируются —
  нельзя released→published без evidence.
- Crash между Discord publish и confirm: publish_events state
  `unknown` → reservation `uncertain` → блокирует до reconcile.
  Никогда не reselect по таймауту.
