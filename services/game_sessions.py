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
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import asyncpg

from storage.db import get_pool
from storage import admin_config_store
from storage.user_balance_store import user_balance_store, _max_balance

logger = logging.getLogger(__name__)

KILL_SWITCH_KEY = "games.kill_switch"
# I8.7/G3: платные сессии — только 4 утверждённые игры. coin_flip
# переведён на durable-инфраструктуру (PvE); retired-игры сюда
# не добавляются — их сессии не создаются.
SESSION_GAMES = {"guess_number", "high_low", "coin_flip"}

# View timeouts (seconds) — must mirror the discord.ui.View timeout.
GAME_VIEW_TIMEOUT = {"guess_number": 180, "high_low": 60,
                     "coin_flip": 60}
# Process boot marker stored in session state['_boot']: distinguishes a
# normal in-process game timeout (same boot -> terminal settle, never
# resumed) from a technical failure across restart (boot mismatch ->
# eligible for a bounded recovery resume).
BOOT_ID = f"{int(time.time())}-{os.getpid()}"
# Max recovery resumes per session — bounds the resume/expire loop so
# an inactive player can never keep a session alive forever.
MAX_SESSION_RESUMES = 1

TERMINAL_RESULTS = {
    "won", "lost", "cancelled", "surrendered", "timeout",
    "refunded", "interrupted",
}
# Results that never move coins.
NO_CREDIT_RESULTS = {"lost", "surrendered", "timeout", "interrupted"}
# Results finish_session may NOT produce: 'cancelled' is the
# pre-commitment refund path, 'refunded' is the audited technical
# refund path — neither may bypass commitment checks.
_FINISH_FORBIDDEN = {"cancelled", "refunded"}

