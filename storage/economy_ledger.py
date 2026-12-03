"""Economy Ledger 1.0 — append-only journal for ALL coin movements.

Append-only table `economy_ledger`. Every mutation of a tracked
account (wallet = user_balance.balance, bank = user_bank.bank_balance)
MUST write a ledger row inside the SAME PostgreSQL transaction as the
balance UPDATE. No commit without both; any failure rolls back both.

Design invariants:
- operation_id is the stable idempotency key (UNIQUE). Retryable
  callers supply deterministic ids (op ids from their own dedup
  tables); non-retryable one-shot callers may use uuid4 — they are
  never re-executed by design.
- amount is the ACTUAL signed delta applied (post cap/decay), never
  the nominal request. balance_after - balance_before == amount.
- Multi-leg operations (transfer wallet->bank deposit/withdraw,
  user->user transfer) share one tx_id.
- Historical balances before cutover are unknown — the opening
  snapshot records current balances as op_type='opening' entries;
  no fabricated history.
- Old specialized dedup keys (admin_finance_ops, match_coin_grants,
  minigame_actions, blackjack ops, shop ops) are preserved and remain
  the primary idempotency mechanism; the ledger is the journal, not
  a second dedup layer. ON CONFLICT (operation_id) DO NOTHING +
  consistency check guards against divergent reuse of an op id.
"""

from __future__ import annotations

import json
import uuid
from typing import Optional

ACCOUNTS = ("wallet", "bank")
CURRENCY = "coins"

# Operation taxonomy (closed set — extend deliberately):
#   mint      — new coins created (admin grant, daily, rewards,
#               tournament/event prizes, opening snapshot)
#   burn      — coins destroyed (fees, resets)
#   wager     — stake debited for a game/session
#   payout    — winnings credited (post-cap actual amount)
#   refund    — stake returned (pre-commit cancel, technical refund)
#   transfer  — user->user movement legs
#   deposit   — wallet -> bank leg
#   withdraw  — bank -> wallet leg
#   adjust    — admin/manual correction, set_balance
#   decay     — daily balance decay burn
#   grant     — match reward grant (idempotent via match_coin_grants)
#   fee       — explicit fee burn (transfer fee is part of transfer)
#   opening   — cutover snapshot entry
OP_TYPES = frozenset({
    "mint", "burn", "wager", "payout", "refund", "transfer",
    "deposit", "withdraw", "adjust", "decay", "grant", "fee",
    "opening", "reset",
})

_DDL = """
CREATE TABLE IF NOT EXISTS economy_ledger (
    entry_id BIGSERIAL PRIMARY KEY,
    operation_id TEXT NOT NULL,
    tx_id TEXT,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    account TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'coins',
    amount BIGINT NOT NULL,
    balance_before BIGINT NOT NULL,
    balance_after BIGINT NOT NULL,
    op_type TEXT NOT NULL,
    source TEXT NOT NULL,
    entity_id TEXT,
    actor_id BIGINT NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    metadata JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (operation_id)
);
CREATE INDEX IF NOT EXISTS economy_ledger_account_idx
    ON economy_ledger (guild_id, user_id, account, created_at);
CREATE INDEX IF NOT EXISTS economy_ledger_optype_idx
    ON economy_ledger (op_type, created_at);
CREATE INDEX IF NOT EXISTS economy_ledger_tx_idx
    ON economy_ledger (tx_id) WHERE tx_id IS NOT NULL;
"""

_schema_ready = False


async def ensure_schema(conn=None) -> None:
    """Create ledger table. Idempotent; safe inside any tx."""
    global _schema_ready
    if _schema_ready:
        return
    if conn is not None:
        await conn.execute(_DDL)
    else:
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as c:
            await c.execute(_DDL)
    _schema_ready = True


def new_operation_id() -> str:
    """Fallback id for non-retryable one-shot mutations only.

    Retryable callers MUST pass a deterministic operation_id derived
    from their own dedup key — a fresh uuid per retry would fake
    idempotency.
    """
    return f"op:{uuid.uuid4().hex}"


