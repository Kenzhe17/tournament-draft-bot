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
import logging
from datetime import UTC, datetime, timedelta

from storage import economy_cases as ec
from storage import economy_ledger as el

logger = logging.getLogger(__name__)

_EXCLUDED = el._REPORT_EXCLUDED_GUILDS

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


async def _obligations(conn, guild_id: int) -> dict:
    """Pending credit obligations kept SEPARATE from circulating coins."""
    out = {"pending_credit": 0, "escrow_reserved": 0,
           "tables_present": {}}
    for table, col in (("arcade_pending_credit", "amount"),
                       ("arcade_escrow", "amount")):
        exists = await conn.fetchval(
            "SELECT to_regclass($1) IS NOT NULL", table)
        out["tables_present"][table] = bool(exists)
        if exists:
            try:
                val = await conn.fetchval(
                    f"SELECT COALESCE(SUM({col}),0) FROM {table}"
                    " WHERE guild_id=$1", guild_id)
                key = "pending_credit" if "pending" in table else "escrow_reserved"
                out[key] = int(val or 0)
            except Exception as exc:  # noqa: BLE001 — schema may differ
                logger.debug("obligation table %s unreadable: %s",
                             table, exc)
    return out


async def _flow_windows(conn, guild_id: int) -> dict:
    """Net sums per bucket over 1d/7d/30d windows, openings excluded
    from all monetary metrics, internals reported separately."""
    windows = {"24h": timedelta(hours=24),
               "7d": timedelta(days=7),
               "30d": timedelta(days=30)}
    out = {}
    for label, delta in windows.items():
        since = datetime.now(UTC) - delta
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
    bal = await _balances(conn, guild_id)
    flows = await _flow_windows(conn, guild_id)
    oblig = await _obligations(conn, guild_id)
    epoch = await _epoch_info(conn, guild_id)
    return {
        "guild_id": guild_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "balances": bal,
        "net_change": flows,
        "obligations": oblig,
        "epoch": epoch,
        "notes": {
            "opening_excluded": True,
            "internal_excluded_from_supply": True,
            "adjust_ambiguous": True,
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
    where = ["guild_id=$1"]
    args: list = [guild_id]
    for key, col in _EXPLORER_FILTERS.items():
        v = f.get(key)
        if v not in (None, ""):
            args.append(v)
            where.append(f"{col}=${len(args)}")
    for key, col in (("operation_id", "operation_id"),
                     ("tx_id", "tx_id"), ("entity_id", "entity_id")):
        v = f.get(key)
        if v not in (None, ""):
            args.append(str(v))
            where.append(f"{col}=${len(args)}")
    if f.get("from"):
        args.append(f["from"])
        where.append(f"created_at >= ${len(args)}")
    if f.get("to"):
        args.append(f["to"])
        where.append(f"created_at <= ${len(args)}")
    if f.get("amount_min") is not None:
        args.append(int(f["amount_min"]))
        where.append(f"amount >= ${len(args)}")
    if f.get("amount_max") is not None:
        args.append(int(f["amount_max"]))
        where.append(f"amount <= ${len(args)}")
    return " AND ".join(where), args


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
    if cursor is not None:
        args.append(int(cursor))
        where += f" AND entry_id < ${len(args)}"
    args.append(limit + 1)
    rows = await conn.fetch(
        f"""
        SELECT entry_id, operation_id, tx_id, user_id, account,
               amount, balance_before, balance_after, op_type, source,
               entity_id, actor_id, reason, metadata, created_at
        FROM economy_ledger
        WHERE {where} AND guild_id NOT IN ({_excl_sql()})
        ORDER BY entry_id DESC LIMIT ${len(args)}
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
    args.append(max_rows)
    rows = await conn.fetch(
        f"""
        SELECT entry_id, operation_id, tx_id, user_id, account,
               amount, balance_before, balance_after, op_type, source,
               entity_id, actor_id, reason, created_at
        FROM economy_ledger
        WHERE {where} AND guild_id NOT IN ({_excl_sql()})
        ORDER BY entry_id DESC LIMIT ${len(args)}
        """,
        *args)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["entry_id", "operation_id", "tx_id", "user_id",
                "account", "amount", "balance_before", "balance_after",
                "op_type", "source", "entity_id", "actor_id", "reason",
                "created_at"])
    for r in rows:
        w.writerow([r["entry_id"], r["operation_id"], r["tx_id"],
                    r["user_id"], r["account"], r["amount"],
                    r["balance_before"], r["balance_after"],
                    r["op_type"], r["source"], r["entity_id"],
                    r["actor_id"], r["reason"], _iso(r["created_at"])])
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Player finance profile
# ---------------------------------------------------------------------------

def _player_category(op_type: str, amount: int, actor_id: int) -> str:
    """Deterministic income/expense attribution."""
    if op_type in ("mint", "grant"):
        return "rewards_mint"
    if op_type == "payout":
        return "game_payout" if amount > 0 else "game_loss"
    if op_type == "refund":
        return "refund"
    if op_type == "wager":
        return "wager"
    if op_type == "transfer":
        return "transfer_in" if amount > 0 else "transfer_out"
    if op_type == "deposit":
        return "bank_deposit"
    if op_type == "withdraw":
        return "bank_withdraw"
    if op_type == "adjust" or actor_id:
        return "admin_adjust"
    if op_type in ("burn", "decay", "fee"):
        return "destruction"
    return "other"


async def player_finance(conn, *, guild_id: int, user_id: int) -> dict:
    wallet = await conn.fetchrow(
        "SELECT balance FROM user_balance WHERE guild_id=$1 AND user_id=$2",
        guild_id, user_id)
    bank = await conn.fetchrow(
        "SELECT bank_balance FROM user_bank WHERE guild_id=$1 AND user_id=$2",
        guild_id, user_id)

    entries = await conn.fetch(
        f"""
        SELECT entry_id, operation_id, tx_id, account, amount,
               balance_before, balance_after, op_type, source,
               entity_id, actor_id, reason, created_at
        FROM economy_ledger
        WHERE guild_id=$1 AND user_id=$2
          AND guild_id NOT IN ({_excl_sql()})
        ORDER BY entry_id
        """, guild_id, user_id)

    openings = {e["account"]: int(e["balance_after"]) for e in entries
                if e["op_type"] == "opening"}
    cats: dict[str, dict] = {}
    post_cutover_net = 0
    for e in entries:
        if e["op_type"] == "opening":
            continue
        cat = _player_category(e["op_type"], int(e["amount"]),
                               int(e["actor_id"] or 0))
        c = cats.setdefault(cat, {"income": 0, "expense": 0, "entries": 0})
        amt = int(e["amount"])
        if amt > 0:
            c["income"] += amt
        else:
            c["expense"] += -amt
        c["entries"] += 1
        post_cutover_net += amt

    # Reconciliation status for THIS user only (derived read-only).
    status = "ok"
    reason = ""
    has_opening = bool(openings)
    has_entries = any(e["op_type"] != "opening" for e in entries)
    if entries and not has_opening and has_entries:
        first = entries[0]
        if not (first["op_type"] == "mint"
                and int(first["balance_before"]) == 0):
            status = "coverage_gap"
            reason = ("no opening entry and no mint baseline — "
                      "pre-ledger account; history unavailable")
    if not entries and ((wallet and int(wallet["balance"]))
                        or (bank and int(bank["bank_balance"]))):
        status = "coverage_gap"
        reason = "balance exists with zero journal coverage"

    recent = await el.op_history(
        conn, guild_id=guild_id, user_id=user_id, limit=50)
    return {
        "guild_id": guild_id,
        "user_id": user_id,
        "balances": {
            "wallet": int(wallet["balance"]) if wallet else 0,
            "bank": int(bank["bank_balance"]) if bank else 0,
        },
        "opening": openings,
        "post_cutover_net": post_cutover_net,
        "categories": cats,
        "history_available": status == "ok" or has_opening,
        "reconciliation_status": status,
        "reconciliation_reason": reason,
        "entry_count": len(entries),
        "recent": [_row(r) for r in recent],
    }


# ---------------------------------------------------------------------------
# Analytics
# ---------------------------------------------------------------------------

async def analytics(conn, *, guild_id: int, days: int = 90) -> dict:
    days = max(1, min(int(days), 365))
    since = datetime.now(UTC) - timedelta(days=days)

    daily = await conn.fetch(
        f"""
        SELECT date_trunc('day', created_at) AS day, op_type,
               SUM(amount) AS net, COUNT(*) AS n
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2
          AND op_type <> 'opening'
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY 1, 2 ORDER BY 1
        """,
        guild_id, since)

    bal = await _balances(conn, guild_id)

    # Supply reconstruction: baseline circulating + cumulative net of
    # supply-relevant ops (excludes internal movements and openings).
    baseline = await conn.fetchrow(
        f"""
        SELECT COALESCE(SUM(balance_after),0) AS opening_total
        FROM economy_ledger
        WHERE guild_id=$1 AND op_type='opening'
          AND guild_id NOT IN ({_excl_sql()})
        """, guild_id)
    supply_series = []
    cum = int(baseline["opening_total"] or 0)
    per_day: dict[str, dict] = {}
    for r in daily:
        d = _iso(r["day"])[:10]
        per_day.setdefault(d, {})[r["op_type"]] = int(r["net"])
    for d in sorted(per_day):
        net_supply = sum(
            v for op, v in
            ((op, per_day[d].get(op, 0)) for op in per_day[d])
            if op not in _SUPPLY_NET_EXCLUDE)
        cum += net_supply
        supply_series.append({"date": d, "net_supply_change": net_supply,
                              "cumulative_supply": cum})

    # Wealth concentration (current snapshot).
    top = await conn.fetch(
        f"""
        SELECT user_id, balance AS amount, 'wallet' AS account
        FROM user_balance WHERE guild_id=$1
          AND guild_id NOT IN ({_excl_sql()})
        UNION ALL
        SELECT user_id, bank_balance, 'bank'
        FROM user_bank WHERE guild_id=$1
          AND guild_id NOT IN ({_excl_sql()})
        ORDER BY amount DESC LIMIT 50
        """, guild_id)
    total = bal["circulating"] or 1
    ranked = [dict(r) for r in top]
    concentration = {}
    for n in (1, 5, 10, 20):
        concentration[f"top{n}"] = round(
            sum(int(r["amount"]) for r in ranked[:n]) / total, 4)

    # Top sources by |net| over the window.
    src = await conn.fetch(
        f"""
        SELECT source, op_type, SUM(amount) AS net, COUNT(*) AS n
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY source, op_type ORDER BY ABS(SUM(amount)) DESC LIMIT 30
        """,
        guild_id, since)

    # Game-related flows.
    game = await conn.fetch(
        f"""
        SELECT op_type, SUM(amount) AS net, COUNT(*) AS n
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2
          AND op_type IN ('wager','payout','refund')
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY op_type
        """,
        guild_id, since)

    recon = await el.reconciliation(conn, guild_id=guild_id)
    recon_counts = {
        acct: {k: len(v) for k, v in rep.items()}
        for acct, rep in recon.items()}

    return {
        "guild_id": guild_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "window_days": days,
        "balances": bal,
        "supply_series": supply_series,
        "concentration": concentration,
        "top_balances": ranked[:20],
        "top_sources": [_row(r) for r in src],
        "game_flows": [_row(r) for r in game],
        "integrity_counts": recon_counts,
        "disclaimer": ("supply growth is a coin-count metric; it is "
                       "not a price/inflation measure without price data"),
    }


# ---------------------------------------------------------------------------
# Integrity center
# ---------------------------------------------------------------------------

async def integrity(conn, *, guild_id: int) -> dict:
    recon = await el.reconciliation(conn, guild_id=guild_id)
    counts = {acct: {k: len(v) for k, v in rep.items()}
              for acct, rep in recon.items()}
    # Derived read-only "deferred" candidates: accounts whose journal
    # cannot be anchored to a trusted baseline. NEVER triggers a
    # snapshot — this is evidence for an operator decision only.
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
    epochs = await conn.fetch(
        """
        SELECT epoch_id, guild_id, is_baseline, created_at
        FROM economy_cutover_epochs
        WHERE guild_id=$1 OR guild_id IS NULL
        ORDER BY created_at DESC LIMIT 50
        """,
        guild_id)
    runs = await ec.latest_runs(conn, guild_id=guild_id, kind="integrity",
                                limit=5)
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
}

_WINDOW_HOURS = {"24h": 24, "7d": 168, "30d": 720}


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
          AND guild_id NOT IN ({_excl_sql()})
        GROUP BY user_id
        """,
        guild_id, since_map["7d"])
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
    rows = await conn.fetch(
        f"""
        SELECT tx_id,
               array_agg(DISTINCT user_id) AS users,
               SUM(ABS(amount)) AS volume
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
        p["volume"] += int(r["volume"])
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
    # Attach stable fingerprints + observation window.
    for a in alerts:
        day = now.strftime("%Y-%m-%d")
        a["fingerprint"] = _fp(
            a["rule_id"], guild_id, a["subject_id"], day)
        a["observation_start"] = since_map.get(
            a.get("window", "24h"), since_map["24h"])
        a["observation_end"] = now
        a["kind"] = a.get("kind", "anomaly")
    return alerts


async def run_monitor_checks(conn, *, guild_id: int) -> dict:
    """One bounded read-only monitoring pass: schema ensure, integrity
    run record, abuse detection with dedup upserts. Sequential — no
    unbounded concurrency. Returns a summary dict."""
    await ec.ensure_schema(conn)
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
