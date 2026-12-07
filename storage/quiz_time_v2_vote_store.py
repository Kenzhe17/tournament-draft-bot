"""Quiz Time V3 — durable community-vote polls.

Две таблицы::

- ``quiz_v2_polls`` — один блок голосования сессии: options
  (snapshot offered topics), deadline, winner, message binding,
  state open|closed|cancelled.
- ``quiz_v2_poll_votes`` — голоса (poll_id, user_id) -> choice_index;
  change-vote = upsert, UNIQUE(poll_id,user_id) — один голос на
  участника, изменение до deadline разрешено.

Атомарность: ``cast_vote`` и ``finalize_poll`` работают в транзакции;
finalize — CAS ``open -> closed`` + tally + winner в ОДНОЙ
транзакции, повторный finalize возвращает уже записанный winner
(idempotent, никогда не перерисовывает committed winner).
"""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from storage.db import get_pool

POLL_OPEN = "open"
POLL_CLOSED = "closed"
POLL_CANCELLED = "cancelled"

VOTE_DDL = """
CREATE TABLE IF NOT EXISTS quiz_v2_polls (
    id            TEXT PRIMARY KEY,
    session_id    UUID NOT NULL,
    guild_id      BIGINT NOT NULL,
    block_seq     INTEGER NOT NULL,
    state         TEXT NOT NULL DEFAULT 'open',
    options       JSONB NOT NULL DEFAULT '[]'::jsonb,
    deadline_at   TIMESTAMPTZ NOT NULL,
    message_id    BIGINT,
    channel_id    BIGINT,
    winner_topic  TEXT NOT NULL DEFAULT '',
    winner_label  TEXT NOT NULL DEFAULT '',
    vote_count    INTEGER NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at     TIMESTAMPTZ,
    finalized_at  TIMESTAMPTZ,
    UNIQUE (session_id, block_seq)
);
CREATE INDEX IF NOT EXISTS quiz_v2_polls_session_idx
    ON quiz_v2_polls (session_id, block_seq);
CREATE INDEX IF NOT EXISTS quiz_v2_polls_state_idx
    ON quiz_v2_polls (guild_id, state);

CREATE TABLE IF NOT EXISTS quiz_v2_poll_votes (
    poll_id      TEXT NOT NULL REFERENCES quiz_v2_polls(id)
                 ON DELETE CASCADE,
    guild_id     BIGINT NOT NULL,
    user_id      BIGINT NOT NULL,
    choice_index INTEGER NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (poll_id, user_id)
);
CREATE INDEX IF NOT EXISTS quiz_v2_poll_votes_poll_idx
    ON quiz_v2_poll_votes (poll_id, choice_index);
"""

_ddl_guard: dict[str, list] = {}
_DDL_LOCK_KEY = 0x51545654  # 'QTVT'


def new_poll_id() -> str:
    return uuid.uuid4().hex[:16]


