# Migration & Recovery Plan (Agent 09, hardened)

## Additive DDL (proposal — НЕ активировано)

Все таблицы создаются `CREATE TABLE IF NOT EXISTS` ТОЛЬКО через
явный `QuizTimeV2SelectionStore.ensure_schema(conn=None)`.
Никаких `_ensure_ddl` в read-путях: preview/history_status/
active_reservations/duplicate_groups/pool_counts — чистые SELECT;
отсутствие схемы → ошибка, не DDL (P1 read-only contract).
Активация (вызов `ensure_schema` из startup migration runner) —
отдельное решение Agent 00.

```sql
CREATE TABLE IF NOT EXISTS quiz_v2_question_fingerprints (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    fingerprint_version TEXT NOT NULL,          -- 'qt2-fp/2'
    question_fingerprint TEXT NOT NULL,
    question_key TEXT NOT NULL,
    pack_id BIGINT NOT NULL,
    revision_id BIGINT NOT NULL,
    ordinal INTEGER,
    source_identity JSONB NOT NULL DEFAULT '{}'::jsonb,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, fingerprint_version, question_fingerprint,
            pack_id, revision_id, question_key)
);
CREATE INDEX IF NOT EXISTS quiz_v2_qfp_guild_idx
    ON quiz_v2_question_fingerprints (guild_id, question_fingerprint);

-- Immutable plan identity (P0.2)
CREATE TABLE IF NOT EXISTS quiz_v2_selection_plans (
    session_id UUID NOT NULL,
    plan_id TEXT NOT NULL,
    guild_id BIGINT NOT NULL,
    plan_digest TEXT NOT NULL,                  -- sha256 items+policy
    policy_digest TEXT NOT NULL,
    fencing_token BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, plan_id)
);

CREATE TABLE IF NOT EXISTS quiz_v2_question_reservations (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    session_id UUID NOT NULL,
    plan_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    pack_id BIGINT NOT NULL,
    revision_id BIGINT NOT NULL,
    question_key TEXT NOT NULL,
    fingerprint_version TEXT NOT NULL,
    question_fingerprint TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'reserved',
       -- reserved|publishing|uncertain|published|released
    lease_owner TEXT NOT NULL DEFAULT '',
    fencing_token BIGINT NOT NULL DEFAULT 0,
    lease_expires_at TIMESTAMPTZ,
    publish_ref TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    released_at TIMESTAMPTZ,
    published_at TIMESTAMPTZ,
    release_reason TEXT NOT NULL DEFAULT '',
    UNIQUE (session_id, seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS quiz_v2_resv_active_fp_idx
    ON quiz_v2_question_reservations
       (guild_id, fingerprint_version, question_fingerprint)
    WHERE state IN ('reserved','publishing','uncertain');
CREATE INDEX IF NOT EXISTS quiz_v2_resv_guild_state_idx
    ON quiz_v2_question_reservations (guild_id, state);
CREATE INDEX IF NOT EXISTS quiz_v2_resv_lease_idx
    ON quiz_v2_question_reservations (state, lease_expires_at);
CREATE INDEX IF NOT EXISTS quiz_v2_resv_session_idx
    ON quiz_v2_question_reservations (session_id, plan_id);

CREATE TABLE IF NOT EXISTS quiz_v2_question_history (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    session_id UUID NOT NULL,
    round_id UUID,
    publication_seq INTEGER NOT NULL DEFAULT 0,
    reservation_id BIGINT,
    pack_id BIGINT NOT NULL,
    revision_id BIGINT NOT NULL,
    question_key TEXT NOT NULL,
    fingerprint_version TEXT NOT NULL,
    question_fingerprint TEXT NOT NULL,
    publication_ref TEXT NOT NULL DEFAULT '',
    source_identity JSONB NOT NULL DEFAULT '{}'::jsonb,
    published_at TIMESTAMPTZ NOT NULL,          -- confirmed UTC
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, pack_id, revision_id,
            question_key, publication_seq)      -- P0.5
);
CREATE INDEX IF NOT EXISTS quiz_v2_hist_fp_idx
    ON quiz_v2_question_history
       (guild_id, fingerprint_version, question_fingerprint,
        published_at DESC);
CREATE INDEX IF NOT EXISTS quiz_v2_hist_guild_time_idx
    ON quiz_v2_question_history (guild_id, published_at DESC);

CREATE SEQUENCE IF NOT EXISTS quiz_v2_fence_seq;
```

## Backfill / versioned mapping

- V1 history (`quiz_question_history`, keyed by legacy
  `question_id`) → V2 fingerprint backfill невозможен без
  переимпорта IR. Не мигрируется; V2 history с чистого листа.
- Sessions до активации не имеют reservations → history для них
  не восстанавливается (manual `record_publication` utility —
  future, не в scope).
- `qt2-fp/1` → `qt2-fp/2` (P1): v2 исключает AnswerSpec из
  identity (alias edits не сбрасывают history), сохраняет регистр
  (v1 casefold'ил), канонизирует parallel-group labels,
  source-bound media fallback. v1-строки
  НЕ мигрируются: eligibility-запросы матчат по
  `fingerprint_version` кандидата, поэтому v1-history не блокирует
  v2-кандидатов и наоборот — versioned contours независимы.
  Если Agent 00 одобрит cross-version dedup — отдельная
  versioned-миграция с dry-run отчётом.
- Duplicate packs: content fingerprint → history блокирует повтор
  в любом пакете guild'а. Registry upsert per-guild.

## Recovery scenarios (crash boundaries — все покрыты PG-тестами)

| # | Сценарий | Состояние | Recovery |
|---|---|---|---|
| 1 | Crash до intent | `reserved` | terminal session → reconcile release |
| 2 | Crash после intent, до send | `publishing` + publish_ref | блокирует; reconcile НЕ release'ит; `resolve_uncertain` по publish_events evidence |
| 3 | Crash после send, до receipt | event `unknown`/`sending` | `mark_uncertain`; never_published rejected пока event не failed/cancelled |
| 4 | Receipt есть, confirm не прошёл | event `published` | `resolve_uncertain(published)` → history exactly once |
| 5 | После atomic confirm | `published` + history | retry → `already_recorded`, timestamp не переписывается |
| 6 | Concurrent cancel vs confirm | CAS row-lock | ровно один исход, без torn state |

| Доп. | publish_events `failed`/`cancelled` | evidence verified | `resolve_uncertain(never_published)` → release + reselectable |
| Доп. | Terminal/missing session, inflight reservation | `publishing`/`uncertain` | reconcile сохраняет; только evidence-based resolve |
| Доп. | Lease expired, session жива | любой active | lease expiry ≠ release; fencing token обязателен |
| Доп. | Conflicting reserve retry | — | `conflicting_retry` error, НЕ silent return |
| Доп. | Stale-writer (wrong fencing_token) | — | `ReservationConflict` на каждой мутации |

## Rollback

Таблицы additive и изолированы: rollback = перестать вызывать
store (код не активирован). Удаление таблиц — только по явному
решению, данные history ценны.
