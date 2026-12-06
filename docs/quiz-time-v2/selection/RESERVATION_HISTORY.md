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

Обязательный порядок композиции (final review):

1. `QuizTimeV2Store.record_publish_intent` — durable event intent
   (intent|sending state machine, per-msg rows).
2. `sel_store.record_publish_intent_tx` — CAS `reserved →
   publishing` + `publish_ref` = event `idempotency_key`.
   publish_ref ОБЯЗАТЕЛЕН и должен резолвиться в существующий
   event row ТОЙ ЖЕ транзакции; terminal events отклоняются.
3. `mark_publish_sending` → per-msg claim → Discord send →
   `record_message_receipt`/`record_publish_receipts` /
   `record_message_failure` (ambiguous → `unknown`).
4. `sel_store.confirm_publication_tx` / `mark_uncertain_tx` —
   атомарно с journal writes.
5. Recovery: `resolve_uncertain_tx` по verified evidence;
   `reconcile_session_reservations_tx` для sweep.

1. `reserve_plan[_tx]` — на start: advisory xact lock
   `hashtextextended('qt2sel:{guild}',0)` → plan-identity check →
   blocking context → all-or-nothing insert. Bounded retry (3).
   Preview — read-only, без reservations.
2. `record_publish_intent[_tx]` — ДО Discord send: CAS
   `reserved → publishing` + `publish_ref`. Композится в одной tx
   с `quiz_v2_publish_events` intent — send защищён durable
   intent'ом.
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

## Evidence contract (P0 — final review, verified vs REAL schemas)

`_load_delivery` — единая точка верификации для `confirm` и
`resolve`. Требования:

- `evidence.idempotency_key` ОБЯЗАТЕЛЕН → durable
  `quiz_v2_publish_events` row по `UNIQUE(idempotency_key)`.
- Точная ассоциация с reservation:
  `event.session_id == res.session_id`,
  `event.question_key == res.question_key`,
  `event.revision_id == res.revision_id`,
  `res.publish_ref` (если задан) == ikey — ЛИБО явный
  `evidence.alternate_delivery=true` для проверенного repost
  (новый idempotency_key/generation по протоколу V2).
- Фаза вопроса: `event.phase_kind == 'question'` (или явный
  `evidence.phase_kind`, сверяемый с event).
- Опциональные `evidence.{round_id, step_seq, phase_index,
  generation}` сверяются с event при наличии.
- `quiz_v2_session_revisions(session_id, pack_id)` pin ОБЯЗАН
  существовать и равняться `res.revision_id` — exact pinned plan
  item.
- `quiz_v2_publish_journal` по `(session_id, round_id,
  phase_kind, step_index=step_seq)` при наличии сверяется по
  `question_key`/`revision_id`/`idempotency_key`.
- `published_at` берётся ТОЛЬКО из durable rows: journal
  `published_at` → max(published msg `updated_at`) → event
  `updated_at`. Произвольный `published_at`/`publication_ref` из
  evidence НЕ является доказательством.

### `resolve_uncertain(outcome="never_published")` — ВСЕ условия

1. **Fenced**: `event.state='cancelled'` (protocol-terminal,
   повторная публикация требует НОВОГО ключа) ИЛИ
   `event.state='failed'` + session terminal ИЛИ round cancelled
   (retry невозможен — engine не пошлёт). `failed` на живой
   сессии НЕ fenced: протокол разрешает failed→sending retry.
2. `journal IS NULL` и `event.message_id IS NULL`.
3. КАЖДОЕ msg в `failed`/`cancelled` — любой `published` msg
   (включая `late` receipt после cancelled) = доказанная
   экспозиция → reject; `intent`/`sending`/`unknown` → reject.
4. `partial`/`published`/`unknown`/in-flight event states →
   reject (partial = частичная видимость → exposure).

### `resolve_uncertain(outcome="published")` / confirm

- `visible` = event `published` ИЛИ любой msg `published`
  (partial/late receipts считаются экспозицией — пишется history).
- Нет in-flight/unknown msgs.
- `event.state='published'` требует journal row (пишется
  атомарно протоколом); partial/late — без journal, ts из msgs.
- `publication_ref` канонизируется в idempotency_key;
  расхождение caller ref → `conflicting_publication_ref`.

### Confirm path (P0)

- `reserved`/`publishing`/`uncertain` → ОБЯЗАТЕЛЕН verified
  durable publication (publish_ref или `evidence.idempotency_key`).
  Arbitrary confirm из `reserved` отклоняется — единственный
  допустимый путь = evidence-verified recovery.
- `published` → idempotent replay по сохранённой identity;
  конфликтующий ref → error; original timestamp не переписывается.
- Same delivery (тот же idempotency_key) НИКОГДА не создаёт вторую
  history row — `publication_seq` ретрай дедуплицируется по
  `publication_ref`. Настоящий repost = новый publish event
  (новый ikey) → новый seq → новая строка.

## Crash boundaries (tested против REAL протокола)

1. **Before intent** — `reserved`; terminal session → reconcile release.
2. **After intent, before send** — `publishing`; blocks; terminal
   reconcile НЕ release'ит; resolve требует event evidence.
3. **After send, before receipt** — event `unknown`/`sending` →
   blocked; never_published rejected.
4. **After receipt, before confirm** — event `published` + journal
   → resolve published → history exactly once, journal timestamp.
5. **After atomic confirm** — history + published; idempotent retry.
6. **Concurrent cancel vs confirm** — CAS/row-lock: ровно один
   исход (release→released+no history ИЛИ published+history),
   без torn state.
7. **failed + live session** — never_published rejected (retryable).
8. **failed + terminal session / cancelled** — fenced → release.
9. **cancelled + late receipt** — exposure proven → published.
10. **partial event** — exposure proven → published + history.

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