MIN_BET = 1
MAX_BET = 1_000_000
# Service-level payout sanity cap relative to stake.
MAX_PAYOUT_MULTIPLIER = 10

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
ALTER TABLE minigame_sessions ADD COLUMN IF NOT EXISTS recovery_claimed_at TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS minigame_actions (
    session_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    result JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, action_id)
);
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
        # expected_version=-1 => create-if-absent CAS (sentinel in
        # admin_config_store.set_value): параллельные первые записи
        # не теряют обновления.
        version = row.get("version") if row else -1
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
    # Service-boundary validation: no negative/absurd stakes.
    if not isinstance(bet, int) or isinstance(bet, bool) \
            or bet < MIN_BET or bet > MAX_BET:
        return SessionStart(ok=False, error="invalid_bet")
    await _ensure_schema_once()
    if not await is_game_enabled(guild_id, game_id):
        return SessionStart(ok=False, error="disabled")

    session_id = str(uuid.uuid4())
    debit_op = f"mgdebit:{session_id}"
    deadline = _deadline_for(game_id)
    if isinstance(state, dict):
        # Boot marker for timeout-vs-crash disambiguation in recovery.
        state = {**state, "_boot": BOOT_ID}
    pool = await get_pool()
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                dup = await conn.fetchrow(
                    """
                    SELECT session_id FROM minigame_sessions
                    WHERE guild_id=$1 AND player1_id=$2 AND game_id=$3
                      AND status IN ('active','manual_review')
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
                from storage import economy_ledger as el
                await el.record(
                    conn, operation_id=debit_op, guild_id=guild_id,
                    user_id=user_id, account="wallet", amount=-bet,
                    balance_before=balance, balance_after=balance - bet,
                    op_type="wager", source="services.game_sessions",
                    entity_id=session_id)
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
    except asyncpg.UniqueViolationError:
        # Гонка duplicate start: partial unique index сработал раньше
        # dup-check (READ COMMITTED не видит незакоммиченную вставку).
        # Транзакция откачена — списания нет.
        return SessionStart(ok=False, error="already_active")
    return SessionStart(ok=True, session_id=session_id)


def _deadline_for(game_id: str):
    """Game deadline = absolute view timeout (no grace). Recovery
    lease/grace lives in claim_orphan/extend_deadline, not here —
    this is what lets on_timeout settle deterministically at the
    Discord timeout instead of racing a later durable deadline."""
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone.utc) + timedelta(
        seconds=GAME_VIEW_TIMEOUT.get(game_id, 120))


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
    conn, *, guild_id: int, user_id: int, amount: int, op_id: str,
    ledger_op_type: str = "payout", ledger_reason: str = "",
    actor_id: int = 0,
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
    if add:
        from storage import economy_ledger as el
        await el.record(
            conn, operation_id=op_id, guild_id=guild_id, user_id=user_id,
            account="wallet", amount=add, balance_before=balance,
            balance_after=balance + add, op_type=ledger_op_type,
            source="services.game_sessions", entity_id=op_id,
            actor_id=actor_id, reason=ledger_reason)
    return add


_TERMINAL_WINNER = {"won"}


async def _settle_in_tx(
    conn, sess: dict, *, result: str, credit_amount: int,
    reason: str,
) -> int:
    """Credit + terminal CAS inside an OPEN transaction where the
    session row is already locked FOR UPDATE. Any failure raises —
    the caller's transaction context rolls EVERYTHING back (credit
    included). Returns actually credited amount."""
    session_id = sess["session_id"]
    user_id = sess["player1_id"]
    guild_id = sess["guild_id"]
    bet = int(sess["player1_bet"] or 0)

    # Financial sanity at service boundary.
    if result == "won":
        if credit_amount <= 0 or credit_amount > bet * MAX_PAYOUT_MULTIPLIER:
            raise ValueError(
                f"invalid payout {credit_amount} for bet {bet}")
    elif credit_amount:
        raise ValueError(f"{result} cannot credit coins")

    settle_op = f"mgsettle:{session_id}"
    credited = await _credit_once(
        conn, guild_id=guild_id, user_id=user_id,
        amount=credit_amount, op_id=settle_op,
        ledger_op_type="payout" if result == "won" else "refund",
        ledger_reason=reason or result,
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
        # Under FOR UPDATE this 'cannot happen' — if it does, raise so
        # the transaction ROLLS BACK the credit too. Never commit a
        # credit without its terminal settlement.
        raise RuntimeError(
            f"settlement CAS failed for session {session_id}")
    return credited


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
    - CAS on status='active': unexpected CAS failure RAISES inside
      the transaction — credit rolls back with it;
    - one terminal outcome per session;
    - 'cancelled'/'refunded' rejected here (dedicated paths only).
    """
    if result not in TERMINAL_RESULTS or result in _FINISH_FORBIDDEN:
        raise ValueError(f"invalid terminal result: {result}")
    if credit_amount < 0:
        raise ValueError("credit_amount must be >= 0")
    if credit_user_id is not None:
        # payout only ever goes to the session owner in this PR
        pool = await get_pool()
        async with pool.acquire() as conn:
            owner = await conn.fetchval(
                "SELECT player1_id FROM minigame_sessions"
                " WHERE session_id=$1", session_id)
        if owner is None or credit_user_id != owner:
            raise ValueError("credit_user_id must be session owner")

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
            return await _settle_in_tx(
                conn, dict(sess), result=result,
                credit_amount=credit_amount, reason=reason,
            )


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
                ledger_op_type="refund",
                ledger_reason="cancel_refund",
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
                raise RuntimeError(
                    f"refund CAS failed for session {session_id}")
            return credited


# ---------------------------------------------------------------------------
# Transactional action engine (P0.1)
# ---------------------------------------------------------------------------

class ActionReject(Exception):
    """Compute callback rejects the action — tx rolls back cleanly,
    nothing is consumed."""


@dataclass
class ActionOutcome:
    ok: bool
    replayed: bool = False
    state_version: int = 0
    state: Optional[dict] = None
    action_result: Optional[dict] = None
    terminal: Optional[dict] = None   # {"result","reason","credited"}
    ended_reason: Optional[str] = None
    error: Optional[str] = None


def _parse_state(raw) -> dict:
    if raw is None:
        return {}
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _action_deadline_seconds(game_id: str) -> int:
    # Recovery lease length after a successful orphan claim — NOT the
    # game deadline. Game deadline is absolute (view timeout).
    return GAME_VIEW_TIMEOUT.get(game_id, 120) + 60


