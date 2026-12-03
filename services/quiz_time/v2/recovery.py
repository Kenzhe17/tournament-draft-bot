"""Quiz Time V2 — reimport & recovery orchestration (Agent 06).

Слой между legacy ``SiqPack`` (services/quiz_time/siq.py) и
``QuizTimeV2Store``: детерминированный SiqPack → PackageIR/asset
manifest/compat adapter миграционного качества + оркестрация
``create_revision`` с идемпотентностью и без разрушения истории.

Это НЕ importer Agent 01: adapter заведомо консервативный — вопрос
становится playable только если siq.py уже пометил его active; весь
неразобранный контент уходит в ``extra``/``diagnostics`` без выдумывания
семантики. Когда importer Agent 01 даст более богатый IR, повторный
import того же ``source_digest`` создаст новую ревизию через другой
``parser_version`` — прежняя ревизия и её playback/journal
сохраняются.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from services.quiz_time.siq import SiqImportError, SiqPack, import_siq_file

_SCHEMA_VERSION = "quiz-time-v2.ir/1"

_KIND_MAP = {
    "image": "image",
    "audio": "audio",
    "video": "video",
    "html": "html",
}


def _package_key(pack: SiqPack) -> str:
    """Стабильный package_key: @id пакета, иначе sha256 архива."""
    pid = (pack.package_id or "").strip()
    if pid:
        return pid
    return f"sha256:{pack.zip_sha256}"


def _src_ref(raw: dict[str, Any], kind: str) -> dict[str, Any]:
    """SiqPack authors/sources → SourceRef dict (linked-ref семантика
    сохраняется в ``raw``/``unresolved``/``resolved``)."""
    raw_str = str(raw.get("raw") or "")
    ref_id = str(raw.get("id") or raw.get("ref") or "")
    out = {
        "kind": kind,
        "raw": raw_str or json.dumps(raw, ensure_ascii=False),
        "ref_id": ref_id,
        "spec": str(raw.get("spec") or ""),
        "resolved": {k: v for k, v in raw.items()
                     if k not in ("raw", "id", "ref", "spec")},
        "unresolved": bool(raw.get("unresolved")),
    }
    return out


def _question_ir(pack_key: str, q: Any, media_keys: list[str],
                 source_format: str) -> dict[str, Any]:
    """SiqQuestion → QuestionIR dict (migration-grade).

    PUBLIC-фаза QUESTION содержит только текст вопроса и media items;
    правильные ответы — в серверном ``answer.aliases``, showman-комменты
    — в ``showman_comments`` (не в phases → RenderPlan leak-free по
    построению). Неразобранное (wrong_answers, siq-специфика) — в
    ``extra`` без интерпретации.
    """
    question_key = f"{pack_key}#{q.ordinal}"
    items: list[dict[str, Any]] = []
    if q.text:
        items.append({"kind": "text", "value": q.text,
                      "placement": "screen", "wait_for_finish": True})
    for i, mk in enumerate(media_keys):
        m = q.media[i] if i < len(q.media) else None
        kind = _KIND_MAP.get(getattr(m, "kind", "image"), "image")
        items.append({
            "kind": kind,
            "value": (getattr(m, "original_name", "")
                      or getattr(m, "relative_path", "") or ""),
            "asset_key": mk,
            "placement": "screen",
            "wait_for_finish": True,
        })
    phases = [{"kind": "question", "items": items}]
    return {
        "question_key": question_key,
        "ordinal": int(q.ordinal),
        "fingerprint": q.fingerprint or "",
        "source_format": source_format,
        "question_type": q.question_type or "",
        "round_name": q.round_name or "",
        "theme_name": q.theme_name or "",
        "phases": phases,
        "answer": {"kind": "aliases",
                   "aliases": list(q.right_answers or []),
                   "case_sensitive": False},
        "cost": q.cost,
        "comments": q.comments or "",
        "showman_comments": q.showman_comments or "",
        "sources": [_src_ref(s, "source") for s in (q.sources or [])],
        "media_asset_keys": list(media_keys),
        "status": q.status or "active",
        "exclude_reason": q.exclude_reason,
        "diagnostics": ([q.exclude_reason] if q.exclude_reason else []),
        "extra": {
            "migration": "qt2-agent06-siq-adapter",
            "wrong_answers": list(q.wrong_answers or []),
            "siq_cost": q.cost,
        },
    }


def siq_pack_to_ir(
    pack: SiqPack, *, media_root: str | Path | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """SiqPack → (PackageIR dict, asset manifest, compat report dict).

    Детерминировано: одинаковый SiqPack → одинаковый IR → одинаковый
    ``parser_version`` → идемпотентный reimport.

    ``media_root`` — существующий media_dir legacy-пакета: manifest
    entries получают status 'stored', если файл реально лежит на диске
    (архив и media НЕ перезаписываются — только читается).
    """
    pack_key = _package_key(pack)
    root = Path(media_root) if media_root else None

    manifest: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    active = 0
    # (round_name, theme_name, QuestionIR-dict) в исходном порядке.
    flat: list[tuple[str, str, dict[str, Any]]] = []
    for q in pack.questions:
        question_key = f"{pack_key}#{q.ordinal}"
        media_keys: list[str] = []
        for i, m in enumerate(q.media or []):
            akey = f"{question_key}/media/{i}"
            media_keys.append(akey)
            kind = _KIND_MAP.get(getattr(m, "kind", "image"), "image")
            rel = getattr(m, "relative_path", "") or ""
            if getattr(m, "external_url", None):
                # Внешние ссылки из пакетов НЕ скачиваются — rejected.
                status = "rejected"
                storage_path = ""
            elif rel:
                exists = bool(root and rel and (root / rel).is_file())
                status = "stored" if exists else "missing"
                storage_path = rel
            else:
                status = "missing"
                storage_path = ""
            manifest.append({
                "key": akey,
                "kind": kind,
                "source_ref": (getattr(m, "external_url", "")
                               or getattr(m, "original_name", "")
                               or rel),
                "archive_path": rel,
                "storage_path": storage_path,
                "mime": getattr(m, "mime", "") or "",
                "size": int(getattr(m, "size", 0) or 0),
                "sha256": getattr(m, "sha256", "") or "",
                "status": status,
            })
        src_fmt = f"siq{pack.version}"
        ir_q = _question_ir(pack_key, q, media_keys, src_fmt)
        if (q.status or "active") == "active":
            active += 1
        else:
            issues.append({
                "code": q.exclude_reason or "excluded",
                "severity": "warning",
                "detail": (q.exclude_reason or "question excluded "
                           "by siq parser"),
                "question_key": question_key,
            })
        flat.append(((q.round_name or "").strip() or "round",
                     (q.theme_name or "").strip() or "theme",
                     ir_q))

    total = len(pack.questions)
    if total == 0:
        compat_status = "unsupported"
        issues.insert(0, {"code": "empty_package", "severity": "error",
                          "detail": "no questions", "question_key": ""})
    elif active == total:
        compat_status = "supported"
    else:
        compat_status = "partial"

    # Иерархия round → theme → questions в порядке первого появления.
    ir_rounds: list[dict[str, Any]] = []
    round_buckets: dict[str, dict[str, Any]] = {}
    for rname, tname, ir_q in flat:
        rb = round_buckets.get(rname)
        if rb is None:
            rjson = {"round_key": f"{pack_key}/round/{len(ir_rounds)}",
                     "name": rname, "themes": []}
            ir_rounds.append(rjson)
            rb = {"json": rjson, "themes": {}}
            round_buckets[rname] = rb
        tjson = rb["themes"].get(tname)
        if tjson is None:
            tjson = {
                "theme_key": (f"{rb['json']['round_key']}"
                              f"/theme/{len(rb['json']['themes'])}"),
                "name": tname, "questions": []}
            rb["json"]["themes"].append(tjson)
            rb["themes"][tname] = tjson
        tjson["questions"].append(ir_q)

    ir = {
        "package_key": pack_key,
        "name": pack.name or "",
        "siq_version": int(pack.version or 5),
        "language": pack.language or "",
        "difficulty": pack.difficulty,
        "publisher": pack.publisher or "",
        "restriction": pack.restriction or "",
        "date": pack.date or "",
        "authors": [_src_ref(a, "author") for a in (pack.authors or [])],
        "sources": [_src_ref(s, "source") for s in (pack.sources or [])],
        "comments": pack.comments or "",
        "tags": list(pack.tags or []),
        "rounds": ir_rounds,
        "warnings": list(pack.warnings or []),
        "source_digest": pack.zip_sha256 or "",
        "extra": {"migration": "qt2-agent06-siq-adapter"},
    }
    compat = {"status": compat_status, "issues": issues}
    return ir, manifest, compat


async def reimport_revision(
    v2store: Any, *, pack_id: int, ir: dict[str, Any],
    asset_manifest: list[dict[str, Any]] | None = None,
    compat_status: str = "unsupported",
    compat_reasons: list[dict[str, Any]] | None = None,
    source_format: str = "siq5",
    source_digest: str = "",
    parser_version: str = "qt2-agent06-siq-adapter/1",
    ir_schema_version: str = _SCHEMA_VERSION,
    created_by: int | None = None,
) -> dict[str, Any]:
    """Idempotent reimport: та же (digest, parser_version) →
    существующая ревизия; исправленный parser (новый
    parser_version) для того же digest → новая immutable ревизия."""
    return await v2store.create_revision(
        pack_id=pack_id, ir=ir, asset_manifest=asset_manifest,
        compat_status=compat_status, compat_reasons=compat_reasons,
        source_format=source_format, source_digest=source_digest,
        parser_version=parser_version,
        ir_schema_version=ir_schema_version, created_by=created_by)


async def migrate_pack_archive(
    legacy_store: Any, v2store: Any, *, pack_id: int,
    created_by: int | None = None,
    media_dir: str | Path | None = None,
    max_archive_bytes: int | None = None,
) -> dict[str, Any]:
    """Мигрировать legacy pack #N в V2-ревизию из его локального
    .siq-архива — владельцу НЕ нужно загружать файл повторно.

    - Оригинальный .siq и существующие media НЕ изменяются и не
      удаляются: архив только читается, manifest сверяется с
      ``quiz_packs.media_dir`` на диске (status stored/missing).
    - Legacy ``quiz_questions`` не трогаются — Quiz Time 1.0 продолжает
      работать.
    - Повторный запуск идемпотентен (тот же digest+parser_version →
      created=False); reimport после исправления parser'а — с новым
      ``parser_version`` → новая ревизия без потери истории.
    - ``media_dir`` — опциональный каталог для потоковой распаковки
      медиа (по умолчанию байты держатся в памяти; для крупных
      пакетов передавайте существующий media_dir пакета — siq.py
      перезапишет идентичные файлы теми же байтами).
    """
    pack_row = await legacy_store.get_pack(pack_id)
    if pack_row is None:
        raise SiqImportError(f"pack_not_found:{pack_id}")
    zip_path = str(pack_row.get("zip_path") or "")
    if not zip_path or not Path(zip_path).is_file():
        raise SiqImportError(
            f"archive_missing:{pack_id}:{zip_path or '<empty>'}")
    siq_pack = import_siq_file(
        zip_path, media_dir=media_dir,
        max_archive_bytes=max_archive_bytes)
    media_root = pack_row.get("media_dir") or None
    ir, manifest, compat = siq_pack_to_ir(siq_pack, media_root=media_root)
    result = await reimport_revision(
        v2store, pack_id=pack_id, ir=ir, asset_manifest=manifest,
        compat_status=compat["status"],
        compat_reasons=compat["issues"],
        source_format=f"siq{siq_pack.version}",
        source_digest=siq_pack.zip_sha256,
        created_by=created_by)
    rev = result["revision"]
    return {
        "pack_id": pack_id,
        "pack_name": pack_row.get("name") or siq_pack.name,
        "created": result["created"],
        "revision_id": rev["id"],
        "revision": rev["revision"],
        "source_digest": siq_pack.zip_sha256,
        "questions": len(list(_iter_questions(ir))),
        "assets": len(manifest),
        "compat_status": compat["status"],
    }


def _iter_questions(ir: dict[str, Any]):
    for r in ir.get("rounds") or []:
        for t in r.get("themes") or []:
            yield from t.get("questions") or []
