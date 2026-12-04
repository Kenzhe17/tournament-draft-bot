"""Economy Control Center 1.0 — investigation & monitoring storage.

Tables (all guild-scoped, created by ensure_schema — idempotent):

  economy_cases          — investigation cases (mutable status fields)
  economy_case_events    — append-only case audit trail (triggers forbid
                           UPDATE/DELETE/TRUNCATE)
  economy_alerts         — deduplicated anti-abuse/integrity alerts
  economy_monitor_runs   — scheduled read-only check results
  economy_monitor_config — per-guild rule threshold overrides

Nothing here mutates balances or the economy ledger. Case "evidence"
stores REFERENCES to ledger entries (entry_id/tx_id/operation_id) plus
operator-supplied external notes — never fabricated transactions.
"""

from __future__ import annotations

import json

_CASE_STATUSES = ("new", "reviewing", "resolved", "dismissed")
_ALERT_STATUSES = ("open", "acknowledged", "dismissed")

_DDL = """
CREATE TABLE IF NOT EXISTS economy_cases (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new'
        CHECK (status IN ('new','reviewing','resolved','dismissed')),
    severity TEXT NOT NULL DEFAULT 'info',
    created_by BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_by BIGINT,
    resolved_at TIMESTAMPTZ,
    resolution TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS economy_cases_guild_idx
    ON economy_cases (guild_id, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS economy_case_events (
    id BIGSERIAL PRIMARY KEY,
    case_id BIGINT NOT NULL REFERENCES economy_cases(id) ON DELETE CASCADE,
    guild_id BIGINT NOT NULL,
    event_type TEXT NOT NULL,
    actor_id BIGINT NOT NULL DEFAULT 0,
    payload JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS economy_case_events_case_idx
    ON economy_case_events (case_id, id);

CREATE TABLE IF NOT EXISTS economy_alerts (
    fingerprint TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    guild_id BIGINT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'anomaly',
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL DEFAULT '',
    severity TEXT NOT NULL DEFAULT 'warning',
    explanation TEXT NOT NULL DEFAULT '',
    evidence JSONB,
    observation_start TIMESTAMPTZ,
    observation_end TIMESTAMPTZ,
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    occurrences INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open','acknowledged','dismissed'))
);
CREATE INDEX IF NOT EXISTS economy_alerts_guild_idx
    ON economy_alerts (guild_id, status, last_seen DESC);

CREATE TABLE IF NOT EXISTS economy_monitor_runs (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    summary JSONB,
    ran_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS economy_monitor_runs_guild_idx
    ON economy_monitor_runs (guild_id, kind, ran_at DESC);

CREATE TABLE IF NOT EXISTS economy_monitor_config (
    guild_id BIGINT NOT NULL,
    rule_id TEXT NOT NULL,
    thresholds JSONB NOT NULL,
    updated_by BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, rule_id)
);
"""

# Append-only guard for the case event trail — same pattern as
# economy_ledger: UPDATE/DELETE/TRUNCATE forbidden at DB level.
_EVENTS_GUARD_DDL = """
CREATE OR REPLACE FUNCTION economy_case_events_immutable()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'economy_case_events is append-only';
END;
$$;
DROP TRIGGER IF EXISTS economy_case_events_no_mutation
    ON economy_case_events;
CREATE TRIGGER economy_case_events_no_mutation
    BEFORE UPDATE OR DELETE ON economy_case_events
    FOR EACH ROW EXECUTE FUNCTION economy_case_events_immutable();
DROP TRIGGER IF EXISTS economy_case_events_no_truncate
    ON economy_case_events;
CREATE TRIGGER economy_case_events_no_truncate
    BEFORE TRUNCATE ON economy_case_events
    FOR EACH STATEMENT EXECUTE FUNCTION economy_case_events_immutable();
"""


