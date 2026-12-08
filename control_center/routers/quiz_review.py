# ruff: noqa: B008
"""Quiz Review Center — единый каталог контента для модерации.

Owner/organizer (perm ``quiz.library``) просматривает prod-паки и
discovered-бандлы: вопросы, ответы, aliases, media, WM-2 variants,
compatibility — до включения в playable-пул. Модерация (approve/
reject/favorite/later/exclude, collections) — ТОЛЬКО review-слой;
production-контент и selection не затрагиваются.

Безопасность: guild-scoping на каждом endpoint; media — allowlist
mime + range streaming + no-store; ответы/aliases только для
quiz.library perm (не публичные).
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from control_center import rbac
from control_center.auth import PanelUser, require_perm
from services import quiz_library as QL
from services.quiz_review_index import bundle_media_path
from storage.quiz_review_store import quiz_review_store
from storage.quiz_time_store import quiz_time_store
from storage.quiz_time_v2_store import QuizTimeV2Store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/quiz-review", tags=["quiz-review"])

_PERM = rbac.PERM_QUIZ_LIBRARY
_viewer = require_perm(_PERM)

_STATUSES = ("pending", "approved", "rejected", "favorite",
             "later", "excluded")


async def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"


def _gid(user: PanelUser) -> int:
    try:
        return int(user.guild_id or 0)
    except (TypeError, ValueError):
        return 0


# ------------------------------------------------------------ catalog

@router.get("/packs")
async def list_packs(
    q: str = "",
    status: str = "",
    source_kind: str = "",
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Единый список review-паков: prod-ревизии + discovered-бандлы."""
    gid = _gid(user)
    packs = await quiz_review_store.list_packs(
        guild_id=gid, status=status, q=q)
    if source_kind:
        packs = [p for p in packs
                 if str(p.get("source_kind")) == source_kind]
    out = []
    for p in packs:
        meta = p.get("meta") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                meta = {}
        total = int(p.get("questions_total") or 0)
        playable = int(p.get("playable_count") or 0)
        out.append({
            "id": int(p["id"]),
            "content_ref": p["content_ref"],
            "pack_key": p["pack_key"],
            "name": p["name"],
            "author": p["author"],
            "source_url": p["source_url"],
            "source_kind": p["source_kind"],
            "status": p["status"],
            "questions_total": total,
            "indexed_questions": int(p.get("indexed_questions") or 0),
            "playable": playable,
            "unsupported": int(p.get("unsupported_count") or 0),
            "duplicate": int(p.get("duplicate_count") or 0),
            "rejected": int(p.get("rejected_count") or 0),
            "compat_pct": (round(100 * playable / total, 1)
                           if total else None),
            "size_bytes": int(p.get("size_bytes") or 0),
            "relevance": float(p.get("relevance") or 0),
            "meta": meta,
            "indexed_at": str(p.get("indexed_at") or ""),
        })
    return {"packs": out, "total": len(out)}


# ---------------------------------------------------------- questions

