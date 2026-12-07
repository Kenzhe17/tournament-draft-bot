"""Economy Control Center 1.0 — read-only report layer.

Every function is guild-scoped and READ-ONLY: it never writes to
economy_ledger, user_balance, user_bank or any financial table, and it
never triggers a snapshot. Synthetic/test guilds are excluded via
storage.economy_ledger._REPORT_EXCLUDED_GUILDS.

Monetary semantics
------------------
- 'opening' entries carry amount=0 and are NEVER counted as emission.
- Internal movements (transfer/deposit/withdraw) are reported
  separately and never inflate emission/turnover metrics.
- Emission = mint + grant (coins created by the system).
- Destruction = burn + decay + fee.
- payout/refund/wager are game flows (redistribution), reported in
  their own buckets — not emission.
- adjust/reset are AMBIGUOUS: reported in a dedicated bucket, never
  silently merged into mint/burn.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from storage import economy_cases as ec
from storage import economy_ledger as el

logger = logging.getLogger(__name__)

_EXCLUDED = el._REPORT_EXCLUDED_GUILDS

# Ledger `source` values that represent game wagering/payout flows.
# Payouts/wagers/refunds from any other source are NOT game flows.
# Exact-match set — kept identical between Python classification and
# the SQL `source = ANY(...)` filter used by analytics.
_GAME_SOURCES = frozenset({
    "storage.bet_store.settle", "blackjack_store.debit",
    "blackjack_store.credit", "services.game_sessions",
    "services.game_sessions.settle", "services.game_sessions.bet",
    "services.economy_bridge.escrow", "services.economy_bridge.settle",
    "services.economy_bridge.refund",
    "services.economy_bridge.claim_pending",
})
_ADMIN_SOURCES = frozenset({
    "admin", "control_center", "system",
})


def _is_game_source(source: str | None) -> bool:
    return bool(source) and source in _GAME_SOURCES


@asynccontextmanager
async def _rr(conn):
    """REPEATABLE READ snapshot for multi-query reports — same
    contract as economy_ledger.reconciliation: inside a caller tx the
    caller's isolation applies, otherwise a fresh RR tx is opened."""
    if conn.is_in_transaction():
        yield conn
        return
    async with conn.transaction(isolation="repeatable_read"):
        yield conn

# op_type -> reporting bucket
_BUCKETS = {
    "mint": "emission", "grant": "emission",
    "burn": "destruction", "decay": "destruction", "fee": "destruction",
    "wager": "wager", "payout": "payout", "refund": "refund",
    "transfer": "internal", "deposit": "internal", "withdraw": "internal",
    "adjust": "adjust", "reset": "adjust", "opening": "opening",
}
_EMISSION_TYPES = ("mint", "grant")
_DESTRUCTION_TYPES = ("burn", "decay", "fee")
_INTERNAL_TYPES = ("transfer", "deposit", "withdraw")
_SUPPLY_NET_EXCLUDE = ("opening",) + _INTERNAL_TYPES  # supply-relevant ops


def _excl_sql() -> str:
    return ",".join(str(g) for g in _EXCLUDED)


def _iso(dt) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt
    return dt.isoformat()


def _row(r) -> dict:
    d = dict(r)
    for k, v in d.items():
        if isinstance(v, (datetime,)):
            d[k] = _iso(v)
        elif isinstance(v, (dict, list)):
            d[k] = v
    return d


async def _balances(conn, guild_id: int) -> dict:
    wallet = await conn.fetchrow(
        "SELECT COUNT(*) AS n, COALESCE(SUM(balance),0) AS total,"
        " COALESCE(MAX(balance),0) AS max_bal"
        f" FROM user_balance WHERE guild_id=$1"
        f" AND guild_id NOT IN ({_excl_sql()})", guild_id)
    bank = await conn.fetchrow(
        "SELECT COUNT(*) AS n, COALESCE(SUM(bank_balance),0) AS total,"
        " COALESCE(MAX(bank_balance),0) AS max_bal"
        f" FROM user_bank WHERE guild_id=$1"
        f" AND guild_id NOT IN ({_excl_sql()})", guild_id)
    return {
        "wallet": {"accounts": int(wallet["n"]),
                   "total": int(wallet["total"]),
                   "max": int(wallet["max_bal"])},
        "bank": {"accounts": int(bank["n"]),
                 "total": int(bank["total"]),
                 "max": int(bank["max_bal"])},
        "circulating": int(wallet["total"]) + int(bank["total"]),
    }


# Obligation sources: (table, key, amount column candidates,
# status column candidates, "active" values).
_OBLIGATION_TABLES = (
    ("arcade_pending_credit", "pending_credit",
     ("amount", "coins", "balance"), ("status", "state"),
     ("pending", "open", "unclaimed", "active")),
    ("arcade_escrow", "escrow_reserved",
     ("amount", "coins", "stake", "balance"), ("status", "state"),
     ("reserved", "active", "open", "escrowed")),
)


