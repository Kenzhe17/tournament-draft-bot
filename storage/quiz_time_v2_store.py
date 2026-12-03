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

import json
import logging
from typing import Any
from uuid import UUID

from storage.db import get_pool

logger = logging.getLogger(__name__)

_JSONB_KEYS = frozenset({
    "ir", "asset_manifest", "compat_reasons", "issues",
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
-- Идемпотентность reimport: один digest = одна ревизия на пакет.
CREATE UNIQUE INDEX IF NOT EXISTS quiz_v2_revisions_digest_idx
    ON quiz_v2_revisions (pack_id, source_digest);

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
        ir_schema_version: str = "quiz-time-v2.ir/1",
        created_by: int | None = None,
    ) -> dict[str, Any]:
        """Создать immutable IR-ревизию. Идемпотентно по
        (pack_id, source_digest): повторный reimport того же архива
        возвращает существующую ревизию без новой записи.

        Всё (revision row + asset rows) пишется одной транзакцией —
        manifest не может существовать без родительской ревизии.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                existing = None
                if source_digest:
                    existing = await conn.fetchrow(
                        """
                        SELECT * FROM quiz_v2_revisions
                        WHERE pack_id=$1 AND source_digest=$2
                        """,
                        pack_id, source_digest)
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
                         ir_schema_version, ir, asset_manifest,
                         compat_status, compat_reasons, created_by)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                    RETURNING *
                    """,
                    pack_id, int(nxt), source_format, source_digest,
                    ir_schema_version,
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
                                   revision_id: int) -> int:
        """Закрепить immutable ревизию за сессией. Один раз: если pin уже
        стоит — возвращает существующий и НЕ перезаписывает (даже если
        совпадает — идемпотентно). Для смены ревизии нужна новая сессия
        или явный admin rollback через repin_session_revision."""
        from services.quiz_time.v2.contracts import RevisionConflict

        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                UPDATE quiz_sessions
                SET v2_revision_id = COALESCE(v2_revision_id, $2),
                    updated_at = now()
                WHERE id=$1
                RETURNING v2_revision_id
                """,
                str(session_id), revision_id)
            if row is None:
                raise RevisionConflict(f"session_not_found:{session_id}")
            pinned = int(row["v2_revision_id"])
            if pinned != int(revision_id):
                # Не откатываем здесь: pin immutable для сессии.
                raise RevisionConflict(
                    f"session_already_pinned:{pinned}!={revision_id}")
            return pinned

    async def session_revision(self, session_id: UUID | str
                               ) -> int | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            return await conn.fetchval(
                "SELECT v2_revision_id FROM quiz_sessions WHERE id=$1",
                str(session_id))

    async def repin_session_revision(self, session_id: UUID | str,
                                     revision_id: int,
                                     *, actor_id: int | None = None
                                     ) -> int:
        """Admin rollback: переключить pin на старую immutable ревизию.
        Разрешено только между уже существующими ревизиями того же
        pack_id; история playback не удаляется."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                sess = await conn.fetchrow(
                    """
                    SELECT s.v2_revision_id AS old_rev, s.pack_ids,
                           r.pack_id AS pinned_pack_id
                    FROM quiz_sessions s
                    LEFT JOIN quiz_v2_revisions r
                        ON r.id = s.v2_revision_id
                    WHERE s.id=$1
                    """,
                    str(session_id))
                if sess is None:
                    raise ValueError(f"session_not_found:{session_id}")
                rev = await conn.fetchrow(
                    "SELECT pack_id FROM quiz_v2_revisions WHERE id=$1",
                    revision_id)
                if rev is None:
                    raise ValueError(f"revision_not_found:{revision_id}")
                # Пакет ревизии должен совпадать с пакетом текущего pin
                # либо входить в pack_ids сессии (для первого pin).
                pack_ids = sess["pack_ids"]
                if isinstance(pack_ids, str):
                    pack_ids = json.loads(pack_ids)
                pack_ids = {int(p) for p in (pack_ids or [])}
                allowed = {int(sess["pinned_pack_id"])} if sess[
                    "pinned_pack_id"] is not None else set()
                allowed |= pack_ids
                if allowed and int(rev["pack_id"]) not in allowed:
                    raise ValueError("revision_pack_mismatch")
                await conn.execute(
                    """
                    UPDATE quiz_sessions
                    SET v2_revision_id=$2, updated_at=now() WHERE id=$1
                    """,
                    str(session_id), revision_id)
                logger.info(
                    "quiz_v2 repin session=%s rev=%s->%s actor=%s",
                    session_id, sess["old_rev"], revision_id, actor_id)
                return revision_id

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
