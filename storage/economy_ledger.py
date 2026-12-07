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

# Synthetic/test guilds excluded from economy reports — smoke-test
# rows must never surface in production reconciliation/coverage.
_REPORT_EXCLUDED_GUILDS = (999999999,)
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

# DB-level append-only guard: installed once by ensure_schema()
# (startup migration). Normal runtime (same DB role) cannot UPDATE or
# DELETE journal rows; only a privileged role altering/dropping the
# trigger could — that is an admin action, not a runtime path.
_GUARD_DDL = """
CREATE OR REPLACE FUNCTION economy_ledger_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'economy_ledger is append-only';
END;
$$;
DROP TRIGGER IF EXISTS economy_ledger_no_mutation ON economy_ledger;
CREATE TRIGGER economy_ledger_no_mutation
    BEFORE UPDATE OR DELETE ON economy_ledger
    FOR EACH ROW EXECUTE FUNCTION economy_ledger_immutable();
DROP TRIGGER IF EXISTS economy_ledger_no_truncate ON economy_ledger;
CREATE TRIGGER economy_ledger_no_truncate
    BEFORE TRUNCATE ON economy_ledger
    FOR EACH STATEMENT EXECUTE FUNCTION economy_ledger_immutable();
"""

# Business-operation idempotency: reserve BEFORE financial mutation,
# store fingerprint + result atomically in the SAME tx. Replay of an
# identical request returns the stored result with zero new balance
# mutations; divergent reuse fails closed. This is the authoritative
# dedup layer — a ledger row collision alone is NOT idempotency.
_OPS_DDL = """
CREATE TABLE IF NOT EXISTS economy_ops (
    op_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    fingerprint JSONB NOT NULL,
    result JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

# Cutover epochs: every snapshot RUN writes an audit row in the SAME
# tx as its opening entries. Exactly ONE row per scope (guild_id,
# NULL = global) is marked is_baseline — the immutable cutover
# watermark. Later runs write supplemental (is_baseline=false) rows
# and tag their openings with the ORIGINAL baseline epoch, so a later
# snapshot can never be mistaken for — or used to hide — a new
# cutover.
_EPOCHS_DDL = """
CREATE TABLE IF NOT EXISTS economy_cutover_epochs (
    epoch_id TEXT PRIMARY KEY,
    guild_id BIGINT,
    wallet_count INTEGER NOT NULL DEFAULT 0,
    bank_count INTEGER NOT NULL DEFAULT 0,
    is_baseline BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE economy_cutover_epochs
    ADD COLUMN IF NOT EXISTS is_baseline
    BOOLEAN NOT NULL DEFAULT false;
CREATE UNIQUE INDEX IF NOT EXISTS economy_cutover_epochs_baseline_uq
    ON economy_cutover_epochs (COALESCE(guild_id, 0))
    WHERE is_baseline;
"""

# Cutover epochs are insert-only evidence: UPDATE/DELETE/TRUNCATE
# are forbidden at runtime so a baseline watermark can never be
# rewritten, hidden or removed. economy_ops legitimately UPDATEs
# `result` once (reserve -> complete), so it only forbids
# DELETE/TRUNCATE.
_EPOCHS_GUARD_DDL = """
CREATE OR REPLACE FUNCTION economy_epochs_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'economy_cutover_epochs is append-only';
END;
$$;
DROP TRIGGER IF EXISTS economy_epochs_no_mutation
    ON economy_cutover_epochs;
CREATE TRIGGER economy_epochs_no_mutation
    BEFORE UPDATE OR DELETE ON economy_cutover_epochs
    FOR EACH ROW EXECUTE FUNCTION economy_epochs_immutable();
DROP TRIGGER IF EXISTS economy_epochs_no_truncate
    ON economy_cutover_epochs;
CREATE TRIGGER economy_epochs_no_truncate
    BEFORE TRUNCATE ON economy_cutover_epochs
    FOR EACH STATEMENT EXECUTE FUNCTION economy_epochs_immutable();
"""

_OPS_GUARD_DDL = """
CREATE OR REPLACE FUNCTION economy_ops_nodelete() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'economy_ops rows cannot be deleted';
END;
$$;
DROP TRIGGER IF EXISTS economy_ops_no_delete ON economy_ops;
CREATE TRIGGER economy_ops_no_delete
    BEFORE DELETE ON economy_ops
    FOR EACH ROW EXECUTE FUNCTION economy_ops_nodelete();
DROP TRIGGER IF EXISTS economy_ops_no_truncate ON economy_ops;
CREATE TRIGGER economy_ops_no_truncate
    BEFORE TRUNCATE ON economy_ops
    FOR EACH STATEMENT EXECUTE FUNCTION economy_ops_nodelete();
CREATE OR REPLACE FUNCTION economy_ops_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- Identity fields are immutable; result may transition
    -- NULL -> value exactly once (reserve -> complete) and never
    -- change afterwards.
    IF NEW.op_id IS DISTINCT FROM OLD.op_id
       OR NEW.kind IS DISTINCT FROM OLD.kind
       OR NEW.fingerprint IS DISTINCT FROM OLD.fingerprint
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'economy_ops identity is immutable';
    END IF;
    IF OLD.result IS NOT NULL
       AND NEW.result IS DISTINCT FROM OLD.result THEN
        RAISE EXCEPTION 'economy_ops result is already committed';
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS economy_ops_no_rewrite ON economy_ops;
CREATE TRIGGER economy_ops_no_rewrite
    BEFORE UPDATE ON economy_ops
    FOR EACH ROW EXECUTE FUNCTION economy_ops_immutable();
"""

_schema_ready = False  # informational only — ensure_schema never skips


async def ensure_schema(conn=None) -> None:
    """Create ledger table + append-only guard. Idempotent; safe inside
    any tx. No process-global skip flag: a repointed pool (tests,
    failover) must still get the guard installed."""
    if conn is not None:
        await conn.execute(_DDL)
        await conn.execute(_OPS_DDL)
        await conn.execute(_EPOCHS_DDL)
        await conn.execute(_GUARD_DDL)
        await conn.execute(_EPOCHS_GUARD_DDL)
        await conn.execute(_OPS_GUARD_DDL)
    else:
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as c:
            await c.execute(_DDL)
            await c.execute(_OPS_DDL)
            await c.execute(_EPOCHS_DDL)
            await c.execute(_GUARD_DDL)
            await c.execute(_EPOCHS_GUARD_DDL)
            await c.execute(_OPS_GUARD_DDL)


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

    NO schema DDL here — hot path. The table is created once by
    ensure_schema() at pool init; a missing table self-heals via a
    cheap catalog check (covers exotic pools that bypassed get_pool).
    """
    exists = await conn.fetchval(
        "SELECT to_regclass('economy_ledger') IS NOT NULL")
    if not exists:
        # Full schema incl. append-only guards — a bare CREATE TABLE
        # here would leave an unprotected ledger behind.
        await ensure_schema(conn)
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
# Business-operation idempotency (economy_ops)
# ---------------------------------------------------------------------------

async def reserve_op(
    conn, op_id: str, kind: str, fingerprint: dict,
) -> Optional[dict]:
    """Reserve a stable business operation id BEFORE mutations.

    Call inside the same tx as the financial mutation, before any
    balance write. Returns:
    - None            -> op is new; proceed with mutations, then
                         complete_op(conn, op_id, result) before commit;
    - dict            -> identical replay: return it to the caller
                         WITHOUT any new balance mutation;
    - raises          -> divergent reuse (different kind/fingerprint)
                         — fail closed, tx aborts.
    """
    exists = await conn.fetchval(
        "SELECT to_regclass('economy_ops') IS NOT NULL")
    if not exists:
        await ensure_schema(conn)
    fp = json.loads(json.dumps(fingerprint, default=list))
    ins = await conn.fetchrow(
        """
        INSERT INTO economy_ops (op_id, kind, fingerprint, result)
        VALUES ($1,$2,$3::jsonb,NULL)
        ON CONFLICT (op_id) DO NOTHING
        RETURNING op_id
        """,
        op_id, kind, json.dumps(fp),
    )
    if ins is not None:
        return None
    row = await conn.fetchrow(
        "SELECT kind, fingerprint, result FROM economy_ops"
        " WHERE op_id=$1", op_id)
    if row is None:
        return None  # conflicting tx rolled back — treat as new
    prev_fp = row["fingerprint"]
    if isinstance(prev_fp, str):
        prev_fp = json.loads(prev_fp)
    res = row["result"]
    if isinstance(res, str):
        res = json.loads(res)
    same = row["kind"] == kind and (prev_fp or {}) == fp
    if not same:
        raise RuntimeError(
            f"economy_ops divergent op_id reuse: {op_id}")
    # Unknown-commit recovery: result may still be NULL if the first
    # tx crashed mid-flight — the row is invisible then anyway
    # (uncommitted), so a committed NULL means caller bug; treat as
    # replay-without-result only if result exists, else raise.
    if res is None:
        raise RuntimeError(
            f"economy_ops op reserved but never completed: {op_id}")
    return {**res, "replayed": True}


async def complete_op(conn, op_id: str, result: dict) -> None:
    """Store the actual result of a reserved op — same tx as the
    financial mutation, so result and balances commit atomically."""
    await conn.execute(
        "UPDATE economy_ops SET result=$2::jsonb WHERE op_id=$1",
        op_id, json.dumps(result, default=list))


# ---------------------------------------------------------------------------
# Opening-balance snapshot (cutover)
# ---------------------------------------------------------------------------

async def snapshot_opening_balances(
    conn, *, guild_id: Optional[int] = None, _attempts: int = 8
) -> dict:
    """Write 'opening' entries for every current balance row.

    OWNERSHIP: this function owns its transaction. Pass a connection
    OUTSIDE any transaction — it opens
    ``conn.transaction(isolation="repeatable_read")`` itself, so the
    wallet rows, bank rows and the already-opened set are read from
    ONE committed snapshot. Passing an in-transaction connection
    raises (there is no way to guarantee the isolation level or the
    first-statement position from inside a caller tx).

    RETRY: the whole transaction is retried (bounded, default 8
    attempts, capped exponential backoff with jitter) on
    serialization failures (40001), deadlocks (40P01) and
    baseline-epoch unique races — a snapshot that loses a race
    simply re-reads a fresher committed state. The FOR UPDATE row
    locks make every concurrent wallet/bank commit a potential
    40001 under REPEATABLE READ, so the bound must absorb sustained
    writer contention (CI: concurrent snapshot + financial writes).

    IDEMPOTENT AND SAFE TO RE-RUN after balances change:
    - accounts that already have an 'opening' entry are SKIPPED —
      re-running after balance changes creates no conflict and no
      duplicated history;
    - accounts created after the first snapshot (no opening entry yet)
      get one on the next run, tagged with the ORIGINAL baseline
      epoch — reconciliation orders by entry_id so their earlier
      journaled mint/moves stay correct.

    Returns {"wallet": n, "bank": n, "epoch_id": <baseline>,
    "run_epoch_id": <this run's audit row>} — counts are rows
    journaled THIS call.

    BASELINE: the FIRST successful snapshot per scope (guild_id,
    NULL = global) writes the single is_baseline epoch row — the
    immutable cutover watermark. Every run (including the baseline
    run) also writes a run-audit epoch row; later runs are
    is_baseline=false and CANNOT mint a new baseline (partial unique
    index), so later snapshots can never conceal missing operations
    behind a fresh watermark. Historical movements before the
    baseline are unknown and NEVER fabricated.
    """
    if conn.is_in_transaction():
        raise RuntimeError(
            "snapshot_opening_balances owns its REPEATABLE READ "
            "transaction — pass a connection outside any tx")
    import asyncio
    import random

    import asyncpg
    last_exc: Optional[BaseException] = None
    for attempt in range(_attempts):
        try:
            async with conn.transaction(
                    isolation="repeatable_read"):
                return await _snapshot_body(conn, guild_id=guild_id)
        except (asyncpg.SerializationError,
                asyncpg.DeadlockDetectedError,
                asyncpg.UniqueViolationError) as e:
            last_exc = e
            if attempt + 1 >= _attempts:
                raise
            await asyncio.sleep(
                min(0.05 * (2 ** attempt), 0.4)
                + random.uniform(0, 0.05))
    raise last_exc  # unreachable, keeps type-checkers happy


async def _snapshot_body(conn, *, guild_id: Optional[int]) -> dict:
    counts = {"wallet": 0, "bank": 0}
    # Rare admin path — self-heal via catalog check only; normal
    # execution relies on ensure_schema() at pool init (no DDL in
    # the snapshot's read tx beyond this one-time guard).
    if not await conn.fetchval(
            "SELECT to_regclass('economy_cutover_epochs') IS NOT NULL"):
        await ensure_schema(conn)
    # Effective baseline for this scope: a guild run is covered by
    # its own guild baseline OR the global (NULL) baseline — a
    # global cutover already watermark every guild, so a later
    # per-guild run must be supplemental, not mint a second baseline.
    # A global run is covered only by the global baseline (guild
    # baselines do not span the whole scope). Guild baseline is
    # preferred when both exist (more specific watermark).
    if guild_id is not None:
        base = await conn.fetchrow(
            "SELECT epoch_id FROM economy_cutover_epochs"
            " WHERE is_baseline"
            " AND (guild_id = $1 OR guild_id IS NULL)"
            " ORDER BY (guild_id IS NULL), created_at, epoch_id"
            " LIMIT 1",
            guild_id)
    else:
        base = await conn.fetchrow(
            "SELECT epoch_id FROM economy_cutover_epochs"
            " WHERE is_baseline AND guild_id IS NULL"
            " ORDER BY created_at, epoch_id LIMIT 1")
    baseline_id = str(base["epoch_id"]) if base else None
    is_baseline = baseline_id is None
    run_epoch_id = f"epoch:{uuid.uuid4().hex}"
    # On the baseline run the audit row IS the baseline epoch;
    # later runs keep tagging openings with the original baseline.
    epoch_id = baseline_id or run_epoch_id
    gw = "WHERE guild_id=$1" if guild_id is not None else ""
    gargs = (guild_id,) if guild_id is not None else ()
    existing = {
        (int(r["guild_id"]), int(r["user_id"]), r["account"])
        for r in await conn.fetch(
            "SELECT DISTINCT guild_id, user_id, account"
            " FROM economy_ledger WHERE op_type='opening'"
            + (" AND guild_id=$1" if guild_id is not None else ""),
            *gargs,
        )
    }
    deferred: list[str] = []

    # Scope overlap guard: a baseline watermark covers its own scope
    # AND every guild scope under the global (NULL) baseline. A
    # per-guild run must therefore verify accounts whenever a global
    # baseline exists, and a global run must verify accounts in every
    # guild that already has its own baseline — otherwise a second
    # scope could mint unverified openings and launder unjournaled
    # deltas past the first baseline.
    baseline_scopes = await conn.fetch(
        "SELECT guild_id FROM economy_cutover_epochs WHERE is_baseline")
    global_baseline = any(r["guild_id"] is None for r in baseline_scopes)
    guild_baselines = {
        int(r["guild_id"]) for r in baseline_scopes
        if r["guild_id"] is not None}

    async def _supplemental_allowed(g, u, account, current: int) -> bool:
        """True iff a supplemental opening for this account is honest.

        Two independent proofs required:
        1. TRUSTED ORIGIN — the earliest journaled entry must be a
           provable account creation: wallet ``mint`` (0->100) or bank
           zero-baseline ``opening`` (0->0). A continuous chain that
           merely STARTS at an arbitrary balance_before proves nothing
           about where that balance came from.
        2. CHAIN RECONCILIATION — the journaled non-opening entries
           must form a continuous chain ending exactly at `current`,
           so no post-creation movement is missing.
        """
        rows = await conn.fetch(
            "SELECT balance_before, balance_after, op_type"
            " FROM economy_ledger"
            " WHERE guild_id=$1 AND user_id=$2 AND account=$3"
            " ORDER BY entry_id",
            g, u, account)
        if not rows:
            # No journaled history at all: only a zero balance is
            # provable (an opening 0->0 cannot launder anything).
            return current == 0
        first = rows[0]
        fb, fa = int(first["balance_before"]), int(first["balance_after"])
        if account == "wallet":
            origin_ok = (
                first["op_type"] == "mint" and fb == 0)
        else:  # bank
            origin_ok = (
                first["op_type"] == "opening" and fb == 0 and fa == 0)
        if not origin_ok:
            return False
        chain = [r for r in rows if r["op_type"] != "opening"]
        if not chain:
            # Only opening markers (e.g. bank zero-baseline): the
            # account balance must equal the marker's balance_after.
            return current == fa
        run = int(chain[0]["balance_before"])
        for r in chain:
            if int(r["balance_before"]) != run:
                return False
            run = int(r["balance_after"])
        return run == current

    async def _needs_verification(g) -> bool:
        return global_baseline or g in guild_baselines

    async def _maybe_open(g, u, account, bal: int) -> bool:
        # Verification applies whenever a baseline watermark covers
        # this account's scope — including cross-scope coverage (a
        # global baseline makes every guild run supplemental; a guild
        # baseline makes a later global run verify that guild).
        if await _needs_verification(g) \
                and not await _supplemental_allowed(g, u, account, bal):
            deferred.append(f"{g}:{u}:{account}")
            return False
        await record(
            conn,
            operation_id=f"opening:{g}:{u}:{account}",
            guild_id=g, user_id=u,
            account=account, amount=0, balance_before=bal,
            balance_after=bal, op_type="opening",
            source="economy_ledger.snapshot", reason="cutover",
            metadata={"epoch": epoch_id,
                      "supplemental": baseline_id is not None},
        )
        return True
    wallet_rows = await conn.fetch(
        f"""
        SELECT guild_id, user_id, balance FROM user_balance
        {gw} ORDER BY guild_id, user_id FOR UPDATE
        """,
        *gargs,
    )
    for r in wallet_rows:
        g, u = int(r["guild_id"]), int(r["user_id"])
        if (g, u, "wallet") in existing:
            continue
        if await _maybe_open(g, u, "wallet", int(r["balance"])):
            counts["wallet"] += 1
    bank_exists = await conn.fetchval(
        "SELECT to_regclass('user_bank') IS NOT NULL")
    bank_rows = []
    if bank_exists:
        bank_rows = await conn.fetch(
            f"""
            SELECT guild_id, user_id, bank_balance FROM user_bank
            {gw} ORDER BY guild_id, user_id FOR UPDATE
            """,
            *gargs,
        )
    for r in bank_rows:
        g, u = int(r["guild_id"]), int(r["user_id"])
        if (g, u, "bank") in existing:
            continue
        if await _maybe_open(g, u, "bank", int(r["bank_balance"])):
            counts["bank"] += 1
    # Run-audit epoch row — ALWAYS written (baseline run marked
    # is_baseline; the partial unique index guarantees at most one
    # baseline per scope even under concurrent snapshots).
    await conn.execute(
        "INSERT INTO economy_cutover_epochs"
        " (epoch_id, guild_id, wallet_count, bank_count, is_baseline)"
        " VALUES ($1,$2,$3,$4,$5)",
        run_epoch_id, guild_id, counts["wallet"], counts["bank"],
        is_baseline)
    counts["epoch_id"] = epoch_id
    counts["run_epoch_id"] = run_epoch_id
    counts["is_baseline"] = is_baseline
    counts["deferred"] = deferred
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


def _empty_account_report() -> dict:
    return {"discrepancies": [], "coverage_gaps": [],
            "sequence_breaks": [], "ledger_only": []}


async def _reconcile_account(
    conn, *, account: str, table: str, bal_col: str,
    guild_id: Optional[int],
) -> dict:
    """Per-account reconciliation for one balance table.

    For every account (union of balance rows and ledger entries):
    - opening entry exists  -> expected = opening.balance_after
      + SUM(amount of entries AFTER it);
    - no opening, has entries -> expected = SUM(all amounts); valid
      only if the first entry is a 'mint' 0->100 baseline, otherwise
      the account predates the ledger -> coverage_gap;
    - balance row but ZERO ledger entries -> coverage_gap
      (uninstrumented write path or pre-ledger account);
    - ledger entries but NO balance row -> ledger_only; expected==0
      means a clean reset, anything else is a discrepancy;
    - sequence check: entries ordered by entry_id must chain
      balance_before == previous balance_after — a break means the
      journal does not describe a consistent balance history
      (integrity discrepancy, distinct from a coverage gap).
    """
    out = _empty_account_report()
    _excl = ",".join(str(g) for g in _REPORT_EXCLUDED_GUILDS)
    bargs = [guild_id] if guild_id is not None else []

    eargs: list = [account]
    egw = ""
    if guild_id is not None:
        eargs.append(guild_id)
        egw = f"AND guild_id=${len(eargs)}"
    entries = await conn.fetch(
        f"""
        SELECT entry_id, guild_id, user_id, amount, balance_before,
               balance_after, op_type, operation_id
        FROM economy_ledger
        WHERE account=$1 {egw}
          AND guild_id NOT IN ({_excl})
        ORDER BY guild_id, user_id, entry_id
        """,
        *eargs,
    )
    by_acct: dict = {}
    for e in entries:
        by_acct.setdefault(
            (int(e["guild_id"]), int(e["user_id"])), []).append(e)

    cur_rows = await conn.fetch(
        f"SELECT guild_id, user_id, {bal_col} AS balance"
        f" FROM {table} WHERE guild_id NOT IN ({_excl})"
        + (" AND guild_id=$1" if guild_id is not None else ""),
        *bargs,
    )
    current = {
        (int(r["guild_id"]), int(r["user_id"])): int(r["balance"])
        for r in cur_rows
    }

    all_keys = set(by_acct) | set(current)
    for g, u in sorted(all_keys):
        ents = by_acct.get((g, u), [])
        cur = current.get((g, u))
        base = {"guild_id": g, "user_id": u, "account": account}
        if not ents:
            # Balance row with zero journal coverage.
            out["coverage_gaps"].append(
                {**base, "current": cur,
                 "reason": "balance row has no ledger entries"})
            continue
        opening = next(
            (e for e in ents if e["op_type"] == "opening"), None)
        if opening is not None:
            oid = int(opening["entry_id"])
            expected = int(opening["balance_after"]) + sum(
                int(e["amount"]) for e in ents
                if int(e["entry_id"]) > oid
                and e["op_type"] != "opening")
        else:
            first = ents[0]
            has_mint_baseline = (
                first["op_type"] == "mint"
                and int(first["balance_before"]) == 0)
            if not has_mint_baseline:
                out["coverage_gaps"].append(
                    {**base, "current": cur,
                     "reason": "no opening entry and no mint "
                               "baseline — pre-ledger account"})
                continue
            expected = sum(int(e["amount"]) for e in ents)
        # Sequence integrity: before/after must chain per account.
        prev_after = None
        broken = None
        for e in ents:
            if prev_after is not None and \
                    int(e["balance_before"]) != prev_after:
                broken = {"entry_id": int(e["entry_id"]),
                          "operation_id": e["operation_id"],
                          "expected_before": prev_after,
                          "actual_before": int(e["balance_before"])}
                break
            prev_after = int(e["balance_after"])
        if broken is not None:
            out["sequence_breaks"].append({**base, **broken})
        if cur is None:
            if expected != 0:
                out["ledger_only"].append(
                    {**base, "expected": expected,
                     "reason": "ledger entries but no balance row"})
            # expected == 0 -> clean reset (row deleted after burn)
        elif cur != expected:
            out["discrepancies"].append(
                {**base, "expected": expected, "current": cur,
                 "diff": cur - expected})
    return out


async def reconciliation(conn, *, guild_id: Optional[int] = None) -> dict:
    """Consistent-snapshot wrapper: runs the report under REPEATABLE
    READ when the caller is not already inside a transaction, so all
    reads (ledger entries + both balance tables) see one committed
    state. Inside a caller tx the caller's isolation applies."""
    if conn.is_in_transaction():
        return await _reconciliation(conn, guild_id=guild_id)
    async with conn.transaction(isolation="repeatable_read"):
        return await _reconciliation(conn, guild_id=guild_id)


async def _reconciliation(conn, *, guild_id: Optional[int] = None) -> dict:
    """Full reconciliation report.

    Returns per-account buckets so callers can distinguish:
    - discrepancies: journal says X, balance table says Y
      (uninstrumented write OR ledger corruption — investigate);
    - coverage_gaps: balance rows with no usable journal baseline
      (expected until Phase-2 paths are instrumented — NOT proof of
      tampering);
    - sequence_breaks: before/after chain violations inside the
      journal itself (integrity bug);
    - ledger_only: journaled accounts with no balance row and
      non-zero expected balance.
    """
    wallet = await _reconcile_account(
        conn, account="wallet", table="user_balance",
        bal_col="balance", guild_id=guild_id)
    bank = _empty_account_report()
    if await conn.fetchval(
            "SELECT to_regclass('user_bank') IS NOT NULL"):
        bank = await _reconcile_account(
            conn, account="bank", table="user_bank",
            bal_col="bank_balance", guild_id=guild_id)
    return {"wallet": wallet, "bank": bank}


async def coverage(conn) -> dict:
    """Aggregate counts/sums per op_type — mint/burn visibility."""
    _excl = ",".join(str(g) for g in _REPORT_EXCLUDED_GUILDS)
    rows = await conn.fetch(
        f"""
        SELECT op_type, account, COUNT(*) AS entries,
               SUM(amount) AS net_amount
        FROM economy_ledger
        WHERE guild_id NOT IN ({_excl})
        GROUP BY op_type, account
        ORDER BY op_type, account
        """
    )
    return [dict(r) for r in rows]