async def ensure_schema(conn=None) -> None:
    """Create Control Center tables + guards. Idempotent."""
    if conn is None:
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as c:
            await ensure_schema(c)
        return
    await conn.execute(_DDL)
    await conn.execute(_EVENTS_GUARD_DDL)


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------

async def create_case(
    conn, *, guild_id: int, title: str, severity: str = "info",
    created_by: int = 0,
) -> dict:
    if not title or not title.strip():
        raise ValueError("title required")
    row = await conn.fetchrow(
        """
        INSERT INTO economy_cases (guild_id, title, severity, created_by)
        VALUES ($1,$2,$3,$4) RETURNING *
        """,
        guild_id, title.strip()[:300],
        severity if severity in ("info", "warning", "critical") else "info",
        created_by,
    )
    case = dict(row)
    await add_event(
        conn, case_id=case["id"], guild_id=guild_id,
        event_type="created", actor_id=created_by,
        payload={"title": case["title"], "severity": case["severity"]},
    )
    return case


async def get_case(conn, *, guild_id: int, case_id: int) -> dict | None:
    row = await conn.fetchrow(
        "SELECT * FROM economy_cases WHERE id=$1 AND guild_id=$2",
        case_id, guild_id)
    return dict(row) if row else None


async def list_cases(
    conn, *, guild_id: int, status: str | None = None,
    limit: int = 100, offset: int = 0,
) -> list[dict]:
    where = ["guild_id=$1"]
    args: list = [guild_id]
    if status:
        args.append(status)
        where.append(f"status=${len(args)}")
    args += [limit, offset]
    rows = await conn.fetch(
        f"""
        SELECT * FROM economy_cases WHERE {' AND '.join(where)}
        ORDER BY updated_at DESC LIMIT ${len(args)-1} OFFSET ${len(args)}
        """,
        *args)
    return [dict(r) for r in rows]


async def add_event(
    conn, *, case_id: int, guild_id: int, event_type: str,
    actor_id: int = 0, payload: dict | None = None,
) -> dict:
    row = await conn.fetchrow(
        """
        INSERT INTO economy_case_events
            (case_id, guild_id, event_type, actor_id, payload)
        VALUES ($1,$2,$3,$4,$5::jsonb) RETURNING *
        """,
        case_id, guild_id, event_type, actor_id,
        json.dumps(payload) if payload is not None else None,
    )
    await conn.execute(
        "UPDATE economy_cases SET updated_at=now() WHERE id=$1",
        case_id)
    return dict(row)


async def set_status(
    conn, *, guild_id: int, case_id: int, status: str,
    actor_id: int = 0, resolution: str = "",
) -> dict | None:
    if status not in _CASE_STATUSES:
        raise ValueError(f"unknown status {status!r}")
    # Row lock: concurrent status changes serialize; the "from" state
    # recorded in the event is the state actually transitioned from.
    row0 = await conn.fetchrow(
        "SELECT * FROM economy_cases WHERE id=$1 AND guild_id=$2"
        " FOR UPDATE", case_id, guild_id)
    if row0 is None:
        return None
    case = dict(row0)
    resolved = status in ("resolved", "dismissed")
    row = await conn.fetchrow(
        """
        UPDATE economy_cases
        SET status=$3, resolution=$4,
            resolved_by = CASE WHEN $5 THEN $6 ELSE resolved_by END,
            resolved_at = CASE WHEN $5 THEN now() ELSE resolved_at END,
            updated_at = now()
        WHERE id=$1 AND guild_id=$2 RETURNING *
        """,
        case_id, guild_id, status, resolution[:2000], resolved, actor_id,
    )
    await add_event(
        conn, case_id=case_id, guild_id=guild_id,
        event_type="status_change", actor_id=actor_id,
        payload={"from": case["status"], "to": status,
                 "resolution": resolution[:2000] or None},
    )
    return dict(row)


