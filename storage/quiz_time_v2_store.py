"""PostgreSQL persistence for Quiz Time 2.0 (additive, legacy-safe).

Дополняет ``storage.quiz_time_store`` — legacy таблицы ``quiz_*`` не
меняются и остаются источником истины для Quiz Time 1.0. Здесь живут:

- ``quiz_v2_revisions`` — immutable IR-ревизии пакета (package IR +
  asset manifest + compat report + source digest). Reimport создаёт
  новую ревизию; старые не трогаются → rollback = repin.
- ``quiz_v2_assets`` — строки asset manifest на ревизию.
- ``quiz_v2_playback`` — прогресс фаз/публикаций на (session, round).
- ``quiz_sessions.v2_revision_id`` — immutable pin активной сессии
  на конкретную ревизию (ставится один раз, не перезаписывается).

JSONB-колонки читаются через локальный ``_j`` — глобальный asyncpg
codec не меняется (как в quiz_time_store).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any, ClassVar
from uuid import UUID

from storage import db as _dbmod
from storage.db import get_pool

logger = logging.getLogger(__name__)

# Session-level advisory lock, сериализующий конкурентные _ensure_ddl
# разных store instances (значение произвольное, уникальное для V2 DDL).
_DDL_LOCK_KEY = 0x71745F7632  # 'qt_v2'

# Состояния playback/раунда, означающие «раунд в полёте»: repin ревизии
# активного раунда запрещён (RevisionConflict).
_ACTIVE_PLAYBACK_STATES = ("pending", "publishing", "published")
_ACTIVE_ROUND_STATES = ("question_open", "closing")
_PREPARE_ACTIVE_STATES = ("pending", "running", "retry_wait")


async def _lock_session(conn, session_id) -> None:
    """Session-level advisory xact lock — контракт §7.7: pin/repin,
    round creation и playback binding. Ключ
    ``hashtext('quiz_v2_session')/hashtext(session_id)``."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock("
        "hashtext('quiz_v2_session'), hashtext($1::text))",
        str(session_id))


async def _lock_round(conn, round_id) -> None:
    """Round-level advisory xact lock — answer/close операции.
    Порядок захвата фиксирован: ТОЛЬКО после session-lock
    (обратный порядок запрещён — deadlock)."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock("
        "hashtext('quiz_round'), hashtext($1::text))",
        str(round_id))

_JSONB_KEYS = frozenset({
    "ir", "asset_manifest", "compat_reasons", "compat_verdicts",
    "issues", "message_ids", "detail", "result", "artifact",
})


def _j(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    s = value.strip()
    if not s or s[0] not in "[{":
        return value
    try:
        return json.loads(s)
    except ValueError:
        return value


def _decode_row(row: Any) -> dict[str, Any]:
    d = dict(row)
    for k in _JSONB_KEYS:
        if k in d:
            d[k] = _j(d[k])
    return d


def _decode_rows(rows: Any) -> list[dict[str, Any]]:
    return [_decode_row(r) for r in rows]


V2_DDL = """
CREATE TABLE IF NOT EXISTS quiz_v2_revisions (
    id BIGSERIAL PRIMARY KEY,
    pack_id BIGINT NOT NULL REFERENCES quiz_packs(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    source_format TEXT NOT NULL,             -- siq4 | siq5
    source_digest TEXT NOT NULL,             -- sha256 .siq
    parser_version TEXT NOT NULL DEFAULT 'siq-importer/1',
    ir_schema_version TEXT NOT NULL,
    ir JSONB NOT NULL,
    asset_manifest JSONB NOT NULL DEFAULT '[]'::jsonb,
    compat_status TEXT NOT NULL,             -- supported|partial|unsupported
    compat_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_by BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (pack_id, revision)
);
CREATE INDEX IF NOT EXISTS quiz_v2_revisions_pack_idx
    ON quiz_v2_revisions (pack_id, revision DESC);
-- Идемпотентность reimport: один (digest, parser_version) = одна
-- ревизия на пакет; новый parser_version для того же digest
-- допускает осознанную новую ревизию без удаления истории.
ALTER TABLE quiz_v2_revisions
    ADD COLUMN IF NOT EXISTS parser_version TEXT NOT NULL
    DEFAULT 'siq-importer/1';
-- §12.2: три независимых уровня совместимости на ревизию —
-- {"structural": {...}, "technical": {...}, "runtime": {...}},
-- каждый {"status": "...", "codes": [<R_* reason codes>]}
-- (канонические коды — contracts.py, §12.3). Снимок на момент
-- импорта: смена compat-политики создаёт новую ревизию через
-- parser_version, эта не перезаписывается — история сохранена.
ALTER TABLE quiz_v2_revisions
    ADD COLUMN IF NOT EXISTS compat_verdicts JSONB NOT NULL
    DEFAULT '{}'::jsonb;
-- Миграция digest-индекса без регулярного DROP/CREATE: старый индекс
-- (pack_id, source_digest) снимается ТОЛЬКО если его определение ещё
-- не содержит parser_version. DO-блок + CREATE IF NOT EXISTS
-- идемпотентны и безопасны при конкурентных _ensure_ddl разных
-- store instances: после первого прогона DROP не выполняется.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_indexes
        WHERE indexname = 'quiz_v2_revisions_digest_idx'
          AND indexdef NOT LIKE '%parser_version%'
    ) THEN
        DROP INDEX IF EXISTS quiz_v2_revisions_digest_idx;
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS quiz_v2_revisions_digest_idx
    ON quiz_v2_revisions (pack_id, source_digest, parser_version);

CREATE TABLE IF NOT EXISTS quiz_v2_assets (
    id BIGSERIAL PRIMARY KEY,
    revision_id BIGINT NOT NULL
        REFERENCES quiz_v2_revisions(id) ON DELETE CASCADE,
    asset_key TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'image',
    source_ref TEXT NOT NULL DEFAULT '',
    archive_path TEXT NOT NULL DEFAULT '',
    storage_path TEXT NOT NULL DEFAULT '',
    prepared_path TEXT NOT NULL DEFAULT '',  -- §8.8: prepared derivative
                                           -- (Agent 02; '' = storage_path)
    mime TEXT NOT NULL DEFAULT '',
    size BIGINT NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',  -- pending|stored|missing|rejected
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (revision_id, asset_key)
);
ALTER TABLE quiz_v2_assets
    ADD COLUMN IF NOT EXISTS prepared_path TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS quiz_v2_assets_status_idx
    ON quiz_v2_assets (revision_id, status);

-- Durable preparation jobs для auto V2 migration: pending -> running ->
-- retry_wait -> ready|failed|cancelled. Lease защищает от зависшего
-- worker'а; expired running перевыпускается claim'ом. Не более одной
-- активной задачи на пакет (partial unique index).
CREATE TABLE IF NOT EXISTS quiz_v2_prepare_jobs (
    id BIGSERIAL PRIMARY KEY,
    pack_id BIGINT NOT NULL REFERENCES quiz_packs(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending',
    -- pending|running|retry_wait|ready|failed|cancelled
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    lease_owner TEXT NOT NULL DEFAULT '',
    lease_until TIMESTAMPTZ,
    available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revision_id BIGINT REFERENCES quiz_v2_revisions(id) ON DELETE SET NULL,
    result JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_error TEXT NOT NULL DEFAULT '',
    created_by BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS quiz_v2_prepare_jobs_active_idx
    ON quiz_v2_prepare_jobs (pack_id)
    WHERE status IN ('pending', 'running', 'retry_wait');
CREATE INDEX IF NOT EXISTS quiz_v2_prepare_jobs_claim_idx
    ON quiz_v2_prepare_jobs (status, available_at, id);
CREATE INDEX IF NOT EXISTS quiz_v2_prepare_jobs_lease_idx
    ON quiz_v2_prepare_jobs (lease_until)
    WHERE status = 'running';

CREATE TABLE IF NOT EXISTS quiz_v2_playback (
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    round_id UUID NOT NULL REFERENCES quiz_rounds(id) ON DELETE CASCADE,
    revision_id BIGINT NOT NULL REFERENCES quiz_v2_revisions(id),
    question_key TEXT NOT NULL DEFAULT '',
    phase_index INTEGER NOT NULL DEFAULT 0,
    phase_kind TEXT NOT NULL DEFAULT 'question',
    phase_state TEXT NOT NULL DEFAULT 'pending',  -- pending|publishing|
                                                 -- published|failed|done
    published_message_id BIGINT,
    deadline_at TIMESTAMPTZ,
    idempotency_key TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, round_id)
);
CREATE INDEX IF NOT EXISTS quiz_v2_playback_rev_idx
    ON quiz_v2_playback (revision_id);

-- Immutable pin активной сессии на ревизию IR. Ставится один раз;
-- повторный pin на другую ревизию отклоняется (RevisionConflict).
ALTER TABLE quiz_sessions
    ADD COLUMN IF NOT EXISTS v2_revision_id BIGINT
    REFERENCES quiz_v2_revisions(id);

-- Multi-pack mapping: сессия может играть несколько пакетов, у каждого
-- свой immutable pin на ревизию. Источник истины для V2; колонка
-- quiz_sessions.v2_revision_id — зеркало первой закреплённой ревизии
-- (back-compat), не перезаписывается после первого pin.
CREATE TABLE IF NOT EXISTS quiz_v2_session_revisions (
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    pack_id BIGINT NOT NULL,
    revision_id BIGINT NOT NULL REFERENCES quiz_v2_revisions(id),
    pinned_by BIGINT,
    pinned_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, pack_id)
);

-- Durable per-step publication journal: каждая публикация шага
-- (фаза × step_index) фиксируется один раз с полным списком
-- message_ids — восстановление после рестарта не дублирует сообщения.
CREATE TABLE IF NOT EXISTS quiz_v2_publish_journal (
    id BIGSERIAL PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    round_id UUID NOT NULL REFERENCES quiz_rounds(id) ON DELETE CASCADE,
    revision_id BIGINT NOT NULL REFERENCES quiz_v2_revisions(id),
    question_key TEXT NOT NULL DEFAULT '',
    phase_kind TEXT NOT NULL,
    step_index INTEGER NOT NULL DEFAULT 0,
    idempotency_key TEXT NOT NULL,
    message_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    published_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, round_id, phase_kind, step_index)
);
CREATE INDEX IF NOT EXISTS quiz_v2_publish_journal_key_idx
    ON quiz_v2_publish_journal (idempotency_key);

