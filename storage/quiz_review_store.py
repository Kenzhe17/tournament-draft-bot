"""Quiz Review store — каталог контента для Content Review Center.

Additive-only DDL (IF NOT EXISTS), guild-scoped. Два вида источников:

- ``prod:{revision_id}`` — immutable V2-ревизия импортированного
  production-пакета (контент уже в quiz_v2_revisions).
- ``ext:{bundle_id}`` — discovered-бандл (IR+manifest+media под
  ``DATA_DIR/quiz_review/bundles/{bundle_id}/``), НЕ является
  playable-контентом до явного production-импорта.

Review-статусы/collections — организational слой поверх источника;
исходный IR/ревизии не модифицируются.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from storage.db import get_pool

REVIEW_DDL = """
CREATE TABLE IF NOT EXISTS quiz_review_packs (
    id            BIGSERIAL PRIMARY KEY,
    guild_id      BIGINT NOT NULL,
    content_ref   TEXT NOT NULL,          -- prod:{rev_id} | ext:{bundle}
    pack_key      TEXT NOT NULL,          -- стабильный ключ источника
    name          TEXT NOT NULL DEFAULT '',
    author        TEXT NOT NULL DEFAULT '',
    source_url    TEXT NOT NULL DEFAULT '',
    source_kind   TEXT NOT NULL DEFAULT 'ext',  -- prod|ext|catalog
    status        TEXT NOT NULL DEFAULT 'discovered',
                   -- discovered|indexed|approved|imported|rejected
    meta          JSONB NOT NULL DEFAULT '{}'::jsonb,
    questions_total INTEGER NOT NULL DEFAULT 0,
    playable_count  INTEGER NOT NULL DEFAULT 0,
    unsupported_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count  INTEGER NOT NULL DEFAULT 0,
    rejected_count   INTEGER NOT NULL DEFAULT 0,
    size_bytes    BIGINT NOT NULL DEFAULT 0,
    relevance     REAL NOT NULL DEFAULT 0,
    indexed_at    TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, content_ref)
);
CREATE INDEX IF NOT EXISTS quiz_review_packs_guild
    ON quiz_review_packs (guild_id, status);

CREATE TABLE IF NOT EXISTS quiz_review_questions (
    id            BIGSERIAL PRIMARY KEY,
    guild_id      BIGINT NOT NULL,
    pack_row_id   BIGINT NOT NULL REFERENCES quiz_review_packs(id)
                  ON DELETE CASCADE,
    content_ref   TEXT NOT NULL,
    question_key  TEXT NOT NULL,
    ordinal       INTEGER NOT NULL DEFAULT 0,
    round_name    TEXT NOT NULL DEFAULT '',
    theme_name    TEXT NOT NULL DEFAULT '',
    question_type TEXT NOT NULL DEFAULT '',
    text          TEXT NOT NULL DEFAULT '',
    text_preview  TEXT NOT NULL DEFAULT '',
    answer_kind   TEXT NOT NULL DEFAULT '',
    answer_display TEXT NOT NULL DEFAULT '',
    aliases       JSONB NOT NULL DEFAULT '[]'::jsonb,
    search_text   TEXT NOT NULL DEFAULT '',
    media_kinds   JSONB NOT NULL DEFAULT '[]'::jsonb,
    has_media     BOOLEAN NOT NULL DEFAULT false,
    playable      BOOLEAN NOT NULL DEFAULT false,
    admission_status TEXT NOT NULL DEFAULT '',
    primary_reason TEXT NOT NULL DEFAULT '',
    is_duplicate  BOOLEAN NOT NULL DEFAULT false,
    review_status TEXT NOT NULL DEFAULT 'pending',
                   -- pending|approved|rejected|favorite|later|excluded
    payload       JSONB NOT NULL DEFAULT '{}'::jsonb,  -- flatten dict
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, content_ref, question_key)
);
CREATE INDEX IF NOT EXISTS quiz_review_q_guild_pack
    ON quiz_review_questions (guild_id, pack_row_id, ordinal);
CREATE INDEX IF NOT EXISTS quiz_review_q_search
    ON quiz_review_questions USING gin (to_tsvector('simple', search_text));
CREATE INDEX IF NOT EXISTS quiz_review_q_status
    ON quiz_review_questions (guild_id, review_status);

