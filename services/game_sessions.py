"""Durable paid-game sessions for /games minigames (economy integrity).

P0-hardened:
- per-game runtime kill switch in admin_config_values, audited via
  admin_config_store.set_value (history + admin_audit_log),
  fail-CLOSED on any read problem incl. malformed config;
- atomic bet debit + session row in ONE transaction, schema ensured
  once per process (no DDL in the game hot path);
- full game state persisted (JSONB) + deadline + message coords so
  committed sessions survive restarts and can be resumed;
- settlement: session row locked FOR UPDATE, single terminal outcome,
  one settle op id per session, credit deduped via match_coin_grants
  inside the SAME transaction — CAS failure => zero financial changes;
- refund only while committed_at IS NULL (pre-commitment cancel);
  committed sessions are never unconditionally refunded — recovery
  resumes them from persisted state or leaves them for the owner.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Optional

from storage.db import get_pool
from storage import admin_config_store
from storage.user_balance_store import user_balance_store, _max_balance

logger = logging.getLogger(__name__)

KILL_SWITCH_KEY = "games.kill_switch"
SESSION_GAMES = {"guess_number", "high_low"}

# View timeouts (seconds) — must mirror the discord.ui.View timeout.
GAME_VIEW_TIMEOUT = {"guess_number": 180, "high_low": 60}
# Grace added to the view deadline before a session counts as orphaned.
DEADLINE_GRACE_SECONDS = 60

TERMINAL_RESULTS = {
    "won", "lost", "cancelled", "surrendered", "timeout",
    "refunded", "interrupted",
}
# Results that never move coins.
NO_CREDIT_RESULTS = {"lost", "surrendered", "timeout", "interrupted"}

_SCHEMA_READY = False

_DDL = """
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS committed_at TIMESTAMPTZ;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS ended_reason TEXT;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS settled_amount INTEGER NOT NULL DEFAULT 0;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS debit_op_id TEXT;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS settle_op_id TEXT;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS state JSONB;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS state_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS deadline TIMESTAMPTZ;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS channel_id BIGINT;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS message_id BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_minigame_sessions_active_user
    ON minigame_sessions (guild_id, player1_id, game_id)
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_minigame_sessions_active_deadline
    ON minigame_sessions (deadline) WHERE status = 'active';
