"""Quiz Review indexer — наполнение review-каталога из IR-источников.

Источники:
- ``prod:{revision_id}`` — ревизия из QuizTimeV2Store (prod packs).
- ``ext:{bundle_id}`` — файл-бандл ``DATA_DIR/quiz_review/bundles/
  {bundle_id}/{ir.json,manifest.json,meta.json}``.

Для каждого источника: flatten IR → admission_report (wm-2) →
по-вопросные строки в quiz_review_questions. Dedup — по
нормализованному тексту вопроса внутри guild (is_duplicate).
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from services import quiz_library as QL
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import preflight as PF
from storage.quiz_review_store import quiz_review_store

BUNDLES_DIRNAME = "quiz_review_bundles"


def bundles_root() -> Path:
    import config
    return Path(config.DATA_DIR) / BUNDLES_DIRNAME


def _norm(s: str) -> str:
    s = (s or "").casefold()
    s = re.sub(r"[^\w]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def _qkey_norm(q: dict[str, Any]) -> str:
    t = _norm(q.get("text") or "")
    if len(t) >= 12:
        return "t:" + t
    a = next((x for x in ((q.get("answer") or {}).get("aliases") or [])
              if len(_norm(str(x))) >= 4), "")
    return "ta:" + (_norm(t) + "|" + _norm(str(a)))[:200]


async def _admission(ir: dict[str, Any], manifest: list[dict[str, Any]],
                     revision_id: int = 0) -> dict[str, Any]:
    entries = [C.AssetManifestEntry.from_dict(a)
               for a in manifest if isinstance(a, dict)]
    rep = await asyncio.to_thread(
        PF.admission_report, ir, entries, revision_id=revision_id)
    return rep.to_dict()


def _taxonomy_annotate(questions: list[dict[str, Any]], *,
                       pack_tags: list[str] | None = None,
                       pack_meta: dict[str, Any] | None = None) -> None:
    """V3: per-question taxonomy → ``q['taxonomy']`` (slim) для
    payload JSONB. Сбои классификации не ломают индексацию —
    вопрос уходит в review queue с classified=False."""
    from services.quiz_taxonomy import (
        classify_question, slim_taxonomy)
    tags = list(pack_tags or [])
    meta = dict(pack_meta or {})
    for q in questions:
        try:
            ans = q.get("answer") or {}
            if not isinstance(ans, dict):
                ans = {}
            aliases = [str(a) for a in (ans.get("aliases") or [])]
            aliases += [str(a) for a in (ans.get("composite") or [])]
            for ch in (ans.get("choices") or []):
                if isinstance(ch, dict) and ch.get("text"):
                    aliases.append(str(ch["text"]))
            tax = classify_question(
                text=str(q.get("text") or ""),
                theme_name=str(q.get("theme_name") or ""),
                round_name=str(q.get("round_name") or ""),
                question_type=str(q.get("question_type") or ""),
                answer_display=str(ans.get("display") or ""),
                aliases=aliases,
                media_kinds=list(q.get("media_kinds") or []),
                has_media=bool(q.get("has_media")),
                pack_tags=tags, pack_meta=meta)
            q["taxonomy"] = slim_taxonomy(tax)
        except Exception:  # noqa: BLE001 — degrade to review queue
            q["taxonomy"] = {"classified": False,
                             "confidence": "low",
                             "source": "error"}


def _dup_marks(questions: list[dict[str, Any]],
               seen: dict[str, int]) -> None:
    """in-place is_duplicate: ключ уже встречался в guild-индексе."""
    for q in questions:
        k = _qkey_norm(q)
        q["is_duplicate"] = k in seen if k else False
        if k and k not in seen:
            seen[k] = 1


async def _seen_keys(guild_id: int) -> dict[str, int]:
    """Все нормализованные ключи вопросов guild (для dup-метки).

    Хранится в payload-подобном поле? Нет — dedup считаем по
    search_text нельзя; используем отдельную таблицу-агрегат:
    хранить ключ в review_questions.is_duplicate при индексации
    невозможно ретроспективно. Прагматично: dedup внутри пакета +
    пометка по text-префиксу через SQL ILIKE дорого. v1: dup-флаг
    только внутри одного bundle/prod-revision (cross-pack dup
    показывает pack-level duplicate_count из метаданных бандла).
    """
    return {}


async def index_revision(*, guild_id: int, revision_id: int,
                         pack_row_meta: dict[str, Any] | None = None
                         ) -> dict[str, Any]:
    """Индексировать prod V2-ревизию в review-каталог."""
    from storage.quiz_time_v2_store import QuizTimeV2Store
    v2 = QuizTimeV2Store()
    rev = await v2.get_revision(int(revision_id))
    if rev is None:
        raise KeyError("revision")
    ir = rev.get("ir") or {}
    manifest = rev.get("asset_manifest") or []
    questions = QL.flatten_ir_questions(ir)
    adm = await _admission(ir, manifest, int(rev.get("id") or 0))
    QL.merge_admission(questions, adm)
    counts = (adm.get("counts") or {})
    playable = int(counts.get("playable") or 0)
    unsupported = sum(int(counts.get(s) or 0) for s in (
        "unsupported", "invalid", "runtime_blocked"))
    content_ref = f"prod:{int(revision_id)}"
    pack_key = f"rev:{int(revision_id)}"
    name = str((pack_row_meta or {}).get("name")
               or rev.get("source_format") or f"rev{revision_id}")
    pack = await quiz_review_store.upsert_pack(
        guild_id=guild_id, content_ref=content_ref, pack_key=pack_key,
        name=name, author="", source_url="",
        source_kind="prod", status="indexed",
        meta={"revision_id": int(revision_id),
              "pack_id": rev.get("pack_id"),
              "compat_status": rev.get("compat_status"),
              **(pack_row_meta or {})},
        questions_total=len(questions), playable_count=playable,
        unsupported_count=unsupported, indexed=True)
    _dup_marks(questions, {})
    try:
        from services.quiz_categories import pack_tags_of as _pt
        _tags = list(_pt(ir) or [])
    except Exception:
        _tags = []
    _taxonomy_annotate(questions, pack_tags=_tags,
                       pack_meta=pack_row_meta or {})
    n = await quiz_review_store.replace_questions(
        pack_row_id=int(pack["id"]), guild_id=guild_id,
        content_ref=content_ref, questions=questions)
    return {"pack_row_id": int(pack["id"]), "questions": n,
            "playable": playable, "content_ref": content_ref}


async def index_bundle(*, guild_id: int, bundle_id: str,
                       meta: dict[str, Any] | None = None
                       ) -> dict[str, Any]:
    """Индексировать ext-бандл (ir.json+manifest.json+meta.json)."""
    bdir = bundles_root() / bundle_id
    ir_path = bdir / "ir.json"
    man_path = bdir / "manifest.json"
    meta_path = bdir / "meta.json"
    if not ir_path.is_file():
        raise KeyError("bundle_ir")
    ir = json.loads(ir_path.read_text(encoding="utf-8"))
    manifest = (json.loads(man_path.read_text(encoding="utf-8"))
                if man_path.is_file() else [])
    bmeta = (json.loads(meta_path.read_text(encoding="utf-8"))
             if meta_path.is_file() else {})
    bmeta.update(meta or {})
    qpath = bdir / "questions.json"
    if qpath.is_file():
        # pre-flattened с реальными verdict'ами из валидации —
        # не пересчитываем admission (prepared assets недоступны)
        questions = json.loads(qpath.read_text(encoding="utf-8"))
        playable = sum(1 for q in questions
                       if (q.get("admission") or {}).get("playable"))
        unsupported = len(questions) - playable
    else:
        questions = QL.flatten_ir_questions(ir)
        try:
            adm = await _admission(ir, manifest)
        except Exception:  # noqa: BLE001 — degraded verdicts ok
            adm = {"counts": {}, "questions": [], "status": "error"}
        QL.merge_admission(questions, adm)
        counts = (adm.get("counts") or {})
        playable = int(counts.get("playable") or 0)
        unsupported = sum(int(counts.get(s) or 0) for s in (
            "unsupported", "invalid", "runtime_blocked"))
    content_ref = f"ext:{bundle_id}"
    pack = await quiz_review_store.upsert_pack(
        guild_id=guild_id, content_ref=content_ref,
        pack_key=f"bundle:{bundle_id}",
        name=str(bmeta.get("name") or bundle_id),
        author=str(bmeta.get("author") or ""),
        source_url=str(bmeta.get("source_url") or ""),
        source_kind="ext", status="indexed",
        meta={**bmeta, "bundle_id": bundle_id},
        questions_total=len(questions), playable_count=playable,
        unsupported_count=unsupported,
        duplicate_count=int(bmeta.get("dup_playable") or 0),
        rejected_count=int(bmeta.get("invalid") or 0),
        size_bytes=int(bmeta.get("size_bytes") or 0),
        relevance=float(bmeta.get("relevance") or 0.0),
        indexed=True)
    _dup_marks(questions, {})
    try:
        from services.quiz_categories import pack_tags_of as _pt
        _tags = list(_pt(ir) or [])
        _tags += [str(t) for t in (bmeta.get("tags") or [])
                  if str(t).strip()]
    except Exception:
        _tags = []
    _taxonomy_annotate(questions, pack_tags=_tags, pack_meta=bmeta)
    n = await quiz_review_store.replace_questions(
        pack_row_id=int(pack["id"]), guild_id=guild_id,
        content_ref=content_ref, questions=questions)
    return {"pack_row_id": int(pack["id"]), "questions": n,
            "playable": playable, "content_ref": content_ref}


def bundle_media_path(bundle_id: str, storage_path: str) -> Path | None:
    """Resolve media file внутри бандла (safe-rel containment)."""
    if not storage_path:
        return None
    rel = Path(storage_path)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    root = (bundles_root() / bundle_id / "media").resolve()
    cand = (root / rel).resolve()
    try:
        cand.relative_to(root)
    except ValueError:
        return None
    return cand if cand.is_file() else None
