"""Durable paid-game sessions for /games minigames (economy integrity).

Provides:
- per-game runtime kill switch backed by admin_config_values
  (audited via admin_config_store.set_value -> admin_config_history +
  admin_audit_log), fail-closed on read errors;
- atomic bet debit + session row creation in ONE PostgreSQL transaction;
- attempt/commitment tracking (first meaningful action);
- idempotent settlement: win payout, pre-commit refund, loss/forfeit —
  each guarded by a unique settle op id recorded in
  match_coin_grants, so retries/restarts/races cannot double-pay.

Scope (this PR): guess_number, high_low. The mechanism is generic —
other /games titles can adopt it incrementally.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from storage.db import get_pool
from storage import admin_config_store
from storage.user_balance_store import user_balance_store, _max_balance

logger = logging.getLogger(__name__)

KILL_SWITCH_KEY = "games.kill_switch"
# Games whose sessions are persisted/settled through this module.
SESSION_GAMES = {"guess_number", "high_low"}

# View timeouts (seconds) mirrored from the game views; used by the
# startup sweep to detect orphaned sessions after a restart.
GAME_VIEW_TIMEOUT = {"guess_number": 180, "high_low": 60}
SWEEP_GRACE_SECONDS = 120

_DDL = """
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS committed_at TIMESTAMPTZ;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS ended_reason TEXT;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS settled_amount INTEGER NOT NULL DEFAULT 0;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS debit_op_id TEXT;
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS settle_op_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_minigame_sessions_active_user
    ON minigame_sessions (guild_id, player1_id, game_id)
    WHERE status = 'active';
"""


class GameDisabledError(Exception):
    """Kill switch is on (or unreadable -> fail closed)."""


class InsufficientFundsError(Exception):
    pass


class SessionConflictError(Exception):
    """User already has an active session for this game."""


@dataclass
class SessionStart:
    ok: bool
    session_id: Optional[str] = None
    error: Optional[str] = None


async def ensure_schema() -> None:
    """Additive migration: session audit columns on minigame_sessions."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(_DDL)


async def is_game_enabled(guild_id: int, game_id: str) -> bool:
    """Runtime kill switch. Fail-CLOSED: any read problem disables
    creation of new paid sessions for that game."""
    try:
        row = await admin_config_store.get_value(guild_id, KILL_SWITCH_KEY)
        disabled = (row or {}).get("value") or {}
        if not isinstance(disabled, dict):
            disabled = {}
        return not bool(disabled.get(game_id))
    except Exception:
        logger.exception("games kill-switch read failed guild=%s -> fail closed", guild_id)
        return False


async def set_game_enabled(
    guild_id: int, game_id: str, enabled: bool, *, actor_id: int
) -> None:
    """Owner-only callers. Persisted + audited by admin_config_store."""
    row = await admin_config_store.get_value(guild_id, KILL_SWITCH_KEY)
    current = (row or {}).get("value") or {}
    if not isinstance(current, dict):
        current = {}
    current = dict(current)
    if enabled:
        current.pop(game_id, None)
    else:
        current[game_id] = True
    await admin_config_store.set_value(
        guild_id, KILL_SWITCH_KEY, current, actor_id=actor_id
    )


async def get_disabled_games(guild_id: int) -> dict:
    try:
        row = await admin_config_store.get_value(guild_id, KILL_SWITCH_KEY)
        value = (row or {}).get("value") or {}
        return value if isinstance(value, dict) else {}
    except Exception:
        logger.exception("games kill-switch list failed guild=%s", guild_id)
        return {}


async def _get_session(conn, session_id: str):
    return await conn.fetchrow(
        "SELECT * FROM minigame_sessions WHERE session_id = $1", session_id
    )