async def add_note(
    conn, *, guild_id: int, case_id: int, actor_id: int,
    note: str, evidence_class: str = "external",
    entry_ids: list[int] | None = None,
    tx_ids: list[str] | None = None,
    operation_ids: list[str] | None = None,
    external_ref: str = "",
) -> dict | None:
    """Attach evidence/note.

    Ledger references (entry_id/tx_id/operation_id) are validated
    to exist in economy_ledger FOR THIS GUILD — missing or
    cross-guild references are rejected. evidence_class is strict:
    'ledger' requires at least one validated ledger reference,
    'external' forbids them (historical exploit evidence stays
    separate from post-cutover ledger evidence)."""
    if evidence_class not in ("ledger", "external"):
        raise ValueError("evidence_class must be 'ledger' or 'external'")
    entry_ids = [int(i) for i in (entry_ids or [])][:200]
    tx_ids = [str(t)[:100] for t in (tx_ids or [])][:200]
    operation_ids = [str(o)[:100] for o in (operation_ids or [])][:200]
    has_refs = bool(entry_ids or tx_ids or operation_ids)
    if has_refs and evidence_class != "ledger":
        raise ValueError(
            "ledger references require evidence_class='ledger'")
    if not has_refs and evidence_class == "ledger":
        raise ValueError(
            "evidence_class='ledger' requires ledger references")
    if has_refs:
        # Same-guild validation: every referenced object must exist
        # in this guild's journal — cross-guild or fabricated refs
        # are rejected outright.
        if entry_ids:
            n = await conn.fetchval(
                "SELECT COUNT(*) FROM economy_ledger"
                " WHERE guild_id=$1 AND entry_id = ANY($2::bigint[])",
                guild_id, entry_ids)
            if int(n) != len(set(entry_ids)):
                raise ValueError(
                    "one or more entry_ids missing for this guild")
        if tx_ids:
            n = await conn.fetchval(
                "SELECT COUNT(DISTINCT tx_id) FROM economy_ledger"
                " WHERE guild_id=$1 AND tx_id = ANY($2::text[])",
                guild_id, tx_ids)
            if int(n) != len(set(tx_ids)):
                raise ValueError(
                    "one or more tx_ids missing for this guild")
        if operation_ids:
            n = await conn.fetchval(
                "SELECT COUNT(DISTINCT operation_id)"
                " FROM economy_ledger"
                " WHERE guild_id=$1 AND operation_id = ANY($2::text[])",
                guild_id, operation_ids)
            if int(n) != len(set(operation_ids)):
                raise ValueError(
                    "one or more operation_ids missing for this guild")
    case = await get_case(conn, guild_id=guild_id, case_id=case_id)
    if case is None:
        return None
    payload = {
        "note": note[:4000],
        "evidence_class": evidence_class,
        "entry_ids": entry_ids,
        "tx_ids": tx_ids,
        "operation_ids": operation_ids,
        "external_ref": external_ref[:500],
    }
    return await add_event(
        conn, case_id=case_id, guild_id=guild_id,
        event_type="evidence" if has_refs else "note",
        actor_id=actor_id, payload=payload)


async def list_events(
    conn, *, guild_id: int, case_id: int,
) -> list[dict]:
    rows = await conn.fetch(
        """
        SELECT * FROM economy_case_events
        WHERE case_id=$1 AND guild_id=$2 ORDER BY id
        """,
        case_id, guild_id)
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Alerts (deduplicated)
# ---------------------------------------------------------------------------

