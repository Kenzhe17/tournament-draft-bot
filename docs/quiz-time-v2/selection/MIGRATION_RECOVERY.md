# Migration & Recovery Plan (Agent 09)

## Additive DDL (proposal — НЕ активировано)

Все таблицы создаются `CREATE TABLE IF NOT EXISTS` из
`QuizTimeV2SelectionStore._ensure_ddl` при первом использовании.
Никаких ALTER существующих таблиц, никаких destructive миграций.
Активация (включение в startup migration runner) — отдельное
решение Agent 00.

```sql
CREATE TABLE IF NOT EXISTS quiz_v2_question_fingerprints (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    fingerprint_version TEXT NOT NULL,
    question_fingerprint TEXT NOT NULL,
    question_key TEXT NOT NULL,
    pack_id BIGINT,
    revision_id BIGINT,
    ordinal INTEGER,
    source_identity JSONB NOT NULL DEFAULT '{}'::jsonb,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, fingerprint_version, question_fingerprint,
            pack_id, revision_id, question_key)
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
    lease_owner TEXT NOT NULL DEFAULT '',
    fencing_token BIGINT NOT NULL DEFAULT 0,
    lease_expires_at TIMESTAMPTZ,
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
    WHERE state IN ('reserved','uncertain');
CREATE INDEX IF NOT EXISTS quiz_v2_resv_guild_state_idx
    ON quiz_v2_question_reservations (guild_id, state);
CREATE INDEX IF NOT EXISTS quiz_v2_resv_lease_idx
    ON quiz_v2_question_reservations (state, lease_expires_at);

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
    source_identity JSONB NOT NULL DEFAULT '{}'::jsonb,
    published_at TIMESTAMPTZ NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, question_key, publication_seq)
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

Существующая история V1 (`quiz_question_history`) и V2 publishes
(`quiz_v2_publish_journal`, `quiz_v2_publish_events`,
`quiz_v2_playback`) НЕ мигрируются автоматически:

- V1 history ключована по `question_id` (legacy pack questions), не
  по content fingerprint — backfill V1→V2 fingerprint невозможен
  без переимпорта IR. Решение: V1 history остаётся V1-механизмом;
  V2 history начинается с чистого листа (документировано, не
  silent merge).
- V2 sessions, уже идущие/прошедшие до активации: их publishes не
  имеют reservations → history для них не восстанавливается
  (recovery audit может добавить вручную через
  `record_publication` с evidence — future utility, не в scope).
- `fingerprint_version`: при смене `qt2-fp/N` старые rows остаются
  под своей версией; eligibility-запросы используют
  `fingerprint_version` кандидата — старая версия history НЕ
  блокирует новую (осознанно: новая спека = новый dedup
  контур; backfill mapping `qt2-fp/1 → qt2-fp/2` — явная
  versioned-миграция с dry-run отчётом, если Agent 00 одобрит).
- Duplicate packs (одинаковый контент, разные pack_id): fingerprint
  content-based → history блокирует повтор в ЛЮБОМ пакете guild'а.
  Registry `quiz_v2_question_fingerprints` — per-guild upsert при
  reserve/confirm; `duplicate_groups` показывает группы.

## Recovery scenarios

| Сценарий | Поведение |
|---|---|
| Crash после reserve, до publish | session terminal → `reconcile_session_reservations` → `released` |
| Crash внутри publish (Discord outcome unknown) | publish_events `unknown` → reservation `uncertain` → блокирует; `resolve_uncertain` по reconcile evidence |
| Publish confirmed, confirm_publication упал | retry idempotent (`ON CONFLICT DO NOTHING`); reservation остаётся `reserved`/`uncertain` — повторный confirm безопасен |
| Бот рестарт, активная сессия жива в БД | reconcile видит non-terminal session → ничего не release |
| Lease expired, сессия жива | lease expiry ≠ release; fencing token защищает от zombie-writer |
| Два процесса reserve одновременно | advisory xact lock + unique partial index → один побеждает, второй blocked/retry |
| confirm после release (race) | row lock + state check → `ReservationConflict`, нет zombie history |
| History row без reservation (legacy/manual) | допустимо — history независим; `reservation_id` nullable |

## Rollback

Таблицы additive и изолированы: rollback = перестать вызывать
store (код не активирован). Удаление таблиц — только по явному
решению, данные history ценны (не дропать автоматически).