def _aware_utc(value: datetime | str) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class QuizTimeV2VoteStore:
    """Polls + ballots. Явный DDL через ``ensure_schema`` (startup
    migration hook), все записи — в транзакциях."""

    async def ensure_schema(self, conn: Any | None = None) -> None:
        if conn is not None:
            await conn.execute(VOTE_DDL)
            return
        import asyncio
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
            pool = await get_pool()
            async with pool.acquire() as acq:
                await acq.execute("SELECT pg_advisory_lock($1)",
                                  _DDL_LOCK_KEY)
                try:
                    await acq.execute(VOTE_DDL)
                finally:
                    await acq.execute(
                        "SELECT pg_advisory_unlock($1)", _DDL_LOCK_KEY)
            guard[1] = True

    # ---------------------------------------------------------- open

    async def open_poll(self, *, session_id: str, guild_id: int,
                        block_seq: int, options: list[dict[str, Any]],
                        deadline_at: datetime,
                        channel_id: int | None = None,
                        poll_id: str | None = None) -> dict[str, Any]:
        """Создать открытый poll. Идемпотентно по (session,block_seq):
        повторный вызов с теми же options возвращает существующий."""
        pid = poll_id or new_poll_id()
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self.ensure_schema(conn)
            row = await conn.fetchrow(
                """
                INSERT INTO quiz_v2_polls
                    (id, session_id, guild_id, block_seq, options,
                     deadline_at, channel_id)
                VALUES ($1,$2,$3,$4,$5,$6,$7)
                ON CONFLICT (session_id, block_seq) DO NOTHING
                RETURNING *
                """,
                pid, str(session_id), int(guild_id), int(block_seq),
                json.dumps(options, ensure_ascii=False),
                _aware_utc(deadline_at),
                int(channel_id) if channel_id else None)
            if row is None:
                row = await conn.fetchrow(
                    """
                    SELECT * FROM quiz_v2_polls
                    WHERE session_id=$1 AND block_seq=$2
                    """, str(session_id), int(block_seq))
            return dict(row)

    async def bind_message(self, poll_id: str, *, message_id: int,
                           channel_id: int) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE quiz_v2_polls
                SET message_id=$2, channel_id=$3
                WHERE id=$1 AND state='open'
                """, str(poll_id), int(message_id), int(channel_id))

    # ---------------------------------------------------------- read

    async def get_poll(self, poll_id: str) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM quiz_v2_polls WHERE id=$1", str(poll_id))
            return dict(row) if row else None

    async def poll_for_block(self, session_id: str,
                             block_seq: int) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT * FROM quiz_v2_polls
                WHERE session_id=$1 AND block_seq=$2
                """, str(session_id), int(block_seq))
            return dict(row) if row else None

    async def open_poll_for_session(self, session_id: str
                                    ) -> dict[str, Any] | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT * FROM quiz_v2_polls
                WHERE session_id=$1 AND state='open'
                ORDER BY block_seq DESC LIMIT 1
                """, str(session_id))
            return dict(row) if row else None

    async def list_polls(self, session_id: str) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM quiz_v2_polls
                WHERE session_id=$1 ORDER BY block_seq
                """, str(session_id))
            return [dict(r) for r in rows]

    async def recent_winners(self, session_id: str, *, limit: int = 2
                             ) -> list[str]:
        """Последние winning topic slugs (для anti-repeat правила)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT winner_topic FROM quiz_v2_polls
                WHERE session_id=$1 AND state='closed'
                  AND winner_topic <> ''
                ORDER BY block_seq DESC LIMIT $2
                """, str(session_id), int(limit))
            return [str(r["winner_topic"]) for r in rows]

    # ---------------------------------------------------------- votes

    async def cast_vote(self, poll_id: str, *, guild_id: int,
                        user_id: int, choice_index: int,
                        now: datetime | None = None) -> str:
        """Записать/изменить голос. Возвращает статус:
        ``ok`` | ``closed`` | ``expired`` | ``bad_choice``.

        Атомарно: состояние и deadline проверяются в одной
        транзакции с upsert — stale interaction после deadline не
        может протиснуться."""
        poll = await self.get_poll(poll_id)
        if poll is None:
            return "missing"
        if str(poll["state"]) != POLL_OPEN:
            return "closed"
        options = poll.get("options") or []
        if isinstance(options, str):
            options = json.loads(options)
        if int(choice_index) < 0 or int(choice_index) >= len(options):
            return "bad_choice"
        ts = _aware_utc(now or datetime.now(UTC))
        if ts > _aware_utc(poll["deadline_at"]):
            return "expired"
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self.ensure_schema(conn)
            async with conn.transaction():
                # Re-check под row lock — гонка с finalize.
                row = await conn.fetchrow(
                    """
                    SELECT state, deadline_at FROM quiz_v2_polls
                    WHERE id=$1 FOR UPDATE
                    """, str(poll_id))
                if row is None or str(row["state"]) != POLL_OPEN:
                    return "closed"
                if ts > _aware_utc(row["deadline_at"]):
                    return "expired"
                await conn.execute(
                    """
                    INSERT INTO quiz_v2_poll_votes
                        (poll_id, guild_id, user_id, choice_index)
                    VALUES ($1,$2,$3,$4)
                    ON CONFLICT (poll_id, user_id) DO UPDATE SET
                        choice_index=EXCLUDED.choice_index,
                        updated_at=now()
                    """, str(poll_id), int(guild_id), int(user_id),
                    int(choice_index))
                await conn.execute(
                    """
                    UPDATE quiz_v2_polls SET vote_count=
                        (SELECT count(*) FROM quiz_v2_poll_votes
                         WHERE poll_id=$1)
                    WHERE id=$1
                    """, str(poll_id))
        return "ok"

    async def tally(self, poll_id: str) -> dict[int, int]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT choice_index, count(*) AS n
                FROM quiz_v2_poll_votes WHERE poll_id=$1
                GROUP BY choice_index
                """, str(poll_id))
            return {int(r["choice_index"]): int(r["n"]) for r in rows}

    async def user_vote(self, poll_id: str,
                        user_id: int) -> int | None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            v = await conn.fetchval(
                """
                SELECT choice_index FROM quiz_v2_poll_votes
                WHERE poll_id=$1 AND user_id=$2
                """, str(poll_id), int(user_id))
            return int(v) if v is not None else None

    # ------------------------------------------------------- finalize

    async def finalize_poll(self, poll_id: str, *,
                            rng: Any = None) -> dict[str, Any] | None:
        """CAS open->closed + подсчёт + выбор победителя — одна
        транзакция. Идемпотентно: уже closed poll возвращает
        сохранённый winner (committed winner никогда не
        перерисовывается). ``rng`` — random.Random для tie-break/
        zero-vote (тестируемость)."""
        import random as _random
        rng = rng or _random.Random()
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self.ensure_schema(conn)
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    SELECT * FROM quiz_v2_polls WHERE id=$1 FOR UPDATE
                    """, str(poll_id))
                if row is None:
                    return None
                poll = dict(row)
                state = str(poll["state"])
                if state == POLL_CANCELLED:
                    return poll
                if state == POLL_CLOSED:
                    return poll  # committed winner — replay
                options = poll.get("options") or []
                if isinstance(options, str):
                    options = json.loads(options)
                votes = await conn.fetch(
                    """
                    SELECT choice_index, count(*) AS n
                    FROM quiz_v2_poll_votes WHERE poll_id=$1
                    GROUP BY choice_index
                    """, str(poll_id))
                tally = {int(v["choice_index"]): int(v["n"])
                         for v in votes}
                total = sum(tally.values())
                if total == 0:
                    # Никто не проголосовал — случайный offered topic.
                    idx = rng.randrange(len(options)) if options else 0
                else:
                    best = max(tally.values())
                    leaders = sorted(i for i, n in tally.items()
                                     if n == best)
                    idx = rng.choice(leaders)
                winner = options[idx] if options and idx < len(options) \
                    else {}
                winner_topic = str(winner.get("topic") or "")
                winner_label = str(winner.get("label") or winner_topic)
                await conn.execute(
                    """
                    UPDATE quiz_v2_polls
                    SET state='closed', closed_at=now(),
                        winner_topic=$2, winner_label=$3,
                        vote_count=$4
                    WHERE id=$1
                    """, str(poll_id), winner_topic, winner_label,
                    int(total))
                poll.update({
                    "state": POLL_CLOSED, "winner_topic": winner_topic,
                    "winner_label": winner_label, "vote_count": total,
                    "tally": tally})
                return poll

    async def cancel_poll(self, poll_id: str, *,
                          reason: str = "") -> None:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE quiz_v2_polls SET state='cancelled'
                WHERE id=$1 AND state='open'
                """, str(poll_id))

    async def cancel_open_polls(self, session_id: str) -> int:
        pool = await get_pool()
        async with pool.acquire() as conn:
            res = await conn.execute(
                """
                UPDATE quiz_v2_polls SET state='cancelled'
                WHERE session_id=$1 AND state='open'
                """, str(session_id))
            try:
                return int(str(res).split()[-1])
            except Exception:
                return 0