async def upsert_alert(
    conn, *, fingerprint: str, rule_id: str, guild_id: int,
    kind: str, subject_type: str, subject_id: str, severity: str,
    explanation: str, evidence: dict,
    observation_start, observation_end,
) -> dict:
    """Insert or refresh a deduplicated alert. Existing status is kept;
    occurrences/last_seen/evidence are updated. Returns the row."""
    row = await conn.fetchrow(
        """
        INSERT INTO economy_alerts
            (fingerprint, rule_id, guild_id, kind, subject_type,
             subject_id, severity, explanation, evidence,
             observation_start, observation_end)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11)
        ON CONFLICT (fingerprint) DO UPDATE SET
            last_seen = now(),
            occurrences = economy_alerts.occurrences + 1,
            evidence = EXCLUDED.evidence,
            observation_end = EXCLUDED.observation_end,
            severity = EXCLUDED.severity,
            explanation = EXCLUDED.explanation
        RETURNING *
        """,
        fingerprint, rule_id, guild_id, kind, subject_type, subject_id,
        severity, explanation[:1000],
        json.dumps(evidence) if evidence is not None else None,
        observation_start, observation_end,
    )
    return dict(row)


async def list_alerts(
    conn, *, guild_id: int, status: str | None = None,
    rule_id: str | None = None, limit: int = 200,
) -> list[dict]:
    where = ["guild_id=$1"]
    args: list = [guild_id]
    if status:
        args.append(status)
        where.append(f"status=${len(args)}")
    if rule_id:
        args.append(rule_id)
        where.append(f"rule_id=${len(args)}")
    args.append(limit)
    rows = await conn.fetch(
        f"""
        SELECT * FROM economy_alerts WHERE {' AND '.join(where)}
        ORDER BY last_seen DESC LIMIT ${len(args)}
        """,
        *args)
    return [dict(r) for r in rows]


async def set_alert_status(
    conn, *, guild_id: int, fingerprint: str, status: str,
) -> dict | None:
    if status not in _ALERT_STATUSES:
        raise ValueError(f"unknown alert status {status!r}")
    row = await conn.fetchrow(
        """
        UPDATE economy_alerts SET status=$3
        WHERE fingerprint=$1 AND guild_id=$2 RETURNING *
        """,
        fingerprint, guild_id, status)
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# Monitor runs & rule config
# ---------------------------------------------------------------------------

async def record_run(
    conn, *, guild_id: int, kind: str, status: str,
    summary: dict | None = None,
) -> dict:
    row = await conn.fetchrow(
        """
        INSERT INTO economy_monitor_runs (guild_id, kind, status, summary)
        VALUES ($1,$2,$3,$4::jsonb) RETURNING id, ran_at
        """,
        guild_id, kind, status,
        json.dumps(summary) if summary is not None else None,
    )
    return dict(row)


async def latest_runs(
    conn, *, guild_id: int, kind: str | None = None,
    limit: int = 20,
) -> list[dict]:
    if kind:
        rows = await conn.fetch(
            """
            SELECT * FROM economy_monitor_runs
            WHERE guild_id=$1 AND kind=$2
            ORDER BY ran_at DESC LIMIT $3
            """,
            guild_id, kind, limit)
    else:
        rows = await conn.fetch(
            """
            SELECT * FROM economy_monitor_runs
            WHERE guild_id=$1 ORDER BY ran_at DESC LIMIT $2
            """,
            guild_id, limit)
    return [dict(r) for r in rows]


async def get_rule_overrides(
    conn, *, guild_id: int,
) -> dict[str, dict]:
    rows = await conn.fetch(
        "SELECT rule_id, thresholds FROM economy_monitor_config"
        " WHERE guild_id=$1", guild_id)
    return {r["rule_id"]: (r["thresholds"] or {}) for r in rows}


async def put_rule_overrides(
    conn, *, guild_id: int, rule_id: str, thresholds: dict,
    updated_by: int = 0,
) -> None:
    await conn.execute(
        """
        INSERT INTO economy_monitor_config
            (guild_id, rule_id, thresholds, updated_by)
        VALUES ($1,$2,$3::jsonb,$4)
        ON CONFLICT (guild_id, rule_id) DO UPDATE SET
            thresholds=EXCLUDED.thresholds,
            updated_by=EXCLUDED.updated_by,
            updated_at=now()
        """,
        guild_id, rule_id, json.dumps(thresholds), updated_by)