async def apply_action(
    session_id: str,
    *,
    action_id: str,
    guild_id: int,
    user_id: int,
    compute,
    expected_state_version: Optional[int] = None,
    expected_gen: Optional[int] = None,
    extend_deadline: bool = False,
) -> ActionOutcome:
    """One atomic game action:

    SELECT session FOR UPDATE -> owner/guild/status/deadline/gen checks
    -> action_id dedup (replay returns STORED result, no new RNG)
    -> compute(state, sess) derives the outcome from AUTHORITATIVE DB
       state -> attempts/state_version/deadline update -> action row
       insert -> optional terminal settlement — ALL in one tx.

    compute(state: dict, sess: dict) -> dict with keys:
      state          full replacement state JSON (must keep "_gen")
      counts_attempt bool (default True; False for pure UI actions)
      action_result  JSON-serialisable payload stored & returned
      terminal       None | {"result","reason","credit_amount"}
    Raises ActionReject(msg) to refuse without consuming anything.
    """
    await _ensure_schema_once()
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            sess = await conn.fetchrow(
                "SELECT * FROM minigame_sessions"
                " WHERE session_id=$1 FOR UPDATE",
                session_id,
            )
            if not sess:
                return ActionOutcome(ok=False, error="not_found")
            if int(sess["guild_id"]) != int(guild_id) \
                    or int(sess["player1_id"]) != int(user_id):
                return ActionOutcome(ok=False, error="forbidden")

            # Idempotent replay: same action_id -> stored result,
            # regardless of current session status.
            prior = await conn.fetchrow(
                "SELECT result FROM minigame_actions"
                " WHERE session_id=$1 AND action_id=$2",
                session_id, action_id,
            )
            if prior is not None:
                stored = _parse_state(prior["result"])
                term = stored.get("terminal")
                return ActionOutcome(
                    ok=True, replayed=True,
                    state_version=int(sess["state_version"] or 0),
                    state=_parse_state(sess["state"]),
                    action_result=stored.get("action_result"),
                    terminal=term,
                    ended_reason=sess["ended_reason"],
                )

            if sess["status"] != "active":
                return ActionOutcome(ok=False, error="not_active",
                                     ended_reason=sess["ended_reason"])

            # Deadline check under the row lock: an action accepted
            # before the deadline commits; a late one is rejected.
            dl = sess["deadline"]
            if dl is not None and dl < datetime.now(timezone.utc):
                return ActionOutcome(ok=False, error="expired")

            state = _parse_state(sess["state"])
            cur_gen = state.get("_gen")
            if expected_gen is not None and cur_gen != expected_gen:
                # Fencing: session was recovered -> old View is stale.
                return ActionOutcome(ok=False, error="stale_view")
            if expected_state_version is not None \
                    and int(sess["state_version"] or 0) \
                    != int(expected_state_version):
                return ActionOutcome(ok=False, error="version_conflict")

            try:
                comp = compute(state, dict(sess))
            except ActionReject as e:
                return ActionOutcome(ok=False, error=str(e) or "rejected")
            if not isinstance(comp, dict) or "state" not in comp:
                raise ValueError("compute must return dict with 'state'")

            new_state = comp["state"]
            if not isinstance(new_state, dict):
                raise ValueError("compute state must be a dict")
            counts_attempt = bool(comp.get("counts_attempt", True))
            terminal = comp.get("terminal")
            action_result = comp.get("action_result") or {}

            # Terminal validation mirrors finish_session rules.
            credited = 0
            if terminal is not None:
                t_result = terminal.get("result")
                t_credit = int(terminal.get("credit_amount") or 0)
                t_reason = terminal.get("reason") or t_result
                if t_result not in {"won", "lost", "surrendered",
                                    "timeout", "interrupted"}:
                    raise ValueError(f"bad terminal result {t_result}")
                if t_result == "won":
                    if t_credit <= 0 or t_credit > int(
                            sess["player1_bet"] or 0) * MAX_PAYOUT_MULTIPLIER:
                        raise ValueError("invalid terminal payout")
                elif t_credit:
                    raise ValueError(f"{t_result} cannot credit")

            # Atomic state + attempt + deadline update. CAS on
            # state_version when the caller pinned one.
            new_ver = int(sess["state_version"] or 0) + 1
            upd = await conn.fetchrow(
                """
                UPDATE minigame_sessions
                SET state=$2::jsonb,
                    state_version=state_version+1,
                    attempts=attempts+$3,
                    committed_at=CASE WHEN $3 > 0
                        THEN COALESCE(committed_at, now())
                        ELSE committed_at END,
                    deadline=CASE WHEN $4 > 0
                        THEN now() + make_interval(secs => $4)
                        ELSE deadline END
                WHERE session_id=$1 AND status='active'
                  AND ($5::int IS NULL OR state_version=$5)
                RETURNING state_version, attempts
                """,
                session_id, json.dumps(new_state),
                1 if counts_attempt else 0,
                _action_deadline_seconds(sess["game_id"])
                if extend_deadline else 0,
                expected_state_version,
            )
            if upd is None:
                raise RuntimeError(
                    f"action CAS failed for session {session_id}")

            ended_reason = None
            if terminal is not None:
                credited = await _settle_in_tx(
                    conn, dict(sess), result=terminal["result"],
                    credit_amount=int(terminal.get("credit_amount") or 0),
                    reason=t_reason,
                )
                ended_reason = t_reason

            # Action row stores the FACTUAL credited amount so replays
            # and audits see the real settlement (MAX_BALANCE-capped).
            stored_payload = {
                "action_result": action_result,
                "terminal": ({**terminal, "credited": credited}
                             if terminal is not None else None),
                "state_version": new_ver,
            }
            await conn.execute(
                """
                INSERT INTO minigame_actions
                    (session_id, action_id, guild_id, user_id, result)
                VALUES ($1,$2,$3,$4,$5::jsonb)
                """,
                session_id, action_id, guild_id, user_id,
                json.dumps(stored_payload),
            )

            return ActionOutcome(
                ok=True, replayed=False,
                state_version=new_ver, state=new_state,
                action_result=action_result, terminal=(
                    {**terminal, "credited": credited}
                    if terminal is not None else None),
                ended_reason=ended_reason,
            )


