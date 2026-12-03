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

import hashlib
import json
import logging
from typing import Any
from uuid import UUID

from storage.db import get_pool

logger = logging.getLogger(__name__)

# Состояния playback/раунда, означающие «раунд в полёте»: repin ревизии
# активного раунда запрещён (RevisionConflict).
_ACTIVE_PLAYBACK_STATES = ("pending", "publishing", "published")
_ACTIVE_ROUND_STATES = ("question_open", "closing")

_JSONB_KEYS = frozenset({
    "ir", "asset_manifest", "compat_reasons", "issues", "message_ids",
    "detail",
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
DROP INDEX IF EXISTS quiz_v2_revisions_digest_idx;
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
    mime TEXT NOT NULL DEFAULT '',
    size BIGINT NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',  -- pending|stored|missing|rejected
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (revision_id, asset_key)
);
CREATE INDEX IF NOT EXISTS quiz_v2_assets_status_idx
    ON quiz_v2_assets (revision_id, status);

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
    idempotency_key TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'intent',
    -- intent|sending|published|failed|unknown|cancelled
    channel_id BIGINT,
    message_id BIGINT,
    payload_digest TEXT NOT NULL DEFAULT '',
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (idempotency_key)
);
CREATE INDEX IF NOT EXISTS quiz_v2_publish_events_round_idx
    ON quiz_v2_publish_events (session_id, round_id, step_seq, id);
CREATE INDEX IF NOT EXISTS quiz_v2_publish_events_state_idx
    ON quiz_v2_publish_events (state, updated_at)
    WHERE state IN ('intent', 'sending', 'unknown');