-- Publish intents lifecycle (Agent 06): durable journal намерений
-- отправки КАЖДОГО шага ДО Discord-вызова. ``quiz_v2_publish_journal``
-- выше — журнал подтверждённых receipts (first-receipt-wins);
-- здесь — state machine intent → sending → published|failed|unknown|
-- cancelled, закрывающая окно «send ушёл, receipt не записан»:
-- SQL upsert сам по себе не гарантирует отсутствие повторной
-- отправки — гарантию даёт UNIQUE idempotency_key + claim через
-- mark_publish_sending.
CREATE TABLE IF NOT EXISTS quiz_v2_publish_events (
    id BIGSERIAL PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    round_id UUID NOT NULL REFERENCES quiz_rounds(id) ON DELETE CASCADE,
    step_seq INTEGER NOT NULL DEFAULT 0,      -- порядок sequential steps
    question_key TEXT NOT NULL DEFAULT '',
    phase_kind TEXT NOT NULL DEFAULT 'question',
    phase_index INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0,    -- automod/playback fence
    revision_id BIGINT,                       -- pin-ревизия шага (для journal)
    idempotency_key TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'intent',
    -- intent|sending|published|failed|unknown|cancelled|partial
    --   intent/sending — в полёте; failed — доказуемо НЕ отправлено
    --   (безопасный retry); unknown — исход неизвестен (только
    --   reconcile); published/cancelled/partial — terminal.
    channel_id BIGINT,
    message_id BIGINT,                        -- первый published msg (удобство)
    payload_digest TEXT NOT NULL DEFAULT '',
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (idempotency_key)
);
ALTER TABLE quiz_v2_publish_events
    ADD COLUMN IF NOT EXISTS revision_id BIGINT;
CREATE INDEX IF NOT EXISTS quiz_v2_publish_events_round_idx
    ON quiz_v2_publish_events (session_id, round_id, step_seq, id);
CREATE INDEX IF NOT EXISTS quiz_v2_publish_events_state_idx
    ON quiz_v2_publish_events (state, updated_at)
    WHERE state IN ('intent', 'sending', 'unknown');