CREATE TABLE IF NOT EXISTS match_coin_grants (
    match_id TEXT NOT NULL,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    amount INTEGER NOT NULL,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (match_id, user_id)
);
"""


class GameDisabledError(Exception):
    pass


class InsufficientFundsError(Exception):
    pass


class SessionConflictError(Exception):
    pass


class SchemaNotReadyError(Exception):
    pass


@dataclass
class SessionStart:
    ok: bool
    session_id: Optional[str] = None
    error: Optional[str] = None


async def ensure_schema() -> None:
    """Additive migration — call once at cog_load, NOT per game."""
    global _SCHEMA_READY
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(_DDL)
    _SCHEMA_READY = True


async def _ensure_schema_once() -> None:
    """Lazy one-shot fallback for tests / missed cog_load. Runs the
    DDL at most once per process — never per game."""
    global _SCHEMA_READY
    if not _SCHEMA_READY:
        await ensure_schema()


# ---------------------------------------------------------------------------
# Kill switch (fail-closed)
# ---------------------------------------------------------------------------

async def is_game_enabled(guild_id: int, game_id: str) -> bool:
    """False on: disabled flag, malformed config, ANY read error."""
    try:
        row = await admin_config_store.get_value(guild_id, KILL_SWITCH_KEY)
        if row is None:
            return True
        disabled = row.get("value")
        if disabled is None:
            return True
        if not isinstance(disabled, dict):
            logger.error("games kill-switch malformed value guild=%s -> fail closed",
                         guild_id)
            return False
        return not bool(disabled.get(game_id))
    except Exception:
        logger.exception("games kill-switch read failed guild=%s -> fail closed",
                         guild_id)
        return False


async def get_disabled_games(guild_id: int) -> Optional[dict]:
    """None => read failed (caller must show UNKNOWN)."""
    try:
        row = await admin_config_store.get_value(guild_id, KILL_SWITCH_KEY)
        value = (row or {}).get("value")
        if value is None:
            return {}
        if not isinstance(value, dict):
            logger.error("games kill-switch malformed guild=%s", guild_id)
            return None
        return value
    except Exception:
        logger.exception("games kill-switch list failed guild=%s", guild_id)
        return None


async def set_game_enabled(
    guild_id: int, game_id: str, enabled: bool, *, actor_id: int
) -> None:
    """Optimistic-concurrency update: no lost updates between
    parallel game_off/game_on. Audited by admin_config_store."""
    from storage.admin_config_store import VersionConflictError
    for _ in range(3):
        row = await admin_config_store.get_value(guild_id, KILL_SWITCH_KEY)
        current = (row or {}).get("value")
        if current is not None and not isinstance(current, dict):
            current = {}
        current = dict(current or {})
        version = row.get("version") if row else None
        if enabled:
            current.pop(game_id, None)
        else:
            current[game_id] = True
        try:
            await admin_config_store.set_value(
                guild_id, KILL_SWITCH_KEY, current,
                actor_id=actor_id, expected_version=version,
            )
            return
        except VersionConflictError:
            continue
    raise RuntimeError("games kill-switch update conflict")


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

async def start_paid_session(
    *, guild_id: int, user_id: int, game_id: str, bet: int,
    state: Optional[dict] = None, channel_id: Optional[int] = None,
    message_id: Optional[int] = None,
) -> SessionStart:
    """Atomically: kill-switch check, duplicate guard, debit (FOR UPDATE),
    session insert. DDL is NOT executed here — schema is ensured once
    at cog_load (lazy one-shot fallback only)."""
    if game_id not in SESSION_GAMES:
        return SessionStart(ok=False, error="unsupported_game")
    await _ensure_schema_once()
    if not await is_game_enabled(guild_id, game_id):
        return SessionStart(ok=False, error="disabled")

    session_id = str(uuid.uuid4())
    debit_op = f"mgdebit:{session_id}"
    deadline = _deadline_for(game_id)
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            dup = await conn.fetchrow(
                """
                SELECT session_id FROM minigame_sessions
                WHERE guild_id=$1 AND player1_id=$2 AND game_id=$3
                  AND status='active'
                """,
                guild_id, user_id, game_id,
            )
            if dup:
                return SessionStart(ok=False, error="already_active")

            await user_balance_store._ensure_row(conn, guild_id, user_id)
            bal = await conn.fetchrow(
                "SELECT balance FROM user_balance"
                " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
                guild_id, user_id,
            )
            balance = await user_balance_store._apply_decay(
                conn, guild_id, user_id, bal["balance"]
            )
            if balance < bet:
                return SessionStart(ok=False, error="insufficient")
            await conn.execute(
                "UPDATE user_balance SET balance=$1"
                " WHERE guild_id=$2 AND user_id=$3",
                balance - bet, guild_id, user_id,
            )
            await conn.execute(
                """
                INSERT INTO minigame_sessions
                (session_id, game_id, guild_id, player1_id, player1_bet,
                 status, created_at, debit_op_id, state, deadline,
                 channel_id, message_id)
                VALUES ($1,$2,$3,$4,$5,'active',now(),$6,$7::jsonb,$8,$9,$10)
                """,
                session_id, game_id, guild_id, user_id, bet, debit_op,
                json.dumps(state) if state is not None else None,
                deadline, channel_id, message_id,
            )
    return SessionStart(ok=True, session_id=session_id)


def _deadline_for(game_id: str):
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone.utc) + timedelta(
        seconds=GAME_VIEW_TIMEOUT.get(game_id, 120)
        + DEADLINE_GRACE_SECONDS)


async def record_attempt(
    session_id: str, *, state: Optional[dict] = None,
    deadline=None,
) -> Optional[int]:
    """Count a validated player action; stamps committed_at on the
    first one and persists updated game state. Returns new attempt
    count, None if the session is no longer active."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE minigame_sessions
            SET attempts = attempts + 1,
                committed_at = COALESCE(committed_at, now()),
                state = COALESCE($2::jsonb, state),
                state_version = state_version + 1,
                deadline = COALESCE($3, deadline)
            WHERE session_id=$1 AND status='active'
            RETURNING attempts
            """,
            session_id,
            json.dumps(state) if state is not None else None,
            deadline,
        )
    return int(row["attempts"]) if row else None


async def save_state(
    session_id: str, state: dict, *, deadline=None,
) -> bool:
    """Persist non-attempt state changes (e.g. high_low reveal phase)
    for active sessions only."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE minigame_sessions
            SET state=$2::jsonb, state_version=state_version+1,
                deadline=COALESCE($3, deadline)
            WHERE session_id=$1 AND status='active'
            RETURNING session_id
            """,
            session_id, json.dumps(state), deadline,
        )
    return row is not None


async def get_session(session_id: str) -> Optional[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM minigame_sessions WHERE session_id=$1",
            session_id,
        )
    if not row:
        return None
    d = dict(row)
    if isinstance(d.get("state"), str):
        try:
            d["state"] = json.loads(d["state"])
        except Exception:
            d["state"] = None
    return d


async def bind_message(session_id: str, channel_id: int,
                       message_id: int) -> None:
    """Record where the game card lives (needed for restart resume)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE minigame_sessions SET channel_id=$2, message_id=$3"
            " WHERE session_id=$1 AND status='active'",
            session_id, channel_id, message_id,
        )