# ---------------------------------------------------------------------------
# Recovery helpers (P0.2)
# ---------------------------------------------------------------------------

async def extend_deadline(session_id: str, seconds: int) -> bool:
    """Push the orphan deadline forward WITHOUT touching state —
    used for coord-less retry backoff and post-resume extension."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE minigame_sessions
            SET deadline = now() + make_interval(secs => $2)
            WHERE session_id=$1 AND status='active'
            RETURNING session_id
            """,
            session_id, seconds,
        )
    return row is not None


async def claim_orphan(
    session_id: str, *, expected_state_version: int,
    new_state: dict, claim_seconds: int = 600,
) -> Optional[int]:
    """CAS-claim an expired committed session for recovery:
    bumps state['_gen'] (fencing stale Views), extends deadline,
    stamps recovery_claimed_at — atomically, only if the session is
    still active AND state_version unchanged (no concurrent action).
    Returns new state_version or None."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE minigame_sessions
            SET state=$2::jsonb,
                state_version=state_version+1,
                recovery_claimed_at=now(),
                deadline=now() + make_interval(secs => $3)
            WHERE session_id=$1 AND status='active'
              AND state_version=$4
              AND deadline < now()
            RETURNING state_version
            """,
            session_id, json.dumps(new_state), claim_seconds,
            expected_state_version,
        )
    return int(row["state_version"]) if row else None