async def _obligations(conn, guild_id: int) -> dict:
    """Outstanding obligations kept SEPARATE from circulating coins.

    Status per source: 'ok' (summed live rows), 'empty' (table exists,
    zero obligations), 'unavailable' (table/columns missing or
    unreadable — reported as UNKNOWN, never silently zero)."""
    out = {"pending_credit": None, "escrow_reserved": None,
           "sources": {}}
    for table, key, amt_cols, st_cols, active_vals in _OBLIGATION_TABLES:
        info = {"status": "unavailable", "total": None,
                "rows": None, "reason": ""}
        exists = await conn.fetchval(
            "SELECT to_regclass($1) IS NOT NULL", table)
        if not exists:
            info["reason"] = "table does not exist"
            out["sources"][key] = info
            continue
        cols = {r["column_name"] for r in await conn.fetch(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name=$1", table)}
        amt_col = next((c for c in amt_cols if c in cols), None)
        if amt_col is None:
            info["reason"] = "no amount column found"
            out["sources"][key] = info
            continue
        st_col = next((c for c in st_cols if c in cols), None)
        guild_col = "guild_id" if "guild_id" in cols else None
        where = ""
        args: list = []
        if guild_col:
            args.append(guild_id)
            where = f"WHERE {guild_col}=${len(args)}"
        if st_col:
            args.append(list(active_vals))
            where += (" AND " if where else "WHERE ") + \
                f"{st_col} = ANY(${len(args)}::text[])"
        try:
            total = await conn.fetchval(
                f"SELECT COALESCE(SUM({amt_col}),0) FROM {table} {where}",
                *args)
            n = await conn.fetchval(
                f"SELECT COUNT(*) FROM {table} {where}", *args)
            info.update(status="ok", total=int(total or 0),
                        rows=int(n or 0))
            out[key] = int(total or 0)
        except Exception as exc:  # noqa: BLE001
            info["reason"] = f"query failed: {exc}"
        out["sources"][key] = info
    out["unknown"] = any(
        s["status"] == "unavailable" for s in out["sources"].values())
    return out


async def _baseline(conn, guild_id: int) -> dict | None:
    """Trusted cutover baseline anchored to the IMMUTABLE epoch row.

    The covering baseline epoch is selected exactly like
    ``economy_ledger._snapshot_body``: the guild baseline is preferred,
    else the global (NULL) baseline.

    Supply counts ONLY openings tagged with that epoch
    (``metadata->>'epoch' = epoch_id``) and not marked supplemental —
    bank zero-baseline openings journaled during normal operation and
    openings from any later snapshot run can never inflate supply.

    ``cutoff_entry_id`` = MAX(entry_id) over entries created at or
    before the epoch timestamp. Because it is derived from the epoch
    (not from opening rows), post-cutover openings — e.g. a new bank
    account's 0->0 baseline — can NEVER move the pre/post-cutover
    boundary.
    """
    epoch = await conn.fetchrow(
        """
        SELECT epoch_id, created_at FROM economy_cutover_epochs
        WHERE is_baseline AND (guild_id=$1 OR guild_id IS NULL)
        ORDER BY (guild_id IS NULL), created_at, epoch_id
        LIMIT 1
        """,
        guild_id)
    if not epoch:
        return None
    epoch_id = str(epoch["epoch_id"])
    epoch_ts = epoch["created_at"]
    row = await conn.fetchrow(
        f"""
        SELECT COALESCE(SUM(balance_after),0) AS supply,
               COUNT(*) AS n
        FROM economy_ledger
        WHERE guild_id=$1 AND op_type='opening'
          AND metadata->>'epoch' = $2
          AND COALESCE(metadata->>'supplemental','false') <> 'true'
          AND guild_id NOT IN ({_excl_sql()})
        """,
        guild_id, epoch_id)
    cutoff = await conn.fetchval(
        """
        SELECT MAX(entry_id) FROM economy_ledger
        WHERE guild_id=$1 AND created_at <= $2
        """,
        guild_id, epoch_ts)
    return {
        "supply": int(row["supply"]) if row else 0,
        "cutoff_entry_id": int(cutoff or 0),
        "opening_entries": int(row["n"]) if row else 0,
        "epoch": _row(epoch),
        "epoch_created_at": _iso(epoch_ts),
    }


async def _flow_windows(conn, guild_id: int,
                        cutoff: int | None = None) -> dict:
    """Net sums per bucket over 1d/7d/30d windows.

    openings are never monetary flow; internal movements are bucketed
    separately (they cancel across legs — fees/cap/rounding losses
    remain visible as their own destruction/adjust entries). When a
    trusted baseline exists, only post-cutover entries
    (entry_id > cutoff) are counted — pre-cutover movements between
    instrumentation deploy and the snapshot are excluded."""
    windows = {"24h": timedelta(hours=24),
               "7d": timedelta(days=7),
               "30d": timedelta(days=30)}
    cutoff_clause = "AND entry_id > $3" if cutoff is not None else ""
    out = {}
    for label, delta in windows.items():
        since = datetime.now(UTC) - delta
        if cutoff is not None:
            rows = await conn.fetch(
                f"""
                SELECT op_type, SUM(amount) AS net, COUNT(*) AS n
                FROM economy_ledger
                WHERE guild_id=$1 AND created_at >= $2
                  AND op_type <> 'opening' {cutoff_clause}
                  AND guild_id NOT IN ({_excl_sql()})
                GROUP BY op_type
                """,
                guild_id, since, cutoff)
        else:
            rows = await conn.fetch(
                f"""
                SELECT op_type, SUM(amount) AS net, COUNT(*) AS n
                FROM economy_ledger
                WHERE guild_id=$1 AND created_at >= $2
                  AND op_type <> 'opening'
                  AND guild_id NOT IN ({_excl_sql()})
                GROUP BY op_type
                """,
                guild_id, since)
        buckets: dict[str, dict] = {}
        for r in rows:
            b = _BUCKETS.get(r["op_type"], "other")
            buckets.setdefault(b, {"net": 0, "entries": 0})
            buckets[b]["net"] += int(r["net"])
            buckets[b]["entries"] += int(r["n"])
        out[label] = buckets
    return out


async def _epoch_info(conn, guild_id: int) -> dict:
    row = await conn.fetchrow(
        """
        SELECT epoch_id, is_baseline, created_at
        FROM economy_cutover_epochs
        WHERE (guild_id=$1 OR guild_id IS NULL) AND is_baseline
        ORDER BY (guild_id IS NULL), created_at DESC LIMIT 1
        """,
        guild_id)
    latest = await conn.fetchrow(
        "SELECT MAX(created_at) AS t FROM economy_ledger"
        " WHERE guild_id=$1", guild_id)
    return {
        "baseline_epoch": (_row(row) if row else None),
        "latest_entry_at": _iso(latest["t"]) if latest else None,
    }


async def overview(conn, *, guild_id: int) -> dict:
    async with _rr(conn) as tx:
        bal = await _balances(tx, guild_id)
        baseline = await _baseline(tx, guild_id)
        cutoff = (baseline["cutoff_entry_id"]
                  if baseline else None)
        flows = await _flow_windows(tx, guild_id, cutoff=cutoff)
        oblig = await _obligations(tx, guild_id)
        epoch = await _epoch_info(tx, guild_id)
    return {
        "guild_id": guild_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "balances": bal,
        "baseline": baseline,
        "metrics_scope": ("post_cutover" if baseline
                          else "all_journaled_no_baseline"),
        "net_change": flows,
        "obligations": oblig,
        "epoch": epoch,
        "notes": {
            "opening_excluded": True,
            "internal_excluded_from_supply": True,
            "adjust_ambiguous": True,
            "supplemental_openings_excluded": True,
        },
    }


# ---------------------------------------------------------------------------
# Transaction explorer
# ---------------------------------------------------------------------------

_EXPLORER_FILTERS = {
    "user_id": "user_id", "account": "account", "op_type": "op_type",
    "source": "source",
}


def _explorer_where(guild_id: int, f: dict) -> tuple[str, list]:
    # Columns are table-qualified: explorer queries LEFT JOIN
    # player_stats for display names, which shares user_id/guild_id.
    where = ["economy_ledger.guild_id=$1"]
    args: list = [guild_id]
    for key, col in _EXPLORER_FILTERS.items():
        v = f.get(key)
        if v not in (None, ""):
            args.append(v)
            where.append(f"economy_ledger.{col}=${len(args)}")
    for key, col in (("operation_id", "operation_id"),
                     ("tx_id", "tx_id"), ("entity_id", "entity_id")):
        v = f.get(key)
        if v not in (None, ""):
            args.append(str(v))
            where.append(f"economy_ledger.{col}=${len(args)}")
    if f.get("from"):
        args.append(f["from"])
        where.append(f"economy_ledger.created_at >= ${len(args)}")
    if f.get("to"):
        args.append(f["to"])
        where.append(f"economy_ledger.created_at <= ${len(args)}")
    if f.get("amount_min") is not None:
        args.append(int(f["amount_min"]))
        where.append(f"economy_ledger.amount >= ${len(args)}")
    if f.get("amount_max") is not None:
        args.append(int(f["amount_max"]))
        where.append(f"economy_ledger.amount <= ${len(args)}")
    return " AND ".join(where), args


async def _names_join(conn) -> tuple[str, str]:
    """Optional LEFT JOIN to player_stats for display names.

    player_stats is a core table but may be absent in minimal test
    schemas — degrade to NULL names rather than failing the report.
    """
    exists = await conn.fetchval(
        "SELECT to_regclass('player_stats') IS NOT NULL")
    if not exists:
        return "", ", NULL AS display_name"
    return (
        (" LEFT JOIN player_stats ps"
         " ON ps.guild_id = economy_ledger.guild_id"
         " AND ps.user_id = economy_ledger.user_id"),
        ", ps.name AS display_name")


async def explorer(
    conn, *, guild_id: int, filters: dict | None = None,
    cursor: int | None = None, limit: int = 50,
) -> dict:
    """Keyset-paginated journal entries (entry_id DESC — stable cursor).

    Returns flat legs; clients group by tx_id for transaction view.
    """
    f = dict(filters or {})
    limit = max(1, min(int(limit), 200))
    where, args = _explorer_where(guild_id, f)
    join, name_col = await _names_join(conn)
    if cursor is not None:
        args.append(int(cursor))
        where += f" AND economy_ledger.entry_id < ${len(args)}"
    args.append(limit + 1)
    rows = await conn.fetch(
        f"""
        SELECT economy_ledger.entry_id, economy_ledger.operation_id,
               economy_ledger.tx_id, economy_ledger.user_id,
               economy_ledger.account,
               economy_ledger.amount, economy_ledger.balance_before,
               economy_ledger.balance_after, economy_ledger.op_type,
               economy_ledger.source,
               economy_ledger.entity_id, economy_ledger.actor_id,
               economy_ledger.reason, economy_ledger.metadata,
               economy_ledger.created_at{name_col}
        FROM economy_ledger{join}
        WHERE {where} AND economy_ledger.guild_id NOT IN ({_excl_sql()})
        ORDER BY economy_ledger.entry_id DESC LIMIT ${len(args)}
        """,
        *args)
    items = [_row(r) for r in rows[:limit]]
    next_cursor = (items[-1]["entry_id"]
                   if len(rows) > limit and items else None)
    return {"items": items, "next_cursor": next_cursor,
            "limit": limit}


async def explorer_csv(conn, *, guild_id: int,
                       filters: dict | None = None,
                       max_rows: int = 50000) -> str:
    """Guild-scoped CSV export. Bounded; caller must audit-log."""
    f = dict(filters or {})
    f.pop("limit", None)
    where, args = _explorer_where(guild_id, f)
    join, name_col = await _names_join(conn)
    args.append(max_rows)
    rows = await conn.fetch(
        f"""
        SELECT economy_ledger.entry_id, economy_ledger.operation_id,
               economy_ledger.tx_id, economy_ledger.user_id,
               economy_ledger.account,
               economy_ledger.amount, economy_ledger.balance_before,
               economy_ledger.balance_after, economy_ledger.op_type,
               economy_ledger.source,
               economy_ledger.entity_id, economy_ledger.actor_id,
               economy_ledger.reason, economy_ledger.created_at{name_col}
        FROM economy_ledger{join}
        WHERE {where} AND economy_ledger.guild_id NOT IN ({_excl_sql()})
        ORDER BY economy_ledger.entry_id DESC LIMIT ${len(args)}
        """,
        *args)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["entry_id", "operation_id", "tx_id", "user_id",
                "display_name", "account", "amount", "balance_before",
                "balance_after",
                "op_type", "source", "entity_id", "actor_id", "reason",
                "created_at"])
    for r in rows:
        w.writerow([_csv_safe(r["entry_id"]),
                    _csv_safe(r["operation_id"]), _csv_safe(r["tx_id"]),
                    _csv_safe(r["user_id"]), _csv_safe(r["display_name"]),
                    _csv_safe(r["account"]),
                    _csv_safe(r["amount"]),
                    _csv_safe(r["balance_before"]),
                    _csv_safe(r["balance_after"]),
                    _csv_safe(r["op_type"]), _csv_safe(r["source"]),
                    _csv_safe(r["entity_id"]), _csv_safe(r["actor_id"]),
                    _csv_safe(r["reason"]), _iso(r["created_at"])])
    return buf.getvalue()


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(v) -> str:
    """Spreadsheet formula-injection guard for CSV exports."""
    s = "" if v is None else str(v)
    if s.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + s
    return s


# ---------------------------------------------------------------------------
# Player finance profile
# ---------------------------------------------------------------------------

def _is_admin_source(source: str) -> bool:
    s = (source or "").lower()
    return s in _ADMIN_SOURCES or "admin" in s or "control" in s


def _player_category(op_type: str, amount: int, actor_id: int,
                     source: str) -> str:
    """Deterministic income/expense attribution.

    - game flows only when the ledger source is game-related;
    - admin_adjust requires an actor or admin/system source;
      actor-less 'adjust' legs are LEGACY adjust (ambiguous);
    - internal wallet<->bank movements are never income/expense."""
    game = _is_game_source(source)
    if op_type in ("mint", "grant"):
        return "rewards_mint"
    if op_type == "payout":
        if not game:
            return "other_payout"
        return "game_payout" if amount > 0 else "game_loss"
    if op_type == "refund":
        return "game_refund" if game else "other_refund"
    if op_type == "wager":
        return "game_wager" if game else "other_wager"
    if op_type == "transfer":
        return "transfer_in" if amount > 0 else "transfer_out"
    if op_type == "deposit":
        return "bank_deposit"
    if op_type == "withdraw":
        return "bank_withdraw"
    if op_type == "adjust":
        if actor_id or _is_admin_source(source):
            return "admin_adjust"
        return "legacy_adjust"
    if op_type in ("burn", "decay", "fee"):
        return "destruction"
    if actor_id:
        return "admin_adjust"
    return "other"


async def _account_recon(conn, *, guild_id: int, user_id: int,
                         account: str, table: str,
                         bal_col: str) -> dict:
    """Real per-account reconciliation for ONE account.

    Mirrors economy_ledger._reconcile_account for a single
    (guild,user,account): expected = opening.balance_after + SUM of
    post-opening non-opening amounts (or mint-baseline SUM), compared
    against the live balance row. An opening alone NEVER yields 'ok'
    — the chain must reconstruct the current balance.
    """
    ents = await conn.fetch(
        f"""
        SELECT entry_id, amount, balance_before, balance_after,
               op_type, operation_id
        FROM economy_ledger
        WHERE guild_id=$1 AND user_id=$2 AND account=$3
          AND guild_id NOT IN ({_excl_sql()})
        ORDER BY entry_id
        """,
        guild_id, user_id, account)
    cur = await conn.fetchval(
        f"SELECT {bal_col} FROM {table}"
        " WHERE guild_id=$1 AND user_id=$2",
        guild_id, user_id)
    base = {"account": account, "entries": len(ents)}
    if not ents:
        if cur is None:
            return {**base, "status": "no_activity"}
        return {**base, "status": "coverage_gap",
                "current": int(cur),
                "reason": "balance row has no ledger entries"}
    opening = next((e for e in ents if e["op_type"] == "opening"), None)
    if opening is not None:
        oid = int(opening["entry_id"])
        expected = int(opening["balance_after"]) + sum(
            int(e["amount"]) for e in ents
            if int(e["entry_id"]) > oid
            and e["op_type"] != "opening")
    else:
        first = ents[0]
        if not (first["op_type"] == "mint"
                and int(first["balance_before"]) == 0):
            return {**base, "status": "coverage_gap",
                    "current": int(cur) if cur is not None else None,
                    "reason": "no opening and no mint baseline — "
                              "pre-ledger account"}
        expected = sum(int(e["amount"]) for e in ents)
    prev_after = None
    for e in ents:
        if prev_after is not None and \
                int(e["balance_before"]) != prev_after:
            return {**base, "status": "sequence_break",
                    "expected": expected,
                    "current": int(cur) if cur is not None else None,
                    "reason": "before/after chain broken at entry "
                              f"{e['entry_id']}"}
        prev_after = int(e["balance_after"])
    if cur is None:
        if expected != 0:
            return {**base, "status": "ledger_only",
                    "expected": expected,
                    "reason": "ledger entries but no balance row"}
        return {**base, "status": "ok", "expected": 0, "current": 0}
    if int(cur) != expected:
        return {**base, "status": "discrepancy", "expected": expected,
                "current": int(cur), "diff": int(cur) - expected}
    return {**base, "status": "ok", "expected": expected,
            "current": int(cur)}


async def player_finance(conn, *, guild_id: int, user_id: int) -> dict:
    async with _rr(conn) as tx:
        wallet = await tx.fetchrow(
            "SELECT balance FROM user_balance"
            " WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
        bank_exists = await tx.fetchval(
            "SELECT to_regclass('user_bank') IS NOT NULL")
        bank = (await tx.fetchrow(
            "SELECT bank_balance FROM user_bank"
            " WHERE guild_id=$1 AND user_id=$2", guild_id, user_id)
            if bank_exists else None)

        entries = await tx.fetch(
            f"""
            SELECT entry_id, operation_id, tx_id, account, amount,
                   balance_before, balance_after, op_type, source,
                   entity_id, actor_id, reason, metadata, created_at
            FROM economy_ledger
            WHERE guild_id=$1 AND user_id=$2
              AND guild_id NOT IN ({_excl_sql()})
            ORDER BY entry_id
            """,
            guild_id, user_id)

        pname = None
        if await tx.fetchval(
                "SELECT to_regclass('player_stats') IS NOT NULL"):
            pname = await tx.fetchval(
                "SELECT name FROM player_stats"
                " WHERE guild_id=$1 AND user_id=$2",
                guild_id, user_id)

        recon_wallet = await _account_recon(
            tx, guild_id=guild_id, user_id=user_id,
            account="wallet", table="user_balance", bal_col="balance")
        recon_bank = (await _account_recon(
            tx, guild_id=guild_id, user_id=user_id,
            account="bank", table="user_bank",
            bal_col="bank_balance") if bank_exists else
            {"account": "bank", "status": "unavailable",
             "reason": "user_bank table missing"})

        baseline = await _baseline(tx, guild_id)
        cutoff = (baseline["cutoff_entry_id"]
                  if baseline else None)

        def _meta(e):
            m = e["metadata"]
            if isinstance(m, str):
                try:
                    m = json.loads(m)
                except Exception:  # noqa: BLE001
                    m = None
            return m if isinstance(m, dict) else {}

        openings = {e["account"]: int(e["balance_after"])
                    for e in entries
                    if e["op_type"] == "opening"
                    and _meta(e).get("supplemental") is not True}
        cats: dict[str, dict] = {}
        post_cutover_net = 0
        for e in entries:
            if e["op_type"] == "opening":
                continue
            # Pre-cutover movements (journaled between instrumentation
            # deploy and the baseline snapshot) are NOT post-cutover
            # metrics.
            if cutoff is not None and int(e["entry_id"]) <= cutoff:
                continue
            cat = _player_category(e["op_type"], int(e["amount"]),
                                   int(e["actor_id"] or 0),
                                   e["source"] or "")
            c = cats.setdefault(cat, {"income": 0, "expense": 0,
                                      "entries": 0})
            amt = int(e["amount"])
            if amt > 0:
                c["income"] += amt
            else:
                c["expense"] += -amt
            c["entries"] += 1
            post_cutover_net += amt

        recent = await el.op_history(
            tx, guild_id=guild_id, user_id=user_id, limit=50)

    player_found = bool(wallet or bank or entries)
    worst = "ok"
    for r in (recon_wallet, recon_bank):
        if r["status"] in ("discrepancy", "sequence_break",
                           "ledger_only", "coverage_gap"):
            worst = r["status"]
            break
    return {
        "guild_id": guild_id,
        "user_id": user_id,
        "player_found": player_found,
        "player_name": pname,
        "balances": {
            "wallet": int(wallet["balance"]) if wallet else 0,
            "bank": int(bank["bank_balance"]) if bank else 0,
        },
        "opening": openings,
        "post_cutover_net": post_cutover_net,
        "categories": cats,
        # Post-cutover journal completeness — pre-cutover history is
        # ALWAYS unavailable (openings are a watermark, not history).
        "post_cutover_history_complete": bool(openings) or not entries,
        "pre_cutover_history": "unavailable",
        "reconciliation": {"wallet": recon_wallet,
                           "bank": recon_bank},
        "reconciliation_status": worst,
        "entry_count": len(entries),
        "recent": [_row(r) for r in recent],
    }


# ---------------------------------------------------------------------------
# Analytics
# ---------------------------------------------------------------------------

async def analytics(conn, *, guild_id: int, days: int = 90) -> dict:
    days = max(1, min(int(days), 365))
    since = datetime.now(UTC) - timedelta(days=days)

    async with _rr(conn) as tx:
        baseline = await _baseline(tx, guild_id)
        cutoff = baseline["cutoff_entry_id"] if baseline else None
        post = "AND entry_id > $3" if cutoff is not None else ""
        # Daily deltas run from the CUTOFF (epoch), not the report
        # window — cumulative supply at any day must include every
        # post-cutover delta since the baseline, including days before
        # `since`. Only the emitted series is window-bounded.
        daily_since = (datetime.fromisoformat(
            baseline["epoch_created_at"]) if baseline else since)
        dargs = [guild_id, daily_since] + (
            [cutoff] if cutoff is not None else [])

        daily = await tx.fetch(
            f"""
            SELECT date_trunc('day', created_at) AS day,
                   SUM(amount) AS net, COUNT(*) AS n
            FROM economy_ledger
            WHERE guild_id=$1 AND created_at >= $2
              AND op_type <> 'opening' {post}
              AND guild_id NOT IN ({_excl_sql()})
            GROUP BY 1 ORDER BY 1
            """,
            *dargs)

        bal = await _balances(tx, guild_id)

        # Supply = trusted baseline supply + cumulative ACTUAL signed
        # deltas of every post-cutover non-opening entry. Internal
        # movements cancel by their own legs; fees, cap losses and
        # rounding losses remain because they are real deltas.
        supply_series = []
        if baseline is not None:
            cum = baseline["supply"]
            since_day = since.date().isoformat()
            for r in daily:
                cum += int(r["net"])
                day = _iso(r["day"])[:10]
                # Emit only in-window days; earlier post-cutover days
                # still advance the cumulative baseline so supply at
                # the window start is correct.
                if day >= since_day:
                    supply_series.append({
                        "date": day,
                        "net_supply_change": int(r["net"]),
                        "cumulative_supply": cum})

        # Wealth concentration — wallet+bank AGGREGATED per unique
        # player, not per account.
        # Aggregate first, then resolve display names — a correlated
        # subquery inside the grouped SELECT would reference non-grouped
        # columns (w.guild_id/b.guild_id) and fail.
        has_names = await tx.fetchval(
            "SELECT to_regclass('player_stats') IS NOT NULL")
        name_join = (" LEFT JOIN player_stats ps"
                     " ON ps.guild_id = $1 AND ps.user_id = t.user_id"
                     if has_names else "")
        name_col = "ps.name" if has_names else "NULL AS name"
        players = await tx.fetch(
            f"""
            SELECT t.user_id, t.total, {name_col}
            FROM (
                SELECT COALESCE(w.user_id, b.user_id) AS user_id,
                       COALESCE(SUM(w.balance),0)
                     + COALESCE(SUM(b.bank_balance),0) AS total
                FROM user_balance w
                FULL OUTER JOIN user_bank b
                  ON b.guild_id = w.guild_id AND b.user_id = w.user_id
                WHERE COALESCE(w.guild_id, b.guild_id) = $1
                  AND COALESCE(w.guild_id, b.guild_id)
                      NOT IN ({_excl_sql()})
                GROUP BY COALESCE(w.user_id, b.user_id)
                ORDER BY total DESC LIMIT 50
            ) t{name_join}
            ORDER BY t.total DESC
            """,
            guild_id)
        total = bal["circulating"] or 1
        ranked = [{"user_id": int(r["user_id"]),
                   "name": r["name"],
                   "total": int(r["total"])} for r in players]
        concentration = {}
        for n in (1, 5, 10, 20):
            concentration[f"top{n}"] = round(
                sum(r["total"] for r in ranked[:n]) / total, 4)

        # Top sources by |net| over the window (post-cutover only).
        qargs = [guild_id, since] + (
            [cutoff] if cutoff is not None else [])
        src = await tx.fetch(
            f"""
            SELECT source, op_type, SUM(amount) AS net, COUNT(*) AS n
            FROM economy_ledger
            WHERE guild_id=$1 AND created_at >= $2
              AND op_type <> 'opening' {post}
              AND guild_id NOT IN ({_excl_sql()})
            GROUP BY source, op_type
            ORDER BY ABS(SUM(amount)) DESC LIMIT 30
            """,
            *qargs)

        # Game-related flows only — payouts/wagers/refunds from
        # non-game sources are reported separately, not as game flow.
        # Params: $1 guild, $2 since, $3 game-source list, $4 cutoff.
        cutoff_clause_g = "AND entry_id > $4" if cutoff is not None else ""
        game_args = [guild_id, since, sorted(_GAME_SOURCES)]
        if cutoff is not None:
            game_args.append(cutoff)
        game = await tx.fetch(
            f"""
            SELECT op_type, SUM(amount) AS net, COUNT(*) AS n
            FROM economy_ledger
            WHERE guild_id=$1 AND created_at >= $2
              AND op_type IN ('wager','payout','refund')
              AND source = ANY($3::text[])
              {cutoff_clause_g}
              AND guild_id NOT IN ({_excl_sql()})
            GROUP BY op_type
            """,
            *game_args)

        recon = await el.reconciliation(tx, guild_id=guild_id)
        recon_counts = {
            acct: {k: len(v) for k, v in rep.items()}
            for acct, rep in recon.items()}
        from services.economy_flow_report import flow_report
        monetary_flows = await flow_report(
            tx, guild_id=guild_id, since=since, days=days, baseline=baseline,
            circulating=bal["circulating"], integrity_counts=recon_counts,
            excluded=_EXCLUDED)
        from services.game_analytics_report import game_report
        game_analytics = await game_report(
            tx, guild_id=guild_id, since=since, days=days, baseline=baseline,
            integrity_counts=recon_counts, excluded=_EXCLUDED)
        from services.shop_analytics_report import shop_report
        shop_analytics = await shop_report(
            tx, guild_id=guild_id, since=since, days=days, baseline=baseline, excluded=_EXCLUDED)

    return {
        "guild_id": guild_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "window_days": days,
        "baseline": baseline,
        "supply_available": baseline is not None,
        "balances": bal,
        "supply_series": supply_series,
        "concentration": concentration,
        "top_players": ranked[:20],
        "top_sources": [_row(r) for r in src],
        "game_flows": [_row(r) for r in game],
        "integrity_counts": recon_counts,
        "monetary_flows": monetary_flows,
        "game_analytics": game_analytics,
        "shop_analytics": shop_analytics,
        "disclaimer": ("supply growth is a coin-count metric; it is "
                       "not a price/inflation measure without price data"),
    }


# ---------------------------------------------------------------------------
# Integrity center
# ---------------------------------------------------------------------------

async def integrity(conn, *, guild_id: int) -> dict:
    async with _rr(conn) as tx:
        recon = await el.reconciliation(tx, guild_id=guild_id)
        counts = {acct: {k: len(v) for k, v in rep.items()}
                  for acct, rep in recon.items()}
        # Derived read-only "deferred" candidates: accounts whose
        # journal cannot be anchored to a trusted baseline. NEVER
        # triggers a snapshot — operator-decision evidence only.
        deferred = []
        for acct, rep in recon.items():
            for gap in rep["coverage_gaps"]:
                deferred.append({
                    "account": acct, "guild_id": gap["guild_id"],
                    "user_id": gap["user_id"],
                    "current": gap.get("current"),
                    "reason": gap["reason"],
                    "evidence": "derived_from_reconciliation",
                })
        epochs = await tx.fetch(
            """
            SELECT epoch_id, guild_id, is_baseline, created_at
            FROM economy_cutover_epochs
            WHERE guild_id=$1 OR guild_id IS NULL
            ORDER BY created_at DESC LIMIT 50
            """,
            guild_id)
        runs = await ec.latest_runs(tx, guild_id=guild_id,
                                    kind="integrity", limit=5)
    last = runs[0] if runs else None
    return {
        "guild_id": guild_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "reconciliation": recon,
        "counts": counts,
        "deferred_accounts": deferred,
        "deferred_note": ("derived read-only evidence; resolving them "
                          "requires an owner-approved snapshot, never "
                          "a dashboard GET"),
        "epochs": [_row(r) for r in epochs],
        "last_runs": [_row(r) for r in runs],
        "last_success": next(
            (r for r in runs if r["status"] == "ok"), None),
        "monitor_stale": bool(
            last and (
                datetime.now(UTC) - last["ran_at"]).total_seconds()
            > 2 * _MONITOR_INTERVAL_DEFAULT),
    }


# ---------------------------------------------------------------------------
# Anti-abuse detection rules
# ---------------------------------------------------------------------------

DEFAULT_RULES: dict[str, dict] = {
    "large_positive_change": {
        "single_entry_amount": 100_000,
        "daily_net_amount": 250_000,
        "severity": "warning",
        "explanation": ("Abnormally large positive balance change. "
                        "Anomaly, not confirmed abuse — verify the "
                        "journaled operation source."),
    },
    "repeated_refunds": {
        "min_count": 5, "window": "24h", "severity": "warning",
        "explanation": ("Repeated refund entries for one account in "
                        "the window — possible refund farming."),
    },
    "payout_wager_ratio": {
        "min_wagers": 10, "max_ratio": 3.0, "window": "7d",
        "severity": "warning",
        "explanation": ("Payout-to-wager ratio far above 1.0 — "
                        "possible advantage play or mispriced game."),
    },
    "admin_grant_volume": {
        "per_actor_amount": 500_000, "window": "30d",
        "severity": "critical",
        "explanation": ("Unusually large administrative grants by a "
                        "single actor — review legitimacy."),
    },
    "concentrated_transfers": {
        "pair_volume": 200_000, "window": "7d", "severity": "warning",
        "explanation": ("High-volume transfers concentrated between "
                        "two accounts — possible coin consolidation."),
    },
    "transaction_frequency": {
        "max_entries_per_hour": 120, "window": "24h",
        "severity": "info",
        "explanation": ("Suspiciously frequent ledger activity for "
                        "one account."),
    },
    "account_creation_reset": {
        "max_new_accounts_per_day": 25, "window": "24h",
        "severity": "warning",
        "explanation": ("Spike of new account mints or resets — "
                        "possible farming or abuse of creation paths."),
    },
    "journal_anomaly": {
        "severity": "critical",
        "explanation": ("Ledger reconciliation found discrepancies, "
                        "sequence breaks or ledger-only accounts."),
    },
    "coverage_gap_post_cutover": {
        "min_gaps": 1, "severity": "warning",
        "explanation": ("Balance accounts without usable journal "
                        "coverage AFTER cutover — possible "
                        "uninstrumented write path. Anomaly, not "
                        "confirmed abuse."),
    },
}

_WINDOW_HOURS = {"24h": 24, "7d": 168, "30d": 720}
_MONITOR_INTERVAL_DEFAULT = 300  # seconds; mirrors CC env default
_SEVERITIES = ("info", "warning", "critical")

# Allowed override params per rule: name -> (kind, lo, hi).
# kind: 'int' (inclusive bounds), 'num' (float, lo exclusive ok),
# 'window' (must be a key of _WINDOW_HOURS), 'severity'.
_RULE_PARAMS: dict[str, dict[str, tuple]] = {
    "large_positive_change": {
        "single_entry_amount": ("int", 1, 10**12),
        "daily_net_amount": ("int", 1, 10**12),
        "severity": ("severity",),
    },
    "repeated_refunds": {
        "min_count": ("int", 1, 100000),
        "window": ("window",), "severity": ("severity",),
    },
    "payout_wager_ratio": {
        "min_wagers": ("int", 1, 1000000),
        "max_ratio": ("num", 0.0, 1000.0),
        "window": ("window",), "severity": ("severity",),
    },
    "admin_grant_volume": {
        "per_actor_amount": ("int", 1, 10**12),
        "window": ("window",), "severity": ("severity",),
    },
    "concentrated_transfers": {
        "pair_volume": ("int", 1, 10**12),
        "window": ("window",), "severity": ("severity",),
    },
    "transaction_frequency": {
        "max_entries_per_hour": ("int", 1, 1000000),
        "window": ("window",), "severity": ("severity",),
    },
    "account_creation_reset": {
        "max_new_accounts_per_day": ("int", 1, 1000000),
        "window": ("window",), "severity": ("severity",),
    },
    "journal_anomaly": {"severity": ("severity",)},
    "coverage_gap_post_cutover": {
        "min_gaps": ("int", 1, 1000000), "severity": ("severity",),
    },
}


def validate_rule_thresholds(rule_id: str, thresholds: dict) -> dict:
    """Validate a rule-override payload. Returns cleaned dict.

    Rejects unknown rule ids (caller checks), unknown params, wrong
    types and out-of-range values — overrides can only TIGHTEN or
    LOOSEN within sane bounds, never inject arbitrary keys."""
    if rule_id not in _RULE_PARAMS:
        raise ValueError(f"unknown rule {rule_id!r}")
    if not isinstance(thresholds, dict):
        raise TypeError("thresholds must be an object")
    spec = _RULE_PARAMS[rule_id]
    out: dict = {}
    for key, val in thresholds.items():
        if key not in spec:
            raise ValueError(f"unknown param {key!r} for {rule_id}")
        kind = spec[key][0]
        if kind == "severity":
            if val not in _SEVERITIES:
                raise ValueError(f"{key} must be one of {_SEVERITIES}")
        elif kind == "window":
            if val not in _WINDOW_HOURS:
                raise ValueError(f"{key} must be one of "
                                 f"{sorted(_WINDOW_HOURS)}")
        elif kind == "int":
            if not isinstance(val, int) or isinstance(val, bool):
                raise ValueError(f"{key} must be an integer")
            _, lo, hi = spec[key]
            if not (lo <= val <= hi):
                raise ValueError(f"{key} out of range [{lo},{hi}]")
        elif kind == "num":
            if not isinstance(val, (int, float)) \
                    or isinstance(val, bool):
                raise ValueError(f"{key} must be a number")
            _, lo, hi = spec[key]
            if not (lo < float(val) <= hi):
                raise ValueError(f"{key} out of range ({lo},{hi}]")
        out[key] = val
    return out


def _merge_rules(overrides: dict) -> dict:
    rules = {k: dict(v) for k, v in DEFAULT_RULES.items()}
    for rid, ov in (overrides or {}).items():
        if rid in rules and isinstance(ov, dict):
            rules[rid].update(ov)
    return rules


def _fp(rule_id: str, guild_id: int, subject: str, bucket: str) -> str:
    import hashlib
    return hashlib.sha1(
        f"{rule_id}|{guild_id}|{subject}|{bucket}".encode()
    ).hexdigest()


async def _rule_large_positive(conn, guild_id, rules, since_map):
    t = rules["large_positive_change"]
    alerts = []
    rows = await conn.fetch(
        f"""
        SELECT user_id, account, MAX(amount) AS max_amt,
               SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END) AS pos,
               COUNT(*) AS n
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2
          AND op_type <> 'opening'
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY user_id, account
        """,
        guild_id, since_map["24h"])
    for r in rows:
        subj = f"{r['user_id']}:{r['account']}"
        sev = t["severity"]
        if int(r["max_amt"]) >= int(t["single_entry_amount"]):
            kind = "single_entry"
        elif int(r["pos"]) >= int(t["daily_net_amount"]):
            kind = "daily_net"
        else:
            continue
        alerts.append({
            "rule_id": "large_positive_change", "kind": kind,
            "subject_type": "account", "subject_id": subj,
            "severity": sev,
            "explanation": t["explanation"],
            "evidence": {"max_entry": int(r["max_amt"]),
                         "positive_sum_24h": int(r["pos"]),
                         "entries": int(r["n"])},
            "window": "24h",
        })
    return alerts


async def _rule_repeated_refunds(conn, guild_id, rules, since_map):
    t = rules["repeated_refunds"]
    rows = await conn.fetch(
        f"""
        SELECT user_id, account, COUNT(*) AS n,
               SUM(ABS(amount)) AS total
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2 AND op_type='refund'
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY user_id, account HAVING COUNT(*) >= $3
        """,
        guild_id, since_map["24h"], int(t["min_count"]))
    return [{
        "rule_id": "repeated_refunds", "kind": "refund_count",
        "subject_type": "account",
        "subject_id": f"{r['user_id']}:{r['account']}",
        "severity": t["severity"], "explanation": t["explanation"],
        "evidence": {"refund_count": int(r["n"]),
                     "refund_total": int(r["total"])},
        "window": "24h",
    } for r in rows]


async def _rule_payout_ratio(conn, guild_id, rules, since_map):
    t = rules["payout_wager_ratio"]
    rows = await conn.fetch(
        f"""
        SELECT user_id,
               SUM(CASE WHEN op_type='payout' AND amount>0
                        THEN amount ELSE 0 END) AS paid,
               SUM(CASE WHEN op_type='wager' AND amount<0
                        THEN -amount ELSE 0 END) AS wagered,
               COUNT(*) FILTER (WHERE op_type='wager') AS wagers
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2
          AND op_type IN ('wager','payout')
          AND source = ANY($3::text[])
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY user_id
        """,
        guild_id, since_map["7d"], sorted(_GAME_SOURCES))
    out = []
    for r in rows:
        wagered = int(r["wagered"] or 0)
        if int(r["wagers"]) < int(t["min_wagers"]) or wagered <= 0:
            continue
        ratio = int(r["paid"] or 0) / wagered
        if ratio > float(t["max_ratio"]):
            out.append({
                "rule_id": "payout_wager_ratio", "kind": "ratio",
                "subject_type": "user", "subject_id": str(r["user_id"]),
                "severity": t["severity"],
                "explanation": t["explanation"],
                "evidence": {"payouts": int(r["paid"] or 0),
                             "wagered": wagered,
                             "ratio": round(ratio, 3),
                             "wager_count": int(r["wagers"])},
                "window": "7d"})
    return out


async def _rule_admin_grants(conn, guild_id, rules, since_map):
    t = rules["admin_grant_volume"]
    rows = await conn.fetch(
        f"""
        SELECT actor_id, SUM(amount) AS net, COUNT(*) AS n
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2
          AND actor_id <> 0 AND op_type IN ('mint','adjust','grant')
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY actor_id HAVING SUM(amount) > $3
        """,
        guild_id, since_map["30d"], int(t["per_actor_amount"]))
    return [{
        "rule_id": "admin_grant_volume", "kind": "actor_volume",
        "subject_type": "actor", "subject_id": str(r["actor_id"]),
        "severity": t["severity"], "explanation": t["explanation"],
        "evidence": {"net_granted": int(r["net"]), "entries": int(r["n"])},
        "window": "30d",
    } for r in rows]


async def _rule_concentrated_transfers(conn, guild_id, rules, since_map):
    t = rules["concentrated_transfers"]
    # Volume = actual coins SENT per transaction (negative legs only).
    # Summing ABS over all legs double-counts every transfer (sender
    # -X and receiver +X); fee legs stay included as real outflow.
    rows = await conn.fetch(
        f"""
        SELECT tx_id,
               array_agg(DISTINCT user_id) AS users,
               -SUM(amount) FILTER (WHERE amount < 0) AS sent
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2 AND op_type='transfer'
          AND tx_id IS NOT NULL
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY tx_id
        HAVING COUNT(DISTINCT user_id) = 2
        """,
        guild_id, since_map["7d"])
    pairs: dict[str, dict] = {}
    for r in rows:
        users = sorted(int(u) for u in r["users"])
        key = f"{users[0]}:{users[1]}"
        p = pairs.setdefault(key, {"volume": 0, "tx_count": 0})
        p["volume"] += int(r["sent"] or 0)
        p["tx_count"] += 1
    return [{
        "rule_id": "concentrated_transfers", "kind": "pair_volume",
        "subject_type": "pair", "subject_id": k,
        "severity": t["severity"], "explanation": t["explanation"],
        "evidence": {"volume": v["volume"], "tx_count": v["tx_count"]},
        "window": "7d",
    } for k, v in pairs.items()
        if v["volume"] >= int(t["pair_volume"])]


async def _rule_frequency(conn, guild_id, rules, since_map):
    t = rules["transaction_frequency"]
    rows = await conn.fetch(
        f"""
        SELECT user_id, COUNT(*) AS n
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY user_id HAVING COUNT(*) > $3
        """,
        guild_id, since_map["24h"], int(t["max_entries_per_hour"]))
    return [{
        "rule_id": "transaction_frequency", "kind": "entry_count",
        "subject_type": "user", "subject_id": str(r["user_id"]),
        "severity": t["severity"], "explanation": t["explanation"],
        "evidence": {"entries_24h": int(r["n"])}, "window": "24h",
    } for r in rows]


async def _rule_account_creation(conn, guild_id, rules, since_map):
    t = rules["account_creation_reset"]
    rows = await conn.fetch(
        f"""
        SELECT COUNT(*) AS n FROM economy_ledger e
        WHERE e.guild_id=$1 AND e.created_at >= $2
          AND e.op_type='mint' AND e.balance_before=0
          AND e.balance_after - e.balance_before = e.amount
          AND e.guild_id NOT IN ({_excl_sql()})
          AND NOT EXISTS (
              SELECT 1 FROM economy_ledger p
              WHERE p.guild_id=e.guild_id AND p.user_id=e.user_id
                AND p.account=e.account AND p.entry_id < e.entry_id)
        """,
        guild_id, since_map["24h"])
    n = int(rows[0]["n"]) if rows else 0
    if n < int(t["max_new_accounts_per_day"]):
        return []
    return [{
        "rule_id": "account_creation_reset", "kind": "creation_spike",
        "subject_type": "guild", "subject_id": str(guild_id),
        "severity": t["severity"], "explanation": t["explanation"],
        "evidence": {"new_accounts_24h": n}, "window": "24h",
    }]


_RULE_FUNCS = {
    "large_positive_change": _rule_large_positive,
    "repeated_refunds": _rule_repeated_refunds,
    "payout_wager_ratio": _rule_payout_ratio,
    "admin_grant_volume": _rule_admin_grants,
    "concentrated_transfers": _rule_concentrated_transfers,
    "transaction_frequency": _rule_frequency,
    "account_creation_reset": _rule_account_creation,
}

# Advisory-lock namespace for monitor single-flight (arbitrary
# constant, distinct from any other advisory-lock user on this DB).
_MONITOR_LOCK_NS = 726451


async def _monitor_lock_held(conn, guild_id: int) -> bool:
    """Cross-process single-flight: transaction-scoped advisory lock.
    Auto-releases on commit/rollback; fails fast if another monitor
    pass (scheduled or manual, any process) holds it."""
    return bool(await conn.fetchval(
        "SELECT pg_try_advisory_xact_lock($1, $2)",
        _MONITOR_LOCK_NS, guild_id % 2147483647))


async def detect_abuse(conn, *, guild_id: int,
                       overrides: dict | None = None) -> list[dict]:
    """Run all anomaly rules over recent windows. Returns alert dicts
    (not yet persisted) — anomalies, never confirmed-abuse verdicts."""
    rules = _merge_rules(overrides)
    now = datetime.now(UTC)
    since_map = {w: now - timedelta(hours=h)
                 for w, h in _WINDOW_HOURS.items()}
    alerts: list[dict] = []
    for fn in _RULE_FUNCS.values():
        alerts.extend(await fn(conn, guild_id, rules, since_map))
    # Integrity anomalies are critical by definition.
    recon = await el.reconciliation(conn, guild_id=guild_id)
    bad = sum(len(v) for rep in recon.values()
              for k, v in rep.items()
              if k in ("discrepancies", "sequence_breaks", "ledger_only"))
    if bad:
        alerts.append({
            "rule_id": "journal_anomaly", "kind": "reconciliation",
            "subject_type": "guild", "subject_id": str(guild_id),
            "severity": rules["journal_anomaly"]["severity"],
            "explanation": rules["journal_anomaly"]["explanation"],
            "evidence": {"bucket_total": bad,
                         "counts": {a: {k: len(v) for k, v in rep.items()}
                                    for a, rep in recon.items()}},
            "window": "current",
        })
    # Post-cutover coverage gaps: only meaningful once a real baseline
    # epoch exists — before cutover every account legitimately lacks a
    # journal anchor, so gaps are expected and must NOT alert. The
    # baseline is anchored to the immutable epoch row.
    baseline = await _baseline(conn, guild_id)
    gaps = sum(len(rep["coverage_gaps"]) for rep in recon.values())
    t_gap = rules["coverage_gap_post_cutover"]
    if baseline is not None and gaps >= int(t_gap["min_gaps"]):
        alerts.append({
            "rule_id": "coverage_gap_post_cutover",
            "kind": "reconciliation",
            "subject_type": "guild", "subject_id": str(guild_id),
            "severity": t_gap["severity"],
            "explanation": t_gap["explanation"],
            "evidence": {"coverage_gaps": gaps,
                         "counts": {a: {k: len(v) for k, v in rep.items()}
                                    for a, rep in recon.items()}},
            "window": "current",
        })
    # Attach stable fingerprints + observation window. The incident
    # `kind` is part of the subject identity so different anomaly
    # types on the same account never collapse into one alert, while
    # repeat detections of the SAME incident still deduplicate.
    for a in alerts:
        day = now.strftime("%Y-%m-%d")
        a["fingerprint"] = _fp(
            a["rule_id"], guild_id,
            f"{a.get('kind', 'anomaly')}:{a['subject_id']}", day)
        a["observation_start"] = since_map.get(
            a.get("window", "24h"), since_map["24h"])
        a["observation_end"] = now
        a["kind"] = a.get("kind", "anomaly")
    return alerts


async def run_monitor_checks(conn, *, guild_id: int) -> dict:
    """One bounded read-only monitoring pass.

    Single-flight via transaction-scoped advisory lock — scheduled
    and manual runs (any process) can never overlap for a guild.
    Schema is owned by startup migration, NOT per-run DDL.
    Returns {"status": "skipped_locked"} when another pass holds
    the lock. Raises on failure — callers persist a 'failed' run.
    """
    if conn.is_in_transaction():
        return await _monitor_pass(conn, guild_id=guild_id)
    async with conn.transaction():
        return await _monitor_pass(conn, guild_id=guild_id)


async def _monitor_pass(conn, *, guild_id: int) -> dict:
    if not await _monitor_lock_held(conn, guild_id):
        return {"status": "skipped_locked", "guild_id": guild_id,
                "alerts": [], "reconciliation": {}}
    overrides = await ec.get_rule_overrides(conn, guild_id=guild_id)
    alerts = await detect_abuse(conn, guild_id=guild_id,
                                overrides=overrides)
    persisted = []
    for a in alerts:
        row = await ec.upsert_alert(
            conn, fingerprint=a["fingerprint"], rule_id=a["rule_id"],
            guild_id=guild_id, kind="anomaly",
            subject_type=a["subject_type"], subject_id=a["subject_id"],
            severity=a["severity"], explanation=a["explanation"],
            evidence=a["evidence"],
            observation_start=a["observation_start"],
            observation_end=a["observation_end"])
        persisted.append({"fingerprint": row["fingerprint"],
                          "rule_id": row["rule_id"],
                          "severity": row["severity"],
                          "occurrences": row["occurrences"]})
    recon = await el.reconciliation(conn, guild_id=guild_id)
    counts = {a: {k: len(v) for k, v in rep.items()}
              for a, rep in recon.items()}
    status = ("ok" if all(v == 0 for rep in counts.values()
                         for v in rep.values()) else "issues")
    run = await ec.record_run(
        conn, guild_id=guild_id, kind="integrity", status=status,
        summary={"alert_count": len(persisted),
                 "reconciliation": counts})
    return {"run_id": run["id"], "ran_at": _iso(run["ran_at"]),
            "status": status, "alerts": persisted,
            "reconciliation": counts}
