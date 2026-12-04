# ruff: noqa: B008
"""Economy Control Center 1.0 API — owner-only, read-only finance.

Every endpoint:
  - requires role == "owner" (server-side, per-request);
  - is scoped to the session guild_id — no cross-guild reads;
  - writes an admin_audit_log row for access, denials, exports and
    investigation actions.

There are intentionally NO endpoints that mutate balances, the
ledger, epochs, or perform snapshots. Investigation cases are the
only writes, and they live in economy_cases/economy_case_events.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from control_center.auth import PanelUser, current_user, verify_csrf
from services import economy_reports as reports
from storage import admin_config_store as audit_store
from storage import economy_cases as ec
from storage.db import get_pool

router = APIRouter(prefix="/api/economy-center", tags=["economy-center"])
logger = logging.getLogger(__name__)


def _gid(user: PanelUser) -> int:
    if not user.guild_id:
        raise HTTPException(403, "no guild scope in session")
    return int(user.guild_id)


async def econ_owner(
    request: Request,
    user: PanelUser = Depends(current_user),
) -> PanelUser:
    """Owner-only gate. Denied access is audit-logged."""
    if user.role != "owner":
        await _audit(user, "economy_cc.denied", request.url.path,
                     result="denied")
        raise HTTPException(403, "owner only")
    return user


async def _audit(user: PanelUser, action: str, obj: str,
                 result: str = "success",
                 new_value: Any = None) -> None:
    try:
        await audit_store.insert_audit(
            guild_id=int(user.guild_id or 0), actor_id=user.id,
            action=action, object_type="economy_center",
            object_id=obj[:200], result=result, new_value=new_value)
    except Exception as exc:  # noqa: BLE001 — audit must not break reads
        logger.warning("economy_cc audit write failed: %s", exc)


async def _pool_conn():
    pool = await get_pool()
    return pool


# ---------------- Session 02: Overview ----------------

@router.get("/overview")
async def overview(user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        data = await reports.overview(conn, guild_id=_gid(user))
    await _audit(user, "economy_cc.overview", "overview")
    return data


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


@router.get("/explorer")
async def explorer(
    user: PanelUser = Depends(econ_owner),
    cursor: int | None = None, limit: int = Query(50, le=200),
    user_id: int | None = None, account: str | None = None,
    op_type: str | None = None, source: str | None = None,
    operation_id: str | None = None, tx_id: str | None = None,
    entity_id: str | None = None,
    date_from: str | None = None, date_to: str | None = None,
    amount_min: int | None = None, amount_max: int | None = None,
) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        data = await reports.explorer(
            conn, guild_id=_gid(user),
            filters=_filters(user_id, account, op_type, source,
                             operation_id, tx_id, entity_id,
                             date_from, date_to, amount_min, amount_max),
            cursor=cursor, limit=limit)
    await _audit(user, "economy_cc.explorer", "explorer",
                 new_value={"filters": _filters(
                     user_id, account, op_type, source, operation_id,
                     tx_id, entity_id, date_from, date_to,
                     amount_min, amount_max)})
    return data


@router.get("/explorer.csv", response_class=PlainTextResponse)
async def explorer_csv(
    user: PanelUser = Depends(econ_owner),
    user_id: int | None = None, account: str | None = None,
    op_type: str | None = None, source: str | None = None,
    operation_id: str | None = None, tx_id: str | None = None,
    entity_id: str | None = None,
    date_from: str | None = None, date_to: str | None = None,
    amount_min: int | None = None, amount_max: int | None = None,
) -> PlainTextResponse:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        csv_text = await reports.explorer_csv(
            conn, guild_id=_gid(user),
            filters=_filters(user_id, account, op_type, source,
                             operation_id, tx_id, entity_id,
                             date_from, date_to, amount_min, amount_max))
    await _audit(user, "economy_cc.export", "explorer.csv",
                 new_value={"filters": _filters(
                     user_id, account, op_type, source, operation_id,
                     tx_id, entity_id, date_from, date_to,
                     amount_min, amount_max)})
    return PlainTextResponse(
        csv_text, media_type="text/csv",
        headers={"Content-Disposition":
                 "attachment; filename=economy-ledger.csv"})


# ---------------- Session 04: Player finance ----------------

@router.get("/player/{user_id}")
async def player_finance(user_id: int,
                         user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        data = await reports.player_finance(
            conn, guild_id=_gid(user), user_id=user_id)
    await _audit(user, "economy_cc.player", f"user:{user_id}")
    return data


# ---------------- Session 05: Analytics ----------------

@router.get("/analytics")
async def analytics(days: int = Query(90, le=365),
                    user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        data = await reports.analytics(conn, guild_id=_gid(user),
                                       days=days)
    await _audit(user, "economy_cc.analytics", f"days:{days}")
    return data


# ---------------- Session 06: Ledger integrity ----------------

@router.get("/integrity")
async def integrity(user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        data = await reports.integrity(conn, guild_id=_gid(user))
    await _audit(user, "economy_cc.integrity", "integrity")
    return data


@router.get("/monitor/runs")
async def monitor_runs(user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        runs = await ec.latest_runs(conn, guild_id=_gid(user), limit=20)
    return {"items": runs}


@router.post("/monitor/run")
async def monitor_run(
    user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    """Manual read-only monitoring pass. Safe to call repeatedly —
    alerts deduplicate on fingerprint."""
    pool = await _pool_conn()
    async with pool.acquire() as conn, conn.transaction():
        data = await reports.run_monitor_checks(
            conn, guild_id=_gid(user))
    await _audit(user, "economy_cc.monitor_run", "monitor",
                 new_value={"status": data["status"],
                            "alerts": len(data["alerts"])})
    return data


# ---------------- Session 07: Anti-abuse alerts ----------------

@router.get("/alerts")
async def alerts(
    user: PanelUser = Depends(econ_owner),
    status: str | None = None, rule_id: str | None = None,
) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        items = await ec.list_alerts(
            conn, guild_id=_gid(user), status=status, rule_id=rule_id)
    await _audit(user, "economy_cc.alerts", "alerts")
    return {"items": items}


class AlertStatus(BaseModel):
    status: str = Field(pattern="^(open|acknowledged|dismissed)$")


@router.post("/alerts/{fingerprint}/status")
async def alert_status(
    fingerprint: str, body: AlertStatus,
    user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        row = await ec.set_alert_status(
            conn, guild_id=_gid(user), fingerprint=fingerprint,
            status=body.status)
    if row is None:
        raise HTTPException(404, "alert not found")
    await _audit(user, "economy_cc.alert_status", fingerprint,
                 new_value={"status": body.status})
    return row


class RulePatch(BaseModel):
    thresholds: dict[str, Any]


@router.get("/rules")
async def rules(user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        overrides = await ec.get_rule_overrides(conn, guild_id=_gid(user))
    return {"defaults": reports.DEFAULT_RULES, "overrides": overrides}


@router.put("/rules/{rule_id}")
async def put_rule(
    rule_id: str, body: RulePatch,
    user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    if rule_id not in reports.DEFAULT_RULES:
        raise HTTPException(404, "unknown rule")
    pool = await _pool_conn()
    async with pool.acquire() as conn, conn.transaction():
        await ec.put_rule_overrides(
            conn, guild_id=_gid(user), rule_id=rule_id,
            thresholds=body.thresholds, updated_by=user.id)
    await _audit(user, "economy_cc.rule_update", rule_id,
                 new_value=body.thresholds)
    return {"rule_id": rule_id, "thresholds": body.thresholds}


# ---------------- Session 08: Investigation cases ----------------

class CaseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    severity: str = "info"


@router.get("/cases")
async def cases(
    user: PanelUser = Depends(econ_owner),
    status: str | None = None,
) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        items = await ec.list_cases(conn, guild_id=_gid(user),
                                    status=status)
    await _audit(user, "economy_cc.cases", "cases")
    return {"items": items}


@router.post("/cases")
async def create_case(
    body: CaseCreate, user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn, conn.transaction():
        case = await ec.create_case(
            conn, guild_id=_gid(user), title=body.title,
            severity=body.severity, created_by=user.id)
    await _audit(user, "economy_cc.case_create", f"case:{case['id']}",
                 new_value={"title": body.title})
    return case


@router.get("/cases/{case_id}")
async def get_case(case_id: int,
                   user: PanelUser = Depends(econ_owner)) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn:
        case = await ec.get_case(conn, guild_id=_gid(user),
                                 case_id=case_id)
        if case is None:
            raise HTTPException(404, "case not found")
        events = await ec.list_events(conn, guild_id=_gid(user),
                                      case_id=case_id)
    await _audit(user, "economy_cc.case_view", f"case:{case_id}")
    return {"case": case, "events": events}


class CaseStatus(BaseModel):
    status: str
    resolution: str = ""


@router.post("/cases/{case_id}/status")
async def case_status(
    case_id: int, body: CaseStatus,
    user: PanelUser = Depends(econ_owner),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    pool = await _pool_conn()
    async with pool.acquire() as conn, conn.transaction():
        case = await ec.set_status(
            conn, guild_id=_gid(user), case_id=case_id,
            status=body.status, actor_id=user.id,
            resolution=body.resolution)
    if case is None:
        raise HTTPException(404, "case not found")
    await _audit(user, "economy_cc.case_status", f"case:{case_id}",
                 new_value={"status": body.status})
    return case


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
    pool = await _pool_conn()
    async with pool.acquire() as conn, conn.transaction():
        ev = await ec.add_note(
            conn, guild_id=_gid(user), case_id=case_id,
            actor_id=user.id, note=body.note,
            evidence_class=body.evidence_class,
            entry_ids=body.entry_ids, tx_ids=body.tx_ids,
            operation_ids=body.operation_ids,
            external_ref=body.external_ref)
    if ev is None:
        raise HTTPException(404, "case not found")
    await _audit(user, "economy_cc.case_note", f"case:{case_id}")
    return ev


@router.get("/cases/{case_id}/export")
async def case_export(case_id: int,
                      user: PanelUser = Depends(econ_owner)) -> dict:
    """Case report: case + immutable event trail + referenced ledger
    entries (read-only fetch by id). External evidence stays marked
    external — no fabricated history."""
    pool = await _pool_conn()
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
        if entry_ids:
            rows = await conn.fetch(
                """
                SELECT * FROM economy_ledger
                WHERE guild_id=$1 AND entry_id = ANY($2::bigint[])
                ORDER BY entry_id
                """,
                _gid(user), sorted(entry_ids))
            refs = [dict(r) for r in rows]
        await _audit(user, "economy_cc.case_export", f"case:{case_id}")
    return {"case": case, "events": events,
            "ledger_references": refs,
            "referenced_tx_ids": sorted(tx_ids),
            "referenced_operation_ids": sorted(op_ids)}