async def technical_refund(
    session_id: str, *, reason: str, actor_id: int = 0,
    expected_guild_id: Optional[int] = None,
) -> Optional[int]:
    """Audited technical refund for verified system failures / owner
    abort. Works on committed sessions too — this is THE explicit
    escape hatch, idempotent via the same settle op id. Writes a
    durable admin_audit_log row (actor/guild/reason/amount/op id)
    in the SAME transaction. Returns credited amount or None
    (already settled/missing/wrong guild)."""
    await _ensure_schema_once()
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            sess = await conn.fetchrow(
                "SELECT * FROM minigame_sessions"
                " WHERE session_id=$1 FOR UPDATE",
                session_id,
            )
            if not sess or sess["status"] not in (
                    "active", MANUAL_REVIEW_STATUS):
                return None
            if expected_guild_id is not None \
                    and int(sess["guild_id"]) != int(expected_guild_id):
                return None
            credited = await _credit_once(
                conn, guild_id=sess["guild_id"],
                user_id=sess["player1_id"],
                amount=int(sess["player1_bet"] or 0),
                op_id=f"mgsettle:{session_id}",
                ledger_op_type="refund",
                ledger_reason=f"technical_refund:{reason}",
                actor_id=actor_id,
            )
            upd = await conn.fetchrow(
                """
                UPDATE minigame_sessions
                SET status='completed', completed_at=now(),
                    ended_reason=$2, settled_amount=$3,
                    settle_op_id=$4, payout_processed=TRUE
                WHERE session_id=$1
                  AND status IN ('active','manual_review')
                RETURNING session_id
                """,
                session_id, f"technical_refund:{reason}",
                credited, f"mgsettle:{session_id}",
            )
            if upd is None:
                raise RuntimeError(
                    f"technical refund CAS failed for {session_id}")
            await conn.execute(
                """
                INSERT INTO admin_audit_log
                    (guild_id, actor_id, action, object_type, object_id,
                     new_value, result, correlation_id)
                VALUES ($1,$2,'game.technical_refund','minigame_session',$3,
                        $4::jsonb,'success',$5)
                """,
                sess["guild_id"], actor_id, session_id,
                json.dumps({
                    "reason": reason,
                    "amount": credited,
                    "bet": int(sess["player1_bet"] or 0),
                    "op_id": f"mgsettle:{session_id}",
                    "game_id": sess["game_id"],
                    "user_id": sess["player1_id"],
                }),
                uuid.uuid4().hex[:16],
            )
            return credited


# ---------------------------------------------------------------------------
# Lifecycle fencing + unknown-commit reconciliation (rev.4)
# ---------------------------------------------------------------------------

@dataclass
class LifecycleResult:
    settled: bool
    refunded: bool = False
    credited: int = 0
    ended_reason: Optional[str] = None
    error: Optional[str] = None  # not_found|not_active|stale_view|not_expired


async def lifecycle_settle(
    session_id: str, *, kind: str,
    expected_gen: Optional[int] = None,
) -> LifecycleResult:
    """Единый lifecycle-settlement для timeout/cancel/surrender —
    session row FOR UPDATE, gen-fencing, durable-deadline check,
    различение uncommitted-refund vs committed-surrender АТОМАРНО
    в одной транзакции. Единый settle op-id mgsettle:{session}.

    kind:
      "cancel"   — uncommitted -> полный refund; committed -> surrender
      "surrender"— всегда поражение (ставка не возвращается)
      "timeout"  — только когда durable deadline реально наступил:
                   uncommitted -> refund, committed -> forfeit.
                   До deadline — ничего не списывается.
    """
    if kind not in {"cancel", "surrender", "timeout"}:
        raise ValueError(f"bad lifecycle kind: {kind}")
    await _ensure_schema_once()
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            sess = await conn.fetchrow(
                "SELECT * FROM minigame_sessions"
                " WHERE session_id=$1 FOR UPDATE",
                session_id,
            )
            if not sess:
                return LifecycleResult(False, error="not_found")
            if sess["status"] != "active":
                return LifecycleResult(
                    False, error="not_active",
                    ended_reason=sess["ended_reason"])
            if expected_gen is not None:
                st = _parse_state(sess["state"])
                if st.get("_gen") != expected_gen:
                    # Stale View не может завершить восстановленную
                    # сессию.
                    return LifecycleResult(False, error="stale_view")

            now = datetime.now(timezone.utc)
            uncommitted = sess["committed_at"] is None

            if kind == "timeout":
                # In-flight recovery delivery is NOT a normal timeout:
                # the resumed card was never confirmed delivered, so a
                # forfeit here would punish a technical failure.
                _st = _parse_state(sess["state"])
                if _st.get("_delivery_pending"):
                    return LifecycleResult(
                        False, error="delivery_pending")
                # Durable deadline — авторитетный expiry: ни refund,
                # ни forfeit до его наступления.
                dl = sess["deadline"]
                expired = (
                    (dl is not None and now >= dl)
                    or (dl is None and sess["created_at"] is not None
                        and now >= sess["created_at"]
                        + timedelta(minutes=10))
                )
                if not expired:
                    return LifecycleResult(False, error="not_expired")

            if uncommitted and kind in {"cancel", "timeout"}:
                # Pre-commitment: атомарный полный возврат.
                reason = ("cancel_refund" if kind == "cancel"
                          else "timeout_refund")
                credited = await _credit_once(
                    conn, guild_id=sess["guild_id"],
                    user_id=sess["player1_id"],
                    amount=int(sess["player1_bet"] or 0),
                    op_id=f"mgsettle:{session_id}",
                    ledger_op_type="refund",
                    ledger_reason=reason,
                )
                upd = await conn.fetchrow(
                    """
                    UPDATE minigame_sessions
                    SET status='completed', completed_at=now(),
                        ended_reason=$2, settled_amount=$3,
                        settle_op_id=$4, payout_processed=TRUE
                    WHERE session_id=$1 AND status='active'
                    RETURNING session_id
                    """,
                    session_id, reason, credited,
                    f"mgsettle:{session_id}",
                )
                if upd is None:
                    raise RuntimeError(
                        f"lifecycle refund CAS failed for {session_id}")
                return LifecycleResult(
                    True, refunded=True, credited=credited,
                    ended_reason=reason)

            # Committed surrender / committed cancel->surrender /
            # committed timeout forfeit — всегда поражение.
            result = "timeout" if kind == "timeout" else "surrendered"
            reason = ("timeout" if kind == "timeout"
                      else "surrender" if kind == "surrender"
                      else "surrender")
            credited = await _settle_in_tx(
                conn, dict(sess), result=result, credit_amount=0,
                reason=reason,
            )
            return LifecycleResult(
                True, credited=credited, ended_reason=reason)