"""


class QuizTimeV2Store:
    """Store V2-слоя. Все multi-write операции — в одной транзакции."""

    def __init__(self) -> None:
        self._ddl_done = False

    async def _ensure_ddl(self, conn) -> None:
        if not self._ddl_done:
            await conn.execute(V2_DDL)
            self._ddl_done = True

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
                         created_by)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                    RETURNING *
                    """,
                    pack_id, int(nxt), source_format, source_digest,
                    parser_version, ir_schema_version,
                    json.dumps(ir, ensure_ascii=False),
                    json.dumps(asset_manifest or [], ensure_ascii=False),
                    compat_status,
                    json.dumps(compat_reasons or [], ensure_ascii=False),
                    created_by,
                )
                revision_id = int(row["id"])
                for a in asset_manifest or []:
                    await conn.execute(
                        """
                        INSERT INTO quiz_v2_assets
                            (revision_id, asset_key, kind, source_ref,
                             archive_path, storage_path, mime, size,
                             sha256, status)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                        ON CONFLICT (revision_id, asset_key) DO NOTHING
                        """,
                        revision_id,
                        str(a.get("key") or ""),
                        str(a.get("kind") or "image"),
                        str(a.get("source_ref") or ""),
                        str(a.get("archive_path") or ""),
                        str(a.get("storage_path") or ""),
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
                       compat_status, created_by, created_at
                FROM quiz_v2_revisions WHERE pack_id=$1
                ORDER BY revision DESC
                """,
                pack_id)
            return _decode_rows(rows)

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
                rev = await conn.fetchrow(
                    "SELECT pack_id FROM quiz_v2_revisions WHERE id=$1",
                    revision_id)
                if rev is None:
                    raise ValueError(f"revision_not_found:{revision_id}")
                if int(rev["pack_id"]) != int(pack_id):
                    raise ValueError("revision_pack_mismatch")
                sess = await conn.fetchrow(
                    "SELECT pack_ids FROM quiz_sessions WHERE id=$1",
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
    ) -> None:
        """Upsert прогресса playback. Идемпотентно по PK
        (session_id, round_id): повторная публикация того же шага
        перезаписывает состояние, не создавая дублей."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                """
                INSERT INTO quiz_v2_playback
                    (session_id, round_id, revision_id, question_key,
                     phase_index, phase_kind, phase_state,
                     published_message_id, deadline_at,
                     idempotency_key, last_error)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                ON CONFLICT (session_id, round_id) DO UPDATE SET
                    revision_id=EXCLUDED.revision_id,
                    question_key=EXCLUDED.question_key,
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
                str(session_id), str(round_id), revision_id, question_key,
                int(phase_index), phase_kind, phase_state,
                published_message_id, deadline_at,
                idempotency_key, last_error,
            )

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
    # ``quiz_v2_publish_journal`` (foundation) — журнал подтверждённых
    # receipts, first-receipt-wins. ``quiz_v2_publish_events`` — журнал
    # НАМЕРЕНИЙ отправки с state machine, закрывающий окно «сообщение
    # ушло в Discord, receipt не записан»:
    #
    # - ``record_publish_intent`` ДО ``channel.send``: created=True →
    #   ``should_send=True``; повтор с тем же idempotency_key →
    #   ``should_send=False`` (вернётся существующее событие) —
    #   повторной отправки не будет.
    # - ``mark_publish_sending`` — claim intent→sending; только один
    #   worker может начать отправку.
    # - ``record_publish_receipt`` — published + message_id.
    # - ``record_publish_failure(ambiguous=True)`` → 'unknown':
    #   сообщение МОГЛО уйти — автоповтор запрещён, только
    #   ``reconcile_publish_event``.
    # - ``unresolved_publishes`` — recovery после рестарта:
    #   'intent' — send не начинался (безопасный retry через
    #   mark_sending); 'sending'/'unknown' — исход неизвестен,
    #   только reconcile.

    async def record_publish_intent(
        self, *, session_id: UUID | str, round_id: UUID | str,
        idempotency_key: str, question_key: str = "",
        phase_kind: str = "question", phase_index: int = 0,
        generation: int = 0, step_seq: int = 0,
        channel_id: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Записать publish intent. Идемпотентно по
        ``idempotency_key``: повтор возвращает существующее событие
        с ``created=False`` и ``should_send`` по состоянию —
        'failed' (доказуемо до отправки) → True, иначе False."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                INSERT INTO quiz_v2_publish_events
                    (session_id, round_id, step_seq, question_key,
                     phase_kind, phase_index, generation, idempotency_key,
                     state, channel_id, payload_digest, detail)
                VALUES ($1,$2::uuid,$3,$4,$5,$6,$7,$8,'intent',
                        $9,$10,$11)
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING *
                """,
                str(session_id), str(round_id), int(step_seq),
                question_key, phase_kind, int(phase_index),
                int(generation), idempotency_key, channel_id,
                _payload_digest(payload),
                json.dumps(payload or {}, ensure_ascii=False))
            if row is not None:
                return {"event": _decode_row(row), "created": True,
                        "should_send": True}
            existing = await conn.fetchrow(
                "SELECT * FROM quiz_v2_publish_events "
                "WHERE idempotency_key=$1", idempotency_key)
            if existing is None:
                raise RuntimeError(
                    f"publish_event_vanished:{idempotency_key}")
            ev = _decode_row(existing)
            return {"event": ev, "created": False,
                    "should_send": ev["state"] == "failed"}

    async def publish_event(self, idempotency_key: str
                            ) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "SELECT * FROM quiz_v2_publish_events "
                "WHERE idempotency_key=$1", idempotency_key)
            return _decode_row(row) if row else None

    async def mark_publish_sending(self, idempotency_key: str
                                   ) -> dict[str, Any] | None:
        """Claim: intent → sending. Возвращает строку только если
        событие было в 'intent' — единственный worker может начать
        отправку. None — уже claimed/published/failed."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                UPDATE quiz_v2_publish_events
                SET state='sending', attempts=attempts+1,
                    updated_at=now()
                WHERE idempotency_key=$1 AND state='intent'
                RETURNING *
                """,
                idempotency_key)
            return _decode_row(row) if row else None

    async def record_publish_receipt(
        self, idempotency_key: str, *, channel_id: int | None = None,
        message_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Подтверждение публикации (PublishReceipt). Идемпотентно:
        повторный receipt возвращает событие без перезаписи."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                UPDATE quiz_v2_publish_events
                SET state='published',
                    channel_id=COALESCE($2, channel_id),
                    message_id=COALESCE($3, message_id),
                    updated_at=now()
                WHERE idempotency_key=$1 AND state<>'published'
                RETURNING *
                """,
                idempotency_key, channel_id, message_id)
            if row is not None:
                return _decode_row(row)
            return await self.publish_event(idempotency_key)

    async def record_publish_failure(
        self, idempotency_key: str, error: str, *,
        ambiguous: bool = True,
    ) -> dict[str, Any] | None:
        """Зафиксировать неудачу publish.

        ``ambiguous=True`` (таймаут/обрыв после возможной отправки) →
        state 'unknown': сообщение МОГЛО уйти — повторная отправка
        запрещена до reconcile. ``ambiguous=False`` (доказуемо ошибка
        до send) → 'failed': безопасный retry тем же idempotency_key."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                UPDATE quiz_v2_publish_events
                SET state=$2, last_error=$3, updated_at=now()
                WHERE idempotency_key=$1 AND state<>'published'
                RETURNING *
                """,
                idempotency_key,
                "unknown" if ambiguous else "failed",
                (error or "")[:500])
            return _decode_row(row) if row else None

    async def reconcile_publish_event(
        self, idempotency_key: str, *, state: str,
        message_id: int | None = None,
        channel_id: int | None = None,
        error: str = "",
    ) -> dict[str, Any] | None:
        """Разрешить 'unknown'/'sending'/'intent' после проверки
        факта в Discord (recovery contract): 'published' (с
        message_id), 'failed' (доказано, что не опубликовано) или
        'cancelled'. 'published' не перезаписывается."""
        if state not in ("published", "failed", "cancelled"):
            raise ValueError(f"bad_reconcile_state:{state}")
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                UPDATE quiz_v2_publish_events
                SET state=$2,
                    message_id=COALESCE($3, message_id),
                    channel_id=COALESCE($4, channel_id),
                    last_error=CASE WHEN $5<>'' THEN $5 ELSE last_error END,
                    updated_at=now()
                WHERE idempotency_key=$1
                  AND state IN ('intent','sending','unknown','failed')
                RETURNING *
                """,
                idempotency_key, state, message_id, channel_id,
                (error or "")[:500])
            return _decode_row(row) if row else None

    async def cancel_publish_event(self, idempotency_key: str,
                                   reason: str = ""
                                   ) -> dict[str, Any] | None:
        """Отменить неотправленный шаг (cleanup/cancel раунда)."""
        return await self.reconcile_publish_event(
            idempotency_key, state="cancelled", error=reason)

    async def list_publish_events(self, session_id: UUID | str,
                                  round_id: UUID | str | None = None
                                  ) -> list[dict[str, Any]]:
        """Полный durable journal publish intents/receipts шагов
        сессии (или одного раунда) в порядке записи."""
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
    ) -> list[dict[str, Any]]:
        """Recovery после рестарта: события без подтверждённого
        исхода. 'intent' — send не начинался (безопасный retry через
        ``mark_publish_sending``); 'sending'/'unknown' — исход
        неизвестен, только ``reconcile_publish_event``."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if older_than_seconds is None:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_publish_events
                    WHERE state IN ('intent','sending','unknown')
                    ORDER BY id LIMIT $1
                    """,
                    int(limit))
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_publish_events
                    WHERE state IN ('intent','sending','unknown')
                      AND updated_at < now() - ($2 || ' seconds')::interval
                    ORDER BY id LIMIT $1
                    """,
                    int(limit), str(int(older_than_seconds)))
            return _decode_rows(rows)


def _payload_digest(payload: dict[str, Any] | None) -> str:
    """Стабильный digest publish payload — для reconciliation
    (сравнить, ЧТО именно должно было быть отправлено)."""
    if not payload:
        return ""
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True,
                   default=str).encode("utf-8")).hexdigest()
