# Reservation & History Lifecycle (Agent 09, hardened)

## States

### Reservation (`quiz_v2_question_reservations.state`)

| State | Значение | Блокирует выбор? | Выходы |
|---|---|---|---|
| `reserved` | план зарезервирован, публикация не начата | да | → `publishing` (intent), → `released` (cancel), → `uncertain` |
| `publishing` | pre-send intent записан, исход send неизвестен | да | → `published` (receipt), → `uncertain`, → `released` (только verified never-published) |
| `uncertain` | исход публикации неизвестен | да | → `published` / `released` ТОЛЬКО через `resolve_uncertain` с verified evidence |
| `published` | подтверждённая публикация, history row записана атомарно | нет (блокирует history) | terminal |
| `released` | безопасно снят (cancel до send / verified never-published / terminal-session reconcile для `reserved`) | нет | terminal |

`ACTIVE_RESERVATION_STATES = (reserved, publishing, uncertain)` —
partial unique index `(guild_id, fingerprint_version,
question_fingerprint) WHERE state IN (…)` — defense-in-depth.

Lease: `lease_owner` + `lease_expires_at` + `fencing_token`
(один token на план, `quiz_v2_fence_seq`). Fencing token
ОБЯЗАТЕЛЕН для всех lifecycle-мутаций (`confirm_publication`,
`record_publish_intent`, `mark_uncertain`, `release_plan`,
`resolve_uncertain`) — stale-writer protection; mismatch →
`ReservationConflict`. Lease expiry сам по себе НИЧЕГО не
освобождает.

### Plan identity (`quiz_v2_selection_plans`)

`PRIMARY KEY (session_id, plan_id)` + `plan_digest` +
`policy_digest` + `fencing_token`. `plan_digest` = sha256
canonical JSON упорядоченных items (seq, question_key, pack_id,
revision_id, fingerprint_version, fingerprint) + policy
(history_days, allow_history_override). Immutable: одинаковый
retry → original receipt; ЛЮБОЕ расхождение →
`SelectionReservationError(plan_error="conflicting_retry")`.
Released/частично released план → `plan_released_or_empty`.

### Publication → History (`quiz_v2_question_history`)

Только подтверждённые публикации. "Published then aborted"
остаётся в history. `published_at` — UTC confirmed
(`PublishReceipt.published_at_ms` / publish_events confirmed), не
record-time.

Publication identity: `UNIQUE (session_id, pack_id, revision_id,
question_key, publication_seq)` — два пакета с одинаковым
question_key и две ревизии одного пакета НЕ коллидируют (P0.5).
`publication_seq` различает повторные публикации того же вопроса
в сессии (repost = новая строка, publish_count=2). `publication_ref`
хранится; retry с тем же identity но ДРУГИМ ref →
`ReservationConflict("conflicting_publication_ref")`, оригинальная
строка и timestamp сохраняются.

## Atomic seams (tx-aware, Agent 00 wiring — НЕ активировано)

Все lifecycle-методы имеют `*_tx(conn, …)` варианты, принимающие
существующий asyncpg connection внутри `conn.transaction()` —
Agent 00 компонует reservation-transition + publish-journal +
history в ОДНОЙ транзакции (P0.3). Публичные обёртки открывают
собственную транзакцию для standalone/test использования.

1. `reserve_plan[_tx]` — на start: advisory xact lock
   `hashtextextended('qt2sel:{guild}',0)` → plan-identity check →
   blocking context → all-or-nothing insert. Bounded retry (3).
   Preview — read-only, без reservations.
2. `record_publish_intent[_tx]` — ДО Discord send: CAS
   `reserved → publishing` + `publish_ref` (idempotency_key
   publish_events). Композится в одной tx с
   `quiz_v2_publish_events` intent — send защищён durable intent'ом.
3. `confirm_publication[_tx]` — по receipt/reconciliation:
   reservation → `published` + history insert (idempotent) +
   registry upsert — атомарно с caller's journal writes.
4. `mark_uncertain[_tx]` — reserved|publishing → uncertain.
5. `resolve_uncertain[_tx]` — uncertain|publishing → published |
   released по VERIFIED evidence.
6. `release_plan[_tx]` — ТОЛЬКО `reserved` → released; fence
   проверяется по каждой строке. Никогда не трогает
   published/publishing/uncertain.
7. `reconcile_session_reservations[_tx]` — terminal/missing
   session → `reserved` released; `publishing`/`uncertain` ВСЕГДА
   сохраняются до evidence-based resolve.

## Evidence contract (P0.3/P0.4)

`resolve_uncertain` требует `evidence` НЕПУСТОЙ и проверяемый:

- `never_published`: `evidence.idempotency_key` → durable
  `quiz_v2_publish_events` row, `session_id`+`question_key`
  обязаны совпадать с reservation, `state ∈ {failed, cancelled}`
  (доказуемо не отправлено). `unknown`/`sending`/`intent`/
  `partial`/`published` → reject, остаётся blocked.
- `published`: event `state='published'` (тогда `published_at` из
  `updated_at`) ИЛИБО явный `published_at` + `publication_ref`.
  `partial` → reject (частичная публикация = вопрос публиковался).
- Голый dict без проверяемого event → `ReservationConflict`.
- Terminal/missing `quiz_sessions.state` — НЕ доказательство
  never-published: reconcile не release'ит inflight states.

## Crash boundaries (tested)

1. **Before intent** — `reserved`; terminal session → reconcile release.
2. **After intent, before send** — `publishing`; blocks; terminal
   reconcile НЕ release'ит; resolve требует event evidence.
3. **After send, before receipt** — event `unknown`/`sending` →
   blocked; never_published rejected.
4. **After receipt, before confirm** — event `published` →
   resolve published → history exactly once.
5. **After atomic confirm** — history + published; idempotent retry.
6. **Concurrent cancel vs confirm** — CAS/row-lock: ровно один
   исход (release→released+no history ИЛИ published+history),
   без torn state.

## Окно history

Per-guild rolling `history_days` (default 30) по UTC
`published_at`. Не глобально; каналы/паки guild'а — одна история;
guilds независимы.

## Идемпотентность

- Plan: `(session_id, plan_id)` + digest — см. выше.
- History: publication identity unique; conflicting ref → error;
  original timestamp never rewritten.
- Reservation: `UNIQUE(session_id, seq)`; один план на сессию.
- `confirm` retry после crash: state='published' + existing
  history → `already_recorded=True`.