async def peek_action(session_id: str, action_id: str) -> Optional[dict]:
    """Read-only lookup of a recorded action — used to reconcile an
    UNKNOWN commit outcome: if the row exists, the action DID commit
    and its stored result is authoritative (no new RNG, no extra
    attempt). Returns the stored payload or None. Raises on DB
    failure — caller must treat that as 'status unknown'."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT result FROM minigame_actions"
            " WHERE session_id=$1 AND action_id=$2",
            session_id, action_id,
        )
    if not row:
        return None
    return _parse_state(row["result"])


# ---------------------------------------------------------------------------
# Post-release hardening: manual review, bounded deferral, stuck list
# ---------------------------------------------------------------------------

MANUAL_REVIEW_STATUS = "manual_review"
MAX_ORPHAN_DEFERS = 5          # ~50 min of coord-less auto-wait
MAX_RESUME_DELIVERY_FAILURES = 2


async def mark_manual_review(session_id: str, *, reason: str,
                             actor_id: int = 0) -> bool:
    """Freeze a session for owner review: status -> 'manual_review'
    (non-active => apply_action/lifecycle_settle reject it), durable
    audit row written in the same tx. Idempotent-ish: only transitions
    from 'active'. Returns True if transitioned."""
    await _ensure_schema_once()
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            sess = await conn.fetchrow(
                "SELECT * FROM minigame_sessions"
                " WHERE session_id=$1 FOR UPDATE",
                session_id,
            )
            if not sess or sess["status"] != "active":
                return False
            upd = await conn.fetchrow(
                """
                UPDATE minigame_sessions
                SET status=$2, ended_reason=$3
                WHERE session_id=$1 AND status='active'
                RETURNING session_id
                """,
                session_id, MANUAL_REVIEW_STATUS, f"manual_review:{reason}",
            )
            if upd is None:
                raise RuntimeError(
                    f"manual_review CAS failed for {session_id}")
            await conn.execute(
                """
                INSERT INTO admin_audit_log
                    (guild_id, actor_id, action, object_type, object_id,
                     new_value, result, correlation_id)
                VALUES ($1,$2,'game.manual_review','minigame_session',$3,
                        $4::jsonb,'success',$5)
                """,
                sess["guild_id"], actor_id, session_id,
                json.dumps({
                    "reason": reason,
                    "bet": int(sess["player1_bet"] or 0),
                    "committed": sess["committed_at"] is not None,
                    "game_id": sess["game_id"],
                    "user_id": sess["player1_id"],
                }),
                uuid.uuid4().hex[:16],
            )
            return True


async def defer_orphan(session_id: str, seconds: int) -> Optional[int]:
    """Coord-less orphan backoff WITH a bound: bumps
    state['_defer_count'] and pushes deadline forward atomically.
    Returns the new defer count, None if session not active."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE minigame_sessions
            SET state = COALESCE(state,'{}'::jsonb)
                       || jsonb_build_object(
                            '_defer_count',
                            COALESCE((state->>'_defer_count')::int,0)+1),
                deadline = now() + make_interval(secs => $2)
            WHERE session_id=$1 AND status='active'
            RETURNING (state->>'_defer_count')::int AS n
            """,
            session_id, seconds,
        )
    return int(row["n"]) if row else None


async def fail_resume_delivery(
    session_id: str, seconds: int, *,
    escalate_after: int,
) -> Optional[tuple[int, bool]]:
    """Unified delivery-failure handler: atomically bumps
    state['_resume_failures'], re-arms deadline, and — in the SAME
    UPDATE — transitions to 'manual_review' once the counter reaches
    escalate_after (durable audit row in the same tx). Returns
    (count, transitioned) or None if session not active. A write
    failure here must NEVER lead to forfeit: _delivery_pending stays
    set so the next tick retries."""
    await _ensure_schema_once()
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                UPDATE minigame_sessions
                SET state = COALESCE(state,'{}'::jsonb)
                           || jsonb_build_object(
                                '_resume_failures',
                                COALESCE((state->>'_resume_failures')::int,0)+1),
                    deadline = now() + make_interval(secs => $2),
                    status = CASE
                        WHEN COALESCE((state->>'_resume_failures')::int,0)+1
                             >= $3
                        THEN 'manual_review' ELSE status END,
                    ended_reason = CASE
                        WHEN COALESCE((state->>'_resume_failures')::int,0)+1
                             >= $3
                        THEN 'manual_review:resume_delivery_failed'
                        ELSE ended_reason END
                WHERE session_id=$1 AND status='active'
                RETURNING (state->>'_resume_failures')::int AS n,
                          status, guild_id, player1_id, player1_bet,
                          game_id
                """,
                session_id, seconds, escalate_after,
            )
            if not row:
                return None
            n = int(row["n"])
            transitioned = row["status"] == MANUAL_REVIEW_STATUS
            if transitioned:
                await conn.execute(
                    """
                    INSERT INTO admin_audit_log
                        (guild_id, actor_id, action, object_type,
                         object_id, new_value, result, correlation_id)
                    VALUES ($1,0,'game.manual_review','minigame_session',$2,
                            $3::jsonb,'success',$4)
                    """,
                    row["guild_id"], session_id,
                    json.dumps({
                        "reason": "resume_delivery_failed",
                        "failures": n,
                        "bet": int(row["player1_bet"] or 0),
                        "game_id": row["game_id"],
                        "user_id": row["player1_id"],
                    }),
                    uuid.uuid4().hex[:16],
                )
            return n, transitioned