CREATE TABLE IF NOT EXISTS quiz_review_collections (
    id          BIGSERIAL PRIMARY KEY,
    guild_id    BIGINT NOT NULL,
    name        TEXT NOT NULL,
    slug        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, slug)
);

CREATE TABLE IF NOT EXISTS quiz_review_collection_items (
    collection_id BIGINT NOT NULL REFERENCES quiz_review_collections(id)
                  ON DELETE CASCADE,
    question_id   BIGINT NOT NULL REFERENCES quiz_review_questions(id)
                  ON DELETE CASCADE,
    added_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (collection_id, question_id)
);
"""

_ddl_guard: dict[str, list] = {}
_DDL_LOCK_KEY = 0x51545256  # 'QTRV'


VIEW_SQL: dict[str, str] = {
    "all": "",
    "unique_playable": "qq.playable AND NOT qq.is_duplicate",
    "first_batch": "",  # resolved via pack_key list in router
    "anime": "p.meta::text ILIKE '%Аниме%'",
    "memes": "p.meta::text ILIKE '%Мемы%'",
    "games": "(p.meta::text ILIKE '%Игры%' OR p.meta::text ILIKE '%Counter%' OR p.meta::text ILIKE '%Dota%')",
    "mobile": "(p.meta::text ILIKE '%Мобильн%' OR p.meta::text ILIKE '%Mobile%' OR p.meta::text ILIKE '%Free Fire%')",
    "music": "p.meta::text ILIKE '%Музык%'",
    "kz": "(p.meta::text ILIKE '%Казахстан%' OR p.meta::text ILIKE '%Қазақ%' OR p.meta::text ILIKE '%Казах%')",
    "flagged": "p.meta::text ILIKE '%flagged%'",
    "unsupported": "NOT qq.playable",
    "awaiting": "qq.review_status='pending'",
    "rejected": "qq.review_status='rejected'",
}


class QuizReviewStore:
    """Async store; DDL идемпотентна + advisory lock (как V2 store)."""

    async def _ensure_ddl(self, conn) -> None:
        from storage import db as _dbmod
        key = _dbmod.DATABASE_URL or "default"
        guard = _ddl_guard.get(key)
        if guard is None:
            guard = [asyncio.Lock(), False]
            _ddl_guard[key] = guard
        if guard[1]:
            return
        async with guard[0]:
            if guard[1]:
                return
            await conn.execute("SELECT pg_advisory_lock($1)", _DDL_LOCK_KEY)
            try:
                await conn.execute(REVIEW_DDL)
            finally:
                await conn.execute(
                    "SELECT pg_advisory_unlock($1)", _DDL_LOCK_KEY)
            guard[1] = True

    # ---------------------------------------------------------- packs

    async def upsert_pack(self, *, guild_id: int, content_ref: str,
                          pack_key: str, name: str = "",
                          author: str = "", source_url: str = "",
                          source_kind: str = "ext",
                          status: str = "discovered",
                          meta: dict | None = None,
                          questions_total: int = 0,
                          playable_count: int = 0,
                          unsupported_count: int = 0,
                          duplicate_count: int = 0,
                          rejected_count: int = 0,
                          size_bytes: int = 0,
                          relevance: float = 0.0,
                          indexed: bool = False) -> dict[str, Any]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                INSERT INTO quiz_review_packs
                    (guild_id, content_ref, pack_key, name, author,
                     source_url, source_kind, status, meta,
                     questions_total, playable_count, unsupported_count,
                     duplicate_count, rejected_count, size_bytes,
                     relevance, indexed_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,
                        $15,$16,$17)
                ON CONFLICT (guild_id, content_ref) DO UPDATE SET
                    name=EXCLUDED.name, author=EXCLUDED.author,
                    source_url=EXCLUDED.source_url,
                    source_kind=EXCLUDED.source_kind,
                    status=EXCLUDED.status, meta=EXCLUDED.meta,
                    questions_total=EXCLUDED.questions_total,
                    playable_count=EXCLUDED.playable_count,
                    unsupported_count=EXCLUDED.unsupported_count,
                    duplicate_count=EXCLUDED.duplicate_count,
                    rejected_count=EXCLUDED.rejected_count,
                    size_bytes=EXCLUDED.size_bytes,
                    relevance=EXCLUDED.relevance,
                    indexed_at=EXCLUDED.indexed_at,
                    updated_at=now()
                RETURNING *
                """,
                int(guild_id), content_ref, pack_key, name, author,
                source_url, source_kind, status,
                json.dumps(meta or {}, ensure_ascii=False),
                int(questions_total), int(playable_count),
                int(unsupported_count), int(duplicate_count),
                int(rejected_count), int(size_bytes), float(relevance),
                datetime.now(UTC) if indexed else None)
            return dict(row)

    async def list_packs(self, *, guild_id: int,
                         status: str = "",
                         q: str = "") -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            where = ["guild_id=$1"]
            args: list[Any] = [int(guild_id)]
            if status:
                args.append(status)
                where.append(f"status=${len(args)}")
            if q.strip():
                args.append(f"%{q.strip()}%")
                where.append(
                    f"(name ILIKE ${len(args)} OR author ILIKE ${len(args)})")
            rows = await conn.fetch(
                f"""
                SELECT p.*,
                  (SELECT count(*) FROM quiz_review_questions qq
                    WHERE qq.pack_row_id=p.id) AS indexed_questions
                FROM quiz_review_packs p
                WHERE {' AND '.join(where)}
                ORDER BY p.relevance DESC, p.playable_count DESC, p.id
                """, *args)
            return [dict(r) for r in rows]

    async def get_pack(self, pack_row_id: int,
                       guild_id: int) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "SELECT * FROM quiz_review_packs "
                "WHERE id=$1 AND guild_id=$2",
                int(pack_row_id), int(guild_id))
            return dict(row) if row else None

    async def set_pack_status(self, pack_row_id: int, guild_id: int,
                              status: str) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                "UPDATE quiz_review_packs SET status=$3, updated_at=now()"
                " WHERE id=$1 AND guild_id=$2",
                int(pack_row_id), int(guild_id), status)

    # ------------------------------------------------------ questions

    async def replace_questions(self, *, pack_row_id: int, guild_id: int,
                                content_ref: str,
                                questions: list[dict[str, Any]]
                                ) -> int:
        """Полная переиндексация вопросов пака (delete+insert в одной
        транзакции). Сохраняет review_status существующих вопросов
        по (content_ref, question_key) — reimport не сбрасывает
        модерацию."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                prev = await conn.fetch(
                    "SELECT question_key, review_status FROM "
                    "quiz_review_questions WHERE pack_row_id=$1 "
                    "AND guild_id=$2", int(pack_row_id), int(guild_id))
                prev_status = {str(r["question_key"]):
                               str(r["review_status"]) for r in prev}
                await conn.execute(
                    "DELETE FROM quiz_review_questions "
                    "WHERE pack_row_id=$1 AND guild_id=$2",
                    int(pack_row_id), int(guild_id))
                rows = [
                    (
                        int(guild_id), int(pack_row_id), content_ref,
                        str(q.get("question_key") or ""),
                        int(q.get("ordinal") or 0),
                        str(q.get("round_name") or ""),
                        str(q.get("theme_name") or ""),
                        str(q.get("question_type") or ""),
                        str(q.get("text") or ""),
                        str(q.get("text_preview") or "")[:200],
                        str((q.get("answer") or {}).get("kind") or ""),
                        str((q.get("answer") or {}).get("display") or ""),
                        json.dumps(list((q.get("answer") or {})
                                        .get("aliases") or []),
                                   ensure_ascii=False),
                        str(q.get("search_text") or "")[:4000],
                        json.dumps(list(q.get("media_kinds") or [])),
                        bool(q.get("has_media")),
                        bool((q.get("admission") or {}).get("playable")),
                        str((q.get("admission") or {}).get("status") or ""),
                        str((q.get("admission") or {})
                            .get("primary_reason") or "")[:300],
                        bool(q.get("is_duplicate")),
                        prev_status.get(
                            str(q.get("question_key") or ""),
                            "pending"),
                        json.dumps(q, ensure_ascii=False, default=str),
                    )
                    for q in questions
                ]
                if rows:
                    await conn.executemany(
                        """
                        INSERT INTO quiz_review_questions
                            (guild_id, pack_row_id, content_ref,
                             question_key, ordinal, round_name,
                             theme_name, question_type, text,
                             text_preview, answer_kind, answer_display,
                             aliases, search_text, media_kinds, has_media,
                             playable, admission_status, primary_reason,
                             is_duplicate, review_status, payload)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,
                                $13,$14,$15,$16,$17,$18,$19,$20,$21,$22)
                        ON CONFLICT (guild_id, content_ref, question_key)
                        DO NOTHING
                        """, rows)
        return len(questions)

    async def list_questions(self, *, guild_id: int,
                             pack_row_id: int | None = None,
                             q: str = "", review_status: str = "",
                             playable: str = "", media: str = "",
                             is_duplicate: bool | None = None,
                             pack_key: str = "",
                             view: str = "",
                             imported: str = "",
                             limit: int = 50, offset: int = 0
                             ) -> tuple[list[dict[str, Any]], int]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            conds = ["qq.guild_id=$1"]
            a: list[Any] = [int(guild_id)]
            if pack_row_id is not None:
                a.append(int(pack_row_id))
                conds.append(f"qq.pack_row_id=${len(a)}")
            if pack_key:
                keys = [k.strip() for k in pack_key.split(",") if k.strip()]
                if len(keys) == 1:
                    a.append(keys[0])
                    conds.append(f"p.pack_key=${len(a)}")
                elif keys:
                    a.append(keys)
                    conds.append(f"p.pack_key = ANY(${len(a)})")
            if q.strip():
                a.append(f"%{q.strip()}%")
                conds.append(f"qq.search_text ILIKE ${len(a)}")
            if review_status:
                if review_status == "pending":
                    conds.append("qq.review_status='pending'")
                else:
                    a.append(review_status)
                    conds.append(f"qq.review_status=${len(a)}")
            if playable in ("yes", "playable"):
                conds.append("qq.playable")
            elif playable in ("no", "unsupported", "not_playable"):
                conds.append("NOT qq.playable")
            elif playable in ("invalid", "pending", "runtime_blocked",
                              "supported", "not_validated"):
                a.append(playable)
                conds.append(f"qq.admission_status=${len(a)}")
            if media in ("with", "yes"):
                conds.append("qq.has_media")
            elif media in ("without", "no", "none"):
                conds.append("NOT qq.has_media")
            elif media in ("image", "audio", "video"):
                a.append(media)
                conds.append(
                    f"qq.media_kinds::text ILIKE ${len(a)}")
            if is_duplicate is not None:
                conds.append(
                    "qq.is_duplicate" if is_duplicate
                    else "NOT qq.is_duplicate")
            vsql = VIEW_SQL.get(view, "")
            w_view = f" AND {vsql}" if vsql else ""
            if imported == "yes":
                w_view += " AND qq.content_ref LIKE 'prod:%'"
            elif imported == "no":
                w_view += " AND qq.content_ref NOT LIKE 'prod:%'"
            w = " AND ".join(conds) + w_view
            join = "JOIN quiz_review_packs p ON p.id=qq.pack_row_id"
            total = int(await conn.fetchval(
                f"SELECT count(*) FROM quiz_review_questions qq {join} "
                f"WHERE {w}", *a))
            a += [int(limit), int(offset)]
            rows = await conn.fetch(
                f"""
                SELECT qq.*, p.name AS pack_name, p.content_ref AS p_ref,
                       p.source_url AS pack_source_url,
                       p.author AS pack_author
                FROM quiz_review_questions qq
                {join}
                WHERE {w}
                ORDER BY qq.pack_row_id, qq.ordinal
                LIMIT ${len(a)-1} OFFSET ${len(a)}
                """, *a)
            return [dict(r) for r in rows], total

    async def get_question(self, question_id: int,
                           guild_id: int) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                SELECT qq.*, p.name AS pack_name, p.content_ref AS p_ref,
                       p.source_url AS pack_source_url,
                       p.author AS pack_author, p.meta AS pack_meta
                FROM quiz_review_questions qq
                JOIN quiz_review_packs p ON p.id=qq.pack_row_id
                WHERE qq.id=$1 AND qq.guild_id=$2
                """, int(question_id), int(guild_id))
            return dict(row) if row else None

    async def set_question_status(self, ids: list[int], guild_id: int,
                                  status: str) -> int:
        if status not in ("pending", "approved", "rejected",
                          "favorite", "later", "excluded"):
            raise ValueError("bad_status")
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            res = await conn.execute(
                "UPDATE quiz_review_questions SET review_status=$3,"
                " updated_at=now() WHERE guild_id=$1 AND id = ANY($2)",
                int(guild_id), [int(i) for i in ids], status)
            return int(res.split()[-1]) if res else 0

    async def set_questions_status_by_filter(
            self, *, guild_id: int, status: str,
            pack_row_id: int | None = None,
            review_status: str = "", playable: str = "",
            q: str = "", media: str = "",
            is_duplicate: bool | None = None) -> int:
        """Bulk по фильтру (как list_questions WHERE)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            conds = ["guild_id=$1"]
            a: list[Any] = [int(guild_id)]
            if pack_row_id is not None:
                a.append(int(pack_row_id))
                conds.append(f"pack_row_id=${len(a)}")
            if q.strip():
                a.append(f"%{q.strip()}%")
                conds.append(f"search_text ILIKE ${len(a)}")
            if review_status:
                a.append(review_status)
                conds.append(f"review_status=${len(a)}")
            if playable in ("yes", "playable"):
                conds.append("playable")
            elif playable in ("no", "unsupported", "not_playable"):
                conds.append("NOT playable")
            if media in ("with", "yes"):
                conds.append("has_media")
            elif media in ("without", "no", "none"):
                conds.append("NOT has_media")
            if is_duplicate is not None:
                conds.append("is_duplicate" if is_duplicate
                             else "NOT is_duplicate")
            a.append(status)
            res = await conn.execute(
                f"UPDATE quiz_review_questions SET review_status=${len(a)},"
                f" updated_at=now() WHERE {' AND '.join(conds)}", *a)
            return int(res.split()[-1]) if res else 0

    # ---------------------------------------------------- collections

    async def list_collections(self, guild_id: int) -> list[dict]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT c.*,
                  (SELECT count(*) FROM quiz_review_collection_items i
                    WHERE i.collection_id=c.id) AS items
                FROM quiz_review_collections c
                WHERE c.guild_id=$1 ORDER BY c.name
                """, int(guild_id))
            return [dict(r) for r in rows]

    async def create_collection(self, *, guild_id: int, name: str,
                                slug: str) -> dict:
        import re as _re
        slug = _re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-") \
            or _re.sub(r"\W+", "-", name.lower()).strip("-")[:40]
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "INSERT INTO quiz_review_collections (guild_id,name,slug)"
                " VALUES ($1,$2,$3) ON CONFLICT (guild_id,slug)"
                " DO UPDATE SET name=EXCLUDED.name RETURNING *",
                int(guild_id), name, slug)
            return dict(row)

    async def delete_collection(self, collection_id: int,
                                guild_id: int) -> bool:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            res = await conn.execute(
                "DELETE FROM quiz_review_collections "
                "WHERE id=$1 AND guild_id=$2",
                int(collection_id), int(guild_id))
            return res.endswith("1")

    async def collection_items(self, collection_id: int,
                               guild_id: int) -> list[int]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                "SELECT i.question_id FROM quiz_review_collection_items i"
                " JOIN quiz_review_collections c ON c.id=i.collection_id"
                " WHERE i.collection_id=$1 AND c.guild_id=$2",
                int(collection_id), int(guild_id))
            return [int(r["question_id"]) for r in rows]

    async def set_collection_items(self, collection_id: int,
                                   guild_id: int,
                                   question_ids: list[int],
                                   add: bool) -> int:
        """add=True → union; False → replace."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            ok = await conn.fetchval(
                "SELECT 1 FROM quiz_review_collections "
                "WHERE id=$1 AND guild_id=$2",
                int(collection_id), int(guild_id))
            if not ok:
                raise KeyError("collection")
            async with conn.transaction():
                if not add:
                    await conn.execute(
                        "DELETE FROM quiz_review_collection_items "
                        "WHERE collection_id=$1", int(collection_id))
                for qid in dict.fromkeys(int(i) for i in question_ids):
                    await conn.execute(
                        "INSERT INTO quiz_review_collection_items"
                        " (collection_id, question_id) VALUES ($1,$2)"
                        " ON CONFLICT DO NOTHING",
                        int(collection_id), qid)
            return len(question_ids)

    # ---------------------------------------------------- taxonomy (V3)

    async def taxonomy_stats(self, guild_id: int) -> dict[str, Any]:
        """Агрегаты классификации из ``payload->'taxonomy'``:
        counts по категориям/топикам/форматам/confidence +
        playable/unclassified счётчики. Один GROUP BY-проход."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT
                  payload->'taxonomy'->>'primary_category' AS cat,
                  payload->'taxonomy'->>'primary_topic' AS topic,
                  payload->'taxonomy'->>'format' AS fmt,
                  payload->'taxonomy'->>'confidence' AS conf,
                  payload->'taxonomy'->>'classified' AS cls,
                  playable,
                  count(*) AS n
                FROM quiz_review_questions
                WHERE guild_id=$1
                GROUP BY 1,2,3,4,5,6
                """, int(guild_id))
        cats: Counter = Counter()
        topics: Counter = Counter()
        topics_playable: Counter = Counter()
        fmts: Counter = Counter()
        confs: Counter = Counter()
        total = classified = playable = playable_classified = 0
        unclassified = 0
        for r in rows:
            n = int(r["n"])
            total += n
            is_play = bool(r["playable"])
            if is_play:
                playable += n
            is_cls = str(r["cls"] or "") == "true"
            if is_cls:
                classified += n
                cat = str(r["cat"] or "")
                topic = str(r["topic"] or "")
                fmt = str(r["fmt"] or "")
                conf = str(r["conf"] or "")
                if cat:
                    cats[cat] += n
                if topic:
                    topics[topic] += n
                    if is_play:
                        topics_playable[topic] += n
                if fmt:
                    fmts[fmt] += n
                if conf:
                    confs[conf] += n
                if is_play:
                    playable_classified += n
            else:
                unclassified += n
        return {
            "total": total, "classified": classified,
            "unclassified": unclassified,
            "playable": playable,
            "playable_classified": playable_classified,
            "by_category": dict(cats.most_common()),
            "by_topic": dict(topics.most_common()),
            "by_topic_playable": dict(topics_playable.most_common()),
            "by_format": dict(fmts.most_common()),
            "by_confidence": dict(confs.most_common()),
        }

    async def taxonomy_review_queue(
            self, *, guild_id: int, limit: int = 100,
            offset: int = 0, playable_only: bool = False,
            low_confidence_only: bool = False) -> tuple[list[dict], int]:
        """Unclassified/low-confidence вопросы для review queue."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            conds = ["qq.guild_id=$1"]
            a: list[Any] = [int(guild_id)]
            conds.append(
                "(payload->'taxonomy'->>'classified' IS NULL "
                "OR payload->'taxonomy'->>'classified' <> 'true' "
                "OR payload->'taxonomy'->>'confidence' = 'low')")
            if playable_only:
                conds.append("qq.playable")
            if low_confidence_only:
                conds.append(
                    "payload->'taxonomy'->>'confidence' = 'low'")
            w = " AND ".join(conds)
            total = int(await conn.fetchval(
                f"SELECT count(*) FROM quiz_review_questions qq "
                f"WHERE {w}", *a))
            a += [int(limit), int(offset)]
            rows = await conn.fetch(
                f"""
                SELECT qq.id, qq.question_key, qq.text_preview,
                       qq.theme_name, qq.round_name, qq.playable,
                       qq.pack_row_id, p.name AS pack_name,
                       payload->'taxonomy' AS taxonomy
                FROM quiz_review_questions qq
                JOIN quiz_review_packs p ON p.id=qq.pack_row_id
                WHERE {w}
                ORDER BY qq.pack_row_id, qq.ordinal
                LIMIT ${len(a)-1} OFFSET ${len(a)}
                """, *a)
            return [dict(r) for r in rows], total

    async def topic_preview(self, *, guild_id: int, topic: str,
                            limit: int = 50,
                            offset: int = 0
                            ) -> tuple[list[dict[str, Any]], int]:
        """Вопросы, принадлежащие топику: primary_topic=topic ИЛИ
        topics[] содержит topic (multi-membership)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            w = ("qq.guild_id=$1 AND ("
                 "payload->'taxonomy'->>'primary_topic'=$2 OR "
                 "payload->'taxonomy'->'topics' @> $3::jsonb)")
            a: list[Any] = [int(guild_id), str(topic),
                            json.dumps([str(topic)])]
            total = int(await conn.fetchval(
                f"SELECT count(*) FROM quiz_review_questions qq "
                f"WHERE {w}", *a))
            a += [int(limit), int(offset)]
            rows = await conn.fetch(
                f"""
                SELECT qq.id, qq.question_key, qq.text_preview,
                       qq.answer_display, qq.theme_name, qq.round_name,
                       qq.playable, qq.review_status, qq.pack_row_id,
                       p.name AS pack_name,
                       payload->'taxonomy' AS taxonomy
                FROM quiz_review_questions qq
                JOIN quiz_review_packs p ON p.id=qq.pack_row_id
                WHERE {w}
                ORDER BY qq.playable DESC, qq.pack_row_id, qq.ordinal
                LIMIT ${len(a)-1} OFFSET ${len(a)}
                """, *a)
            return [dict(r) for r in rows], total

    async def update_taxonomy(
            self, *, guild_id: int, question_ids: list[int],
            fields: dict[str, Any],
            actor: str = "") -> int:
        """Bulk correction: обновить taxonomy-поля в payload +
        taxonomy_review (source='manual', by=actor). Оригинальный
        контент вопроса не трогается — только payload.taxonomy.

        ``fields`` — подмножество {primary_category, primary_topic,
        topics, secondary_tags, format, subject, difficulty,
        language, classified, confidence}."""
        allowed = {"primary_category", "primary_topic", "topics",
                   "secondary_tags", "format", "subject",
                   "difficulty", "language", "classified",
                   "confidence"}
        clean = {k: v for k, v in (fields or {}).items()
                 if k in allowed}
        if not clean or not question_ids:
            return 0
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            res = await conn.execute(
                """
                UPDATE quiz_review_questions SET
                  payload = jsonb_set(
                    jsonb_set(payload, '{taxonomy}',
                      COALESCE(payload->'taxonomy','{}'::jsonb)
                        || $3::jsonb, true),
                    '{taxonomy_review}',
                    jsonb_build_object(
                      'status','corrected',
                      'by',$4::text,
                      'at',now()::text), true),
                  updated_at=now()
                WHERE guild_id=$1 AND id = ANY($2)
                """, int(guild_id), [int(i) for i in question_ids],
                json.dumps(clean, ensure_ascii=False),
                str(actor or "")[:80])
            return int(res.split()[-1]) if res else 0

    async def update_taxonomy_by_filter(
            self, *, guild_id: int, fields: dict[str, Any],
            pack_row_id: int | None = None,
            topic: str = "", category: str = "",
            review_status: str = "", playable: str = "",
            q: str = "", actor: str = "") -> int:
        """Bulk category correction по фильтру (как
        ``set_questions_status_by_filter``): все вопросы,
        подходящие под фильтр, получают taxonomy-поля."""
        allowed = {"primary_category", "primary_topic", "topics",
                   "secondary_tags", "format", "subject",
                   "difficulty", "language", "classified",
                   "confidence"}
        clean = {k: v for k, v in (fields or {}).items()
                 if k in allowed}
        if not clean:
            return 0
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            conds = ["guild_id=$1"]
            a: list[Any] = [int(guild_id)]
            if pack_row_id is not None:
                a.append(int(pack_row_id))
                conds.append(f"pack_row_id=${len(a)}")
            if topic:
                a.append(str(topic))
                tidx = len(a)
                a.append(json.dumps([str(topic)]))
                aidx2 = len(a)
                conds.append(
                    f"(payload->'taxonomy'->>'primary_topic'=${tidx}"
                    f" OR payload->'taxonomy'->'topics' @> ${aidx2}::jsonb)")
            if category:
                a.append(str(category))
                conds.append(
                    f"payload->'taxonomy'->>'primary_category'="
                    f"${len(a)}")
            if review_status:
                a.append(review_status)
                conds.append(f"review_status=${len(a)}")
            if playable in ("yes", "playable"):
                conds.append("playable")
            elif playable in ("no", "unsupported", "not_playable"):
                conds.append("NOT playable")
            if q.strip():
                a.append(f"%{q.strip()}%")
                conds.append(f"search_text ILIKE ${len(a)}")
            a.append(json.dumps(clean, ensure_ascii=False))
            fidx = len(a)
            a.append(str(actor or "")[:80])
            aidx = len(a)
            res = await conn.execute(
                f"""
                UPDATE quiz_review_questions SET
                  payload = jsonb_set(
                    jsonb_set(payload, '{{taxonomy}}',
                      COALESCE(payload->'taxonomy','{{}}'::jsonb)
                        || ${fidx}::jsonb, true),
                    '{{taxonomy_review}}',
                    jsonb_build_object(
                      'status','corrected_bulk',
                      'by',${aidx}::text,
                      'at',now()::text), true),
                  updated_at=now()
                WHERE {' AND '.join(conds)}
                """, *a)
            return int(res.split()[-1]) if res else 0


quiz_review_store = QuizReviewStore()