@router.get("/questions")
async def list_questions(
    q: str = "",
    pack_id: int | None = None,
    pack_key: str = "",
    review_status: str = "",
    playable: str = "",
    media: str = "",
    is_duplicate: bool | None = None,
    collection_id: int | None = None,
    view: str = "",
    imported: str = "",
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Плоский поиск по всему review-каталогу (server-side)."""
    gid = _gid(user)
    if collection_id is not None:
        # dedicated path: collection items are an explicit id set
        items, total = await _collection_questions(
            gid, int(collection_id), q=q, limit=limit, offset=offset)
        return {"items": items, "total": total,
                "limit": limit, "offset": offset}
    if view == "first_batch":
        pack_key = ",".join(_first_batch_keys())
        view = ""
    rows, total = await quiz_review_store.list_questions(
        guild_id=gid, pack_row_id=pack_id, pack_key=pack_key, q=q,
        review_status=review_status, playable=playable, media=media,
        is_duplicate=is_duplicate, view=view, imported=imported,
        limit=limit, offset=offset)
    items = [_q_brief(r) for r in rows]
    return {"items": items, "total": total,
            "limit": limit, "offset": offset}


def _first_batch_keys() -> list[str]:
    try:
        from services.quiz_review_index import bundles_root
        fbp = bundles_root() / "_first_batch.json"
        if fbp.is_file():
            return [f"bundle:{b}" for b in json.loads(
                fbp.read_text(encoding="utf-8")).get("bundle_ids") or []]
    except Exception:  # noqa: BLE001, S110
        pass
    return []


async def _collection_questions(gid: int, collection_id: int, *,
                                q: str, limit: int, offset: int
                                ) -> tuple[list[dict], int]:
    ids = await quiz_review_store.collection_items(collection_id, gid)
    if not ids:
        return [], 0
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT qq.*, p.name AS pack_name, p.content_ref AS p_ref,
                   p.source_url AS pack_source_url, p.author AS pack_author
            FROM quiz_review_questions qq
            JOIN quiz_review_packs p ON p.id=qq.pack_row_id
            WHERE qq.guild_id=$1 AND qq.id = ANY($2)
              AND ($3='' OR qq.search_text ILIKE '%'||$3||'%')
            ORDER BY qq.pack_row_id, qq.ordinal
            LIMIT $4 OFFSET $5
            """, gid, ids, q.strip(), int(limit), int(offset))
        total = int(await conn.fetchval(
            "SELECT count(*) FROM quiz_review_questions qq"
            " WHERE qq.guild_id=$1 AND qq.id = ANY($2)"
            " AND ($3='' OR qq.search_text ILIKE '%'||$3||'%')",
            gid, ids, q.strip()))
    return [_q_brief(dict(r)) for r in rows], total


async def _pool():
    from storage.db import get_pool
    return await get_pool()


def _jlist(v: Any) -> list[Any]:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return list(v) if isinstance(v, list) else []