async def stuck_sessions(guild_id: Optional[int] = None,
                              limit: int = 50) -> list[dict]:
    """Sessions frozen for manual owner review, optionally scoped
    to one guild."""
    await _ensure_schema_once()
    pool = await get_pool()
    async with pool.acquire() as conn:
        if guild_id is None:
            rows = await conn.fetch(
                """
                SELECT session_id, game_id, guild_id, player1_id,
                       player1_bet, committed_at, ended_reason, created_at
                FROM minigame_sessions
                WHERE status='manual_review'
                ORDER BY created_at ASC
                LIMIT $1
                """,
                limit,
            )
        else:
            rows = await conn.fetch(
                """
                SELECT session_id, game_id, guild_id, player1_id,
                       player1_bet, committed_at, ended_reason, created_at
                FROM minigame_sessions
                WHERE status='manual_review' AND guild_id=$2
                ORDER BY created_at ASC
                LIMIT $1
                """,
                limit, guild_id,
            )
    return [dict(r) for r in rows]


async def clear_resume_failures(session_id: str) -> None:
    """Resume card delivered successfully — reset the delivery-failure
    counter so a later normal timeout settles terminally."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE minigame_sessions
            SET state = COALESCE(state,'{}'::jsonb)
                       || '{"_resume_failures":0,"_delivery_pending":false}'::jsonb
            WHERE session_id=$1 AND status='active'
            """,
            session_id,
        )
