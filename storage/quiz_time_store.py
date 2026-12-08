"""PostgreSQL persistence for r!z3 QUIZ TIME 1.0.

Таблицы ``quiz_*`` — источник истины для пакетов, вопросов, сессий,
раундов, ответов, ограничений чата, истории показов, статистики и
выплат. Все переходы, которые могут повториться после рестарта,
идемпотентны: UNIQUE-ключи + ON CONFLICT + lease/fencing по образцу
``event_reward_store``.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from storage.db import get_pool

logger = logging.getLogger(__name__)

# JSONB-колонки возвращаются asyncpg как str (codec не зарегистрирован).
# Декодируем централизованно здесь — не трогая глобальный pool codec.
_JSONB_KEYS = frozenset({
    "config", "pack_ids", "topic_filter", "channel_overwrites",
    "right_answers", "wrong_answers", "sources", "media",
    "authors", "tags", "patterns",
})


def _j(value: Any) -> Any:
    """Декодировать JSONB-строку; уже раскодированные значения и
    не-JSON строки возвращаются как есть (без двойного декодирования)."""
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


DDL = """
CREATE TABLE IF NOT EXISTS quiz_packs (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT,
    name TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 4,
    package_id TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT '',
    difficulty INTEGER,
    publisher TEXT NOT NULL DEFAULT '',
    restriction TEXT NOT NULL DEFAULT '',
    date TEXT NOT NULL DEFAULT '',
    authors JSONB NOT NULL DEFAULT '[]'::jsonb,
    sources JSONB NOT NULL DEFAULT '[]'::jsonb,
    comments TEXT NOT NULL DEFAULT '',
    tags JSONB NOT NULL DEFAULT '[]'::jsonb,
    zip_sha256 TEXT NOT NULL,
    zip_size BIGINT NOT NULL DEFAULT 0,
    zip_path TEXT NOT NULL DEFAULT '',
    media_dir TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'imported',  -- imported|approved|archived|rejected
    approved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, zip_sha256)
);