async def start_paid_session(
    *, guild_id: int, user_id: int, game_id: str, bet: int
) -> SessionStart:
    """Atomically: verify kill switch, reject duplicate active session,
    debit stake (FOR UPDATE) and insert the durable session row.

    Any failure before COMMIT leaves balance and session tables
    untouched — no half-debited games.
    """
    if game_id not in SESSION_GAMES:
        return SessionStart(ok=False, error="unsupported_game")
    if not await is_game_enabled(guild_id, game_id):
        return SessionStart(ok=False, error="disabled")

    session_id = str(uuid.uuid4())
    debit_op = f"mgdebit:{session_id}"
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(_DDL)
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
                 status, created_at, debit_op_id)
                VALUES ($1,$2,$3,$4,$5,'active',now(),$6)
                """,
                session_id, game_id, guild_id, user_id, bet, debit_op,
            )
    return SessionStart(ok=True, session_id=session_id)


async def record_attempt(session_id: str) -> Optional[int]:
    """Count a validated player action; stamps committed_at on the
    first one. Returns new attempt count, None if session inactive."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE minigame_sessions
            SET attempts = attempts + 1,
                committed_at = COALESCE(committed_at, now())
            WHERE session_id=$1 AND status='active'
            RETURNING attempts
            """,
            session_id,
        )
    return int(row["attempts"]) if row else None


async def _credit_once(
    conn, *, guild_id: int, user_id: int, amount: int, op_id: str
) -> int:
    """Idempotent credit inside an existing transaction.

    Dedupes on match_coin_grants(op_id) exactly like
    user_balance_store.add_balance_once, but shares the caller's
    transaction so session completion and payout commit atomically.
    """
    if amount <= 0:
        return 0
    await conn.execute(user_balance_store._GRANT_DDL)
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


async def finish_session(
    session_id: str,
    *,
    result: str,
    credit_amount: int = 0,
    credit_user_id: Optional[int] = None,
    reason: str = "",
) -> bool:
    """Settle a session exactly once.

    result: 'won' | 'lost' | 'cancelled' | 'surrendered' | 'timeout'
            | 'refunded' | 'interrupted'
    credit_amount: coins to return/award (0 for losses).
    Idempotent: session CAS + op-id dedupe on the credit.
    Returns True if this call performed the settlement.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            sess = await _get_session(conn, session_id)
            if not sess or sess["status"] != "active":
                return False
            guild_id = sess["guild_id"]
            user_id = credit_user_id or sess["player1_id"]
            settle_op = f"mgsettle:{session_id}:{result}"

            credited = await _credit_once(
                conn,
                guild_id=guild_id,
                user_id=user_id,
                amount=credit_amount,
                op_id=settle_op,
            )
            winner = user_id if (result == "won" and credit_amount > 0) else None
            upd = await conn.fetchrow(
                """
                UPDATE minigame_sessions
                SET status='completed', completed_at=now(),
                    winner_id=$2, winnings=$3, ended_reason=$4,
                    settled_amount=$5, settle_op_id=$6
                WHERE session_id=$1 AND status='active'
                RETURNING session_id
                """,
                session_id, winner, credit_amount, reason or result,
                credited, settle_op,
            )
            return upd is not None


async def refund_if_uncommitted(session_id: str) -> bool:
    """Pre-commitment cancel: full refund allowed ONLY while no
    validated action has been recorded (committed_at IS NULL).

    Single transaction: lock session row, verify commitment state,
    credit stake under a dedicated op id, mark completed — atomic,
    idempotent, race-safe against record_attempt.
    """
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
                return False
            op = f"mgrefund:{session_id}"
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
                    settle_op_id=$3
                WHERE session_id=$1 AND status='active'
                RETURNING session_id
                """,
                session_id, credited, op,
            )
            return upd is not None


async def sweep_stale_sessions() -> int:
    """Startup recovery: active sessions whose view timeout has long
    passed (bot restarted -> in-memory views are gone) are settled as
    'interrupted' WITH full refund — conservative: the player never
    got to finish, and pre-commit rules would allow refund anyway.
    Idempotent via finish_session op ids; safe to run repeatedly.
    """
    pool = await get_pool()
    cutoff = datetime.now(timezone.utc) - timedelta(
        seconds=max(GAME_VIEW_TIMEOUT.values()) + SWEEP_GRACE_SECONDS
    )
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT session_id, guild_id, player1_id, player1_bet, game_id
            FROM minigame_sessions
            WHERE status='active' AND created_at < $1
            """,
            cutoff,
        )
    settled = 0
    for r in rows:
        try:
            ok = await finish_session(
                r["session_id"],
                result="interrupted",
                credit_amount=r["player1_bet"],
                reason="restart_orphan",
            )
            settled += 1 if ok else 0
        except Exception:
            logger.exception("sweep failed for session %s", r["session_id"])
    if settled:
        logger.warning("game_sessions sweep: settled %d orphaned sessions", settled)
    return settled