def _q_brief(r: dict[str, Any]) -> dict[str, Any]:
    payload = r.get("payload") or {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    return {
        "id": int(r["id"]),
        "pack_row_id": int(r["pack_row_id"]),
        "content_ref": r["content_ref"],
        "question_key": r["question_key"],
        "ordinal": int(r["ordinal"] or 0),
        "round_name": r["round_name"],
        "theme_name": r["theme_name"],
        "question_type": r["question_type"],
        "text_preview": r["text_preview"],
        "answer_kind": r["answer_kind"],
        "answer_display": r["answer_display"],
        "aliases": _jlist(r.get("aliases")),
        "media_kinds": _jlist(r.get("media_kinds")),
        "has_media": bool(r["has_media"]),
        "playable": bool(r["playable"]),
        "admission_status": r["admission_status"],
        "primary_reason": r["primary_reason"],
        "is_duplicate": bool(r["is_duplicate"]),
        "review_status": r["review_status"],
        "pack_name": r.get("pack_name"),
        "pack_source_url": r.get("pack_source_url"),
        "pack_author": r.get("pack_author"),
        "taxonomy": payload.get("taxonomy") or {},
    }


@router.get("/questions/{question_id}")
async def question_detail(
    question_id: int,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Полная карточка: вопрос, фазы, ответ, aliases, WM-2 variants,
    hints, media refs, compat, review-статус."""
    gid = _gid(user)
    row = await quiz_review_store.get_question(int(question_id), gid)
    if row is None:
        raise HTTPException(404, "question not found")
    payload = row.get("payload") or {}
    if isinstance(payload, str):
        payload = json.loads(payload)
    content_ref = str(row["content_ref"])
    pack_meta = row.get("pack_meta") or {}
    if isinstance(pack_meta, str):
        try:
            pack_meta = json.loads(pack_meta)
        except ValueError:
            pack_meta = {}
    media = await _resolve_media(gid, content_ref, payload, pack_meta)
    answer = payload.get("answer") or {}
    wm2 = _wm2_variants(answer)
    return {
        "id": int(row["id"]),
        "content_ref": content_ref,
        "question_key": row["question_key"],
        "ordinal": int(row["ordinal"] or 0),
        "round_name": row["round_name"],
        "theme_name": row["theme_name"],
        "question_type": row["question_type"],
        "text": payload.get("text") or "",
        "text_preview": payload.get("text_preview") or "",
        "question": payload.get("question") or _phase_items(
            payload, "question"),
        "answer_phase": payload.get("answer_phase") or _phase_items(
            payload, "answer"),
        "explanation": payload.get("explanation") or _phase_items(
            payload, "explanation"),
        "explanation_text": payload.get("explanation_text") or "",
        "answer": {
            "kind": answer.get("kind"),
            "display": answer.get("display"),
            "aliases": list(answer.get("aliases") or []),
            "composite": answer.get("composite"),
            "choices": answer.get("choices"),
            "original": True,
        },
        "wm2_variants": wm2,
        "media": media,
        "playable": bool(row["playable"]),
        "admission": {
            "status": row["admission_status"],
            "primary_reason": row["primary_reason"],
        },
        "is_duplicate": bool(row["is_duplicate"]),
        "review_status": row["review_status"],
        "taxonomy": payload.get("taxonomy") or {},
        "taxonomy_review": payload.get("taxonomy_review") or {},
        "pack": {
            "name": row.get("pack_name"),
            "author": row.get("pack_author"),
            "source_url": row.get("pack_source_url"),
            "content_ref": content_ref,
        },
    }


def _phase_items(payload: dict[str, Any], which: str) -> list[dict]:
    """Извлечь items фазы из flatten-payload (question_media/
    answer_media/explanation_items уже плоские)."""
    if which == "question":
        return [{"kind": m.get("kind"), "value": m.get("value") or "",
                 "asset_key": m.get("asset_key")}
                for m in (payload.get("question_media") or [])]
    if which == "answer":
        return [{"kind": m.get("kind"), "value": m.get("value") or "",
                 "asset_key": m.get("asset_key")}
                for m in (payload.get("answer_media") or [])]
    return list(payload.get("explanation_items") or [])


def _wm2_variants(answer: dict[str, Any]) -> dict[str, Any]:
    """WM-2 принимаемые варианты: generated vs original — явно."""
    aliases = [str(a) for a in (answer.get("aliases") or [])]
    out = {"generated": [], "original_aliases": aliases}
    try:
        from services.quiz_time.v2 import answer_contract as AC
        for a in aliases[:50]:
            try:
                keys = AC.contract_keys(a)
            except Exception:  # noqa: BLE001, S112 — alias may be odd
                continue
            gen = sorted({k for k in keys if k != _norm_key(a)})
            if gen:
                out["generated"].append(
                    {"alias": a, "variants": gen[:12]})
    except Exception:  # noqa: BLE001, S110 — variants best-effort
        pass
    return out


def _norm_key(s: str) -> str:
    import re as _re
    s = (s or "").casefold()
    s = _re.sub(r"[^\w]+", " ", s, flags=_re.UNICODE)
    return _re.sub(r"\s+", " ", s).strip()


async def _resolve_media(gid: int, content_ref: str,
                         payload: dict[str, Any],
                         pack_meta: dict[str, Any] | None = None
                         ) -> dict[str, Any]:
    """Media map для вопроса: asset_key → servable URL + meta.

    prod:{rev} → существующий quiz-library media path.
    ext:{bundle} → review media endpoint (bundle media dir).
    """
    out: dict[str, Any] = {}
    kind = content_ref.split(":", 1)[0]
    for section in ("question_media", "answer_media",
                    "explanation_items"):
        for m in (payload.get(section) or []):
            if not isinstance(m, dict):
                continue
            key = str(m.get("asset_key") or "")
            if not key:
                continue
            if kind == "prod":
                rev_id = content_ref.split(":", 1)[1]
                pid = int((pack_meta or {}).get("pack_id") or 0)
                url = (f"/api/quiz-library/packs/{pid}"
                       f"/revisions/{rev_id}"
                       f"/assets/content?key={_q(key)}&variant=auto")
                out[key] = {"key": key, "kind": m.get("kind"),
                            "value": m.get("value"),
                            "url": url, "servable": True,
                            "source": "prod"}
            else:
                bid = content_ref.split(":", 1)[1]
                url = (f"/api/quiz-review/media/{bid}"
                       f"?key={_q(key)}")
                out[key] = {"key": key, "kind": m.get("kind"),
                            "value": m.get("value"),
                            "url": url, "servable": True,
                            "source": "ext"}
    return out


def _q(s: str) -> str:
    from urllib.parse import quote
    return quote(str(s), safe="")


# ------------------------------------------------------------- media

@router.get("/media/{bundle_id}")
async def review_media(
    bundle_id: str,
    key: str = Query(...),
    request: Request = None,  # type: ignore[assignment]
    user: PanelUser = Depends(_viewer),
    _: Response = Depends(_no_store),
) -> Any:
    """Media из ext-бандла. ``key`` — asset_key из manifest;
    резолвится через meta.json.asset_map -> storage_path внутри
    media/ бандла."""
    rel = key
    from services.quiz_review_index import bundles_root
    bdir = bundles_root() / bundle_id
    mp = bdir / "meta.json"
    if mp.is_file():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
            amap = meta.get("asset_map") or {}
            rel = str(amap.get(key) or key)
        except (OSError, ValueError):
            pass
    path = bundle_media_path(bundle_id, rel)
    if path is None:
        raise HTTPException(404, "media not found")
    mime = QL.guess_mime(path.name, "")
    if not QL.mime_allowed(mime, path.name):
        raise HTTPException(415, "mime not allowed")
    size = path.stat().st_size
    if size > QL.MAX_PREVIEW_BYTES:
        raise HTTPException(413, "file too large")
    # single-range stream (компактная версия _stream_file)
    start, end, status = 0, size - 1, 200
    rng = (request.headers.get("range") if request else None)
    if rng:
        m = re.match(r"^bytes=(\d*)-(\d*)$", rng.strip())
        if m and (m.group(1) or m.group(2)):
            try:
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                    end = size - 1
                if start >= size or start > end or start < 0:
                    raise HTTPException(416, "range not satisfiable")
                status = 206
            except ValueError:
                raise HTTPException(416, "range not satisfiable") from None
    def _gen() -> Any:
        with path.open("rb") as f:
            f.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = f.read(min(1 << 20, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
    safe = re.sub(r"[^\w.\- ()\[\]]+", "_",
                  Path(path.name).name)[:120] or "media"
    headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f'inline; filename="{safe}"',
        "Accept-Ranges": "bytes",
        "Content-Type": mime,
        "Content-Length": str(end - start + 1),
    }
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(_gen(), status_code=status,
                             media_type=mime, headers=headers)


# -------------------------------------------------------- moderation

class StatusIn(BaseModel):
    ids: list[int]
    status: str


class BulkStatusIn(BaseModel):
    status: str
    pack_id: int | None = None
    pack_key: str = ""
    q: str = ""
    review_status: str = ""
    playable: str = ""
    media: str = ""
    is_duplicate: bool | None = None


@router.post("/questions/status")
async def set_status(
    body: StatusIn,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    if body.status not in _STATUSES:
        raise HTTPException(400, "bad status")
    if not body.ids:
        raise HTTPException(400, "ids required")
    gid = _gid(user)
    n = await quiz_review_store.set_question_status(
        body.ids, gid, body.status)
    return {"updated": n, "status": body.status}


@router.post("/questions/status-bulk")
async def set_status_bulk(
    body: BulkStatusIn,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Bulk по фильтру — явный scope, без implicit approve-all."""
    if body.status not in _STATUSES:
        raise HTTPException(400, "bad status")
    gid = _gid(user)
    n = await quiz_review_store.set_questions_status_by_filter(
        guild_id=gid, status=body.status, pack_row_id=body.pack_id,
        review_status=body.review_status, playable=body.playable,
        q=body.q, media=body.media, is_duplicate=body.is_duplicate)
    return {"updated": n, "status": body.status}


class CollectionIn(BaseModel):
    name: str
    slug: str = ""


class CollectionItemsIn(BaseModel):
    question_ids: list[int]
    mode: str = "add"      # add|replace


@router.get("/collections")
async def list_collections(
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    return {"collections": await quiz_review_store.list_collections(
        _gid(user))}


@router.post("/collections")
async def create_collection(
    body: CollectionIn,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    if not body.name.strip():
        raise HTTPException(400, "name required")
    return await quiz_review_store.create_collection(
        guild_id=_gid(user), name=body.name.strip(),
        slug=body.slug or body.name)


@router.delete("/collections/{collection_id}")
async def delete_collection(
    collection_id: int,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    ok = await quiz_review_store.delete_collection(
        collection_id, _gid(user))
    if not ok:
        raise HTTPException(404, "collection not found")
    return {"deleted": True}


@router.put("/collections/{collection_id}/items")
async def set_collection_items(
    collection_id: int,
    body: CollectionItemsIn,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    try:
        n = await quiz_review_store.set_collection_items(
            collection_id, _gid(user), body.question_ids,
            add=(body.mode != "replace"))
    except KeyError:
        raise HTTPException(404, "collection not found") from None
    return {"collection_id": collection_id, "items": n}


# --------------------------------------------------------- sync/index

@router.post("/sync-prod")
async def sync_prod(
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Индексировать все V2-ревизии видимых guild-паков в review.

    Read-only по отношению к прод-контенту: только review-таблицы.
    """
    from services.quiz_review_index import index_revision
    gid = _gid(user)
    packs = await quiz_time_store.list_packs(guild_id=gid)
    v2 = QuizTimeV2Store()
    done, errors = [], []
    for p in packs:
        pid = int(p["id"])
        try:
            revs = await v2.list_revisions(pid)
        except Exception:  # noqa: BLE001, S112 — pack w/o v2 ok
            continue
        for rev in revs:
            try:
                r = await index_revision(
                    guild_id=gid, revision_id=int(rev["id"]),
                    pack_row_meta={"name": str(p.get("name") or ""),
                                   "author": str(
                                       p.get("publisher") or "")})
                done.append(r["content_ref"])
            except Exception as exc:  # noqa: BLE001
                errors.append({"rev": rev.get("id"),
                               "error": type(exc).__name__})
    return {"indexed": done, "errors": errors}


@router.post("/sync-bundles")
async def sync_bundles(
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Индексировать ВСЕ обнаруженные бандлы в review-каталог.

    Читает DATA_DIR/quiz_review_bundles/*/meta.json. Идемпотентно
    (upsert по content_ref). Не трогает production-контент."""
    from services.quiz_review_index import bundles_root, index_bundle
    root = bundles_root()
    done, errors, skipped = [], [], 0
    if root.is_dir():
        for bdir in sorted(root.iterdir()):
            if not (bdir / "meta.json").is_file():
                skipped += 1
                continue
            try:
                r = await index_bundle(guild_id=_gid(user),
                                       bundle_id=bdir.name)
                done.append({"bundle": bdir.name,
                             "questions": r["questions"]})
            except Exception as exc:  # noqa: BLE001
                errors.append({"bundle": bdir.name,
                               "error": type(exc).__name__})
    return {"indexed": done, "errors": errors, "skipped": skipped}


@router.post("/index-bundle/{bundle_id}")
async def index_bundle_endpoint(
    bundle_id: str,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    from services.quiz_review_index import index_bundle
    try:
        return await index_bundle(guild_id=_gid(user),
                                  bundle_id=bundle_id)
    except KeyError as e:
        raise HTTPException(404, f"bundle {e}") from None


# ------------------------------------------------------------- views

_VIEWS = {
    "all": "",
    "unique_playable": "AND qq.playable AND NOT qq.is_duplicate",
    "first_batch": "AND p.pack_key LIKE 'bundle:%'",
    "anime": "AND p.meta::text ILIKE '%Аниме%'",
    "memes": "AND p.meta::text ILIKE '%Мемы%'",
    "games": "AND (p.meta::text ILIKE '%Игры%' OR p.meta::text ILIKE '%Counter%' OR p.meta::text ILIKE '%Dota%')",
    "mobile": "AND (p.meta::text ILIKE '%Мобильн%' OR p.meta::text ILIKE '%Mobile%' OR p.meta::text ILIKE '%Free Fire%')",
    "music": "AND p.meta::text ILIKE '%Музык%'",
    "kz": "AND (p.meta::text ILIKE '%Казахстан%' OR p.meta::text ILIKE '%Қазақ%' OR p.meta::text ILIKE '%Казах%')",
    "flagged": "AND p.meta::text ILIKE '%flagged%'",
    "unsupported": "AND NOT qq.playable",
    "awaiting": "AND qq.review_status='pending'",
    "rejected": "AND qq.review_status='rejected'",
}


@router.get("/views")
async def catalog_views(
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Счётчики по каталожным представлениям (server-side)."""
    gid = _gid(user)
    pool = await _pool()
    fb_bids: set[str] = set()
    try:
        from services.quiz_review_index import bundles_root
        fbp = bundles_root() / "_first_batch.json"
        if fbp.is_file():
            fb_bids = set(json.loads(
                fbp.read_text(encoding="utf-8")).get("bundle_ids") or [])
    except Exception:  # noqa: BLE001, S110
        pass
    out: dict[str, Any] = {}
    async with pool.acquire() as conn:
        for name, extra in _VIEWS.items():
            if name == "first_batch":
                # first_batch — отдельный подсчёт по bundle_ids
                if not fb_bids:
                    out[name] = {"questions": 0, "playable": 0}
                    continue
                rows = await conn.fetch(
                    "SELECT qq.playable, count(*) c FROM "
                    "quiz_review_questions qq JOIN quiz_review_packs p "
                    "ON p.id=qq.pack_row_id WHERE qq.guild_id=$1 "
                    "AND p.pack_key = ANY($2) GROUP BY qq.playable",
                    gid, [f"bundle:{b}" for b in fb_bids])
                tot = sum(int(r["c"]) for r in rows)
                play = sum(int(r["c"]) for r in rows if r["playable"])
                out[name] = {"questions": tot, "playable": play,
                             "packs": len(fb_bids)}
                continue
            row = await conn.fetchrow(
                "SELECT count(*) total, "
                "count(*) FILTER (WHERE qq.playable) playable "
                "FROM quiz_review_questions qq "
                "JOIN quiz_review_packs p ON p.id=qq.pack_row_id "
                f"WHERE qq.guild_id=$1 {extra}", gid)
            out[name] = {"questions": int(row["total"] or 0),
                         "playable": int(row["playable"] or 0)}
    return {"views": out}


# --------------------------------------------------------- import plan

class ImportPlanIn(BaseModel):
    question_ids: list[int]


@router.post("/import-plan")
async def import_plan(
    body: ImportPlanIn,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Оценка storage для выбранных вопросов: уникальные media
    (shared dedup по storage_path внутри bundle manifest) +
    prepared-derivatives estimate. Ничего не импортирует."""
    gid = _gid(user)
    ids = [int(i) for i in body.question_ids[:5000]]
    if not ids:
        raise HTTPException(400, "question_ids required")
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, content_ref, payload FROM quiz_review_questions "
            "WHERE guild_id=$1 AND id = ANY($2)", gid, ids)
    from services.quiz_review_index import bundles_root
    root = bundles_root()
    manifests: dict[str, dict[str, dict[str, Any]]] = {}

    def _manifest(bundle_id: str) -> dict[str, dict[str, Any]]:
        if bundle_id not in manifests:
            mp = root / bundle_id / "manifest.json"
            m: dict[str, dict[str, Any]] = {}
            if mp.is_file():
                try:
                    for e in json.loads(mp.read_text(
                            encoding="utf-8")):
                        if isinstance(e, dict):
                            m[str(e.get("key") or "")] = e
                except (OSError, ValueError):
                    pass
            manifests[bundle_id] = m
        return manifests[bundle_id]

    per_pack: dict[str, dict[str, Any]] = {}
    seen_paths: set[str] = set()
    total_orig = 0
    missing_media = 0
    for r in rows:
        ref = str(r["content_ref"])
        kind, _, bid = ref.partition(":")
        payload = r["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        keys = list(payload.get("media_asset_keys") or [])
        for sect in ("question_media", "answer_media",
                     "explanation_items"):
            for it in (payload.get(sect) or []):
                if isinstance(it, dict) and it.get("asset_key"):
                    keys.append(str(it["asset_key"]))
        pk = per_pack.setdefault(ref, {
            "content_ref": ref, "questions": 0,
            "media_files": 0, "media_bytes": 0})
        pk["questions"] += 1
        if kind != "ext":
            continue  # prod assets уже на prod volume — 0 нового
        man = _manifest(bid)
        pack_paths: set[str] = set()
        for k in dict.fromkeys(keys):
            e = man.get(k)
            if not e:
                missing_media += 1
                continue
            sp = str(e.get("storage_path") or "")
            if not sp:
                continue
            pack_paths.add(sp)
        for sp in pack_paths:
            if sp in seen_paths:
                continue
            seen_paths.add(sp)
            e = next((man.get(k) for k in keys
                      if str((man.get(k) or {}).get("storage_path"))
                      == sp), {})
            size = int((e or {}).get("size") or 0)
            pk["media_files"] += 1
            pk["media_bytes"] += size
            total_orig += size
    packs_out = sorted(per_pack.values(),
                       key=lambda x: -x["media_bytes"])
    return {
        "questions": len(rows),
        "packs": packs_out,
        "unique_media_files": len(seen_paths),
        "originals_bytes": total_orig,
        "originals_mb": round(total_orig / 1e6, 1),
        "missing_media_refs": missing_media,
        "note": ("originals only; prepared derivatives (transcode/"
                 "composition) добавят ~10-30% для A/V; prod-rev "
                 "вопросы уже имеют assets на prod volume"),
    }


# --------------------------------------------------------- taxonomy (V3)

@router.get("/taxonomy/stats")
async def taxonomy_stats(
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Агрегаты классификации: категории/топики/форматы/
    confidence + playable/unclassified."""
    from services.quiz_taxonomy import (
        CATEGORIES, TOPICS, category_label, topic_label)
    stats = await quiz_review_store.taxonomy_stats(_gid(user))
    topics_ranked = []
    for slug, n in sorted(
            (stats.get("by_topic_playable") or {}).items(),
            key=lambda kv: -kv[1]):
        t = TOPICS.get(slug) or {}
        topics_ranked.append({
            "topic": slug,
            "label": topic_label(slug),
            "category": t.get("category") or "",
            "category_label": category_label(
                str(t.get("category") or "")),
            "playable_count": int(n),
            "total_count": int(
                (stats.get("by_topic") or {}).get(slug) or 0)})
    return {**stats,
            "categories_meta": CATEGORIES,
            "topics_meta": {
                s: {"name": t["name"], "category": t["category"],
                    "format": t.get("format")}
                for s, t in TOPICS.items()},
            "topics_ranked": topics_ranked}


@router.get("/taxonomy/topic/{topic}")
async def taxonomy_topic_preview(
    topic: str,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Preview voting topic: его вопросы (multi-membership)."""
    from services.quiz_taxonomy import TOPICS, topic_label
    if topic not in TOPICS:
        raise HTTPException(404, f"unknown topic: {topic}")
    rows, total = await quiz_review_store.topic_preview(
        guild_id=_gid(user), topic=topic, limit=limit, offset=offset)
    return {"topic": topic, "label": topic_label(topic),
            "meta": TOPICS[topic], "total": total,
            "questions": [_q_brief(r) | {
                "taxonomy": r.get("taxonomy"),
                "review_status": r.get("review_status")}
                for r in rows]}


@router.get("/taxonomy/review-queue")
async def taxonomy_review_queue(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    playable_only: bool = Query(False),
    low_confidence_only: bool = Query(False),
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Unclassified/low-confidence вопросы — review queue."""
    rows, total = await quiz_review_store.taxonomy_review_queue(
        guild_id=_gid(user), limit=limit, offset=offset,
        playable_only=playable_only,
        low_confidence_only=low_confidence_only)
    return {"total": total, "questions": rows}


class TaxonomyCorrectIn(BaseModel):
    question_ids: list[int]
    fields: dict[str, Any]


class TaxonomyCorrectBulkIn(BaseModel):
    fields: dict[str, Any]
    pack_row_id: int | None = None
    topic: str = ""
    category: str = ""
    review_status: str = ""
    playable: str = ""
    q: str = ""


@router.post("/taxonomy/correct")
async def taxonomy_correct(
    body: TaxonomyCorrectIn,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Ручная коррекция taxonomy вопроса/выборки — payload only,
    оригинальный контент не меняется."""
    if not body.question_ids:
        raise HTTPException(400, "question_ids required")
    n = await quiz_review_store.update_taxonomy(
        guild_id=_gid(user), question_ids=body.question_ids,
        fields=body.fields, actor=str(getattr(user, "username", "") or user.id))
    return {"updated": n}


@router.post("/taxonomy/correct-bulk")
async def taxonomy_correct_bulk(
    body: TaxonomyCorrectBulkIn,
    _: Response = Depends(_no_store),
    user: PanelUser = Depends(_viewer),
) -> dict[str, Any]:
    """Bulk category correction по фильтру (pack/topic/category/…)."""
    n = await quiz_review_store.update_taxonomy_by_filter(
        guild_id=_gid(user), fields=body.fields,
        pack_row_id=body.pack_row_id, topic=body.topic,
        category=body.category, review_status=body.review_status,
        playable=body.playable, q=body.q,
        actor=str(getattr(user, "username", "") or user.id))
    return {"updated": n}