async def record(
    conn,
    *,
    operation_id: str,
    guild_id: int,
    user_id: int,
    account: str,
    amount: int,
    balance_before: int,
    balance_after: int,
    op_type: str,
    source: str,
    tx_id: Optional[str] = None,
    entity_id: Optional[str] = None,
    actor_id: int = 0,
    reason: str = "",
    metadata: Optional[dict] = None,
) -> None:
    """Append one ledger row inside the caller's transaction.

    balance_after - balance_before MUST equal amount — enforced.
    On operation_id conflict the row is verified to describe the SAME
    movement; a divergent reuse raises (integrity violation aborts tx).
    """
    # DDL every call: CREATE TABLE IF NOT EXISTS is cheap, and a
    # process-global "already ensured" flag would be wrong when the
    # pool is repointed at a fresh database (tests, failover).
    await conn.execute(_DDL)
    if account not in ACCOUNTS:
        raise ValueError(f"unknown account {account!r}")
    if op_type not in OP_TYPES:
        raise ValueError(f"unknown op_type {op_type!r}")
    if balance_after - balance_before != amount:
        raise ValueError(
            f"ledger invariant violated: {balance_before} + {amount} "
            f"!= {balance_after}")
    row = await conn.fetchrow(
        """
        INSERT INTO economy_ledger
            (operation_id, tx_id, guild_id, user_id, account, currency,
             amount, balance_before, balance_after, op_type, source,
             entity_id, actor_id, reason, metadata)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15::jsonb)
        ON CONFLICT (operation_id) DO NOTHING
        RETURNING entry_id
        """,
        operation_id, tx_id, guild_id, user_id, account, CURRENCY,
        amount, balance_before, balance_after, op_type, source,
        entity_id, actor_id, (reason or "")[:500],
        json.dumps(metadata) if metadata is not None else None,
    )
    if row is not None:
        return
    # Conflict: same operation_id already journaled. It must describe
    # the identical movement — otherwise this is an id collision bug.
    prev = await conn.fetchrow(
        """
        SELECT guild_id, user_id, account, amount, balance_before,
               balance_after, op_type, source
        FROM economy_ledger WHERE operation_id=$1
        """,
        operation_id,
    )
    if prev is None:
        return  # raced insert rolled back — nothing to verify
    same = (
        int(prev["guild_id"]) == guild_id
        and int(prev["user_id"]) == user_id
        and prev["account"] == account
        and int(prev["amount"]) == amount
        and int(prev["balance_before"]) == balance_before
        and int(prev["balance_after"]) == balance_after
        and prev["op_type"] == op_type
        and prev["source"] == source
    )
    if not same:
        raise RuntimeError(
            f"ledger operation_id collision with divergent entry: "
            f"{operation_id}")


# ---------------------------------------------------------------------------
# Opening-balance snapshot (cutover)
# ---------------------------------------------------------------------------

async def snapshot_opening_balances(
    conn, *, guild_id: Optional[int] = None
) -> dict:
    """Write 'opening' entries for every current balance row.

    Runs inside the caller's transaction so the snapshot is taken at a
    consistent point: balances read FOR UPDATE are journaled with
    balance_before=balance_after=current value, amount=0. Historical
    movements before this watermark are unknown and are NEVER
    fabricated. Idempotent via operation_id 'opening:{g}:{u}:{acct}'.

    Returns {"wallet": n, "bank": n} rows journaled this call.
    """
    counts = {"wallet": 0, "bank": 0}
    await conn.execute(_DDL)
    wallet_rows = await conn.fetch(
        """
        SELECT guild_id, user_id, balance FROM user_balance
        """ + ("WHERE guild_id=$1" if guild_id is not None else "")
        + " ORDER BY guild_id, user_id"
        + (" FOR UPDATE" if guild_id is None else ""),
        *((guild_id,) if guild_id is not None else ()),
    )
    for r in wallet_rows:
        bal = int(r["balance"])
        await record(
            conn,
            operation_id=f"opening:{r['guild_id']}:{r['user_id']}:wallet",
            guild_id=int(r["guild_id"]), user_id=int(r["user_id"]),
            account="wallet", amount=0, balance_before=bal,
            balance_after=bal, op_type="opening",
            source="economy_ledger.snapshot", reason="cutover",
        )
        counts["wallet"] += 1
    bank_exists = await conn.fetchval(
        "SELECT to_regclass('user_bank') IS NOT NULL")
    bank_rows = []
    if bank_exists:
        bank_rows = await conn.fetch(
            """
            SELECT guild_id, user_id, bank_balance FROM user_bank
            """ + ("WHERE guild_id=$1" if guild_id is not None else "")
            + " ORDER BY guild_id, user_id",
            *((guild_id,) if guild_id is not None else ()),
        )
    for r in bank_rows:
        bal = int(r["bank_balance"])
        await record(
            conn,
            operation_id=f"opening:{r['guild_id']}:{r['user_id']}:bank",
            guild_id=int(r["guild_id"]), user_id=int(r["user_id"]),
            account="bank", amount=0, balance_before=bal,
            balance_after=bal, op_type="opening",
            source="economy_ledger.snapshot", reason="cutover",
        )
        counts["bank"] += 1
    return counts


# ---------------------------------------------------------------------------
# Owner-only read-only reports
# ---------------------------------------------------------------------------