async def expired_active_sessions(limit: int = 50) -> list[dict]:
    """Active sessions whose deadline passed — orphan candidates.
    deadline is TIMESTAMPTZ; comparison in SQL avoids tz pitfalls."""
    await _ensure_schema_once()
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT * FROM minigame_sessions
            WHERE status='active' AND (
                (deadline IS NOT NULL AND deadline < now())
                OR (deadline IS NULL AND created_at < now()::timestamp - interval '10 minutes')
            )
            ORDER BY COALESCE(deadline, created_at) ASC
            LIMIT $1
            """,
            limit,
        )
    out = []
    for r in rows:
        d = dict(r)
        if isinstance(d.get("state"), str):
            try:
                d["state"] = json.loads(d["state"])
            except Exception:
                d["state"] = None
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# Settlement — single lock order: session row -> balance row.
# ---------------------------------------------------------------------------

async def _credit_once(
    conn, *, guild_id: int, user_id: int, amount: int, op_id: str
) -> int:
    """Idempotent credit inside caller's transaction (dedupe on
    match_coin_grants). Returns actually credited amount."""
    if amount <= 0:
        return 0
    row = await conn.fetchrow(
        """
        INSERT INTO match_coin_grants (match_id, guild_id, user_id, amount)
        VALUES ($1,$2,$3,$4)
        ON CONFLICT (match_id, user_id) DO NOTHING
        RETURNING amount
        """,
        op_id, guild_id, user_id, amount,
    )
    if row is not None:
        granted = int(row["amount"])
    else:
        existing = await conn.fetchrow(
            "SELECT amount FROM match_coin_grants"
            " WHERE match_id=$1 AND user_id=$2",
            op_id, user_id,
        )
        return int(existing["amount"]) if existing else 0

    await user_balance_store._ensure_row(conn, guild_id, user_id)
    bal = await conn.fetchrow(
        "SELECT balance FROM user_balance"
        " WHERE guild_id=$1 AND user_id=$2 FOR UPDATE",
        guild_id, user_id,
    )
    balance = await user_balance_store._apply_decay(
        conn, guild_id, user_id, bal["balance"]
    )
    add = min(granted, max(0, _max_balance() - balance))
    await conn.execute(
        "UPDATE user_balance SET balance=$1 WHERE guild_id=$2 AND user_id=$3",
        balance + add, guild_id, user_id,
    )
    await conn.execute(
        "UPDATE match_coin_grants SET amount=$1"
        " WHERE match_id=$2 AND user_id=$3",
        add, op_id, user_id,
    )
    return add


_TERMINAL_WINNER = {"won"}


async def finish_session(
    session_id: str,
    *,
    result: str,
    credit_amount: int = 0,
    credit_user_id: Optional[int] = None,
    reason: str = "",
) -> Optional[int]:
    """Settle a session exactly once. Returns the actually credited
    amount if THIS call performed the settlement, None otherwise
    (already settled / invalid / session missing).

    Guarantees:
    - session row locked FOR UPDATE before any financial op;
    - single settle op id `mgsettle:{session_id}` for ALL outcomes;
    - credit deduped via match_coin_grants in the same transaction;
    - CAS on status='active': if it fails, the whole tx rolls back —
      no financial changes;
    - one terminal outcome per session.
    """
    if result not in TERMINAL_RESULTS:
        raise ValueError(f"invalid terminal result: {result}")
    if credit_amount < 0:
        raise ValueError("credit_amount must be >= 0")
    if result == "cancelled":
        # 'cancelled' is only the pre-commitment refund path;
        # committed sessions must go through explicit results.
        raise ValueError("use refund_if_uncommitted for cancels")
    if result in NO_CREDIT_RESULTS and credit_amount:
        raise ValueError(f"{result} cannot credit coins")

    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            sess = await conn.fetchrow(
                "SELECT * FROM minigame_sessions"
                " WHERE session_id=$1 FOR UPDATE",
                session_id,
            )
            if not sess or sess["status"] != "active":
                return None
            guild_id = sess["guild_id"]
            user_id = credit_user_id or sess["player1_id"]
            # payout only ever goes to the session owner in this PR
            if user_id != sess["player1_id"]:
                raise ValueError("credit_user_id must be session owner")

            settle_op = f"mgsettle:{session_id}"
            credited = await _credit_once(
                conn, guild_id=guild_id, user_id=user_id,
                amount=credit_amount, op_id=settle_op,
            )
            winner = user_id if (result == "won" and credited > 0) else None
            upd = await conn.fetchrow(
                """
                UPDATE minigame_sessions
                SET status='completed', completed_at=now(),
                    winner_id=$2, winnings=$3, ended_reason=$4,
                    settled_amount=$5, settle_op_id=$6,
                    payout_processed=TRUE
                WHERE session_id=$1 AND status='active'
                RETURNING session_id
                """,
                session_id, winner, credit_amount,
                reason or result, credited, settle_op,
            )
            if upd is None:
                # Cannot happen under FOR UPDATE, but if it does the
                # transaction rolls back — credit included.
                return None
            return credited


async def refund_if_uncommitted(session_id: str) -> Optional[int]:
    """Pre-commitment cancel: full refund ONLY while committed_at IS
    NULL. Single transaction, session locked FOR UPDATE, same lock
    order (session -> balance), idempotent via settle op id.
    Returns credited amount or None."""
    await _ensure_schema_once()
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            sess = await conn.fetchrow(
                "SELECT * FROM minigame_sessions"
                " WHERE session_id=$1 FOR UPDATE",
                session_id,
            )
            if (
                not sess
                or sess["status"] != "active"
                or sess["committed_at"] is not None
            ):
                return None
            op = f"mgsettle:{session_id}"
            credited = await _credit_once(
                conn,
                guild_id=sess["guild_id"],
                user_id=sess["player1_id"],
                amount=sess["player1_bet"],
                op_id=op,
            )
            upd = await conn.fetchrow(
                """
                UPDATE minigame_sessions
                SET status='completed', completed_at=now(),
                    ended_reason='cancel_refund', settled_amount=$2,
                    settle_op_id=$3, payout_processed=TRUE
                WHERE session_id=$1 AND status='active'
                RETURNING session_id
                """,
                session_id, credited, op,
            )
            if upd is None:
                return None
            return credited
