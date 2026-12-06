# ruff: noqa: B008
"""Quiz Library — read-only инспекция импортированных SIQ-пакетов.

Owner/organizers (perm ``quiz.library``) могут просматривать packs,
V2-ревизии, вопросы с ответами и media-preview ДО старта игры.
Никаких записей: endpoint'ы только GET; scoring/gameplay/importer
не затрагиваются.

Guild isolation: pack виден, только если ``quiz_packs.guild_id``
IS NULL (общий пакет) или равен ``user.guild_id`` сессии панели.
Каждый запрос (JSON и media) повторно проверяет видимость pack и
связь pack→revision→question→asset на сервере — IDOR/cross-guild
дают 404, path traversal невозможен (safe-rel + containment).

Media: только allowlisted mime (image/audio/video, без html/svg),
``Cache-Control: private, no-store``, ``nosniff``, single-range
streaming. Source vs prepared — явные ``variant`` параметры.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

from control_center import rbac
from control_center.auth import PanelUser, require_perm
from services import quiz_library as QL
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import preflight as PF
from storage.db import get_pool
from storage.quiz_time_store import quiz_time_store
from storage.quiz_time_v2_store import QuizTimeV2Store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/quiz-library", tags=["quiz-library"])

_PERM = rbac.PERM_QUIZ_LIBRARY
_viewer = require_perm(_PERM)


async def _no_store(response: Response) -> None:
    """Protected answers/meta — никогда не кэшировать (RFC 9111)."""
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"

# In-process кэш flatten+admission по immutable revision_id.
# Ревизии неизменяемы → кэш безопасен; LRU ограничен.
_REV_CACHE_SIZE = 8
_rev_cache: OrderedDict[int, dict[str, Any]] = OrderedDict()


# ------------------------------------------------------------ helpers

def _guild_id(user: PanelUser) -> int:
    try:
        return int(user.guild_id or 0)
    except (TypeError, ValueError):
        return 0


async def _visible_pack(user: PanelUser, pack_id: int
                        ) -> dict[str, Any]:
    """Pack, видимый панели: NULL guild (общий) или свой guild.

    Чужой/несуществующий pack → 404 (не раскрываем существование).
    """
    pack = await quiz_time_store.get_pack(int(pack_id))
    if pack is None:
        raise HTTPException(404, "pack not found")
    pg = pack.get("guild_id")
    gid = _guild_id(user)
    if pg is not None and (not gid or int(pg) != gid):
        raise HTTPException(404, "pack not found")
    return pack


def _revision_brief(rev: dict[str, Any],
                    pins: dict[str, int] | None = None) -> dict[str, Any]:
    verdicts = rev.get("compat_verdicts") or {}
    levels = {}
    if isinstance(verdicts, dict):
        for lvl, v in verdicts.items():
            if isinstance(v, dict):
                levels[lvl] = {
                    "status": str(v.get("status") or ""),
                    "codes": [str(c) for c in (v.get("codes") or [])][:10],
                }
    reasons = rev.get("compat_reasons") or []
    reason_codes: dict[str, int] = {}
    for issue in reasons if isinstance(reasons, list) else []:
        if isinstance(issue, dict):
            code = str(issue.get("code") or "")
            if code:
                reason_codes[code] = reason_codes.get(code, 0) + 1
    return {
        "id": int(rev.get("id") or 0),
        "revision": int(rev.get("revision") or 0),
        "source_format": str(rev.get("source_format") or ""),
        "parser_version": str(rev.get("parser_version") or ""),
        "ir_schema_version": str(rev.get("ir_schema_version") or ""),
        "source_digest": str(rev.get("source_digest") or "")[:16],
        "compat_status": str(rev.get("compat_status") or ""),
        "compat_levels": levels,
        "compat_reason_codes": reason_codes,
        "created_by": rev.get("created_by"),
        "created_at": str(rev.get("created_at") or ""),
        "pinned_sessions": (pins or {}).get("total", 0),
        "pinned_active_sessions": (pins or {}).get("active", 0),
    }


def _job_brief(job: dict[str, Any] | None) -> dict[str, Any] | None:
    if not job:
        return None
    return {
        "id": int(job.get("id") or 0),
        "status": str(job.get("status") or ""),
        "attempts": int(job.get("attempts") or 0),
        "max_attempts": int(job.get("max_attempts") or 0),
        "revision_id": job.get("revision_id"),
        "last_error": str(job.get("last_error") or "")[:300],
        "result": job.get("result") if isinstance(
            job.get("result"), dict) else {},
        "created_at": str(job.get("created_at") or ""),
        "updated_at": str(job.get("updated_at") or ""),
        "started_at": str(job.get("started_at") or ""),
        "finished_at": str(job.get("finished_at") or ""),
    }


async def _revision_view(revision_id: int) -> dict[str, Any]:
    """Flattened questions + admission для immutable revision (LRU)."""
    if revision_id in _rev_cache:
        _rev_cache.move_to_end(revision_id)
        return _rev_cache[revision_id]
    v2 = QuizTimeV2Store()
    rev = await v2.get_revision(int(revision_id))
    if rev is None:
        raise HTTPException(404, "revision not found")
    ir = rev.get("ir") or {}
    questions = QL.flatten_ir_questions(ir)
    manifest = [C.AssetManifestEntry.from_dict(a)
                for a in (rev.get("asset_manifest") or [])
                if isinstance(a, dict)]
    try:
        # admission_report принимает raw IR-dict; manifest — typed.
        adm = await _to_thread_admission(ir, manifest,
                                         int(rev.get("id") or 0))
        adm_d = adm.to_dict()
    except Exception as exc:  # noqa: BLE001 — admission best-effort
        logger.warning("quiz-library admission failed rev=%s: %s",
                       revision_id, exc)
        adm_d = {"status": "error", "counts": {},
                 "reason_counts": {}, "questions": []}
    QL.merge_admission(questions, adm_d)
    view = {
        "revision": rev,
        "questions": questions,
        "admission": adm_d,
        "rounds_themes": QL.rounds_themes_summary(questions),
        "media": QL.media_breakdown(questions),
    }
    _rev_cache[revision_id] = view
    while len(_rev_cache) > _REV_CACHE_SIZE:
        _rev_cache.popitem(last=False)
    return view


async def _to_thread_admission(ir: dict[str, Any],
                               manifest: list[C.AssetManifestEntry],
                               revision_id: int) -> PF.AdmissionReport:
    """admission_report — CPU-bound sync; уводим в thread."""
    import asyncio
    return await asyncio.to_thread(
        PF.admission_report, ir, manifest, revision_id=revision_id)


async def _revision_for_pack(pack_id: int,
                             revision_id: int | None) -> dict[str, Any]:
    """Revision, принадлежащая pack'у (IDOR-safe)."""
    v2 = QuizTimeV2Store()
    if revision_id is not None:
        rev = await v2.get_revision(int(revision_id))
    else:
        rev = await v2.latest_revision(int(pack_id))
    if rev is None or int(rev.get("pack_id") or 0) != int(pack_id):
        raise HTTPException(404, "revision not found")
    return rev