async def op_history(
    conn, *, guild_id: int, user_id: Optional[int] = None,
    account: Optional[str] = None, limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """Journal entries, newest first. Read-only."""
    where = ["guild_id=$1"]
    args: list = [guild_id]
    if user_id is not None:
        args.append(user_id)
        where.append(f"user_id=${len(args)}")
    if account is not None:
        args.append(account)
        where.append(f"account=${len(args)}")
    args += [limit, offset]
    rows = await conn.fetch(
        f"""
        SELECT entry_id, operation_id, tx_id, user_id, account,
               amount, balance_before, balance_after, op_type, source,
               entity_id, actor_id, reason, created_at
        FROM economy_ledger
        WHERE {' AND '.join(where)}
        ORDER BY entry_id DESC
        LIMIT ${len(args)-1} OFFSET ${len(args)}
        """,
        *args,
    )
    return [dict(r) for r in rows]


async def reconciliation(conn, *, guild_id: Optional[int] = None) -> dict:
    """Compare journaled net movement vs current balances.

    Valid ONLY for movements after the opening snapshot — the delta
    between 'opening' balance_after and current balance must equal
    SUM(amount) of non-opening entries per account. Discrepancies mean
    either an uninstrumented write path or ledger corruption.
    """
    gw = "AND guild_id=$1" if guild_id is not None else ""
    args = [guild_id] if guild_id is not None else []
    out = {"wallet": [], "bank": []}
    wallet = await conn.fetch(
        f"""
        WITH opening AS (
            SELECT guild_id, user_id, balance_after
            FROM economy_ledger
            WHERE op_type='opening' AND account='wallet' {gw}
        ),
        moves AS (
            SELECT guild_id, user_id, SUM(amount) AS net
            FROM economy_ledger
            WHERE op_type<>'opening' AND account='wallet' {gw}
            GROUP BY guild_id, user_id
        ),
        cur AS (
            SELECT guild_id, user_id, balance
            FROM user_balance
            WHERE 1=1 {"AND guild_id=$1" if guild_id is not None else ""}
        )
        SELECT o.guild_id, o.user_id, o.balance_after AS opening,
               COALESCE(m.net,0) AS net,
               c.balance AS current,
               (o.balance_after + COALESCE(m.net,0)) AS expected
        FROM opening o
        LEFT JOIN moves m ON m.guild_id=o.guild_id AND m.user_id=o.user_id
        LEFT JOIN cur c ON c.guild_id=o.guild_id AND c.user_id=o.user_id
        """,
        *args,
    )
    for r in wallet:
        exp = int(r["expected"])
        cur = int(r["current"]) if r["current"] is not None else None
        if cur is not None and cur != exp:
            out["wallet"].append({
                "guild_id": int(r["guild_id"]),
                "user_id": int(r["user_id"]),
                "expected": exp, "current": cur,
                "diff": cur - exp,
            })
    bank_exists = await conn.fetchval(
        "SELECT to_regclass('user_bank') IS NOT NULL")
    if bank_exists:
        bank = await conn.fetch(
            f"""
            WITH opening AS (
                SELECT guild_id, user_id, balance_after
                FROM economy_ledger
                WHERE op_type='opening' AND account='bank' {gw}
            ),
            moves AS (
                SELECT guild_id, user_id, SUM(amount) AS net
                FROM economy_ledger
                WHERE op_type<>'opening' AND account='bank' {gw}
                GROUP BY guild_id, user_id
            ),
            cur AS (
                SELECT guild_id, user_id, bank_balance AS balance
                FROM user_bank
                WHERE 1=1 {"AND guild_id=$1" if guild_id is not None else ""}
            )
            SELECT o.guild_id, o.user_id, o.balance_after AS opening,
                   COALESCE(m.net,0) AS net,
                   c.balance AS current,
                   (o.balance_after + COALESCE(m.net,0)) AS expected
            FROM opening o
            LEFT JOIN moves m ON m.guild_id=o.guild_id AND m.user_id=o.user_id
            LEFT JOIN cur c ON c.guild_id=o.guild_id AND c.user_id=o.user_id
            """,
            *args,
        )
        for r in bank:
            exp = int(r["expected"])
            cur = int(r["current"]) if r["current"] is not None else None
            if cur is not None and cur != exp:
                out["bank"].append({
                    "guild_id": int(r["guild_id"]),
                    "user_id": int(r["user_id"]),
                    "expected": exp, "current": cur,
                    "diff": cur - exp,
                })
    return out


async def coverage(conn) -> dict:
    """Aggregate counts/sums per op_type — mint/burn visibility."""
    rows = await conn.fetch(
        """
        SELECT op_type, account, COUNT(*) AS entries,
               SUM(amount) AS net_amount
        FROM economy_ledger
        GROUP BY op_type, account
        ORDER BY op_type, account
        """
    )
    return [dict(r) for r in rows]