-- Per-message durable intents внутри шага (PublishReceipt.messages[]):
-- каждый ordinal — отдельная CAS-строка, поэтому частичная публикация,
-- сбой «send ушёл — receipt не сохранён», отмена после части отправок
-- и поздние receipts фиксируются без blind resend. Финальная фиксация
-- шага ('published' + publish_journal) — одной транзакцией.
CREATE TABLE IF NOT EXISTS quiz_v2_publish_event_msgs (
    event_id BIGINT NOT NULL
        REFERENCES quiz_v2_publish_events(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'intent',
    -- intent|sending|published|failed|unknown|cancelled
    message_id BIGINT,
    channel_id BIGINT,
    payload_digest TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    late BOOLEAN NOT NULL DEFAULT FALSE,  -- receipt после terminal/claim-free
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (event_id, ordinal)
);
CREATE INDEX IF NOT EXISTS quiz_v2_publish_event_msgs_state_idx
    ON quiz_v2_publish_event_msgs (state)
    WHERE state IN ('intent', 'sending', 'unknown');

-- Smart Answers P0 (shadow): immutable compiled acceptance artifacts.
-- Append-only by (revision_id, question_key, compiler_fingerprint):
-- a changed compiler produces a NEW fingerprint -> NEW row; the
-- artifact a historical session pinned is never overwritten
-- (owner amendment C). ``artifact`` = AcceptedAnswerSet JSON.
CREATE TABLE IF NOT EXISTS quiz_v2_acceptance_artifacts (
    id BIGSERIAL PRIMARY KEY,
    revision_id BIGINT NOT NULL
        REFERENCES quiz_v2_revisions(id) ON DELETE CASCADE,
    question_key TEXT NOT NULL,
    compiler_fingerprint TEXT NOT NULL,
    spec_version TEXT NOT NULL,
    matching_mode TEXT NOT NULL DEFAULT 'whole_message',
    artifact JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (revision_id, question_key, compiler_fingerprint)
);
CREATE INDEX IF NOT EXISTS quiz_v2_acceptance_artifacts_rev_idx
    ON quiz_v2_acceptance_artifacts (revision_id);
"""


class QuizTimeV2Store:
    """Store V2-слоя. Все multi-write операции — в одной транзакции."""

    # DDL-gate per DATABASE_URL: [asyncio.Lock, done]. Все экземпляры
    # store и все корутины процесса проходят через один прогон V2_DDL
    # на базу — DDL (AccessExclusive/ShareLock от CREATE INDEX/ALTER/
    # DROP INDEX) никогда не пересекается с конкурентным DML этого
    # процесса: ожидающие вызовы продолжаются только после коммита
    # DDL. Ключ по DSN — тесты поднимают разные БД в одном процессе.
    _ddl_guards: ClassVar[dict[str, list]] = {}

    async def _ensure_ddl(self, conn) -> None:
        """DDL один раз на (процесс × базу); между процессами —
        session-level advisory lock. Все операторы V2_DDL
        идемпотентны — повторный прогон безопасен."""
        key = _dbmod.DATABASE_URL or "default"
        guard = self._ddl_guards.get(key)
        if guard is None:
            guard = [asyncio.Lock(), False]
            self._ddl_guards[key] = guard
        if guard[1]:
            return
        async with guard[0]:
            if guard[1]:
                return
            await conn.execute(
                "SELECT pg_advisory_lock($1)", _DDL_LOCK_KEY)
            try:
                await conn.execute(V2_DDL)
            finally:
                await conn.execute(
                    "SELECT pg_advisory_unlock($1)", _DDL_LOCK_KEY)
            guard[1] = True

    # ---------------------------------------------------------- revisions

    async def create_revision(
        self, *, pack_id: int, ir: dict[str, Any],
        asset_manifest: list[dict[str, Any]] | None = None,
        compat_status: str = "unsupported",
        compat_reasons: list[dict[str, Any]] | None = None,
        source_format: str = "siq5",
        source_digest: str = "",
        parser_version: str = "siq-importer/1",
        ir_schema_version: str = "quiz-time-v2.ir/1",
        compat_verdicts: dict[str, Any] | None = None,
        created_by: int | None = None,
    ) -> dict[str, Any]:
        """Создать immutable IR-ревизию. Идемпотентно по
        (pack_id, source_digest, parser_version): повторный reimport
        тем же парсером возвращает существующую ревизию; новый
        parser_version для того же digest создаёт новую ревизию
        (осознанная реимплементация без удаления истории).

        Всё (revision row + asset rows) пишется одной транзакцией —
        manifest не может существовать без родительской ревизии.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                # Advisory xact lock на пакет: MAX(revision)+1 не гонится
                # при конкурентных reimport одного пакета.
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext($1))",
                    f"quiz_v2_rev:{pack_id}")
                existing = None
                if source_digest:
                    existing = await conn.fetchrow(
                        """
                        SELECT * FROM quiz_v2_revisions
                        WHERE pack_id=$1 AND source_digest=$2
                          AND parser_version=$3
                        """,
                        pack_id, source_digest, parser_version)
                if existing is not None:
                    return {"revision": _decode_row(existing),
                            "created": False}
                nxt = await conn.fetchval(
                    """
                    SELECT COALESCE(MAX(revision),0)+1
                    FROM quiz_v2_revisions WHERE pack_id=$1
                    """,
                    pack_id)
                row = await conn.fetchrow(
                    """
                    INSERT INTO quiz_v2_revisions
                        (pack_id, revision, source_format, source_digest,
                         parser_version, ir_schema_version, ir,
                         asset_manifest, compat_status, compat_reasons,
                         compat_verdicts, created_by)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
                    RETURNING *
                    """,
                    pack_id, int(nxt), source_format, source_digest,
                    parser_version, ir_schema_version,
                    json.dumps(ir, ensure_ascii=False),
                    json.dumps(asset_manifest or [], ensure_ascii=False),
                    compat_status,
                    json.dumps(compat_reasons or [], ensure_ascii=False),
                    json.dumps(compat_verdicts or {}, ensure_ascii=False),
                    created_by,
                )
                revision_id = int(row["id"])
                for a in asset_manifest or []:
                    await conn.execute(
                        """
                        INSERT INTO quiz_v2_assets
                            (revision_id, asset_key, kind, source_ref,
                             archive_path, storage_path, prepared_path,
                             mime, size, sha256, status)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                        ON CONFLICT (revision_id, asset_key) DO NOTHING
                        """,
                        revision_id,
                        str(a.get("key") or ""),
                        str(a.get("kind") or "image"),
                        str(a.get("source_ref") or ""),
                        str(a.get("archive_path") or ""),
                        str(a.get("storage_path") or ""),
                        str(a.get("prepared_path") or ""),
                        str(a.get("mime") or ""),
                        int(a.get("size") or 0),
                        str(a.get("sha256") or ""),
                        str(a.get("status") or "pending"),
                    )
                return {"revision": _decode_row(row), "created": True}

    async def get_revision(self, revision_id: int) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "SELECT * FROM quiz_v2_revisions WHERE id=$1", revision_id)
            return _decode_row(row) if row else None

    async def latest_revision(self, pack_id: int) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                SELECT * FROM quiz_v2_revisions
                WHERE pack_id=$1 ORDER BY revision DESC LIMIT 1
                """,
                pack_id)
            return _decode_row(row) if row else None

    async def list_revisions(self, pack_id: int) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT id, pack_id, revision, source_format, source_digest,
                       compat_status, compat_verdicts, created_by,
                       created_at
                FROM quiz_v2_revisions WHERE pack_id=$1
                ORDER BY revision DESC
                """,
                pack_id)
            return _decode_rows(rows)

    # ------------------------------------- acceptance artifacts (P0)

    async def put_acceptance_artifact(
        self, *, revision_id: int, question_key: str,
        compiler_fingerprint: str, spec_version: str,
        matching_mode: str, artifact: dict[str, Any],
    ) -> bool:
        """Append-only insert. Same (rev, qkey, fingerprint) -> no-op
        (idempotent re-prepare); changed compiler -> new fingerprint
        -> new row, history preserved (amendment C)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                INSERT INTO quiz_v2_acceptance_artifacts
                    (revision_id, question_key, compiler_fingerprint,
                     spec_version, matching_mode, artifact)
                VALUES ($1,$2,$3,$4,$5,$6)
                ON CONFLICT (revision_id, question_key,
                             compiler_fingerprint) DO NOTHING
                RETURNING id
                """,
                revision_id, question_key, compiler_fingerprint,
                spec_version, matching_mode,
                json.dumps(artifact, ensure_ascii=False))
            return row is not None

    async def acceptance_artifacts(
        self, revision_id: int,
    ) -> list[dict[str, Any]]:
        """All artifacts for a revision (all compiler generations)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT question_key, compiler_fingerprint, spec_version,
                       matching_mode, artifact, created_at
                FROM quiz_v2_acceptance_artifacts
                WHERE revision_id=$1
                ORDER BY question_key, compiler_fingerprint
                """,
                revision_id)
            return _decode_rows(rows)

    async def acceptance_artifact(
        self, revision_id: int, question_key: str,
        compiler_fingerprint: str | None = None,
    ) -> dict[str, Any] | None:
        """Latest artifact for (rev, qkey); optional fingerprint pin."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if compiler_fingerprint:
                row = await conn.fetchrow(
                    """
                    SELECT artifact FROM quiz_v2_acceptance_artifacts
                    WHERE revision_id=$1 AND question_key=$2
                      AND compiler_fingerprint=$3
                    """,
                    revision_id, question_key, compiler_fingerprint)
            else:
                row = await conn.fetchrow(
                    """
                    SELECT artifact FROM quiz_v2_acceptance_artifacts
                    WHERE revision_id=$1 AND question_key=$2
                    ORDER BY created_at DESC, id DESC LIMIT 1
                    """,
                    revision_id, question_key)
            if not row:
                return None
            art = row["artifact"]
            if isinstance(art, str):
                art = json.loads(art)
            return art

    # ------------------------------------------------- prepare jobs

    async def enqueue_prepare_job(
        self, *, pack_id: int, created_by: int | None = None,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        """Поставить durable prepare-job для pack.

        Не более одной активной задачи на пакет: повторный enqueue при
        pending/running/retry_wait возвращает существующую задачу.
        Терминальная задача не блокирует новую (retry после failed).
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext($1))",
                    f"quiz_v2_prepare:{int(pack_id)}")
                existing = await conn.fetchrow(
                    """
                    SELECT * FROM quiz_v2_prepare_jobs
                    WHERE pack_id=$1 AND status = ANY($2::text[])
                    ORDER BY id DESC LIMIT 1
                    """,
                    int(pack_id), list(_PREPARE_ACTIVE_STATES))
                if existing is not None:
                    return {"job": _decode_row(existing), "created": False}
                row = await conn.fetchrow(
                    """
                    INSERT INTO quiz_v2_prepare_jobs
                        (pack_id, status, max_attempts, created_by)
                    VALUES ($1, 'pending', $2, $3)
                    RETURNING *
                    """,
                    int(pack_id), int(max_attempts), created_by)
                return {"job": _decode_row(row), "created": True}

    async def claim_prepare_jobs(
        self, *, worker_id: str, limit: int = 1,
        lease_seconds: int = 900,
    ) -> list[dict[str, Any]]:
        """Атомарно claim'нуть due prepare-jobs для worker'а.

        Перед выборкой expired ``running`` lease'ы переводятся в
        ``retry_wait`` (или ``failed`` при исчерпании attempts) —
        рестарт/зависший worker не оставляет задачу навсегда в
        running. ``FOR UPDATE SKIP LOCKED`` допускает несколько
        worker'ов без двойного claim.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                await conn.execute(
                    """
                    UPDATE quiz_v2_prepare_jobs
                    SET status = CASE
                            WHEN attempts >= max_attempts THEN 'failed'
                            ELSE 'retry_wait' END,
                        available_at = now(),
                        lease_owner = '',
                        lease_until = NULL,
                        last_error = CASE
                            WHEN attempts >= max_attempts
                                THEN 'worker_lease_expired'
                            ELSE last_error END,
                        finished_at = CASE
                            WHEN attempts >= max_attempts THEN now()
                            ELSE finished_at END,
                        updated_at = now()
                    WHERE status='running'
                      AND lease_until IS NOT NULL
                      AND lease_until < now()
                    """)
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_prepare_jobs
                    WHERE (status='pending' AND available_at <= now())
                       OR (status='retry_wait' AND available_at <= now())
                    ORDER BY available_at, id
                    LIMIT $1
                    FOR UPDATE SKIP LOCKED
                    """,
                    int(limit))
                out: list[dict[str, Any]] = []
                for row in rows:
                    claimed = await conn.fetchrow(
                        """
                        UPDATE quiz_v2_prepare_jobs
                        SET status='running',
                            attempts=attempts+1,
                            lease_owner=$2,
                            lease_until=now() + make_interval(secs => $3),
                            started_at=COALESCE(started_at, now()),
                            updated_at=now()
                        WHERE id=$1
                        RETURNING *
                        """,
                        row["id"], worker_id, int(lease_seconds))
                    if claimed is not None:
                        out.append(_decode_row(claimed))
                return out

    async def heartbeat_prepare_job(
        self, job_id: int, *, worker_id: str,
        lease_seconds: int = 900,
    ) -> bool:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            res = await conn.execute(
                """
                UPDATE quiz_v2_prepare_jobs
                SET lease_until=now() + make_interval(secs => $3),
                    updated_at=now()
                WHERE id=$1 AND status='running' AND lease_owner=$2
                """,
                int(job_id), worker_id, int(lease_seconds))
            return res.endswith("1")

    async def complete_prepare_job(
        self, job_id: int, *, worker_id: str,
        revision_id: int, result: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                UPDATE quiz_v2_prepare_jobs
                SET status='ready', revision_id=$3,
                    result=$4, last_error='',
                    lease_owner='', lease_until=NULL,
                    finished_at=now(), updated_at=now()
                WHERE id=$1 AND status='running' AND lease_owner=$2
                RETURNING *
                """,
                int(job_id), worker_id, int(revision_id),
                json.dumps(result or {}, ensure_ascii=False))
            return _decode_row(row) if row else None

    async def fail_prepare_job(
        self, job_id: int, *, worker_id: str, error: str,
        retryable: bool = True, retry_after_seconds: int = 30,
    ) -> dict[str, Any] | None:
        """Пометить job failed либо вернуть в retry_wait.

        ``attempts`` уже инкрементирован claim'ом: retry разрешён пока
        ``attempts < max_attempts``. ``retryable=False`` (например,
        pack_not_found/archive_missing) завершает задачу сразу.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                UPDATE quiz_v2_prepare_jobs
                SET status = CASE
                        WHEN $4 AND attempts < max_attempts
                            THEN 'retry_wait' ELSE 'failed' END,
                    available_at = CASE
                        WHEN $4 AND attempts < max_attempts
                            THEN now() + make_interval(secs => $5)
                        ELSE available_at END,
                    last_error = $3,
                    lease_owner = '', lease_until = NULL,
                    finished_at = CASE
                        WHEN $4 AND attempts < max_attempts
                            THEN finished_at ELSE now() END,
                    updated_at = now()
                WHERE id=$1 AND status='running' AND lease_owner=$2
                RETURNING *
                """,
                int(job_id), worker_id, str(error)[:1000],
                bool(retryable), int(retry_after_seconds))
            return _decode_row(row) if row else None

    async def cancel_prepare_job(self, *, pack_id: int | None = None,
                                 job_id: int | None = None) -> dict[str, Any] | None:
        """Отменить активную prepare-задачу (pack_id имеет приоритет)."""
        if pack_id is None and job_id is None:
            raise ValueError("pack_id_or_job_id_required")
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if pack_id is not None:
                row = await conn.fetchrow(
                    """
                    UPDATE quiz_v2_prepare_jobs
                    SET status='cancelled', lease_owner='', lease_until=NULL,
                        finished_at=now(), updated_at=now()
                    WHERE pack_id=$1 AND status = ANY($2::text[])
                    RETURNING *
                    """,
                    int(pack_id), list(_PREPARE_ACTIVE_STATES))
            else:
                row = await conn.fetchrow(
                    """
                    UPDATE quiz_v2_prepare_jobs
                    SET status='cancelled', lease_owner='', lease_until=NULL,
                        finished_at=now(), updated_at=now()
                    WHERE id=$1 AND status = ANY($2::text[])
                    RETURNING *
                    """,
                    int(job_id), list(_PREPARE_ACTIVE_STATES))
            return _decode_row(row) if row else None

    async def latest_prepare_job(self, pack_id: int
                                 ) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                SELECT * FROM quiz_v2_prepare_jobs
                WHERE pack_id=$1 ORDER BY id DESC LIMIT 1
                """,
                int(pack_id))
            return _decode_row(row) if row else None

    async def prepare_jobs_for_packs(
        self, pack_ids: list[int] | tuple[int, ...],
    ) -> dict[int, dict[str, Any]]:
        """Последняя prepare-job для каждого pack_id."""
        ids = [int(p) for p in pack_ids]
        if not ids:
            return {}
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT DISTINCT ON (pack_id) *
                FROM quiz_v2_prepare_jobs
                WHERE pack_id = ANY($1::bigint[])
                ORDER BY pack_id, id DESC
                """,
                ids)
            return {int(r["pack_id"]): _decode_row(r) for r in rows}

    async def list_assets(self, revision_id: int,
                          status: str | None = None
                          ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if status:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_assets
                    WHERE revision_id=$1 AND status=$2 ORDER BY asset_key
                    """,
                    revision_id, status)
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_assets
                    WHERE revision_id=$1 ORDER BY asset_key
                    """,
                    revision_id)
            return _decode_rows(rows)

    async def set_asset_status(self, revision_id: int, asset_key: str,
                               status: str, storage_path: str = ""
                               ) -> bool:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            res = await conn.execute(
                """
                UPDATE quiz_v2_assets
                SET status=$3,
                    storage_path=CASE WHEN $4<>'' THEN $4 ELSE storage_path END,
                    updated_at=now()
                WHERE revision_id=$1 AND asset_key=$2
                """,
                revision_id, asset_key, status, storage_path)
            return res.endswith("1")

    # --------------------------------------------------- session revision

    async def pin_session_revision(self, session_id: UUID | str,
                                   pack_id: int, revision_id: int,
                                   *, actor_id: int | None = None
                                   ) -> int:
        """Закрепить immutable ревизию за (session, pack). Один раз на
        пару: повторный pin тем же revision_id идемпотентен, на другую
        ревизию — RevisionConflict. Колонка quiz_sessions.v2_revision_id
        зеркалит первую закреплённую ревизию (back-compat)."""
        from services.quiz_time.v2.contracts import RevisionConflict

        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                # Session advisory lock — контракт §7.7 (pin).
                await _lock_session(conn, session_id)
                rev = await conn.fetchrow(
                    "SELECT pack_id FROM quiz_v2_revisions WHERE id=$1",
                    revision_id)
                if rev is None:
                    raise RevisionConflict(
                        f"revision_not_found:{revision_id}")
                if int(rev["pack_id"]) != int(pack_id):
                    raise RevisionConflict("revision_pack_mismatch")
                sess = await conn.fetchrow(
                    "SELECT id FROM quiz_sessions WHERE id=$1",
                    str(session_id))
                if sess is None:
                    raise RevisionConflict(f"session_not_found:{session_id}")
                await conn.execute(
                    """
                    INSERT INTO quiz_v2_session_revisions
                        (session_id, pack_id, revision_id, pinned_by)
                    VALUES ($1,$2,$3,$4)
                    ON CONFLICT (session_id, pack_id) DO NOTHING
                    """,
                    str(session_id), int(pack_id), revision_id, actor_id)
                row = await conn.fetchrow(
                    """
                    SELECT revision_id FROM quiz_v2_session_revisions
                    WHERE session_id=$1 AND pack_id=$2
                    """,
                    str(session_id), int(pack_id))
                pinned = int(row["revision_id"])
                if pinned != int(revision_id):
                    raise RevisionConflict(
                        f"session_already_pinned:{pinned}!={revision_id}")
                # Back-compat зеркало: только первая pin-ревизия.
                await conn.execute(
                    """
                    UPDATE quiz_sessions
                    SET v2_revision_id = COALESCE(v2_revision_id, $2),
                        updated_at = now()
                    WHERE id=$1
                    """,
                    str(session_id), revision_id)
                return pinned

    async def session_revisions(self, session_id: UUID | str
                                ) -> dict[int, int]:
        """Все pin'ы сессии: {pack_id: revision_id}."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT pack_id, revision_id FROM quiz_v2_session_revisions
                WHERE session_id=$1 ORDER BY pack_id
                """,
                str(session_id))
            return {int(r["pack_id"]): int(r["revision_id"])
                    for r in rows}

    async def session_revision(self, session_id: UUID | str,
                               pack_id: int | None = None
                               ) -> int | None:
        """Pin для конкретного pack_id; без pack_id — единственный pin
        сессии (или None при multi-pack неоднозначности)."""
        if pack_id is not None:
            return (await self.session_revisions(session_id)).get(
                int(pack_id))
        revs = await self.session_revisions(session_id)
        if len(revs) == 1:
            return next(iter(revs.values()))
        return None

    async def repin_session_revision(self, session_id: UUID | str,
                                     pack_id: int, revision_id: int,
                                     *, actor_id: int | None = None
                                     ) -> int:
        """Admin rollback: переключить pin (session, pack) на другую
        ревизию того же pack_id. История playback/journal не удаляется."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                # Session advisory lock — контракт §7.7 (repin).
                # Сериализуется с start_round_playback: repin vs
                # round start не может разойтись.
                await _lock_session(conn, session_id)
                rev = await conn.fetchrow(
                    "SELECT pack_id FROM quiz_v2_revisions WHERE id=$1",
                    revision_id)
                if rev is None:
                    raise ValueError(f"revision_not_found:{revision_id}")
                if int(rev["pack_id"]) != int(pack_id):
                    raise ValueError("revision_pack_mismatch")
                # FOR UPDATE: repin сериализуется с start_round_playback
                # на той же строке quiz_sessions — concurrent repin vs
                # round start не может разойтись.
                sess = await conn.fetchrow(
                    "SELECT pack_ids FROM quiz_sessions WHERE id=$1 "
                    "FOR UPDATE",
                    str(session_id))
                if sess is None:
                    raise ValueError(f"session_not_found:{session_id}")
                pack_ids = sess["pack_ids"]
                if isinstance(pack_ids, str):
                    pack_ids = json.loads(pack_ids)
                if pack_ids and int(pack_id) not in {
                        int(p) for p in pack_ids}:
                    raise ValueError("pack_not_in_session")
                # Revision активного раунда immutable: repin запрещён,
                # пока у сессии есть playback в полёте либо раунд
                # question_open/closing. История при этом сохраняется.
                from services.quiz_time.v2.contracts import RevisionConflict
                active_pb = await conn.fetchval(
                    """
                    SELECT 1 FROM quiz_v2_playback
                    WHERE session_id=$1 AND phase_state = ANY($2::text[])
                    LIMIT 1
                    """,
                    str(session_id), list(_ACTIVE_PLAYBACK_STATES))
                active_round = await conn.fetchval(
                    """
                    SELECT 1 FROM quiz_rounds
                    WHERE session_id=$1 AND state = ANY($2::text[])
                    LIMIT 1
                    """,
                    str(session_id), list(_ACTIVE_ROUND_STATES))
                if active_pb or active_round:
                    raise RevisionConflict(
                        "active_round_revision_locked")
                # Незакрытые publish intents сессии — repin запрещён:
                # шаги в полёте привязаны к старой ревизии.
                open_intent = await conn.fetchval(
                    """
                    SELECT 1 FROM quiz_v2_publish_events
                    WHERE session_id=$1
                      AND state IN ('intent','sending','unknown')
                    LIMIT 1
                    """,
                    str(session_id))
                if open_intent:
                    raise RevisionConflict("unresolved_publishes")
                old = await conn.fetchval(
                    """
                    SELECT revision_id FROM quiz_v2_session_revisions
                    WHERE session_id=$1 AND pack_id=$2
                    """,
                    str(session_id), int(pack_id))
                await conn.execute(
                    """
                    INSERT INTO quiz_v2_session_revisions
                        (session_id, pack_id, revision_id, pinned_by)
                    VALUES ($1,$2,$3,$4)
                    ON CONFLICT (session_id, pack_id)
                    DO UPDATE SET revision_id=EXCLUDED.revision_id,
                                  pinned_by=EXCLUDED.pinned_by,
                                  pinned_at=now()
                    """,
                    str(session_id), int(pack_id), revision_id, actor_id)
                logger.info(
                    "quiz_v2 repin session=%s pack=%s rev=%s->%s actor=%s",
                    session_id, pack_id, old, revision_id, actor_id)
                return revision_id

    # ------------------------------------------------ publish journal

    async def record_publish(
        self, *, session_id: UUID | str, round_id: UUID | str,
        revision_id: int, question_key: str,
        phase_kind: str, step_index: int,
        idempotency_key: str,
        message_ids: list[int] | tuple[int, ...] | None = None,
    ) -> dict[str, Any]:
        """Зафиксировать durable per-step публикацию.

        Идемпотентно по (session_id, round_id, phase_kind, step_index):
        повторная запись того же шага возвращает существующую строку
        и НЕ перезаписывает message_ids (первый подтверждённый
        receipt — источник истины). Возвращает {row, created}."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                INSERT INTO quiz_v2_publish_journal
                    (session_id, round_id, revision_id, question_key,
                     phase_kind, step_index, idempotency_key, message_ids)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                ON CONFLICT (session_id, round_id, phase_kind, step_index)
                DO NOTHING
                RETURNING *
                """,
                str(session_id), str(round_id), revision_id, question_key,
                phase_kind, int(step_index), idempotency_key,
                json.dumps(list(message_ids or []), ensure_ascii=False))
            if row is not None:
                return {"row": _decode_row(row), "created": True}
            existing = await conn.fetchrow(
                """
                SELECT * FROM quiz_v2_publish_journal
                WHERE session_id=$1 AND round_id=$2
                  AND phase_kind=$3 AND step_index=$4
                """,
                str(session_id), str(round_id), phase_kind,
                int(step_index))
            return {"row": _decode_row(existing) if existing else None,
                    "created": False}

    async def list_publishes(self, session_id: UUID | str,
                             round_id: UUID | str | None = None
                             ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if round_id is not None:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_publish_journal
                    WHERE session_id=$1 AND round_id=$2
                    ORDER BY phase_kind, step_index, id
                    """,
                    str(session_id), str(round_id))
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_publish_journal
                    WHERE session_id=$1
                    ORDER BY round_id, phase_kind, step_index, id
                    """,
                    str(session_id))
            return _decode_rows(rows)

    # ------------------------------------------------------------ playback

    async def save_playback(
        self, *, session_id: UUID | str, round_id: UUID | str,
        revision_id: int, question_key: str = "",
        phase_index: int = 0, phase_kind: str = "question",
        phase_state: str = "pending",
        published_message_id: int | None = None,
        deadline_at: Any = None,
        idempotency_key: str = "",
        last_error: str = "",
        expected_states: tuple[str, ...] | list[str] | None = None,
        expected_generation: int | None = None,
    ) -> None:
        """Upsert прогресса playback. Идемпотентно по PK
        (session_id, round_id).

        Fencing (P0.5):
        - ``revision_id``/``question_key`` существующей строки
          immutable — попытка сменить → ``RevisionConflict``
          (rollback идёт через repin pin'а, не через перезапись
          исторических раундов).
        - ``expected_states`` — stale-worker fence: если текущее
          ``phase_state`` не входит в список, запись отклоняется
          (``RevisionConflict('stale_playback_write')``).
        - ``expected_generation`` — fencing по
          ``quiz_rounds.automod_generation``: устаревший worker
          (старая automod-генерация) не может перезаписать состояние
          нового поколения раунда."""
        from services.quiz_time.v2.contracts import RevisionConflict

        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                # §7.7: session → round advisory, затем row locks.
                await _lock_session(conn, session_id)
                await _lock_round(conn, round_id)
                existing = await conn.fetchrow(
                    """
                    SELECT revision_id, question_key, phase_state
                    FROM quiz_v2_playback
                    WHERE session_id=$1 AND round_id=$2
                    FOR UPDATE
                    """,
                    str(session_id), str(round_id))
                if existing is not None:
                    if int(existing["revision_id"]) != int(revision_id):
                        raise RevisionConflict(
                            "playback_revision_immutable:"
                            f"{existing['revision_id']}!={revision_id}")
                    old_q = str(existing["question_key"] or "")
                    if old_q and question_key and old_q != question_key:
                        raise RevisionConflict(
                            "playback_question_immutable:"
                            f"{old_q}!={question_key}")
                    if (expected_states is not None
                            and str(existing["phase_state"])
                            not in {str(s) for s in expected_states}):
                        raise RevisionConflict(
                            "stale_playback_write:"
                            f"{existing['phase_state']} not in "
                            f"{sorted(expected_states)}")
                if expected_generation is not None:
                    gen = await conn.fetchval(
                        "SELECT automod_generation FROM quiz_rounds "
                        "WHERE id=$1",
                        str(round_id))
                    if gen is not None and int(gen) != int(
                            expected_generation):
                        raise RevisionConflict(
                            "stale_generation:"
                            f"{gen}!={expected_generation}")
                await conn.execute(
                    """
                    INSERT INTO quiz_v2_playback
                        (session_id, round_id, revision_id, question_key,
                         phase_index, phase_kind, phase_state,
                         published_message_id, deadline_at,
                         idempotency_key, last_error)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                    ON CONFLICT (session_id, round_id) DO UPDATE SET
                        phase_index=EXCLUDED.phase_index,
                        phase_kind=EXCLUDED.phase_kind,
                        phase_state=EXCLUDED.phase_state,
                        published_message_id=COALESCE(
                            EXCLUDED.published_message_id,
                            quiz_v2_playback.published_message_id),
                        deadline_at=EXCLUDED.deadline_at,
                        idempotency_key=EXCLUDED.idempotency_key,
                        last_error=EXCLUDED.last_error,
                        updated_at=now()
                    """,
                    str(session_id), str(round_id), revision_id,
                    question_key,
                    int(phase_index), phase_kind, phase_state,
                    published_message_id, deadline_at,
                    idempotency_key, last_error,
                )

    async def start_round_playback(
        self, *, session_id: UUID | str, round_id: UUID | str,
        pack_id: int, revision_id: int, question_key: str = "",
        phase_kind: str = "question",
    ) -> dict[str, Any]:
        """Round-start fencing contract (P0.5): одна транзакция,
        сериализованная с ``repin_session_revision`` на строке
        ``quiz_sessions ... FOR UPDATE``.

        Проверки до первого publish-шага раунда:
        - сессия существует и не в терминальном состоянии;
        - раунд принадлежит сессии и не отменён;
        - ``pack_id`` есть в ``session.pack_ids`` ИЛИ уже закреплён
          в ``quiz_v2_session_revisions``;
        - pin (session, pack) существует и равен ``revision_id``
          (stale worker со старой ревизией отклоняется);
        - нет незакрытых publish intents сессии;
        - существующий playback раунда не противоречит
          revision/question_key (immutable).

        Возвращает playback-строку (созданную 'pending' или
        существующую — идемпотентный повторный start)."""
        from services.quiz_time.v2.contracts import RevisionConflict

        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                # §7.7: session advisory → round advisory → row locks.
                # Session-lock сериализует с repin/pin; round-lock —
                # с answer/close операциями других агентов.
                await _lock_session(conn, session_id)
                await _lock_round(conn, round_id)
                sess = await conn.fetchrow(
                    "SELECT state, pack_ids, guild_id, channel_id "
                    "FROM quiz_sessions WHERE id=$1 FOR UPDATE",
                    str(session_id))
                if sess is None:
                    raise RevisionConflict(
                        f"session_not_found:{session_id}")
                if str(sess["state"]) in ("finished", "cancelled",
                                          "failed"):
                    raise RevisionConflict(
                        f"session_closed:{sess['state']}")
                pack_ids = sess["pack_ids"]
                if isinstance(pack_ids, str):
                    pack_ids = json.loads(pack_ids)
                pinned = pack_ids and int(pack_id) in {
                    int(p) for p in pack_ids}
                pin_row = await conn.fetchrow(
                    """
                    SELECT revision_id FROM quiz_v2_session_revisions
                    WHERE session_id=$1 AND pack_id=$2
                    """,
                    str(session_id), int(pack_id))
                if pin_row is not None:
                    pinned = True
                    if int(pin_row["revision_id"]) != int(revision_id):
                        raise RevisionConflict(
                            "revision_pin_mismatch:"
                            f"{pin_row['revision_id']}!={revision_id}")
                if not pinned:
                    raise RevisionConflict("pack_not_in_session")
                if pin_row is None:
                    raise RevisionConflict("revision_not_pinned")
                # §12.5: один активный вопрос/раунд на канал —
                # persistence boundary. Конфликт = ДРУГАЯ живая
                # сессия в том же guild+channel с незавершённым раундом
                # или in-flight playback. Своя сессия не проверяется:
                # parallel group Agent 04 легально открывает несколько
                # раундов одной сессии до publish.
                channel_busy = await conn.fetchval(
                    """
                    SELECT 1 FROM quiz_sessions s
                    WHERE s.guild_id=$1 AND s.channel_id=$2
                      AND s.id <> $3::uuid
                      AND s.state NOT IN ('finished','cancelled',
                                          'failed')
                      AND (
                        EXISTS (
                          SELECT 1 FROM quiz_rounds r
                          WHERE r.session_id = s.id
                            AND r.state IN ('prepared','question_open',
                                            'closing','cleanup','result'))
                        OR EXISTS (
                          SELECT 1 FROM quiz_v2_playback pb
                          JOIN quiz_rounds r2 ON r2.id = pb.round_id
                          WHERE r2.session_id = s.id
                            AND pb.phase_state = ANY($4::text[]))
                      )
                    LIMIT 1
                    """,
                    int(sess["guild_id"]), int(sess["channel_id"]),
                    str(session_id), list(_ACTIVE_PLAYBACK_STATES))
                if channel_busy:
                    raise RevisionConflict("channel_busy")
                rnd = await conn.fetchrow(
                    """
                    SELECT state FROM quiz_rounds
                    WHERE id=$1 AND session_id=$2
                    """,
                    str(round_id), str(session_id))
                if rnd is None:
                    raise RevisionConflict(
                        f"round_not_in_session:{round_id}")
                if str(rnd["state"]) == "cancelled":
                    raise RevisionConflict("round_cancelled")
                open_intent = await conn.fetchval(
                    """
                    SELECT 1 FROM quiz_v2_publish_events
                    WHERE session_id=$1
                      AND state IN ('intent','sending','unknown')
                    LIMIT 1
                    """,
                    str(session_id))
                if open_intent:
                    raise RevisionConflict("unresolved_publishes")
                existing = await conn.fetchrow(
                    """
                    SELECT * FROM quiz_v2_playback
                    WHERE session_id=$1 AND round_id=$2
                    FOR UPDATE
                    """,
                    str(session_id), str(round_id))
                if existing is not None:
                    if int(existing["revision_id"]) != int(revision_id):
                        raise RevisionConflict(
                            "playback_revision_immutable")
                    old_q = str(existing["question_key"] or "")
                    if old_q and question_key and old_q != question_key:
                        raise RevisionConflict(
                            "playback_question_immutable")
                    return _decode_row(existing)
                row = await conn.fetchrow(
                    """
                    INSERT INTO quiz_v2_playback
                        (session_id, round_id, revision_id, question_key,
                         phase_kind, phase_state)
                    VALUES ($1,$2,$3,$4,$5,'pending')
                    RETURNING *
                    """,
                    str(session_id), str(round_id), revision_id,
                    question_key, phase_kind)
                return _decode_row(row)

    async def get_playback(self, session_id: UUID | str,
                           round_id: UUID | str
                           ) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                SELECT * FROM quiz_v2_playback
                WHERE session_id=$1 AND round_id=$2
                """,
                str(session_id), str(round_id))
            return _decode_row(row) if row else None

    async def playback_for_session(self, session_id: UUID | str
                                   ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT * FROM quiz_v2_playback
                WHERE session_id=$1 ORDER BY created_at
                """,
                str(session_id))
            return _decode_rows(rows)

    async def find_revision_by_digest(self, pack_id: int,
                                      source_digest: str
                                      ) -> dict[str, Any] | None:
        """Последняя (наибольший revision) ревизия для данного архива —
        «последняя обработанная ревизия» для reimport-оркестрации."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                SELECT * FROM quiz_v2_revisions
                WHERE pack_id=$1 AND source_digest=$2
                ORDER BY revision DESC LIMIT 1
                """,
                pack_id, source_digest)
            return _decode_row(row) if row else None

    # -------------------------------------- publish intents (Agent 06)
    #
    # Двухуровневый durable journal публикаций:
    #
    # - ``quiz_v2_publish_events`` — шаг (phase × step_seq): state machine
    #   ``intent → sending → published|failed|unknown|cancelled|partial``.
    #   exactly-once Discord delivery UNIQUE key НЕ даёт — её даёт
    #   протокол claim → per-message send → receipt.
    # - ``quiz_v2_publish_event_msgs`` — отдельные сообщения шага
    #   (PublishReceipt.messages[]): per-ordinal CAS, частичная
    #   публикация, поздние receipts как recovery evidence.
    # - ``quiz_v2_publish_journal`` (foundation) — подтверждённые
    #   receipts, first-receipt-wins; финальная фиксация шага пишет
    #   его в ТОЙ ЖЕ транзакции, что и event='published'.
    #
    # Протокол отправки (обязательный порядок):
    #   1. ``record_publish_intent`` — ДО любого Discord-вызова.
    #      Повтор с тем же idempotency_key валидирует payload_digest,
    #      session/round/phase/step/generation: mismatch →
    #      ``V2Error('publish_intent_conflict')``. ``should_send=True`` только для
    #      created / 'intent' / 'failed' (доказуемо неотправленное).
    #   2. ``mark_publish_sending`` — CAS-claim шага
    #      (intent|failed → sending). 'unknown'/'sending'/'published'/
    #      'cancelled'/'partial' claim отклоняет — blind resend
    #      запрещён, только ``reconcile_publish_event``.
    #   3. ``claim_publish_message`` — CAS-claim каждого ordinal
    #      (intent|failed → sending) внутри sending-шага.
    #   4. send → ``record_message_receipt`` / ``record_message_failure``.
    #      Когда все messages терминальны, состояние шага выводится
    #      автоматически; 'published' фиксируется транзакционно
    #      вместе с publish_journal.
    #
    # 'failed' ставится ТОЛЬКО для доказуемо неотправленного
    # (ambiguous=False либо msg ещё 'intent'); 'unknown' — когда send
    # мог состояться (таймаут/обрыв). Terminal: published, cancelled,
    # partial. 'cancelled' не открывается повторно: поздние receipts
    # сохраняются как evidence (msg.late=TRUE), шаг не реанимируется —
    # повторная публикация требует НОВОГО idempotency_key/generation.

    _EVENT_INFLIGHT = ("intent", "sending")
    _EVENT_DERIVABLE = ("intent", "sending", "failed", "unknown")
    _EVENT_TERMINAL = ("published", "cancelled", "partial")
    # Раунд/сессия в этих состояниях не принимает новые publish intents —
    # повторная активация отменённого раунда запрещена.
    _CLOSED_ROUND_STATES = ("cancelled",)
    _CLOSED_SESSION_STATES = ("finished", "cancelled", "failed")

    async def _get_publish_event(self, conn, idempotency_key: str,
                                 *, for_update: bool = False
                                 ) -> dict[str, Any] | None:
        row = await conn.fetchrow(
            "SELECT * FROM quiz_v2_publish_events WHERE idempotency_key=$1"
            + (" FOR UPDATE" if for_update else ""),
            idempotency_key)
        return _decode_row(row) if row else None

    async def _get_publish_msgs(self, conn, event_id: int
                                ) -> list[dict[str, Any]]:
        rows = await conn.fetch(
            "SELECT * FROM quiz_v2_publish_event_msgs "
            "WHERE event_id=$1 ORDER BY ordinal", int(event_id))
        return _decode_rows(rows)

    async def _event_with_msgs(self, conn, event: dict[str, Any]
                               ) -> dict[str, Any]:
        ev = dict(event)
        ev["messages"] = await self._get_publish_msgs(conn, ev["id"])
        return ev

    async def _derive_event_state(self, conn, event_id: int) -> str:
        """Вывести состояние шага из per-message строк. Вызывается в
        той же транзакции после изменения msgs; для terminal-событий
        не вызывается. Возвращает итоговый state."""
        ev = await conn.fetchrow(
            "SELECT state FROM quiz_v2_publish_events WHERE id=$1",
            int(event_id))
        cur = str(ev["state"])
        if cur not in self._EVENT_DERIVABLE:
            return cur
        c = await conn.fetchrow(
            """
            SELECT count(*) AS total,
                   count(*) FILTER (WHERE state='published') AS pub,
                   count(*) FILTER (WHERE state='unknown') AS unk,
                   count(*) FILTER (WHERE state='failed') AS fail,
                   count(*) FILTER (WHERE state='cancelled') AS canc,
                   count(*) FILTER (WHERE state IN ('intent','sending'))
                       AS open_
            FROM quiz_v2_publish_event_msgs WHERE event_id=$1
            """,
            int(event_id))
        total = int(c["total"] or 0)
        pub, unk = int(c["pub"] or 0), int(c["unk"] or 0)
        fail, open_ = int(c["fail"] or 0), int(c["open_"] or 0)
        if total == 0 or open_ > 0:
            return cur                      # ещё в полёте
        if pub == total:
            new_state = "published"
        elif unk > 0:
            new_state = "unknown"
        elif pub == 0 and fail == 0 and int(c["canc"] or 0) == total:
            new_state = "cancelled"
        elif pub == 0 and fail == total:
            new_state = "failed"
        else:
            new_state = "partial"
        if new_state == cur:
            return cur
        if new_state == "published":
            # Финальная фиксация шага — транзакционно: event +
            # publish_journal (first-receipt-wins) атомарно.
            msgs = await self._get_publish_msgs(conn, event_id)
            ids = [int(m["message_id"]) for m in msgs
                   if m["state"] == "published" and m["message_id"]]
            await conn.execute(
                """
                UPDATE quiz_v2_publish_events
                SET state='published',
                    message_id = COALESCE(
                        (SELECT min(message_id)
                         FROM quiz_v2_publish_event_msgs
                         WHERE event_id=$1 AND state='published'
                           AND message_id IS NOT NULL),
                        message_id),
                    updated_at=now()
                WHERE id=$1
                """,
                int(event_id))
            full = await conn.fetchrow(
                "SELECT * FROM quiz_v2_publish_events WHERE id=$1",
                int(event_id))
            if full is not None and full["revision_id"] is not None:
                await conn.execute(
                    """
                    INSERT INTO quiz_v2_publish_journal
                        (session_id, round_id, revision_id, question_key,
                         phase_kind, step_index, idempotency_key,
                         message_ids)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                    ON CONFLICT (session_id, round_id, phase_kind,
                                 step_index) DO NOTHING
                    """,
                    full["session_id"], full["round_id"],
                    full["revision_id"], full["question_key"],
                    full["phase_kind"], int(full["step_seq"]),
                    full["idempotency_key"],
                    json.dumps(ids, ensure_ascii=False))
            return "published"
        await conn.execute(
            """
            UPDATE quiz_v2_publish_events
            SET state=$2, updated_at=now() WHERE id=$1
            """,
            int(event_id), new_state)
        return new_state

    async def record_publish_intent(
        self, *, session_id: UUID | str, round_id: UUID | str,
        idempotency_key: str, question_key: str = "",
        phase_kind: str = "question", phase_index: int = 0,
        generation: int = 0, step_seq: int = 0,
        channel_id: int | None = None,
        revision_id: int | None = None,
        message_ordinals: list[int] | tuple[int, ...] | None = None,
        payload: dict[str, Any] | None = None,
        _tx_conn: Any | None = None,
    ) -> dict[str, Any]:
        """Записать publish intent шага ДО Discord-вызова.

        Идемпотентно по ``idempotency_key``: повтор валидирует
        идентичность (session/round/phase/step_seq/generation/
        payload_digest/revision_id/question_key) — mismatch →
        ``V2Error('publish_intent_conflict')``. ``should_send=True``
        только когда повторная отправка ДОКАЗУЕМО безопасна:
        created / state 'intent' (ещё не claimed) / 'failed'
        (доказуемо не отправлено). Отправка всё равно требует
        успешного ``mark_publish_sending`` — claim выигрывает ровно
        один worker."""
        from services.quiz_time.v2.contracts import V2Error

        ordinals = sorted({int(o) for o in (message_ordinals or [0])})
        digest = _payload_digest(payload)
        if _tx_conn is None:
            pool = await get_pool()
            async with pool.acquire() as _conn:
                await self._ensure_ddl(_conn)
                async with _conn.transaction():
                    return await self.record_publish_intent(
                        session_id=session_id, round_id=round_id,
                        idempotency_key=idempotency_key,
                        question_key=question_key,
                        phase_kind=phase_kind,
                        phase_index=phase_index,
                        generation=generation, step_seq=step_seq,
                        channel_id=channel_id, revision_id=revision_id,
                        message_ordinals=message_ordinals,
                        payload=payload, _tx_conn=_conn)
        conn = _tx_conn
        await self._ensure_ddl(conn)
        if True:  # caller may own tx; body indent preserved
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    INSERT INTO quiz_v2_publish_events
                        (session_id, round_id, step_seq, question_key,
                         phase_kind, phase_index, generation, revision_id,
                         idempotency_key, state, channel_id,
                         payload_digest, detail)
                    VALUES ($1,$2::uuid,$3,$4,$5,$6,$7,$8,$9,'intent',
                            $10,$11,$12)
                    ON CONFLICT (idempotency_key) DO NOTHING
                    RETURNING *
                    """,
                    str(session_id), str(round_id), int(step_seq),
                    question_key, phase_kind, int(phase_index),
                    int(generation),
                    int(revision_id) if revision_id is not None else None,
                    idempotency_key, channel_id, digest,
                    json.dumps(payload or {}, ensure_ascii=False))
                if row is not None:
                    # Новый intent: раунд/сессия не должны быть закрыты —
                    # повторная активация отменённого раунда запрещена.
                    ctx = await conn.fetchrow(
                        """
                        SELECT r.state AS rstate, s.state AS sstate
                        FROM quiz_rounds r
                        JOIN quiz_sessions s ON s.id = r.session_id
                        WHERE r.id = $1::uuid
                        """,
                        str(round_id))
                    if ctx is not None:
                        if str(ctx["rstate"]) in self._CLOSED_ROUND_STATES:
                            raise V2Error(
                                "round_closed",
                                f"{round_id}:{ctx['rstate']}")
                        if str(ctx["sstate"]) in self._CLOSED_SESSION_STATES:
                            raise V2Error(
                                "session_closed",
                                f"{session_id}:{ctx['sstate']}")
                    ev_id = int(row["id"])
                    for o in ordinals:
                        await conn.execute(
                            """
                            INSERT INTO quiz_v2_publish_event_msgs
                                (event_id, ordinal, state)
                            VALUES ($1,$2,'intent')
                            ON CONFLICT (event_id, ordinal) DO NOTHING
                            """,
                            ev_id, o)
                    ev = await self._event_with_msgs(conn, _decode_row(row))
                    return {"event": ev, "created": True,
                            "should_send": True,
                            "state": "intent"}
                existing = await self._get_publish_event(
                    conn, idempotency_key)
                if existing is None:
                    raise RuntimeError(
                        f"publish_event_vanished:{idempotency_key}")
                # Валидация повторного использования ключа: любое
                # расхождение идентичности — конфликт, а не silent reuse.
                mism = []
                if str(existing["session_id"]) != str(session_id):
                    mism.append("session_id")
                if str(existing["round_id"]) != str(round_id):
                    mism.append("round_id")
                if int(existing["step_seq"]) != int(step_seq):
                    mism.append("step_seq")
                if str(existing["question_key"] or "") != question_key:
                    mism.append("question_key")
                if str(existing["phase_kind"]) != phase_kind:
                    mism.append("phase_kind")
                if int(existing["phase_index"]) != int(phase_index):
                    mism.append("phase_index")
                if int(existing["generation"]) != int(generation):
                    mism.append("generation")
                if str(existing["payload_digest"] or "") != digest:
                    mism.append("payload_digest")
                ex_rev = existing["revision_id"]
                new_rev = (int(revision_id)
                           if revision_id is not None else None)
                if (ex_rev is None) != (new_rev is None) or (
                        ex_rev is not None
                        and int(ex_rev) != int(new_rev)):
                    mism.append("revision_id")
                if mism:
                    raise V2Error(
                        "publish_intent_conflict",
                        f"{idempotency_key}:{','.join(mism)}")
                # Досоздать msg-строки, если intent записан раньше
                # без полного списка ordinal'ов.
                have = {int(m["ordinal"]) for m in
                        await self._get_publish_msgs(conn, existing["id"])}
                for o in ordinals:
                    if o not in have:
                        await conn.execute(
                            """
                            INSERT INTO quiz_v2_publish_event_msgs
                                (event_id, ordinal, state)
                            VALUES ($1,$2,'intent')
                            ON CONFLICT (event_id, ordinal) DO NOTHING
                            """,
                            int(existing["id"]), o)
                ev = await self._event_with_msgs(conn, existing)
                return {"event": ev, "created": False,
                        "should_send": ev["state"] in
                        ("intent", "failed"),
                        "state": ev["state"]}

    async def publish_event(self, idempotency_key: str
                            ) -> dict[str, Any] | None:
        """Событие шага + per-message строки (``event['messages']``)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                ev = await self._get_publish_event(conn, idempotency_key)
                if ev is None:
                    return None
                return await self._event_with_msgs(conn, ev)

    async def publish_event_messages(self, idempotency_key: str
                                     ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            ev = await self._get_publish_event(conn, idempotency_key)
            if ev is None:
                return []
            return await self._get_publish_msgs(conn, ev["id"])

    async def mark_publish_sending(self, idempotency_key: str, *,
                                   generation: int | None = None,
                                   _tx_conn: Any | None = None
                                   ) -> dict[str, Any] | None:
        """Claim шага: ``intent|failed → sending``. Возвращает строку
        только победившему worker'у — единственный, кто может начать
        отправку. ``failed`` claim'ится, т.к. 'failed' ставится
        исключительно для доказуемо неотправленного события.
        ``generation`` — fencing: stale worker с чужой генерацией
        получает None. ``_tx_conn`` — compose inside caller tx."""
        if _tx_conn is None:
            pool = await get_pool()
            async with pool.acquire() as _conn:
                await self._ensure_ddl(_conn)
                async with _conn.transaction():
                    return await self.mark_publish_sending(
                        idempotency_key, generation=generation,
                        _tx_conn=_conn)
        conn = _tx_conn
        await self._ensure_ddl(conn)
        if True:  # caller may own tx; keep nested savepoint
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    UPDATE quiz_v2_publish_events
                    SET state='sending', attempts=attempts+1,
                        updated_at=now()
                    WHERE idempotency_key=$1
                      AND state IN ('intent','failed')
                      AND ($2::int IS NULL OR generation=$2)
                    RETURNING *
                    """,
                    idempotency_key, generation)
                return _decode_row(row) if row else None

    async def claim_publish_message(self, idempotency_key: str,
                                    ordinal: int, *,
                                    generation: int | None = None
                                    ) -> dict[str, Any] | None:
        """Claim конкретного сообщения внутри sending-шага:
        msg ``intent|failed → sending``. Шаг должен быть 'sending' —
        per-message send без claim шага невозможен."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                UPDATE quiz_v2_publish_event_msgs m
                SET state='sending', attempts=m.attempts+1,
                    updated_at=now()
                FROM quiz_v2_publish_events e
                WHERE m.event_id = e.id
                  AND e.idempotency_key = $1
                  AND m.ordinal = $2
                  AND m.state IN ('intent','failed')
                  AND e.state = 'sending'
                  AND ($3::int IS NULL OR e.generation = $3)
                RETURNING m.*
                """,
                idempotency_key, int(ordinal), generation)
            return _decode_row(row) if row else None

    async def _msg_receipt_tx(self, conn, event: dict[str, Any],
                             ordinal: int, message_id: int,
                             channel_id: int | None) -> dict[str, Any]:
        """Зафиксировать receipt одного сообщения в уже открытой
        транзакции. Возвращает {'message':..., 'late':..., 'finalized':...}."""
        from services.quiz_time.v2.contracts import V2Error

        msg = await conn.fetchrow(
            "SELECT * FROM quiz_v2_publish_event_msgs "
            "WHERE event_id=$1 AND ordinal=$2 FOR UPDATE",
            int(event["id"]), int(ordinal))
        if msg is None:
            raise V2Error("unknown_msg_ordinal",
                          f"{event['id']}:{ordinal}")
        prev_state = str(msg["state"])
        if prev_state == "published":
            # Duplicate callback: first receipt wins, message_id не
            # перезаписывается.
            if (msg["message_id"] is not None
                    and int(msg["message_id"]) != int(message_id)):
                raise V2Error(
                    "receipt_conflict",
                    f"{event['id']}:{ordinal}:"
                    f"{msg['message_id']}!={message_id}")
            return {"message": _decode_row(msg), "late": False,
                    "finalized": False, "duplicate": True}
        # Актуальное состояние события из БД (в batch-вызовах event
        # мог уже стать terminal после предыдущего receipt).
        ev_now = await conn.fetchval(
            "SELECT state FROM quiz_v2_publish_events WHERE id=$1",
            int(event["id"]))
        ev_terminal = str(ev_now) in self._EVENT_TERMINAL
        # late = receipt пришёл после terminal-события либо для msg,
        # которая не была в полёте (intent/failed/cancelled) —
        # сохранён как evidence, но шаг не «открывается» заново.
        late = bool(ev_terminal or prev_state in
                    ("intent", "failed", "cancelled"))
        row = await conn.fetchrow(
            """
            UPDATE quiz_v2_publish_event_msgs
            SET state='published', message_id=$3,
                channel_id=COALESCE($4, channel_id),
                late = late OR $5,
                updated_at=now()
            WHERE event_id=$1 AND ordinal=$2
            RETURNING *
            """,
            int(event["id"]), int(ordinal), int(message_id),
            channel_id, late)
        finalized = False
        if str(ev_now) in self._EVENT_DERIVABLE:
            new_state = await self._derive_event_state(
                conn, int(event["id"]))
            finalized = new_state == "published"
        return {"message": _decode_row(row), "late": late,
                "finalized": finalized, "duplicate": False}

    async def record_message_receipt(
        self, idempotency_key: str, ordinal: int, *,
        message_id: int, channel_id: int | None = None,
        generation: int | None = None,
    ) -> dict[str, Any] | None:
        """Receipt одного Discord-сообщения шага.

        - msg 'sending' → 'published' (нормальный путь);
          'unknown' → 'published' (разрешение неоднозначности);
          'intent'/'failed'/'cancelled' → 'published' + ``late=True``
          (evidence, шаг не реанимируется);
        - событие terminal → msg обновляется как evidence,
          event.state НЕ меняется (завершённый раунд не открывается);
        - ``generation`` — fencing против stale worker.
        Когда все msgs шага published — event→'published' и
        publish_journal пишутся в этой же транзакции."""
        from services.quiz_time.v2.contracts import RevisionConflict

        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                ev = await self._get_publish_event(
                    conn, idempotency_key, for_update=True)
                if ev is None:
                    return None
                if (generation is not None
                        and int(ev["generation"]) != int(generation)):
                    raise RevisionConflict("stale_generation")
                res = await self._msg_receipt_tx(
                    conn, ev, ordinal, message_id, channel_id)
                ev2 = await self._get_publish_event(
                    conn, idempotency_key)
                return {"event": await self._event_with_msgs(conn, ev2),
                        **res}

    async def record_publish_receipts(
        self, idempotency_key: str, messages: list[dict[str, Any]], *,
        generation: int | None = None,
        _tx_conn: Any | None = None,
    ) -> dict[str, Any] | None:
        """Пакетное receipt всех сообщений шага одной транзакцией —
        финальная фиксация атомарна даже при частичном списке.
        ``_tx_conn`` — compose inside caller tx (Agent 09 confirm)."""
        if _tx_conn is None:
            pool = await get_pool()
            async with pool.acquire() as _conn:
                await self._ensure_ddl(_conn)
                async with _conn.transaction():
                    return await self.record_publish_receipts(
                        idempotency_key, messages,
                        generation=generation, _tx_conn=_conn)
        conn = _tx_conn
        await self._ensure_ddl(conn)
        if True:  # caller may own tx; keep body indent
            async with conn.transaction():
                ev = await self._get_publish_event(
                    conn, idempotency_key, for_update=True)
                if ev is None:
                    return None
                if (generation is not None
                        and int(ev["generation"]) != int(generation)):
                    from services.quiz_time.v2.contracts import RevisionConflict
                    raise RevisionConflict("stale_generation")
                results = []
                for m in messages:
                    results.append(await self._msg_receipt_tx(
                        conn, ev, int(m.get("ordinal", 0)),
                        int(m["message_id"]),
                        m.get("channel_id")))
                ev2 = await self._get_publish_event(
                    conn, idempotency_key)
                return {"event": await self._event_with_msgs(conn, ev2),
                        "results": results}

    async def record_publish_receipt(
        self, idempotency_key: str, *, channel_id: int | None = None,
        message_id: int | None = None, ordinal: int = 0,
        generation: int | None = None,
    ) -> dict[str, Any] | None:
        """Back-compat single-message receipt → msg ``ordinal``.
        ``message_id`` обязателен: published без receipt-proof
        запрещён (P0.2)."""
        if message_id is None:
            from services.quiz_time.v2.contracts import V2Error
            raise V2Error("receipt_requires_message_id", idempotency_key)
        return await self.record_message_receipt(
            idempotency_key, ordinal, message_id=message_id,
            channel_id=channel_id, generation=generation)

    async def _msg_failure_tx(self, conn, event: dict[str, Any],
                              ordinal: int, error: str,
                              ambiguous: bool) -> dict[str, Any]:
        msg = await conn.fetchrow(
            "SELECT * FROM quiz_v2_publish_event_msgs "
            "WHERE event_id=$1 AND ordinal=$2 FOR UPDATE",
            int(event["id"]), int(ordinal))
        if msg is None:
            return {"message": None}
        prev = str(msg["state"])
        if prev in ("published", "cancelled"):
            return {"message": _decode_row(msg), "changed": False}
        # 'intent' — send доказуемо не начинался → всегда 'failed'
        # (retryable); 'failed' — уже доказуемо не отправлено, ambiguous
        # failure не должен блокировать retryом до 'unknown';
        # 'sending'/'unknown' → ambiguous? 'unknown' : 'failed'.
        if prev in ("intent", "failed"):
            new_state = "failed"
        elif ambiguous:
            new_state = "unknown"
        else:
            new_state = "failed"
        row = await conn.fetchrow(
            """
            UPDATE quiz_v2_publish_event_msgs
            SET state=$3, last_error=$4, updated_at=now()
            WHERE event_id=$1 AND ordinal=$2
            RETURNING *
            """,
            int(event["id"]), int(ordinal), new_state,
            (error or "")[:500])
        if str(event["state"]) in self._EVENT_DERIVABLE:
            await self._derive_event_state(conn, int(event["id"]))
        return {"message": _decode_row(row), "changed": True}

    async def record_message_failure(
        self, idempotency_key: str, ordinal: int, error: str, *,
        ambiguous: bool = True, generation: int | None = None,
    ) -> dict[str, Any] | None:
        """Зафиксировать неудачу одного сообщения. ``ambiguous=True``
        (таймаут/обрыв — send мог состояться) → 'unknown', только
        reconcile; ``ambiguous=False`` (доказуемо до send) → 'failed',
        безопасный retry."""
        from services.quiz_time.v2.contracts import RevisionConflict

        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                ev = await self._get_publish_event(
                    conn, idempotency_key, for_update=True)
                if ev is None:
                    return None
                if (generation is not None
                        and int(ev["generation"]) != int(generation)):
                    raise RevisionConflict("stale_generation")
                res = await self._msg_failure_tx(
                    conn, ev, ordinal, error, ambiguous)
                ev2 = await self._get_publish_event(
                    conn, idempotency_key)
                return {"event": await self._event_with_msgs(conn, ev2),
                        **res}

    async def record_publish_failure(
        self, idempotency_key: str, error: str, *,
        ambiguous: bool = True, generation: int | None = None,
        _tx_conn: Any | None = None,
    ) -> dict[str, Any] | None:
        """Шаг-уровневая неудача: применяется ко всем незавершённым
        сообщениям, затем состояние шага выводится из msgs
        (``_derive_event_state``). 'published'/'cancelled'/'partial'
        не трогаются. ``_tx_conn`` — compose inside caller tx."""
        from services.quiz_time.v2.contracts import RevisionConflict

        if _tx_conn is None:
            pool = await get_pool()
            async with pool.acquire() as _conn:
                await self._ensure_ddl(_conn)
                async with _conn.transaction():
                    return await self.record_publish_failure(
                        idempotency_key, error, ambiguous=ambiguous,
                        generation=generation, _tx_conn=_conn)
        conn = _tx_conn
        await self._ensure_ddl(conn)
        if True:  # caller may own tx; keep body indent
            async with conn.transaction():
                ev = await self._get_publish_event(
                    conn, idempotency_key, for_update=True)
                if ev is None:
                    return None
                if (generation is not None
                        and int(ev["generation"]) != int(generation)):
                    raise RevisionConflict("stale_generation")
                if str(ev["state"]) in self._EVENT_DERIVABLE:
                    msgs = await self._get_publish_msgs(
                        conn, int(ev["id"]))
                    for m in msgs:
                        if str(m["state"]) in ("published", "cancelled"):
                            continue
                        await self._msg_failure_tx(
                            conn, ev, int(m["ordinal"]), error,
                            ambiguous)
                    await self._derive_event_state(conn, int(ev["id"]))
                ev2 = await self._get_publish_event(
                    conn, idempotency_key)
                return await self._event_with_msgs(conn, ev2)

    async def reconcile_publish_event(
        self, idempotency_key: str, *, state: str,
        message_id: int | None = None,
        channel_id: int | None = None,
        error: str = "",
        evidence: dict[str, Any] | None = None,
        generation: int | None = None,
    ) -> dict[str, Any] | None:
        """Reconciliation 'unknown'/'sending'/'intent'/'failed' после
        проверки факта в Discord.

        - ``state='published'`` ТРЕБУЕТ ``evidence`` с фактическими
          message ids (``{"messages":[{"ordinal":N,"message_id":M}]}``
          или ``{"message_ids":[...]}`` по ordinal-порядку
          неpublished msgs) — без доказательства отклоняется.
        - ``'failed'`` — все незавершённые msgs → 'failed';
        - ``'cancelled'`` — незавершённые msgs → 'cancelled';
          при наличии published msgs шаг → 'partial';
        - ``'partial'`` — терминал с частичной публикацией.
        Terminal-события (published/cancelled/partial) НЕ имеют
        исходящих переходов: cancelled → published запрещён —
        повторная публикация только с новым idempotency_key.
        ``generation`` — fencing."""
        from services.quiz_time.v2.contracts import RevisionConflict, V2Error

        if state not in ("published", "failed", "cancelled", "partial"):
            raise ValueError(f"bad_reconcile_state:{state}")
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                ev = await self._get_publish_event(
                    conn, idempotency_key, for_update=True)
                if ev is None:
                    return None
                if str(ev["state"]) in self._EVENT_TERMINAL:
                    return None      # terminal: переходов нет
                if (generation is not None
                        and int(ev["generation"]) != int(generation)):
                    raise RevisionConflict("stale_generation")
                msgs = await self._get_publish_msgs(conn, int(ev["id"]))
                detail = dict(ev.get("detail") or {})
                detail["reconcile"] = {
                    "state": state, "evidence": evidence or {},
                    "error": (error or "")[:500]}
                if state == "published":
                    ev_msgs = (evidence or {}).get("messages") or []
                    flat_ids = (evidence or {}).get("message_ids") or []
                    if message_id is not None:
                        ev_msgs = list(ev_msgs) + [{
                            "ordinal": 0, "message_id": message_id}]
                    if not ev_msgs and not flat_ids:
                        raise V2Error(
                            "reconcile_requires_evidence",
                            idempotency_key)
                    open_msgs = [m for m in msgs
                                 if str(m["state"]) != "published"]
                    if flat_ids and not ev_msgs:
                        ev_msgs = [
                            {"ordinal": int(m["ordinal"]),
                             "message_id": int(mid)}
                            for m, mid in zip(open_msgs, flat_ids)]
                    by_ord = {int(m["ordinal"]): m for m in msgs}
                    for em in ev_msgs:
                        o = int(em.get("ordinal", 0))
                        mid = em.get("message_id")
                        if mid is None or o not in by_ord:
                            continue
                        await self._msg_receipt_tx(
                            conn, ev, o, int(mid),
                            em.get("channel_id") or channel_id)
                    await self._derive_event_state(conn, int(ev["id"]))
                else:
                    target = ("cancelled" if state == "cancelled"
                              else "failed" if state == "failed"
                              else "cancelled")
                    for m in msgs:
                        # published/failed/cancelled — уже зафиксированный
                        # исход, сохраняем как evidence без перезаписи.
                        if str(m["state"]) in (
                                "published", "cancelled", "failed"):
                            continue
                        await conn.execute(
                            """
                            UPDATE quiz_v2_publish_event_msgs
                            SET state=$3, last_error=$4, updated_at=now()
                            WHERE event_id=$1 AND ordinal=$2
                            """,
                            int(ev["id"]), int(m["ordinal"]), target,
                            (error or "")[:500])
                    if state == "partial":
                        await conn.execute(
                            "UPDATE quiz_v2_publish_events "
                            "SET state='partial', detail=$2, "
                            "last_error=$3, updated_at=now() WHERE id=$1",
                            int(ev["id"]),
                            json.dumps(detail, ensure_ascii=False),
                            (error or "")[:500])
                    else:
                        # cancelled: published msgs есть → partial.
                        has_pub = any(
                            str(m["state"]) == "published" for m in msgs)
                        final = ("partial" if (state == "cancelled"
                                               and has_pub)
                                 else state)
                        await conn.execute(
                            "UPDATE quiz_v2_publish_events "
                            "SET state=$2, detail=$3, last_error=$4, "
                            "updated_at=now() WHERE id=$1",
                            int(ev["id"]), final,
                            json.dumps(detail, ensure_ascii=False),
                            (error or "")[:500])
                ev2 = await self._get_publish_event(
                    conn, idempotency_key)
                return await self._event_with_msgs(conn, ev2)

    async def cancel_publish_event(self, idempotency_key: str,
                                   reason: str = ""
                                   ) -> dict[str, Any] | None:
        """Отменить шаг: незавершённые msgs → 'cancelled'; при частичной
        публикации шаг → 'partial' (evidence сохраняется). Terminal
        события не трогаются; поздние receipts лягут как ``late``."""
        return await self.reconcile_publish_event(
            idempotency_key, state="cancelled", error=reason)

    async def list_publish_events(self, session_id: UUID | str,
                                  round_id: UUID | str | None = None
                                  ) -> list[dict[str, Any]]:
        """Журнал publish intents/receipts шагов сессии (или раунда)
        в порядке записи. ``event['messages']`` не заполняется —
        для per-message деталей используйте ``publish_event``."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if round_id is not None:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_publish_events
                    WHERE session_id=$1 AND round_id=$2
                    ORDER BY id
                    """,
                    str(session_id), str(round_id))
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_publish_events
                    WHERE session_id=$1 ORDER BY id
                    """,
                    str(session_id))
            return _decode_rows(rows)

    async def unresolved_publishes(
        self, *, older_than_seconds: int | None = None,
        limit: int = 200,
        session_id: UUID | str | None = None,
        round_id: UUID | str | None = None,
    ) -> list[dict[str, Any]]:
        """Recovery после рестарта: шаги без подтверждённого исхода.

        'intent' — send не начинался (безопасный retry через
        ``mark_publish_sending``); 'sending'/'unknown' — исход
        неизвестен, только ``reconcile_publish_event`` /
        ``record_message_receipt``. 'failed'/'partial'/terminal —
        не unresolved."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            clauses = ["state IN ('intent','sending','unknown')"]
            args: list[Any] = []
            if session_id is not None:
                args.append(str(session_id))
                clauses.append(f"session_id=${len(args)}")
            if round_id is not None:
                args.append(str(round_id))
                clauses.append(f"round_id=${len(args)}::uuid")
            if older_than_seconds is not None:
                args.append(str(int(older_than_seconds)))
                clauses.append(
                    f"updated_at < now() - (${len(args)} || ' seconds')"
                    "::interval")
            args.append(int(limit))
            rows = await conn.fetch(
                f"""
                SELECT * FROM quiz_v2_publish_events
                WHERE {' AND '.join(clauses)}
                ORDER BY id LIMIT ${len(args)}
                """,
                *args)
            return _decode_rows(rows)


def _payload_digest(payload: dict[str, Any] | None) -> str:
    """Стабильный digest publish payload — для reconciliation
    (сравнить, ЧТО именно должно было быть отправлено)."""
    if not payload:
        return ""
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True,
                   default=str).encode("utf-8")).hexdigest()