# ------------------------------------------------------------- packs

@router.get("/packs")
async def list_packs(
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Каталог пакетов, видимых guild панели.

    На каждый pack: approval status, questions counters, список V2
    ревизий (compat verdicts), последний prepare-job и admission
    сводку последней ревизии (playable/excluded reasons).
    """
    gid = _guild_id(user)
    packs = await quiz_time_store.list_packs(guild_id=gid)
    v2 = QuizTimeV2Store()
    pack_ids = [int(p["id"]) for p in packs]
    jobs = await v2.prepare_jobs_for_packs(pack_ids)
    # anti-N+1: revisions и pin-counts — по одному запросу на каталог
    revs_by_pack: dict[int, list[dict[str, Any]]] = {}
    pin_by_pack: dict[int, dict[int, dict[str, int]]] = {}
    if pack_ids:
        try:
            revs_by_pack = await QL.revisions_for_packs(pack_ids)
            pin_by_pack = await QL.pin_counts_for_packs(pack_ids)
        except Exception:
            logger.debug("quiz-library batch meta failed",
                         exc_info=True)
            for pid in pack_ids:
                try:
                    revs_by_pack[pid] = await v2.list_revisions(pid)
                except Exception:  # noqa: BLE001
                    revs_by_pack[pid] = []

    out = []
    for p in packs:
        pid = int(p["id"])
        revs = revs_by_pack.get(pid, [])
        pack_pins = pin_by_pack.get(pid, {})
        rev_briefs = [
            _revision_brief(r, pack_pins.get(int(r.get("id") or 0)))
            for r in revs]
        latest_rev = revs[0] if revs else None
        adm_summary = None
        if latest_rev is not None:
            try:
                view = await _revision_view(int(latest_rev["id"]))
                adm = view["admission"] or {}
                adm_summary = {
                    "status": adm.get("status"),
                    "questions_total": adm.get("questions_total"),
                    "counts": adm.get("counts") or {},
                    "reason_counts": adm.get("reason_counts") or {},
                    "revision_id": int(latest_rev["id"]),
                }
            except HTTPException:
                adm_summary = None
            except Exception:
                logger.debug("admission summary failed pack=%s",
                             pid, exc_info=True)
        out.append({
            "id": pid,
            "name": str(p.get("name") or ""),
            "version": p.get("version"),
            "language": str(p.get("language") or ""),
            "status": str(p.get("status") or ""),
            "approved_at": str(p.get("approved_at") or ""),
            "difficulty": p.get("difficulty"),
            "publisher": str(p.get("publisher") or ""),
            "tags": p.get("tags") or [],
            "active_questions": int(p.get("active_questions") or 0),
            "total_questions": int(p.get("total_questions") or 0),
            "media_available": bool(p.get("media_dir")),
            "created_at": str(p.get("created_at") or ""),
            "revisions": rev_briefs,
            "latest_revision_id": (int(latest_rev["id"])
                                   if latest_rev else None),
            "prepare_job": _job_brief(jobs.get(pid)),
            "admission": adm_summary,
        })
    return {"packs": out, "total": len(out)}


@router.get("/packs/{pack_id}")
async def pack_detail(
    pack_id: int,
    revision_id: int | None = None,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Деталь пакета: метаданные, ревизии, prepare-jobs, rounds/themes,
    media breakdown и admission выбранной ревизии."""
    pack = await _visible_pack(user, pack_id)
    v2 = QuizTimeV2Store()
    revs = await v2.list_revisions(pack_id)
    try:
        pin_counts = await QL.pack_revision_pin_counts(pack_id)
    except Exception:
        logger.debug("quiz-library pin counts failed pack=%s",
                     pack_id, exc_info=True)
        pin_counts = {}
    rev_briefs = [
        _revision_brief(r, pin_counts.get(int(r.get("id") or 0)))
        for r in revs]

    selected = None
    view = None
    if revs:
        target = revision_id or int(revs[0]["id"])
        rev = next((r for r in revs if int(r.get("id")) == int(target)),
                   None)
        if rev is not None:
            full = await v2.get_revision(int(rev["id"]))
            if full is not None:
                view = await _revision_view(int(full["id"]))
                selected = _revision_brief(full,
                                           pin_counts.get(int(full["id"])))

    # V1 questions stats (fallback view для паков без V2) — агрегаты
    # в БД, без выгрузки всех строк (пакеты бывают по 5000+ вопросов).
    pool = await get_pool()
    async with pool.acquire() as conn:
        v1_rows = await conn.fetch(
            """
            SELECT COALESCE(status,'active') AS st,
                   COALESCE(NULLIF(theme_name,''),
                            NULLIF(round_name,''),'—') AS theme,
                   count(*) AS c
            FROM quiz_questions WHERE pack_id=$1
            GROUP BY 1, 2
            """,
            int(pack_id))
    v1_status: dict[str, int] = {}
    v1_themes: dict[str, int] = {}
    for r in v1_rows:
        v1_status[str(r["st"])] = v1_status.get(str(r["st"]), 0) \
            + int(r["c"])
        v1_themes[str(r["theme"])] = v1_themes.get(str(r["theme"]), 0) \
            + int(r["c"])
    v1_total = sum(v1_status.values())

    return {
        "pack": {
            "id": int(pack["id"]),
            "name": str(pack.get("name") or ""),
            "version": pack.get("version"),
            "package_id": str(pack.get("package_id") or ""),
            "language": str(pack.get("language") or ""),
            "status": str(pack.get("status") or ""),
            "approved_at": str(pack.get("approved_at") or ""),
            "difficulty": pack.get("difficulty"),
            "publisher": str(pack.get("publisher") or ""),
            "restriction": str(pack.get("restriction") or ""),
            "date": str(pack.get("date") or ""),
            "authors": pack.get("authors") or [],
            "sources": pack.get("sources") or [],
            "comments": str(pack.get("comments") or ""),
            "tags": pack.get("tags") or [],
            "zip_sha256": str(pack.get("zip_sha256") or "")[:16],
            "zip_size": int(pack.get("zip_size") or 0),
            "media_available": bool(pack.get("media_dir")),
            "created_at": str(pack.get("created_at") or ""),
            "updated_at": str(pack.get("updated_at") or ""),
        },
        "revisions": rev_briefs,
        "selected_revision": selected,
        "prepare_job": _job_brief(
            await v2.latest_prepare_job(pack_id)),
        "v1_questions": {
            "total": v1_total,
            "by_status": v1_status,
            "themes": sorted(
                ({"name": k, "questions": v}
                 for k, v in v1_themes.items()),
                key=lambda t: (-t["questions"], t["name"]))[:100],
        },
        "v2": ({
            "questions_total": len(view["questions"]),
            "admission": {
                "status": (view["admission"] or {}).get("status"),
                "questions_total": (view["admission"] or {}).get(
                    "questions_total"),
                "counts": (view["admission"] or {}).get("counts") or {},
                "reason_counts": (view["admission"] or {}).get(
                    "reason_counts") or {},
            },
            "rounds_themes": view["rounds_themes"],
            "media": view["media"],
        } if view is not None else None),
    }


# ---------------------------------------------------------- questions

@router.get("/packs/{pack_id}/questions")
async def list_questions(
    pack_id: int,
    revision_id: int | None = None,
    engine: str = "auto",           # auto|v2|v1
    q: str = "",
    theme: str = "",
    round_name: str = Query(default="", alias="round"),
    media: str = "",                # with|without|image|audio|video|html
    playability: str = "",          # admission status / excluded / all
    status: str = "",               # importer status (v1+v2)
    enabled: bool | None = None,
    answer_class: str = "",         # v2 smart answer_class / 'none'
    smart: str = "",                # v2 coverage status / 'none' / 'all'
    exclude_reason: str = "",       # substring по exclude_reason
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Вопросы пакета: V2 revision IR (default) или V1 quiz_questions.

    Server-side pagination/search/filter; ответы в списке не
    раскрываются (только answer kind/count) — полный ответ в detail.
    """
    await _visible_pack(user, pack_id)
    v2 = QuizTimeV2Store()
    use_v2 = engine == "v2" or (
        engine == "auto" and await v2.latest_revision(pack_id)
        is not None)
    if engine == "v1":
        use_v2 = False

    if use_v2:
        rev = await _revision_for_pack(pack_id, revision_id)
        view = await _revision_view(int(rev["id"]))
        smart_map: dict[str, dict[str, Any]] = {}
        if answer_class or (smart and smart != "all"):
            try:
                smart_map = await QL.acceptance_summaries(
                    int(rev["id"]))
            except Exception:  # фильтр best-effort
                logger.debug("smart summaries failed rev=%s",
                             rev.get("id"), exc_info=True)
        filtered = QL.filter_questions(
            view["questions"], q=q, theme=theme, round_name=round_name,
            media=media, playability=playability, status=status,
            answer_class=answer_class, smart=smart,
            exclude_reason=exclude_reason, smart_map=smart_map)
        total = len(filtered)
        page = filtered[offset:offset + limit]
        items = [{
            "question_key": it["question_key"],
            "ordinal": it["ordinal"],
            "round_name": it["round_name"],
            "theme_name": it["theme_name"],
            "question_type": it["question_type"],
            "text_preview": it["text_preview"],
            "cost": it["cost"],
            "status": it["status"],
            "exclude_reason": it["exclude_reason"],
            "has_media": it["has_media"],
            "media_kinds": it["media_kinds"],
            "answer_kind": (it["answer"] or {}).get("kind"),
            "admission": it.get("admission") or {},
            "smart": smart_map.get(it["question_key"]),
        } for it in page]
        return {
            "engine": "v2",
            "pack_id": pack_id,
            "revision": _revision_brief(rev),
            "items": items, "total": total,
            "limit": limit, "offset": offset,
        }

    # ---- V1 fallback: quiz_questions rows -------------------------
    items, total = await _v1_questions_page(
        pack_id, q=q, theme=theme, round_name=round_name, media=media,
        status=status, enabled=enabled, limit=limit, offset=offset)
    return {
        "engine": "v1",
        "pack_id": pack_id,
        "revision": None,
        "items": items, "total": total,
        "limit": limit, "offset": offset,
    }


_V1_MEDIA_KIND_SQL = {
    "image": "image", "audio": "audio", "video": "video",
    "html": "html",
}


async def _v1_questions_page(
    pack_id: int, *, q: str, theme: str, round_name: str, media: str,
    status: str, enabled: bool | None, limit: int, offset: int,
) -> tuple[list[dict[str, Any]], int]:
    """Постраничная выборка V1 вопросов с фильтрами (read-only)."""
    where = ["pack_id=$1"]
    args: list[Any] = [int(pack_id)]

    def add(cond: str, *vals: Any) -> None:
        """Добавить условие с placeholders $n..$n+k (cond содержит '?')."""
        parts = cond.split("?")
        sql = parts[0]
        for i, v in enumerate(vals):
            args.append(v)
            sql += f"${len(args)}" + parts[i + 1]
        where.append(sql)

    if q.strip():
        # поиск по тексту вопроса И по правильным/неверным ответам
        add("(text ILIKE ? OR theme_name ILIKE ? "
            "OR round_name ILIKE ? OR right_answers::text ILIKE ? "
            "OR wrong_answers::text ILIKE ?)",
            f"%{q.strip()}%", f"%{q.strip()}%", f"%{q.strip()}%",
            f"%{q.strip()}%", f"%{q.strip()}%")
    if theme:
        add("theme_name=?", theme)
    if round_name:
        add("round_name=?", round_name)
    if media in ("with", "without"):
        if media == "with":
            where.append("media <> '[]'::jsonb")
        else:
            where.append("media = '[]'::jsonb")
    elif media in _V1_MEDIA_KIND_SQL:
        kind = _V1_MEDIA_KIND_SQL[media]
        where.append(
            "EXISTS (SELECT 1 FROM jsonb_array_elements(media) m "
            f"WHERE m->>'kind' = '{kind}')")
    if status:
        add("status=?", status)
    if enabled is not None:
        add("enabled=?", enabled)

    w = " AND ".join(where)
    pool = await get_pool()
    async with pool.acquire() as conn:
        total = int(await conn.fetchval(
            f"SELECT count(*) FROM quiz_questions WHERE {w}", *args))
        lim_i = len(args) + 1
        off_i = len(args) + 2
        rows = await conn.fetch(
            f"""
            SELECT id, pack_id, ordinal, round_name, theme_name,
                   question_type, left(text, 200) AS text_preview,
                   cost, status, exclude_reason, enabled, shown_count,
                   jsonb_array_length(right_answers) AS answer_count,
                   jsonb_array_length(wrong_answers) AS wrong_count,
                   media
            FROM quiz_questions WHERE {w}
            ORDER BY ordinal, id
            LIMIT ${lim_i} OFFSET ${off_i}
            """,
            *args, int(limit), int(offset))
    items = []
    for r in rows:
        media_raw = r["media"]
        if isinstance(media_raw, str):
            try:
                media_raw = json.loads(media_raw)
            except ValueError:
                media_raw = []
        media_list = media_raw if isinstance(media_raw, list) else []
        items.append({
            "id": int(r["id"]),
            "ordinal": int(r["ordinal"]),
            "round_name": str(r["round_name"] or ""),
            "theme_name": str(r["theme_name"] or ""),
            "question_type": str(r["question_type"] or ""),
            "text_preview": str(r["text_preview"] or ""),
            "cost": r["cost"],
            "status": str(r["status"] or ""),
            "exclude_reason": r["exclude_reason"],
            "enabled": bool(r["enabled"]),
            "shown_count": int(r["shown_count"] or 0),
            "answer_count": int(r["answer_count"] or 0),
            "wrong_count": int(r["wrong_count"] or 0),
            "has_media": bool(media_list),
            "media_kinds": sorted({
                str(m.get("kind") or "")
                for m in media_list
                if isinstance(m, dict)} - {""}),
        })
    return items, total


# ------------------------------------------------------- question detail

@router.get("/packs/{pack_id}/questions/{question_key:path}/acceptance-test")
async def acceptance_test(
    pack_id: int,
    question_key: str,
    message: str = "",
    revision_id: int | None = None,
    fingerprint: str | None = None,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Ожидаемый вердикт для произвольного ответа (SHADOW preview).

    Сравнивает ввод с скомпилированным acceptance-артефактом
    (smart/normalize + accepted keys) и с legacy AnswerSpec через
    production ``session.match_answer_spec``. Только чтение —
    scoring/gameplay не затрагивается; результат experimental.
    """
    await _visible_pack(user, pack_id)
    rev = await _revision_for_pack(pack_id, revision_id)
    view = await _revision_view(int(rev["id"]))
    q = next((x for x in view["questions"]
              if x["question_key"] == question_key), None)
    if q is None:
        raise HTTPException(404, "question not found")
    v2 = QuizTimeV2Store()
    artifact = await v2.acceptance_artifact(
        int(rev["id"]), question_key,
        compiler_fingerprint=fingerprint)
    if artifact is None:
        raise HTTPException(404, "no acceptance artifact")

    smart = QL.smart_test_verdict(artifact, message)

    # Legacy verdict — реальный production matching path.
    legacy: dict[str, Any] | None = None
    try:
        from services.quiz_time.v2 import session as V2S
        spec = C.AnswerSpec.from_dict(q.get("answer_spec") or {})
        matched = V2S.match_answer_spec(spec, message or "")
        legacy = {
            "matched": matched is not None,
            "matched_answer": matched,
            "playable_kind": spec.kind in C.PLAYABLE_ANSWER_KINDS,
        }
    except Exception as exc:  # noqa: BLE001 — verdict best-effort
        legacy = {"error": type(exc).__name__}

    return {
        "engine": "v2",
        "question_key": question_key,
        "revision_id": int(rev["id"]),
        "shadow_only": True,
        "experimental": True,
        "smart": smart,
        "legacy": legacy,
    }


@router.get("/packs/{pack_id}/revisions/compare")
async def revisions_compare(
    pack_id: int,
    a: int,                          # revision_id «было»
    b: int,                          # revision_id «стало»
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Сравнение двух immutable ревизий пакета (read-only).

    Обе ревизии обязаны принадлежать pack_id — cross-pack IDOR → 404.
    """
    await _visible_pack(user, pack_id)
    v2 = QuizTimeV2Store()
    ra = await v2.get_revision(int(a))
    rb = await v2.get_revision(int(b))
    for r in (ra, rb):
        if r is None or int(r.get("pack_id") or 0) != int(pack_id):
            raise HTTPException(404, "revision not found")
    va = await _revision_view(int(ra["id"]))
    vb = await _revision_view(int(rb["id"]))
    qa = {q["question_key"]: q for q in va["questions"]}
    qb = {q["question_key"]: q for q in vb["questions"]}
    only_a = sorted(set(qa) - set(qb))
    only_b = sorted(set(qb) - set(qa))
    changed = []
    for k in sorted(set(qa) & set(qb)):
        x, y = qa[k], qb[k]
        diffs = [f for f in (
            "text", "status", "exclude_reason", "answer", "fingerprint",
            "media_asset_keys") if x.get(f) != y.get(f)]
        if diffs:
            changed.append({
                "question_key": k,
                "ordinal": y.get("ordinal") or x.get("ordinal"),
                "text_preview": (y.get("text_preview")
                                 or x.get("text_preview") or "")[:120],
                "fields": diffs,
            })
    return {
        "pack_id": int(pack_id),
        "from": _revision_brief(ra),
        "to": _revision_brief(rb),
        "summary": {
            "from_total": len(qa),
            "to_total": len(qb),
            "only_in_from": len(only_a),
            "only_in_to": len(only_b),
            "changed": len(changed),
            "unchanged": len(set(qa) & set(qb)) - len(changed),
        },
        "only_in_from": [{"question_key": k,
                          "text_preview": (qa[k].get("text_preview")
                                           or "")[:120]}
                         for k in only_a[:200]],
        "only_in_to": [{"question_key": k,
                        "text_preview": (qb[k].get("text_preview")
                                         or "")[:120]}
                       for k in only_b[:200]],
        "changed": changed[:500],
        "changed_truncated": len(changed) > 500,
    }


@router.get("/packs/{pack_id}/questions/{question_key:path}")
async def question_detail_v2(
    pack_id: int,
    question_key: str,
    revision_id: int | None = None,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Полная карточка V2-вопроса: текст, ordered media, ответы,
    объяснение, источники, exclusion reason, admission, pins."""
    pack = await _visible_pack(user, pack_id)
    rev = await _revision_for_pack(pack_id, revision_id)
    v2 = QuizTimeV2Store()
    view = await _revision_view(int(rev["id"]))
    q = next((x for x in view["questions"]
              if x["question_key"] == question_key), None)
    if q is None:
        raise HTTPException(404, "question not found")

    # Резолв media-ссылок для всех asset_keys вопроса.
    manifest = {str(a.get("key") or ""): a
                for a in (rev.get("asset_manifest") or [])
                if isinstance(a, dict)}
    media_map: dict[str, dict[str, Any]] = {}
    for key in q["media_asset_keys"]:
        entry = manifest.get(key)
        if entry is None:
            media_map[key] = {"key": key, "status": "unknown",
                              "missing_manifest": True}
            continue
        src, dst, _variant = QL.v2_asset_candidates(
            pack_id, rev, entry, "auto")
        pub = QL.asset_public(
            entry, has_source=src is not None,
            has_prepared=dst is not None,
            pack_id=pack_id, revision_id=int(rev["id"]))
        pub["servable"] = QL.mime_allowed(
            pub["mime"], str(entry.get("source_ref") or ""))
        media_map[key] = pub

    pins = await QL.revision_pin_counts([int(rev["id"])])

    # Smart Answers — read-only preview/1 из последнего acceptance
    # artifact'а ревизии (shadow-only, experimental; gameplay не
    # затрагивается). None, если shadow compile ещё не производил
    # артефакт для этого вопроса.
    smart_prev = None
    try:
        artifact = await v2.acceptance_artifact(
            int(rev["id"]), question_key)
        smart_prev = QL.smart_preview(artifact)
    except Exception:  # preview best-effort
        logger.debug("smart preview failed rev=%s q=%s",
                     rev.get("id"), question_key, exc_info=True)

    # Синтетические composition-ассеты (seq/au MP4), привязанные
    # именно к этому вопросу через extra.qt2_comp.question_key.
    composed = []
    for c in QL.composed_assets_for_question(rev, question_key):
        fname = c["key"]
        mime = QL.guess_mime(fname, c["mime"])
        servable = QL.mime_allowed(mime, fname)
        # файл должен реально существовать в prepared/-сторе
        if servable:
            _s, _d, _ch = QL.v2_asset_candidates(
                int(pack_id), rev,
                {"storage_path": "", "prepared_path":
                 c.get("prepared_path") or ""}, "auto")
            servable = _d is not None or _s is not None
        ckey = QL._urlq(c["key"])
        composed.append({
            **c,
            "mime": mime,
            "servable": servable,
            "content_url": (
                f"/api/quiz-library/packs/{int(pack_id)}"
                f"/revisions/{int(rev['id'])}/assets/content"
                f"?key={ckey}&variant=prepared"
                if servable else None),
        })
    return {
        "engine": "v2",
        "pack": {"id": int(pack["id"]), "name": str(pack.get("name")
                                                  or "")},
        "revision": _revision_brief(
            rev, pins.get(int(rev["id"]))),
        "question": q,
        "media": media_map,
        "composed": composed,
        "smart": smart_prev,
    }


@router.get("/packs/{pack_id}/v1/questions/{question_id}")
async def question_detail_v1(
    pack_id: int,
    question_id: int,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Полная карточка V1-вопроса (quiz_questions row)."""
    pack = await _visible_pack(user, pack_id)
    q = await quiz_time_store.get_question(int(question_id))
    if q is None or int(q.get("pack_id") or 0) != int(pack_id):
        raise HTTPException(404, "question not found")
    media = []
    for i, m in enumerate(q.get("media") or []):
        if not isinstance(m, dict):
            continue
        rel = str(m.get("relative_path") or "")
        media.append({
            "index": i,
            "kind": str(m.get("kind") or ""),
            "original_name": str(m.get("original_name") or ""),
            "mime": str(m.get("mime") or ""),
            "size": int(m.get("size") or 0),
            "is_ref": bool(m.get("is_ref", True)),
            "external_url": (None if m.get("is_ref", True)
                             else str(m.get("external_url") or "")),
            "available": (QL.v1_media_path(pack, rel) is not None
                          if rel else False),
            "content_url": (
                f"/api/quiz-library/packs/{int(pack_id)}"
                f"/v1/questions/{int(question_id)}/media/{i}"
                if rel else None),
        })
    return {
        "engine": "v1",
        "pack": {"id": int(pack["id"]), "name": str(pack.get("name")
                                                  or "")},
        "question": {
            "id": int(q["id"]),
            "ordinal": int(q.get("ordinal") or 0),
            "round_name": str(q.get("round_name") or ""),
            "theme_name": str(q.get("theme_name") or ""),
            "question_type": str(q.get("question_type") or ""),
            "text": str(q.get("text") or ""),
            "right_answers": q.get("right_answers") or [],
            "wrong_answers": q.get("wrong_answers") or [],
            "cost": q.get("cost"),
            "comments": str(q.get("comments") or ""),
            "showman_comments": str(q.get("showman_comments") or ""),
            "sources": q.get("sources") or [],
            "status": str(q.get("status") or ""),
            "exclude_reason": q.get("exclude_reason"),
            "enabled": bool(q.get("enabled")),
            "shown_count": int(q.get("shown_count") or 0),
            "fingerprint": str(q.get("fingerprint") or "")[:16],
        },
        "media": media,
    }


# ------------------------------------------------- selection preview (09)


@router.get("/selection-preview")
async def selection_preview(
    request: Request,
    response: Response,
    pack_ids: str = Query(..., description="comma-separated pack ids"),
    count: int = Query(30, ge=1, le=200),
    mode: str = Query("random", pattern="^(random|sequential|seeded)$"),
    seed: str | None = Query(None),
    history_days: int = Query(30, ge=1, le=365),
    theme: str | None = Query(None),
    round_name: str | None = Query(None),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Agent 08/09 seam: read-only selection preview.

    Organizer-only, guild-scoped. Builds the candidate pool via
    ``selection.repository.load_candidates`` (approved+scoped packs,
    pinned revisions, admission gate), applies ``core.select``
    policy, and reports counts + frozen plan digest + public-safe
    items. NO reservation, NO writes, NO DDL — preview only.
    Requires selection schema to exist (else 503, never implicit
    DDL)."""
    await _no_store(response)
    guild_id = _guild_id(user)
    pids = [int(p) for p in re.split(r"[,\s]+", pack_ids) if p.strip()]
    if not pids:
        raise HTTPException(400, "pack_ids required")
    for pid in pids:
        await _visible_pack(user, pid)
    from services.quiz_time.v2.selection import core as SC
    from services.quiz_time.v2.selection import repository as SR
    from storage.quiz_time_v2_selection_store import QuizTimeV2SelectionStore

    filters = SC.SelectionFilters(
        theme=tuple(t for t in (theme or "").split(",") if t),
        round_name=tuple(t for t in (round_name or "").split(",")
                         if t))
    try:
        pool = await SR.load_candidates(
            guild_id=guild_id, pack_ids=pids, filters=filters)
        sel = QuizTimeV2SelectionStore()
        fp_keys = [f"{c.fingerprint_version}:{c.fingerprint}"
                   for c in pool.candidates]
        hist_rows = await sel.history_status(
            guild_id=guild_id, fingerprint_keys=fp_keys,
            history_days=history_days)
        reservations = await sel.active_reservation_keys(
            guild_id=guild_id)
    except Exception as exc:  # noqa: BLE001 — read-only preview: any
        # store/pool failure degrades to 503, never a write or 500.
        raise HTTPException(
            503, f"selection_unavailable:{type(exc).__name__}")
    history = {
        k: SC.HistoryHit(
            fingerprint_version=k.split(":", 1)[0],
            fingerprint=k.split(":", 1)[1],
            last_published_at=(v or {}).get("last_published_at"),
            publish_count=int((v or {}).get("publish_count") or 1))
        for k, v in (hist_rows or {}).items()}
    policy = SC.SelectionPolicy(
        mode=mode, count=int(count),
        seed=(int(seed) if seed and seed.lstrip("-").isdigit()
              else seed),
        filters=filters, history_days=int(history_days))
    try:
        result = SC.select(
            pool.candidates, policy=policy, guild_id=guild_id,
            plan_id=f"preview-{uuid.uuid4()}",
            history=history, reservations=reservations)
    except SC.SelectionError as exc:
        raise HTTPException(400, str(exc))
    return {
        "guild_id": guild_id,
        "mode": result.plan.mode,
        "snapshot_digest": result.plan.snapshot_digest,
        "counts": {k: getattr(result.counts, k)
                   for k in result.counts.__dataclass_fields__},
        "rejections_summary": _rejections_summary(result.rejections),
        "plan": result.plan.to_public_dict(),
        "pack_reports": [
            {"pack_id": r.pack_id, "revision_id": r.revision_id,
             "revision": r.revision, "questions_total":
             r.questions_total, "eligible": r.eligible,
             "unsupported": r.unsupported, "error": r.error}
            for r in pool.reports],
        "shadow_only": True,
        "note": "preview only — nothing reserved or published",
    }


def _rejections_summary(rejections: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rejections or ():
        out[r.reason] = out.get(r.reason, 0) + 1
    return out


# ------------------------------------------------------------- media IO

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _media_headers(filename: str, mime: str, size: int,
                   start: int | None, end: int | None) -> dict[str, str]:
    """Безопасные response-заголовки для protected media."""
    safe_name = re.sub(r"[^\w.\- ()\[\]]+", "_",
                       Path(filename or "media").name)[:120] or "media"
    h = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f'inline; filename="{safe_name}"',
        "Accept-Ranges": "bytes",
    }
    if start is not None and end is not None:
        h["Content-Range"] = f"bytes {start}-{end}/{size}"
    return h


async def _stream_file(path: Path, request: Request,
                       mime: str, filename: str) -> StreamingResponse:
    """Bounded streaming с single-range поддержкой (RFC 7233)."""
    size = path.stat().st_size
    if size > QL.MAX_PREVIEW_BYTES:
        raise HTTPException(413, "file too large")
    start: int | None = None
    end: int | None = None
    status = 200
    rng = request.headers.get("range")
    if rng:
        m = _RANGE_RE.match(rng.strip())
        if m and (m.group(1) or m.group(2)):
            try:
                if m.group(1):
                    start = int(m.group(1))
                    end = (int(m.group(2)) if m.group(2)
                           else size - 1)
                else:  # suffix range bytes=-N
                    n = int(m.group(2))
                    start = max(0, size - n)
                    end = size - 1
                if start >= size or start > end or start < 0:
                    raise HTTPException(
                        416, "range not satisfiable",
                        headers={"Content-Range": f"bytes */{size}"})
            except ValueError:
                raise HTTPException(416, "range not satisfiable") \
                    from None
            status = 206
        # невалидный Range игнорируем -> 200 full (RFC 7233 §3.1)

    if start is None:
        start, end = 0, size - 1
    length = end - start + 1

    async def gen() -> AsyncIterator[bytes]:
        with path.open("rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = _media_headers(filename, mime, size, start, end)
    headers["Content-Length"] = str(length)
    if start == 0 and end == size - 1:
        headers.pop("Content-Range", None)
    return StreamingResponse(
        gen(), status_code=status, media_type=mime, headers=headers)


async def _servable(path: Path, entry_mime: str,
                    fallback_name: str) -> tuple[str, str]:
    """(mime, filename) после allowlist-проверки; 415 иначе.

    Mime приоритет: реальное имя отдаваемого файла -> entry.mime ->
    fallback name (source_ref может врать про расширение prepared).
    """
    mime = (QL.guess_mime(path.name, "")
            or QL.guess_mime(fallback_name, entry_mime)
            or QL.guess_mime(fallback_name, ""))
    if not QL.mime_allowed(mime, fallback_name):
        raise HTTPException(415, "media type not previewable")
    return mime, Path(fallback_name or path.name).name


@router.get("/packs/{pack_id}/revisions/{revision_id}/assets/content")
async def asset_content(
    pack_id: int,
    revision_id: int,
    request: Request,
    key: str = Query(..., min_length=1, max_length=500),
    variant: str = "auto",         # auto|prepared|source
    user: PanelUser = Depends(_viewer),
) -> StreamingResponse:
    """Preview V2 asset'а (prepared или source original).

    Порядок проверок: pack visibility -> revision.pack_id ->
    asset_key ∈ revision.asset_manifest -> path containment ->
    mime allowlist -> bounded stream.
    """
    await _visible_pack(user, pack_id)
    v2 = QuizTimeV2Store()
    rev = await v2.get_revision(int(revision_id))
    if rev is None or int(rev.get("pack_id") or 0) != int(pack_id):
        raise HTTPException(404, "revision not found")
    entry = QL.v2_asset_entry(rev, key)
    if entry is None:
        raise HTTPException(404, "asset not found")
    if variant not in ("auto", "prepared", "source"):
        raise HTTPException(422, "bad variant")
    src, dst, chosen = QL.v2_asset_candidates(
        pack_id, rev, entry, variant)
    path = dst if chosen == "prepared" else src
    if path is None:
        # auto fallback: если выбранный вариант отсутствует — пробуем другой
        if variant == "auto":
            path = src if dst is None else dst
        if path is None:
            raise HTTPException(404, "asset file missing")
    name = str(entry.get("source_ref") or entry.get("key") or "media")
    mime, fname = await _servable(
        path, str(entry.get("mime") or ""), Path(name).name)
    return await _stream_file(path, request, mime, fname)


@router.get("/packs/{pack_id}/v1/questions/{question_id}/media/{index}")
async def v1_media_content(
    pack_id: int,
    question_id: int,
    index: int,
    request: Request,
    user: PanelUser = Depends(_viewer),
) -> StreamingResponse:
    """Preview V1 media-файла вопроса (media_dir + relative_path)."""
    pack = await _visible_pack(user, pack_id)
    q = await quiz_time_store.get_question(int(question_id))
    if q is None or int(q.get("pack_id") or 0) != int(pack_id):
        raise HTTPException(404, "question not found")
    media = [m for m in (q.get("media") or []) if isinstance(m, dict)]
    if index < 0 or index >= len(media):
        raise HTTPException(404, "media not found")
    m = media[index]
    rel = str(m.get("relative_path") or "")
    if not rel:
        raise HTTPException(404, "media not found")
    path = QL.v1_media_path(pack, rel)
    if path is None:
        raise HTTPException(404, "media file missing")
    name = str(m.get("original_name") or Path(rel).name or "media")
    mime, fname = await _servable(
        path, str(m.get("mime") or ""), name)
    return await _stream_file(path, request, mime, fname)