CREATE TABLE IF NOT EXISTS quiz_questions (
    id BIGSERIAL PRIMARY KEY,
    pack_id BIGINT NOT NULL REFERENCES quiz_packs(id) ON DELETE CASCADE,
    guild_id BIGINT,
    ordinal INTEGER NOT NULL,
    round_name TEXT NOT NULL DEFAULT '',
    theme_name TEXT NOT NULL DEFAULT '',
    question_type TEXT NOT NULL DEFAULT 'text',
    text TEXT NOT NULL DEFAULT '',
    right_answers JSONB NOT NULL DEFAULT '[]'::jsonb,
    wrong_answers JSONB NOT NULL DEFAULT '[]'::jsonb,
    cost INTEGER,
    comments TEXT NOT NULL DEFAULT '',
    showman_comments TEXT NOT NULL DEFAULT '',
    sources JSONB NOT NULL DEFAULT '[]'::jsonb,
    media JSONB NOT NULL DEFAULT '[]'::jsonb,
    fingerprint TEXT NOT NULL,
    image_phash TEXT,
    status TEXT NOT NULL DEFAULT 'active',  -- active|excluded|archived
    exclude_reason TEXT,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    shown_count INTEGER NOT NULL DEFAULT 0,
    last_shown_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (pack_id, ordinal),
    UNIQUE (pack_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS quiz_questions_pool_idx
    ON quiz_questions (guild_id, status, enabled, pack_id);
CREATE INDEX IF NOT EXISTS quiz_questions_fingerprint_idx
    ON quiz_questions (fingerprint);

CREATE TABLE IF NOT EXISTS quiz_sessions (
    id UUID PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    channel_id BIGINT NOT NULL,
    owner_id BIGINT NOT NULL,
    state TEXT NOT NULL DEFAULT 'created',
    config JSONB NOT NULL DEFAULT '{}'::jsonb,
    pack_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    topic_filter JSONB NOT NULL DEFAULT '[]'::jsonb,
    question_count INTEGER NOT NULL DEFAULT 30,
    question_index INTEGER NOT NULL DEFAULT 0,
    prize_pool INTEGER NOT NULL DEFAULT 0,
    slowmode_original INTEGER,
    channel_overwrites JSONB,
    finalized_at TIMESTAMPTZ,
    stats_applied BOOLEAN NOT NULL DEFAULT FALSE,
    announcement_message_id BIGINT,
    current_round_id UUID,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS quiz_sessions_guild_state_idx
    ON quiz_sessions (guild_id, state);

CREATE TABLE IF NOT EXISTS quiz_rounds (
    id UUID PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    question_id BIGINT REFERENCES quiz_questions(id) ON DELETE SET NULL,
    state TEXT NOT NULL DEFAULT 'prepared',
    deadline_at TIMESTAMPTZ,
    opened_at TIMESTAMPTZ,
    closed_at TIMESTAMPTZ,
    question_message_id BIGINT,
    reminder_message_id BIGINT,
    result_message_id BIGINT,
    automod_rule_id BIGINT,
    automod_generation INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, seq)
);
CREATE INDEX IF NOT EXISTS quiz_rounds_session_idx ON quiz_rounds (session_id, seq);

CREATE TABLE IF NOT EXISTS quiz_answers (
    id BIGSERIAL PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    round_id UUID NOT NULL REFERENCES quiz_rounds(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL,
    answer_source TEXT NOT NULL,  -- automod|admin
    score INTEGER NOT NULL DEFAULT 0,
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    matched_answer TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, round_id, user_id)
);
CREATE INDEX IF NOT EXISTS quiz_answers_session_user_idx
    ON quiz_answers (session_id, user_id);

CREATE TABLE IF NOT EXISTS quiz_restrictions (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    channel_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    round_id UUID REFERENCES quiz_rounds(id) ON DELETE SET NULL,
    original_send_messages BOOLEAN,       -- NULL = наследование
    applied_send_messages BOOLEAN,        -- что поставили мы (FALSE)
    status TEXT NOT NULL DEFAULT 'pending_apply',
    applied_at TIMESTAMPTZ,
    release_after TIMESTAMPTZ,
    released_at TIMESTAMPTZ,
    conflict_note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS quiz_restrictions_status_idx
    ON quiz_restrictions (status, release_after);
CREATE INDEX IF NOT EXISTS quiz_restrictions_round_idx
    ON quiz_restrictions (round_id, user_id);

CREATE TABLE IF NOT EXISTS quiz_question_history (
    id BIGSERIAL PRIMARY KEY,
    question_id BIGINT NOT NULL REFERENCES quiz_questions(id) ON DELETE CASCADE,
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    round_id UUID REFERENCES quiz_rounds(id) ON DELETE SET NULL,
    shown_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS quiz_question_history_q_idx
    ON quiz_question_history (question_id, shown_at DESC);
CREATE INDEX IF NOT EXISTS quiz_question_history_fingerprint_idx
    ON quiz_question_history (question_id, shown_at);

CREATE TABLE IF NOT EXISTS quiz_player_stats (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    total_score BIGINT NOT NULL DEFAULT 0,
    correct_count BIGINT NOT NULL DEFAULT 0,
    total_time_ms BIGINT NOT NULL DEFAULT 0,
    sessions_played BIGINT NOT NULL DEFAULT 0,
    first_correct_count BIGINT NOT NULL DEFAULT 0,
    fastest_ms BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS quiz_reward_ledger (
    grant_key TEXT PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    amount INTEGER NOT NULL,
    rank INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending|processing|completed|failed
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ,
    locked_until TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS quiz_reward_due_idx
    ON quiz_reward_ledger (next_attempt_at)
    WHERE status IN ('pending','processing');

CREATE TABLE IF NOT EXISTS quiz_automod_state (
    id BIGSERIAL PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    round_id UUID REFERENCES quiz_rounds(id) ON DELETE CASCADE,
    guild_id BIGINT NOT NULL,
    channel_id BIGINT NOT NULL,
    rule_id BIGINT,
    generation INTEGER NOT NULL DEFAULT 0,
    patterns JSONB NOT NULL DEFAULT '[]'::jsonb,
    contract_version TEXT,
    status TEXT NOT NULL DEFAULT 'active',  -- active|disabled|deleted|failed
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS quiz_automod_state_round_idx
    ON quiz_automod_state (round_id, status);
"""


class QuizTimeStore:
    def __init__(self) -> None:
        self._ddl_done: set[str] = set()

    async def _ensure_ddl(self, conn) -> None:
        from storage import db as _dbmod
        _key = _dbmod.DATABASE_URL or "default"
        if _key not in self._ddl_done:
            await conn.execute(DDL)
            # Миграции для существующих БД (CREATE TABLE IF NOT EXISTS
            # не добавляет колонки в уже созданные таблицы).
            await conn.execute(
                "ALTER TABLE quiz_sessions "
                "ADD COLUMN IF NOT EXISTS finalized_at TIMESTAMPTZ")
            await conn.execute(
                "ALTER TABLE quiz_sessions "
                "ADD COLUMN IF NOT EXISTS stats_applied BOOLEAN "
                "NOT NULL DEFAULT FALSE")
            await conn.execute(
                "ALTER TABLE quiz_automod_state "
                "ADD COLUMN IF NOT EXISTS contract_version TEXT")
            await conn.execute(
                "ALTER TABLE quiz_sessions "
                "ADD COLUMN IF NOT EXISTS channel_overwrites JSONB")
            self._ddl_done.add(_key)

    # ------------------------------------------------ packs/questions

    async def import_pack(self, pack: Any, *, guild_id: int | None,
                          zip_path: str, media_dir: str) -> int:
        """Сохранить импортированный пакет и вопросы одной транзакцией."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                pack_row = await conn.fetchrow(
                    """
                    INSERT INTO quiz_packs
                        (guild_id, name, version, package_id, language,
                         difficulty, publisher, restriction, date,
                         authors, sources, comments, tags,
                         zip_sha256, zip_size, zip_path, media_dir,
                         status)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,
                            $14,$15,$16,$17,'imported')
                    ON CONFLICT (guild_id, zip_sha256) DO UPDATE
                    SET name = EXCLUDED.name,
                        version = EXCLUDED.version,
                        package_id = EXCLUDED.package_id,
                        language = EXCLUDED.language,
                        difficulty = EXCLUDED.difficulty,
                        publisher = EXCLUDED.publisher,
                        restriction = EXCLUDED.restriction,
                        date = EXCLUDED.date,
                        authors = EXCLUDED.authors,
                        sources = EXCLUDED.sources,
                        comments = EXCLUDED.comments,
                        tags = EXCLUDED.tags,
                        zip_size = EXCLUDED.zip_size,
                        zip_path = EXCLUDED.zip_path,
                        media_dir = EXCLUDED.media_dir,
                        status = 'imported',
                        updated_at = now()
                    RETURNING id
                    """,
                    guild_id, pack.name, pack.version, pack.package_id,
                    pack.language, pack.difficulty, pack.publisher,
                    pack.restriction, pack.date,
                    json.dumps(pack.authors, ensure_ascii=False),
                    json.dumps(pack.sources, ensure_ascii=False),
                    pack.comments,
                    json.dumps(pack.tags, ensure_ascii=False),
                    pack.zip_sha256, pack.zip_size, zip_path, media_dir,
                )
                pack_id = int(pack_row["id"])
                # Переимпорт: сбрасываем вопросы пакета и вставляем заново.
                await conn.execute(
                    "DELETE FROM quiz_questions WHERE pack_id = $1", pack_id)
                for q in pack.questions:
                    media_json = []
                    for m in q.media:
                        media_json.append({
                            "kind": getattr(m, "kind", ""),
                            "original_name": getattr(m, "original_name", ""),
                            "archive_name": getattr(m, "archive_name", ""),
                            "relative_path": getattr(m, "relative_path", ""),
                            "mime": getattr(m, "mime", ""),
                            "size": getattr(m, "size", 0),
                            "sha256": getattr(m, "sha256", ""),
                            "is_ref": getattr(m, "is_ref", True),
                            "external_url": getattr(m, "external_url", None),
                            "phash": getattr(m, "phash", None),
                        })
                    await conn.execute(
                        """
                        INSERT INTO quiz_questions
                            (pack_id, guild_id, ordinal, round_name, theme_name,
                             question_type, text, right_answers, wrong_answers,
                             cost, comments, showman_comments, sources, media,
                             fingerprint, image_phash, status, exclude_reason,
                             enabled)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,
                                $15,$16,$17,$18,$19)
                        ON CONFLICT (pack_id, ordinal) DO UPDATE SET
                            round_name=EXCLUDED.round_name,
                            theme_name=EXCLUDED.theme_name,
                            question_type=EXCLUDED.question_type,
                            text=EXCLUDED.text,
                            right_answers=EXCLUDED.right_answers,
                            wrong_answers=EXCLUDED.wrong_answers,
                            cost=EXCLUDED.cost,
                            comments=EXCLUDED.comments,
                            showman_comments=EXCLUDED.showman_comments,
                            sources=EXCLUDED.sources,
                            media=EXCLUDED.media,
                            fingerprint=EXCLUDED.fingerprint,
                            image_phash=EXCLUDED.image_phash,
                            status=EXCLUDED.status,
                            exclude_reason=EXCLUDED.exclude_reason,
                            enabled=EXCLUDED.enabled,
                            updated_at=now()
                        """,
                        pack_id, guild_id, q.ordinal, q.round_name,
                        q.theme_name, q.question_type, q.text,
                        json.dumps(q.right_answers, ensure_ascii=False),
                        json.dumps(q.wrong_answers, ensure_ascii=False),
                        q.cost, q.comments, q.showman_comments,
                        json.dumps(q.sources, ensure_ascii=False),
                        json.dumps(media_json, ensure_ascii=False),
                        q.fingerprint, q.image_phash, q.status,
                        q.exclude_reason, q.status == "active",
                    )
            return pack_id

    async def list_packs(self, guild_id: int | None = None,
                         include_archived: bool = False) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT p.*,
                       (SELECT count(*) FROM quiz_questions q
                         WHERE q.pack_id = p.id AND q.status='active'
                           AND q.enabled) AS active_questions,
                       (SELECT count(*) FROM quiz_questions q
                         WHERE q.pack_id = p.id) AS total_questions
                FROM quiz_packs p
                WHERE ($1::bigint IS NULL OR p.guild_id = $1 OR p.guild_id IS NULL)
                  AND ($2 OR p.status != 'archived')
                ORDER BY p.created_at DESC
                """,
                guild_id, include_archived,
            )
            return _decode_rows(rows)

    async def get_pack(self, pack_id: int) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "SELECT * FROM quiz_packs WHERE id = $1", pack_id)
            return _decode_row(row) if row else None

    async def set_pack_status(self, pack_id: int, status: str) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                """
                UPDATE quiz_packs
                SET status=$2,
                    approved_at = CASE WHEN $2='approved' THEN now()
                                       WHEN $2='imported' THEN NULL
                                       ELSE approved_at END,
                    updated_at=now()
                WHERE id=$1
                """,
                pack_id, status,
            )

    async def list_questions(self, pack_id: int,
                             status: str | None = None) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if status:
                rows = await conn.fetch(
                    "SELECT * FROM quiz_questions WHERE pack_id=$1 AND status=$2 "
                    "ORDER BY ordinal", pack_id, status)
            else:
                rows = await conn.fetch(
                    "SELECT * FROM quiz_questions WHERE pack_id=$1 ORDER BY ordinal",
                    pack_id)
            return _decode_rows(rows)

    async def get_question(self, question_id: int) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "SELECT * FROM quiz_questions WHERE id=$1", question_id)
            return _decode_row(row) if row else None

    async def candidate_questions(self, guild_id: int,
                                  pack_ids: list[int] | None = None,
                                  topic_filter: list[str] | None = None,
                                  limit: int = 5000) -> list[dict[str, Any]]:
        """Активные включённые вопросы одобренных пакетов для guild.

        guild_id в quiz_questions — владелец импорта; NULL = общий пакет.
        Пакеты должны быть approved и не archived.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT q.*, p.name AS pack_name, p.status AS pack_status
                FROM quiz_questions q
                JOIN quiz_packs p ON p.id = q.pack_id
                WHERE q.status='active' AND q.enabled
                  AND p.status='approved'
                  AND (q.guild_id IS NULL OR q.guild_id=$1)
                  AND ($2::bigint[] IS NULL OR q.pack_id = ANY($2::bigint[]))
                ORDER BY q.id
                LIMIT $3
                """,
                guild_id,
                pack_ids if pack_ids else None,
                limit,
            )
            return _decode_rows(rows)

    async def annul_round(self, round_id: str) -> int:
        """Аннулировать вопрос: удалить ответы раунда и пометить cancelled.

        Очки за аннулированный вопрос не учитываются в финальном рейтинге.
        Возвращает число удалённых ответов.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                # Тот же advisory lock, что и record_answer/begin_round_close:
                # settlement либо успел закоммититься (ответы удалятся ниже),
                # либо будет отклонён guard'ом после cancelled.
                await conn.execute(
                    "SELECT pg_advisory_xact_lock("
                    "hashtext('quiz_round'), hashtext($1::text))",
                    round_id)
                res = await conn.execute(
                    "DELETE FROM quiz_answers WHERE round_id=$1::uuid",
                    round_id)
                await conn.execute(
                    """
                    UPDATE quiz_rounds
                    SET state='cancelled', updated_at=now()
                    WHERE id=$1::uuid
                    """,
                    round_id)
                # deleted rows count in "DELETE n"
                try:
                    return int(res.split()[-1])
                except (IndexError, ValueError):
                    return 0

    async def update_question(self, question_id: int, **fields: Any) -> None:
        allowed = {"text", "right_answers", "wrong_answers", "enabled",
                   "status", "exclude_reason", "comments", "showman_comments",
                   "sources", "theme_name", "round_name"}
        sets = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            sets.append(f"{k} = ${len(vals)+2}")
            if k in {"right_answers", "wrong_answers", "sources"} and not isinstance(v, str):
                vals.append(json.dumps(v, ensure_ascii=False))
            else:
                vals.append(v)
        if not sets:
            return
        sets.append("updated_at = now()")
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                f"UPDATE quiz_questions SET {', '.join(sets)} WHERE id=$1",
                question_id, *vals)

    # ------------------------------------------------ sessions/rounds

    async def create_session_tx(self, conn: Any, *, session_id: str,
                                guild_id: int, channel_id: int,
                                owner_id: int, config: dict[str, Any],
                                pack_ids: list[int],
                                topic_filter: list[str],
                                question_count: int,
                                prize_pool: int) -> None:
        """Session insert INSIDE caller's transaction — composes
        atomically with selection ``reserve_plan_tx`` (Agent 09):
        session row + frozen reservations commit or roll back
        together, eliminating the reserve/session race.

        Mutual exclusion (quiz × spontaneous events): xact advisory
        lock на guild + durable-проверка активных событий ДО insert
        — одновременный старт с событием невозможен; блокировка
        снимается сама при терминальном state сессии."""
        from storage import activity_exclusion as _ax
        await _ax.lock_guild_tx(conn, guild_id)
        await _ax.check_or_raise(conn, guild_id, ignore="quiz")
        await conn.execute(
            """
            INSERT INTO quiz_sessions
                (id, guild_id, channel_id, owner_id, state, config,
                 pack_ids, topic_filter, question_count, prize_pool,
                 started_at)
            VALUES ($1,$2,$3,$4,'created',$5,$6,$7,$8,$9,now())
            """,
            session_id, guild_id, channel_id, owner_id,
            json.dumps(config, ensure_ascii=False),
            json.dumps(pack_ids), json.dumps(topic_filter),
            question_count, prize_pool,
        )

    async def create_session(self, *, session_id: str, guild_id: int,
                             channel_id: int, owner_id: int,
                             config: dict[str, Any], pack_ids: list[int],
                             topic_filter: list[str], question_count: int,
                             prize_pool: int) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                await self.create_session_tx(
                    conn, session_id=session_id, guild_id=guild_id,
                    channel_id=channel_id, owner_id=owner_id,
                    config=config, pack_ids=pack_ids,
                    topic_filter=topic_filter,
                    question_count=question_count,
                    prize_pool=prize_pool)

    async def get_session(self, session_id: str) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "SELECT * FROM quiz_sessions WHERE id=$1::uuid", session_id)
            return _decode_row(row) if row else None

    async def active_session_for_guild(self, guild_id: int) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                SELECT * FROM quiz_sessions
                WHERE guild_id=$1 AND state NOT IN ('finished','cancelled','failed')
                ORDER BY created_at DESC LIMIT 1
                """,
                guild_id,
            )
            return _decode_row(row) if row else None

    async def update_session(self, session_id: str, **fields: Any) -> None:
        allowed = {"state", "config", "pack_ids", "topic_filter",
                   "question_count", "question_index", "prize_pool",
                   "slowmode_original", "channel_overwrites",
                   "announcement_message_id",
                   "current_round_id", "started_at", "finished_at"}
        sets = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            sets.append(f"{k} = ${len(vals)+2}")
            if k in {"config", "pack_ids", "topic_filter",
                     "channel_overwrites"} \
                    and v is not None and not isinstance(v, str):
                vals.append(json.dumps(v, ensure_ascii=False))
            else:
                vals.append(v)
        if not sets:
            return
        sets.append("updated_at = now()")
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                f"UPDATE quiz_sessions SET {', '.join(sets)} WHERE id=$1::uuid",
                session_id, *vals)

    async def create_round(self, *, round_id: str, session_id: str, seq: int,
                           question_id: int | None) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                """
                INSERT INTO quiz_rounds (id, session_id, seq, question_id, state)
                VALUES ($1::uuid,$2::uuid,$3,$4,'prepared')
                ON CONFLICT (session_id, seq) DO NOTHING
                """,
                round_id, session_id, seq, question_id,
            )

    async def get_round(self, round_id: str) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "SELECT * FROM quiz_rounds WHERE id=$1::uuid", round_id)
            return _decode_row(row) if row else None

    async def current_round_for_session(self, session_id: str) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                SELECT * FROM quiz_rounds
                WHERE session_id=$1::uuid
                  AND state IN ('prepared','question_open','closing','cleanup','result')
                ORDER BY seq DESC LIMIT 1
                """,
                session_id,
            )
            return _decode_row(row) if row else None

    async def update_round(self, round_id: str, **fields: Any) -> None:
        allowed = {"state", "deadline_at", "opened_at", "closed_at",
                   "question_message_id", "reminder_message_id",
                   "result_message_id", "automod_rule_id", "automod_generation"}
        sets = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            sets.append(f"{k} = ${len(vals)+2}")
            vals.append(v)
        if not sets:
            return
        sets.append("updated_at = now()")
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                f"UPDATE quiz_rounds SET {', '.join(sets)} WHERE id=$1::uuid",
                round_id, *vals)

    async def mark_question_shown(self, question_id: int, session_id: str,
                                  round_id: str | None) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                await conn.execute(
                    """
                    INSERT INTO quiz_question_history
                        (question_id, session_id, round_id, shown_at)
                    VALUES ($1,$2,$3::uuid,now())
                    """,
                    question_id, session_id, round_id,
                )
                await conn.execute(
                    """
                    UPDATE quiz_questions
                    SET shown_count = shown_count + 1,
                        last_shown_at = now(),
                        updated_at = now()
                    WHERE id=$1
                    """,
                    question_id,
                )

    # ------------------------------------------------ answers/scoring

    async def record_answer(self, *, session_id: str, round_id: str,
                            user_id: int, answer_source: str,
                            score: int, elapsed_ms: int,
                            matched_answer: str,
                            received_at: float) -> dict[str, Any] | None:
        """Атомарно сохранить правильный ответ. None — дубликат/фенсинг.

        Settlement сериализован с close/annul общим advisory lock на
        round_id: либо ответ коммитится до перевода раунда в closing
        (и попадает в snapshot), либо после — и отсекается EXISTS-guard.
        Своевременность проверяется по ``received_at`` (время поступления
        события), а не по времени выполнения SQL.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                await conn.execute(
                    "SELECT pg_advisory_xact_lock("
                    "hashtext('quiz_round'), hashtext($1::text))",
                    round_id)
                row = await conn.fetchrow(
                    """
                    INSERT INTO quiz_answers
                        (session_id, round_id, user_id, answer_source,
                         score, elapsed_ms, matched_answer)
                    SELECT $1::uuid,$2::uuid,$3,$4,$5,$6,$7
                    WHERE EXISTS (
                        SELECT 1
                        FROM quiz_rounds r
                        JOIN quiz_sessions s ON s.id = r.session_id
                        WHERE r.id = $2::uuid
                          AND r.session_id = $1::uuid
                          AND r.state = 'question_open'
                          AND r.deadline_at IS NOT NULL
                          AND r.deadline_at > to_timestamp($8)
                          AND r.closed_at IS NULL
                          AND r.automod_generation > 0
                          AND s.state NOT IN ('finished','cancelled','failed')
                    )
                    ON CONFLICT (session_id, round_id, user_id) DO NOTHING
                    RETURNING *
                    """,
                    session_id, round_id, user_id, answer_source,
                    score, elapsed_ms, matched_answer[:200], received_at,
                )
            return _decode_row(row) if row else None

    async def begin_round_close(self, round_id: str) -> bool:
        """Атомарно перевести раунд question_open → closing под тем же
        advisory lock, что и record_answer. True — переход наш.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                await conn.execute(
                    "SELECT pg_advisory_xact_lock("
                    "hashtext('quiz_round'), hashtext($1::text))",
                    round_id)
                row = await conn.fetchrow(
                    """
                    UPDATE quiz_rounds
                    SET state='closing', closed_at=now(), updated_at=now()
                    WHERE id=$1::uuid AND state='question_open'
                    RETURNING id
                    """,
                    round_id)
                return row is not None

    async def answers_for_round(self, round_id: str) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                "SELECT * FROM quiz_answers WHERE round_id=$1::uuid "
                "ORDER BY score DESC, elapsed_ms ASC, created_at ASC",
                round_id)
            return _decode_rows(rows)

    async def session_scores(self, session_id: str) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT user_id,
                       SUM(score) AS total_score,
                       COUNT(*) AS correct_count,
                       SUM(elapsed_ms) AS total_time_ms,
                       MIN(elapsed_ms) AS fastest_ms
                FROM quiz_answers
                WHERE session_id=$1::uuid
                GROUP BY user_id
                ORDER BY total_score DESC,
                         correct_count DESC,
                         total_time_ms ASC,
                         user_id ASC
                """,
                session_id,
            )
            return _decode_rows(rows)

    async def upsert_player_stats(self, guild_id: int, user_id: int,
                                  delta_score: int, correct: int,
                                  elapsed_ms: int,
                                  is_first_correct: bool) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                """
                INSERT INTO quiz_player_stats
                    (guild_id, user_id, total_score, correct_count,
                     total_time_ms, sessions_played, first_correct_count,
                     fastest_ms, updated_at)
                VALUES ($1,$2,$3,$4,$5,1,$6,$7,now())
                ON CONFLICT (guild_id, user_id) DO UPDATE SET
                    total_score = quiz_player_stats.total_score + EXCLUDED.total_score,
                    correct_count = quiz_player_stats.correct_count + EXCLUDED.correct_count,
                    total_time_ms = quiz_player_stats.total_time_ms + EXCLUDED.total_time_ms,
                    sessions_played = quiz_player_stats.sessions_played + 1,
                    first_correct_count = quiz_player_stats.first_correct_count + EXCLUDED.first_correct_count,
                    fastest_ms = CASE
                        WHEN quiz_player_stats.fastest_ms IS NULL THEN EXCLUDED.fastest_ms
                        WHEN EXCLUDED.fastest_ms IS NULL THEN quiz_player_stats.fastest_ms
                        ELSE LEAST(quiz_player_stats.fastest_ms, EXCLUDED.fastest_ms)
                    END,
                    updated_at = now()
                """,
                guild_id, user_id, delta_score, correct, elapsed_ms,
                1 if is_first_correct else 0, elapsed_ms,
            )

    async def apply_session_stats(self, session_id: str, guild_id: int,
                                  rows: list[dict[str, Any]]) -> bool:
        """Атомарно применить player stats всей сессии.

        Claim stats_applied + все upsert'ы — одна транзакция: падение
        между игроками откатывает всё, stats_applied не выставляется
        до фактического применения. False — уже применено ранее.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                claimed = await conn.fetchrow(
                    """
                    UPDATE quiz_sessions
                    SET stats_applied=TRUE, updated_at=now()
                    WHERE id=$1::uuid AND stats_applied=FALSE
                    RETURNING id
                    """,
                    session_id)
                if claimed is None:
                    return False
                for r in rows:
                    await conn.execute(
                        """
                        INSERT INTO quiz_player_stats
                            (guild_id, user_id, total_score, correct_count,
                             total_time_ms, sessions_played,
                             first_correct_count, fastest_ms, updated_at)
                        VALUES ($1,$2,$3,$4,$5,1,0,$6,now())
                        ON CONFLICT (guild_id, user_id) DO UPDATE SET
                            total_score = quiz_player_stats.total_score
                                + EXCLUDED.total_score,
                            correct_count = quiz_player_stats.correct_count
                                + EXCLUDED.correct_count,
                            total_time_ms = quiz_player_stats.total_time_ms
                                + EXCLUDED.total_time_ms,
                            sessions_played = quiz_player_stats.sessions_played
                                + 1,
                            fastest_ms = CASE
                                WHEN quiz_player_stats.fastest_ms IS NULL
                                    THEN EXCLUDED.fastest_ms
                                WHEN EXCLUDED.fastest_ms IS NULL
                                    THEN quiz_player_stats.fastest_ms
                                ELSE LEAST(quiz_player_stats.fastest_ms,
                                           EXCLUDED.fastest_ms)
                            END,
                            updated_at = now()
                        """,
                        guild_id, int(r["user_id"]),
                        int(r["total_score"]), int(r["correct_count"]),
                        int(r.get("total_time_ms") or 0),
                        int(r.get("fastest_ms") or 0) or None,
                    )
                return True

    async def sessions_needing_finalize(self) -> list[dict[str, Any]]:
        """finished-сессии без finalized_at — кандидаты на доведение
        финализации после рестарта (rewards идемпотентны по grant_key,
        stats — по stats_applied)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT * FROM quiz_sessions
                WHERE state='finished' AND finalized_at IS NULL
                ORDER BY finished_at
                """)
            return _decode_rows(rows)

    # ------------------------------------------------ restrictions ledger

    async def add_restriction(self, *, guild_id: int, channel_id: int,
                              user_id: int, session_id: str, round_id: str,
                              original_send_messages: bool | None,
                              release_after: Any) -> int:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                INSERT INTO quiz_restrictions
                    (guild_id, channel_id, user_id, session_id, round_id,
                     original_send_messages, applied_send_messages, status,
                     release_after)
                VALUES ($1,$2,$3,$4::uuid,$5::uuid,$6,FALSE,'pending_apply',$7)
                RETURNING id
                """,
                guild_id, channel_id, user_id, session_id, round_id,
                original_send_messages, release_after,
            )
            return int(row["id"])

    async def mark_restriction_applied(self, restriction_id: int) -> bool:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            res = await conn.execute(
                """
                UPDATE quiz_restrictions
                SET status='active', applied_at=now(), updated_at=now()
                WHERE id=$1 AND status='pending_apply'
                """,
                restriction_id,
            )
            return res == "UPDATE 1"

    async def mark_restriction_failed(self, restriction_id: int,
                                      note: str) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                """
                UPDATE quiz_restrictions
                SET status='failed', conflict_note=$2, updated_at=now()
                WHERE id=$1
                """,
                restriction_id, note[:500],
            )

    async def pending_release_restrictions(self, session_id: str | None = None,
                                           round_id: str | None = None
                                           ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if session_id:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_restrictions
                    WHERE session_id=$1::uuid
                      AND status IN ('pending_apply','active','pending_release','failed')
                    ORDER BY id
                    """,
                    session_id)
            elif round_id:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_restrictions
                    WHERE round_id=$1::uuid
                      AND status IN ('pending_apply','active','pending_release','failed')
                    ORDER BY id
                    """,
                    round_id)
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_restrictions
                    WHERE status IN ('pending_apply','active','pending_release','failed')
                    ORDER BY id LIMIT 500
                    """)
            return _decode_rows(rows)

    async def mark_restriction_released(self, restriction_id: int,
                                        conflict: str | None = None) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if conflict:
                await conn.execute(
                    """
                    UPDATE quiz_restrictions
                    SET status='conflict', conflict_note=$2,
                        released_at=now(), updated_at=now()
                    WHERE id=$1
                    """,
                    restriction_id, conflict[:500])
            else:
                await conn.execute(
                    """
                    UPDATE quiz_restrictions
                    SET status='released', released_at=now(), updated_at=now()
                    WHERE id=$1
                    """,
                    restriction_id)

    async def get_restriction(self, restriction_id: int
                              ) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "SELECT * FROM quiz_restrictions WHERE id=$1",
                restriction_id)
            return _decode_row(row) if row else None

    async def overdue_restrictions(self, limit: int = 200) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT * FROM quiz_restrictions
                WHERE status IN ('active','pending_apply','pending_release','failed')
                  AND release_after IS NOT NULL
                  AND release_after < now() - interval '2 minutes'
                ORDER BY release_after LIMIT $1
                """,
                limit)
            return _decode_rows(rows)

    async def sessions_with_slowmode_original(self, guild_id: int | None = None
                                              ) -> list[dict[str, Any]]:
        """Все сессии с невосстановленным slowmode — независимо от state.

        Обязательство восстановления не должно теряться после перехода
        сессии в finished/cancelled/failed.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if guild_id is None:
                rows = await conn.fetch(
                    "SELECT * FROM quiz_sessions "
                    "WHERE slowmode_original IS NOT NULL")
            else:
                rows = await conn.fetch(
                    "SELECT * FROM quiz_sessions "
                    "WHERE guild_id=$1 AND slowmode_original IS NOT NULL",
                    guild_id)
            return _decode_rows(rows)

    async def sessions_with_channel_overwrites(
            self, guild_id: int | None = None
    ) -> list[dict[str, Any]]:
        """Сессии с неприменённым обязательством восстановления
        канальных permission-overwrites (V2 session restrictions)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if guild_id is None:
                rows = await conn.fetch(
                    "SELECT * FROM quiz_sessions "
                    "WHERE channel_overwrites IS NOT NULL")
            else:
                rows = await conn.fetch(
                    "SELECT * FROM quiz_sessions "
                    "WHERE guild_id=$1 AND channel_overwrites IS NOT NULL",
                    guild_id)
            return _decode_rows(rows)

    async def claim_session_stats(self, session_id: str) -> bool:
        """Атомарно claim'нуть применение player stats (один раз)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            res = await conn.execute(
                """
                UPDATE quiz_sessions SET stats_applied=TRUE, updated_at=now()
                WHERE id=$1::uuid AND stats_applied=FALSE
                """,
                session_id)
            return res == "UPDATE 1"

    async def finalize_session_state(self, session_id: str,
                                     cancelled: bool) -> bool:
        """Терминальный переход сессии. True — переход выполнен нами.

        failed→finished/cancelled запрещён: failed считается терминальным.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            target = "cancelled" if cancelled else "finished"
            row = await conn.fetchrow(
                """
                UPDATE quiz_sessions
                SET state=$2, finished_at=now(), finalized_at=now(),
                    updated_at=now()
                WHERE id=$1::uuid
                  AND state NOT IN ('cancelled','failed')
                  AND finalized_at IS NULL
                RETURNING id
                """,
                session_id, target)
            return row is not None

    # ------------------------------------------------ automod state

    async def upsert_automod_state(self, *, session_id: str, round_id: str | None,
                                   guild_id: int, channel_id: int,
                                   rule_id: int | None, generation: int,
                                   patterns: list[str], status: str,
                                   contract_version: str | None = None) -> int:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                INSERT INTO quiz_automod_state
                    (session_id, round_id, guild_id, channel_id, rule_id,
                     generation, patterns, contract_version, status)
                VALUES ($1::uuid,$2::uuid,$3,$4,$5,$6,$7,$8,$9)
                RETURNING id
                """,
                session_id, round_id, guild_id, channel_id, rule_id,
                generation, json.dumps(patterns), contract_version,
                status,
            )
            return int(row["id"])

    async def update_automod_state(self, state_id: int, **fields: Any) -> None:
        allowed = {"rule_id", "generation", "patterns", "status",
                   "contract_version"}
        sets = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            sets.append(f"{k} = ${len(vals)+2}")
            vals.append(json.dumps(v) if k == "patterns" and not isinstance(v, str) else v)
        if not sets:
            return
        sets.append("updated_at = now()")
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            await conn.execute(
                f"UPDATE quiz_automod_state SET {', '.join(sets)} WHERE id=$1",
                state_id, *vals)

    async def active_automod_states(self, guild_id: int | None = None
                                    ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if guild_id is None:
                rows = await conn.fetch(
                    "SELECT * FROM quiz_automod_state WHERE status='active' ORDER BY id")
            else:
                rows = await conn.fetch(
                    "SELECT * FROM quiz_automod_state WHERE guild_id=$1 AND status='active' ORDER BY id",
                    guild_id)
            return _decode_rows(rows)

    async def automod_states_for_session(self, session_id: str,
                                         statuses: tuple = ("active",)
                                         ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT * FROM quiz_automod_state
                WHERE session_id=$1::uuid AND status = ANY($2)
                ORDER BY id
                """,
                session_id, list(statuses))
            return _decode_rows(rows)

    async def creating_automod_states(self, older_than_seconds: int = 600,
                                      guild_id: int | None = None
                                      ) -> list[dict[str, Any]]:
        """Ledger-строки 'creating' старше порога — кандидаты на failed
        (падение между create intent и сохранением rule_id либо зависший
        create)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if guild_id is None:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_automod_state
                    WHERE status='creating'
                      AND created_at < now() - make_interval(secs => $1)
                    ORDER BY id
                    """,
                    older_than_seconds)
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_automod_state
                    WHERE status='creating' AND guild_id=$2
                      AND created_at < now() - make_interval(secs => $1)
                    ORDER BY id
                    """,
                    older_than_seconds, guild_id)
            return _decode_rows(rows)

    # ------------------------------------------------ rewards

    async def record_reward(self, *, grant_key: str, session_id: str,
                            guild_id: int, user_id: int, amount: int,
                            rank: int | None) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                INSERT INTO quiz_reward_ledger
                    (grant_key, session_id, guild_id, user_id, amount, rank,
                     status, next_attempt_at)
                VALUES ($1,$2::uuid,$3,$4,$5,$6,'pending',now())
                ON CONFLICT (grant_key) DO NOTHING
                RETURNING *
                """,
                grant_key, session_id, guild_id, user_id, amount, rank,
            )
            if row is None:
                row = await conn.fetchrow(
                    "SELECT * FROM quiz_reward_ledger WHERE grant_key=$1",
                    grant_key)
            return _decode_row(row) if row else None

    async def claim_reward(self, grant_key: str,
                           lease_seconds: int = 120) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                UPDATE quiz_reward_ledger
                SET status='processing', attempts=attempts+1,
                    locked_until=now() + ($2 || ' seconds')::interval
                WHERE grant_key=$1
                  AND (status='pending'
                       OR (status='processing' AND locked_until < now()))
                RETURNING *
                """,
                grant_key, str(lease_seconds))
            return _decode_row(row) if row else None

    async def complete_reward(self, grant_key: str,
                              attempts: int | None = None) -> bool:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if attempts is None:
                res = await conn.execute(
                    """
                    UPDATE quiz_reward_ledger
                    SET status='completed', completed_at=now(),
                        locked_until=NULL, last_error=NULL
                    WHERE grant_key=$1 AND status='processing'
                    """,
                    grant_key)
            else:
                res = await conn.execute(
                    """
                    UPDATE quiz_reward_ledger
                    SET status='completed', completed_at=now(),
                        locked_until=NULL, last_error=NULL
                    WHERE grant_key=$1 AND status='processing'
                      AND attempts=$2
                    """,
                    grant_key, attempts)
            return res == "UPDATE 1"

    async def fail_reward(self, grant_key: str, attempts: int,
                          error: str, delay_seconds: float = 30.0) -> bool:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            res = await conn.execute(
                """
                UPDATE quiz_reward_ledger
                SET status='pending', locked_until=NULL,
                    next_attempt_at=now() + ($3 || ' seconds')::interval,
                    last_error=$4
                WHERE grant_key=$1 AND status='processing' AND attempts=$2
                """,
                grant_key, attempts, str(max(0.0, delay_seconds)),
                (error or "")[:300])
            return res == "UPDATE 1"

    async def pending_rewards(self, limit: int = 50) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT * FROM quiz_reward_ledger
                WHERE (
                    status='pending'
                    AND (next_attempt_at IS NULL OR next_attempt_at <= now())
                ) OR (
                    status='processing' AND locked_until < now()
                )
                ORDER BY created_at LIMIT $1
                """,
                limit)
            return _decode_rows(rows)

    # ------------------------------------------------ public stats/history

    async def top_players(self, guild_id: int, limit: int = 10
                          ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT * FROM quiz_player_stats
                WHERE guild_id=$1
                ORDER BY total_score DESC, correct_count DESC,
                         total_time_ms ASC, user_id ASC
                LIMIT $2
                """,
                guild_id, limit)
            return _decode_rows(rows)

    async def player_stats(self, guild_id: int, user_id: int
                           ) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                "SELECT * FROM quiz_player_stats WHERE guild_id=$1 AND user_id=$2",
                guild_id, user_id)
            return _decode_row(row) if row else None

    async def list_unfinished_sessions(self) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT * FROM quiz_sessions
                WHERE state NOT IN ('finished','cancelled','failed')
                ORDER BY created_at
                """)
            return _decode_rows(rows)

    async def recent_sessions(self, guild_id: int, limit: int = 10
                              ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT * FROM quiz_sessions
                WHERE guild_id=$1 AND state='finished'
                ORDER BY finished_at DESC NULLS LAST LIMIT $2
                """,
                guild_id, limit)
            return _decode_rows(rows)

    async def session_rounds(self, session_id: str) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                "SELECT * FROM quiz_rounds WHERE session_id=$1::uuid ORDER BY seq",
                session_id)
            return _decode_rows(rows)

    async def recent_history(self, guild_id: int, limit: int = 10
                             ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT h.shown_at, q.id AS question_id, q.text,
                       q.theme_name, q.round_name, p.name AS pack_name
                FROM quiz_question_history h
                JOIN quiz_questions q ON q.id = h.question_id
                JOIN quiz_sessions s ON s.id = h.session_id
                LEFT JOIN quiz_packs p ON p.id = q.pack_id
                WHERE s.guild_id=$1
                ORDER BY h.shown_at DESC LIMIT $2
                """,
                guild_id, limit)
            return _decode_rows(rows)

    async def recently_shown_question_ids(self, days: int = 30,
                                          limit: int = 5000
                                          ) -> set[int]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT DISTINCT question_id
                FROM quiz_question_history
                WHERE shown_at > now() - ($1 || ' days')::interval
                LIMIT $2
                """,
                str(days), limit)
            return {int(r["question_id"]) for r in rows}

    async def duplicate_fingerprints(self) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT fingerprint, count(*) AS c,
                       array_agg(id ORDER BY id) AS ids
                FROM quiz_questions
                WHERE status='active'
                GROUP BY fingerprint
                HAVING count(*) > 1
                ORDER BY c DESC LIMIT 200
                """)
            return _decode_rows(rows)


quiz_time_store = QuizTimeStore()
