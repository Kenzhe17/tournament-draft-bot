# ruff: noqa: B008
"""Economy Control Center 1.0 API — owner-only, read-only finance.

Every endpoint:
  - requires role == "owner" AND session guild == the explicitly
    configured CONTROL_CENTER_GUILD_ID (no arbitrary-guild fallback);
  - is scoped to that guild — no cross-guild reads;
  - is audit-logged by the app-level economy_cc middleware
    (access, denials, failures, exports) plus a fail-closed explicit
    audit write before CSV export.

There are intentionally NO endpoints that mutate balances, the
ledger, epochs, or perform snapshots. Investigation cases are the
only writes, in economy_cases/economy_case_events.

Discord snowflakes (user_id/guild_id/actor_id) are serialized as
STRINGS at this boundary — 19-digit IDs exceed JS safe integers.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from control_center import config
from control_center.auth import PanelUser, current_user, verify_csrf
from services import economy_reports as reports
from storage import admin_config_store as audit_store
from storage import economy_cases as ec
from storage.db import get_pool

router = APIRouter(prefix="/api/economy-center", tags=["economy-center"])
logger = logging.getLogger(__name__)

# Keys whose integer values are Discord snowflakes — serialized as
# strings at the API boundary.
_ID_KEYS = {"user_id", "guild_id", "actor_id", "created_by",
            "resolved_by"}


def _sid(obj: Any) -> Any:
    """Recursively stringify Discord-ID fields. Exact IDs preserved —
    no int64 truncation anywhere in the payload."""
    if isinstance(obj, dict):
        return {k: (str(v) if k in _ID_KEYS and isinstance(v, int)
                    else _sid(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sid(v) for v in obj]
    return obj


def _gid(user: PanelUser) -> int:
    """Strict guild scope: Economy Center requires an EXPLICIT
    CONTROL_CENTER_GUILD_ID and a session bound to exactly that
    guild — never an arbitrary/fallback guild."""
    if not config.PANEL_GUILD_ID:
        raise HTTPException(
            403, "economy center requires CONTROL_CENTER_GUILD_ID")
    if not user.guild_id or int(user.guild_id) != config.PANEL_GUILD_ID:
        raise HTTPException(403, "guild scope violation")
    return int(user.guild_id)


async def econ_schema(request: Request) -> None:
    """Fail-closed schema gate: set by the app lifespan after the
    complete economy_cases migration succeeds. If initialization
    failed, every Economy Center endpoint returns 503 — never an
    unprotected or partially-migrated surface."""
    if not getattr(request.app.state, "econ_schema_ok", False):
        raise HTTPException(503, "economy schema unavailable")


async def econ_owner(
    request: Request,
    user: PanelUser = Depends(current_user),
    _schema: None = Depends(econ_schema),
) -> PanelUser:
    """Owner-only gate (denials are logged by the audit middleware)."""
    if user.role != "owner":
        raise HTTPException(403, "owner only")
    return user


def _snowflake(v: str | None, name: str = "id") -> int | None:
    """Validate a Discord-snowflake string param -> int for SQL."""
    if v in (None, ""):
        return None
    if not str(v).isdigit():
        raise HTTPException(422, f"{name} must be a numeric snowflake")
    return int(v)


async def _audit_required(user: PanelUser, action: str, obj: str,
                          new_value: Any = None) -> None:
    """Fail-closed audit: if the audit row cannot be persisted the
    sensitive operation must NOT proceed."""
    await audit_store.insert_audit(
        guild_id=int(user.guild_id or 0), actor_id=user.id,
        action=action, object_type="economy_center",
        object_id=obj[:200], result="success", new_value=new_value)


# ---------------- Session 02: Overview ----------------

@router.get("/overview")
async def overview(user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        data = await reports.overview(conn, guild_id=_gid(user))
    return _sid(data)


# ---------------- Session 03: Transaction explorer ----------------

def _filters(
    user_id: int | None = None, account: str | None = None,
    op_type: str | None = None, source: str | None = None,
    operation_id: str | None = None, tx_id: str | None = None,
    entity_id: str | None = None,
    date_from: str | None = None, date_to: str | None = None,
    amount_min: int | None = None, amount_max: int | None = None,
) -> dict:
    return {k: v for k, v in {
        "user_id": user_id, "account": account, "op_type": op_type,
        "source": source, "operation_id": operation_id, "tx_id": tx_id,
        "entity_id": entity_id, "from": date_from, "to": date_to,
        "amount_min": amount_min, "amount_max": amount_max,
    }.items() if v is not None}


async def _explorer_common(user, params) -> dict:
    uid = _snowflake(params.get("user_id"), "user_id")
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await reports.explorer(
            conn, guild_id=_gid(user),
            filters=_filters(
                uid, params.get("account"), params.get("op_type"),
                params.get("source"), params.get("operation_id"),
                params.get("tx_id"), params.get("entity_id"),
                params.get("date_from"), params.get("date_to"),
                params.get("amount_min"), params.get("amount_max")),
            cursor=params.get("cursor"),
            limit=params.get("limit") or 50)


@router.get("/explorer")
async def explorer(
    user: PanelUser = Depends(econ_owner),
    cursor: int | None = None, limit: int = Query(50, le=200),
    user_id: str | None = None, account: str | None = None,
    op_type: str | None = None, source: str | None = None,
    operation_id: str | None = None, tx_id: str | None = None,
    entity_id: str | None = None,
    date_from: str | None = None, date_to: str | None = None,
    amount_min: int | None = None, amount_max: int | None = None,
) -> dict:
    params = {"user_id": user_id, "account": account,
              "op_type": op_type, "source": source,
              "operation_id": operation_id, "tx_id": tx_id,
              "entity_id": entity_id, "date_from": date_from,
              "date_to": date_to, "amount_min": amount_min,
              "amount_max": amount_max, "cursor": cursor, "limit": limit}
    data = await _explorer_common(user, params)
    return _sid(data)


@router.get("/explorer.csv", response_class=PlainTextResponse)
async def explorer_csv(
    request: Request,
    user: PanelUser = Depends(econ_owner),
    user_id: str | None = None, account: str | None = None,
    op_type: str | None = None, source: str | None = None,
    operation_id: str | None = None, tx_id: str | None = None,
    entity_id: str | None = None,
    date_from: str | None = None, date_to: str | None = None,
    amount_min: int | None = None, amount_max: int | None = None,
) -> PlainTextResponse:
    uid = _snowflake(user_id, "user_id")
    filters = _filters(uid, account, op_type, source, operation_id,
                       tx_id, entity_id, date_from, date_to,
                       amount_min, amount_max)
    pool = await get_pool()
    async with pool.acquire() as conn:
        data = await reports.explorer_csv(
            conn, guild_id=_gid(user), filters=filters)
    # Fail-closed: the export must not leave the building if its
    # audit record cannot be persisted. Cells are formula-injection
    # sanitized inside reports.explorer_csv.
    await _audit_required(
        user, "economy_cc.export", "explorer.csv",
        new_value={"filters": filters,
                   "query": request.url.query[:500]})
    return PlainTextResponse(
        data, media_type="text/csv",
        headers={"Content-Disposition":
                 "attachment; filename=economy-ledger.csv"})


# ---------------- Session 04: Player finance ----------------

@router.get("/player/{user_id}")
async def player_finance(user_id: str,
                         user: PanelUser = Depends(econ_owner)) -> dict:
    uid = _snowflake(user_id, "user_id")
    pool = await get_pool()
    async with pool.acquire() as conn:
        data = await reports.player_finance(
            conn, guild_id=_gid(user), user_id=uid)
    return _sid(data)


# ---------------- Session 05: Analytics ----------------

@router.get("/analytics")
async def analytics(days: int = Query(90, le=365),
                    user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        data = await reports.analytics(conn, guild_id=_gid(user),
                                       days=days)
    return _sid(data)


# ---------------- Session 06: Ledger integrity ----------------

@router.get("/integrity")
async def integrity(user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        data = await reports.integrity(conn, guild_id=_gid(user))
    return _sid(data)


@router.get("/monitor/runs")
async def monitor_runs(user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        runs = await ec.latest_runs(conn, guild_id=_gid(user), limit=20)
    return {"items": _sid(runs)}


@router.post("/monitor/run")
async def monitor_run(
    user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    """Manual read-only monitoring pass. Single-flight via advisory
    lock; failures are persisted as 'failed' runs."""
    pool = await get_pool()
    try:
        async with pool.acquire() as conn:
            data = await reports.run_monitor_checks(
                conn, guild_id=_gid(user))
    except Exception:
        try:
            async with pool.acquire() as conn:
                await ec.record_run(
                    conn, guild_id=_gid(user), kind="integrity",
                    status="failed",
                    summary={"error": "monitor pass raised"})
        except Exception:
            logger.warning("failed to persist monitor failure",
                           exc_info=True)
        raise
    return _sid(data)


# ---------------- Session 07: Anti-abuse alerts ----------------

@router.get("/alerts")
async def alerts(
    user: PanelUser = Depends(econ_owner),
    status: str | None = None, rule_id: str | None = None,
) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        items = await ec.list_alerts(
            conn, guild_id=_gid(user), status=status, rule_id=rule_id)
    return {"items": _sid(items)}


class AlertStatus(BaseModel):
    status: str = Field(pattern="^(open|acknowledged|dismissed)$")


@router.post("/alerts/{fingerprint}/status")
async def alert_status(
    fingerprint: str, body: AlertStatus,
    user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await ec.set_alert_status(
            conn, guild_id=_gid(user), fingerprint=fingerprint,
            status=body.status)
    if row is None:
        raise HTTPException(404, "alert not found")
    return _sid(row)


class RulePatch(BaseModel):
    thresholds: dict[str, Any]


@router.get("/rules")
async def rules(user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        overrides = await ec.get_rule_overrides(conn, guild_id=_gid(user))
    return {"defaults": reports.DEFAULT_RULES, "overrides": overrides}


@router.put("/rules/{rule_id}")
async def put_rule(
    rule_id: str, body: RulePatch,
    user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    try:
        clean = reports.validate_rule_thresholds(
            rule_id, body.thresholds)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await ec.put_rule_overrides(
            conn, guild_id=_gid(user), rule_id=rule_id,
            thresholds=clean, updated_by=user.id)
    await _audit_required(user, "economy_cc.rule_update", rule_id,
                          new_value=clean)
    return {"rule_id": rule_id, "thresholds": clean}


# ---------------- Session 08: Investigation cases ----------------

class CaseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    severity: str = "info"


@router.get("/cases")
async def cases(
    user: PanelUser = Depends(econ_owner),
    status: str | None = None,
) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        items = await ec.list_cases(conn, guild_id=_gid(user),
                                    status=status)
    return {"items": _sid(items)}


@router.post("/cases")
async def create_case(
    body: CaseCreate, user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        case = await ec.create_case(
            conn, guild_id=_gid(user), title=body.title,
            severity=body.severity, created_by=user.id)
    await _audit_required(user, "economy_cc.case_create",
                          f"case:{case['id']}",
                          new_value={"title": body.title})
    return _sid(case)


@router.get("/cases/{case_id}")
async def get_case(case_id: int,
                   user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        case = await ec.get_case(conn, guild_id=_gid(user),
                                 case_id=case_id)
        if case is None:
            raise HTTPException(404, "case not found")
        events = await ec.list_events(conn, guild_id=_gid(user),
                                      case_id=case_id)
    return _sid({"case": case, "events": events})


class CaseStatus(BaseModel):
    status: str
    resolution: str = ""


@router.post("/cases/{case_id}/status")
async def case_status(
    case_id: int, body: CaseStatus,
    user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        case = await ec.set_status(
            conn, guild_id=_gid(user), case_id=case_id,
            status=body.status, actor_id=user.id,
            resolution=body.resolution)
    if case is None:
        raise HTTPException(404, "case not found")
    await _audit_required(user, "economy_cc.case_status",
                          f"case:{case_id}",
                          new_value={"status": body.status})
    return _sid(case)


class CaseNote(BaseModel):
    note: str = Field(min_length=1, max_length=4000)
    evidence_class: str = "external"
    entry_ids: list[int] = []
    tx_ids: list[str] = []
    operation_ids: list[str] = []
    external_ref: str = ""


@router.post("/cases/{case_id}/notes")
async def case_note(
    case_id: int, body: CaseNote,
    user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    pool = await get_pool()
    try:
        async with pool.acquire() as conn, conn.transaction():
            ev = await ec.add_note(
                conn, guild_id=_gid(user), case_id=case_id,
                actor_id=user.id, note=body.note,
                evidence_class=body.evidence_class,
                entry_ids=body.entry_ids, tx_ids=body.tx_ids,
                operation_ids=body.operation_ids,
                external_ref=body.external_ref)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    if ev is None:
        raise HTTPException(404, "case not found")
    await _audit_required(user, "economy_cc.case_note",
                          f"case:{case_id}")
    return _sid(ev)


@router.get("/cases/{case_id}/export")
async def case_export(case_id: int,
                      user: PanelUser = Depends(econ_owner)) -> dict:
    """Case report: case + immutable event trail + COMPLETE referenced
    transaction groups (all legs of referenced tx_ids) — read-only."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        case = await ec.get_case(conn, guild_id=_gid(user),
                                 case_id=case_id)
        if case is None:
            raise HTTPException(404, "case not found")
        events = await ec.list_events(conn, guild_id=_gid(user),
                                      case_id=case_id)
        entry_ids: set[int] = set()
        tx_ids: set[str] = set()
        op_ids: set[str] = set()
        for ev in events:
            p = ev.get("payload") or {}
            if isinstance(p, str):
                p = json.loads(p)
            entry_ids.update(p.get("entry_ids") or [])
            tx_ids.update(p.get("tx_ids") or [])
            op_ids.update(p.get("operation_ids") or [])
        refs = []
        if entry_ids or tx_ids or op_ids:
            rows = await conn.fetch(
                """
                SELECT * FROM economy_ledger
                WHERE guild_id=$1 AND (
                    entry_id = ANY($2::bigint[])
                    OR tx_id = ANY($3::text[])
                    OR operation_id = ANY($4::text[]))
                ORDER BY entry_id
                """,
                _gid(user),
                sorted(entry_ids) if entry_ids else [],
                sorted(tx_ids) if tx_ids else [],
                sorted(op_ids) if op_ids else [])
            refs = [_sid(dict(r)) for r in rows]
        await _audit_required(user, "economy_cc.case_export",
                              f"case:{case_id}")
    return {"case": _sid(case), "events": _sid(events),
            "ledger_references": refs,
            "referenced_tx_ids": sorted(tx_ids),
            "referenced_operation_ids": sorted(op_ids)}
