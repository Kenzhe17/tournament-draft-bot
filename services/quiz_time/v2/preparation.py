"""Quiz Time V2 — durable pack preparation.

Canonical path: legacy ``quiz_packs`` row -> disk-backed SIQ import ->
``AssetPipeline.prepare_package`` (ffmpeg) -> immutable V2 revision ->
admission preflight. Используется фоновым worker'ом cog'а и ручным
``scripts/quiz_time_v2_prepare_migrate.py``; никаких Discord-вызовов.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

import config
from services.quiz_time.v2 import assets as A
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import importer as imp
from services.quiz_time.v2 import preflight as PF
from services.quiz_time.v2.recovery import reimport_revision
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import QuizTimeV2Store

logger = logging.getLogger(__name__)

# Prepared revisions are a distinct parser stage: an existing canonical
# (unprepared) revision for the same digest must not satisfy idempotency —
# otherwise re-preparation would return the old manifest without
# prepared_path/status. Prepared reruns stay idempotent under this key.
# v2: ffmpeg RLIMIT_AS fix — revs prepared under the broken VA cap have
# no composition entries and must not satisfy idempotency.
PREPARED_PARSER_VERSION = "siq-importer/1+prepared/2"


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if hasattr(v, "value"):
        return v.value
    if is_dataclass(v) and not isinstance(v, type):
        return _jsonable(asdict(v))
    return v


def _preflight_summary(pkg: C.PackageIR, manifest: list[C.AssetManifestEntry],
                       revision_id: int,
                       prepared_dir: Any = None) -> dict[str, Any]:
    """Сводный admission-отчёт без per-question payload в job result."""
    adm = PF.admission_report(pkg, manifest, revision_id=revision_id,
                              prepared_dir=prepared_dir)
    data = adm.to_dict()
    return {
        "status": data.get("status"),
        "questions_total": data.get("questions_total"),
        "playable_count": data.get("counts", {}).get(
            PF.AdmissionStatus.PLAYABLE, 0),
        "counts": data.get("counts") or {},
        "reason_counts": data.get("reason_counts") or {},
    }


async def migrate_prepared(
    pack_id: int,
    *,
    asset_root: str | Path,
    created_by: int | None,
    legacy_store: Any | None = None,
    v2store: Any | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Подготовить canonical V2-ревизию для legacy pack.

    Идемпотентно: повторный прогон того же ``(source_digest,
    parser_version)`` возвращает существующую ревизию. Временный
    staging всегда удаляется; prepared-файлы живут в
    ``config.DATA_DIR/quiz_time_v2`` (AssetStore), исходные media —
    в ``asset_root/pack_<id>``.
    """
    legacy = legacy_store or QuizTimeStore()
    v2 = v2store or QuizTimeV2Store()
    pack_row = await legacy.get_pack(pack_id)
    if pack_row is None:
        raise SystemExit(f"pack_not_found:{pack_id}")
    zp = Path(str(pack_row.get("zip_path") or ""))
    if not zp.is_file():
        raise SystemExit(f"archive_missing:{zp}")

    # media_root — persistent originals area (path contract: storage_path
    # originals never deleted). Импортер сам использует уникальный
    # .qt2-staging/<digest> и чистит его при ошибке/cancel; отдельный
    # временный каталог для originals не нужен.
    media_root = Path(asset_root) / f"pack_{pack_id}"
    media_root.mkdir(parents=True, exist_ok=True)
    media_dir = media_root
    asset_store = A.AssetStore(Path(config.DATA_DIR) / "quiz_time_v2")
    pipe = A.AssetPipeline(asset_store)

    res = await asyncio.to_thread(
        imp.import_siq_v2_file, zp, media_dir=media_dir,
        source_name=None)
    pkg = res.package
    entries = list(res.assets or ())
    prep = await asyncio.to_thread(
        pipe.prepare_package, pkg, entries, media_dir,
        cancel=cancel)

    report = res.report
    rep_d = _jsonable(report) if report is not None else {}
    verdicts = (rep_d.get("verdicts")
                if isinstance(rep_d, dict) else None)
    if verdicts is None:
        verdicts = getattr(report, "verdicts", None)
    manifest = [_jsonable(e) for e in prep.entries]
    # Durable compositions: seq/av-скомпонованные файлы уже лежат в
    # prepared/-сторе — сохраняем manifest-записи, чтобы runtime
    # восстановил composition_groups/compositions при старте сессии
    # (live E2E caa66049: без этого Q11 отдавал два image вместо MP4).
    manifest += A.composition_manifest_entries(
        prep.compositions or {}, prep.composition_groups or {})
    result = await reimport_revision(
        v2, pack_id=pack_id, ir=C.ir_package_to_dict(pkg),
        asset_manifest=manifest,
        compat_status=str(rep_d.get("status") or "unsupported"),
        compat_reasons=list(rep_d.get("issues") or []),
        compat_verdicts=_jsonable(verdicts) if verdicts else {},
        source_format=f"siq{pkg.siq_version}",
        source_digest=(pkg.source_digest
                       or hashlib.sha256(zp.read_bytes()).hexdigest()),
        parser_version=PREPARED_PARSER_VERSION,
        created_by=created_by)
    rev = result["revision"]
    manifest_entries = [C.AssetManifestEntry.from_dict(a)
                        for a in (rev.get("asset_manifest") or [])]
    preflight = await asyncio.to_thread(
        _preflight_summary, pkg, manifest_entries,
        int(rev.get("id") or 0), asset_store.prepared_dir)

    statuses = Counter(
        getattr(e.status, "value", str(e.status)) for e in prep.entries)

    # Smart Answers P0 — SHADOW compile: persisted acceptance
    # artifacts only. Consumers (AutoMod/engine/admission) unchanged;
    # any failure is recorded, never fatal (amendment B).
    smart_shadow: dict[str, Any] = {"compiled": 0}
    try:
        from services.quiz_time.v2.smart import compiler as SC
        artifacts, srep = await asyncio.to_thread(
            SC.compile_package, pkg, revision_id=int(rev["id"]))
        inserted = 0
        for qkey, art in artifacts.items():
            ok = await v2.put_acceptance_artifact(
                revision_id=int(rev["id"]), question_key=qkey,
                compiler_fingerprint=art.compiler_fingerprint,
                spec_version=art.spec_version,
                matching_mode=art.matching_mode,
                artifact=art.to_dict())
            inserted += int(bool(ok))
        smart_shadow = {
            "compiled": srep.compiled,
            "questions_total": srep.questions_total,
            "coverage_full": srep.coverage_full,
            "coverage_uncoverable": srep.coverage_uncoverable,
            "coverage_budget_overflow": srep.coverage_budget_overflow,
            "accepted_total": srep.accepted_total,
            "rejected_total": srep.rejected_total,
            "widening_candidates": srep.widening_candidates,
            "playable_legacy": srep.playable_legacy,
            "elapsed_ms": round(srep.elapsed_ms, 2),
            "artifacts_inserted": inserted,
            "issues": [{"question_key": i.question_key, "code": i.code}
                       for i in srep.issues[:20]],
        }
    except Exception as exc:  # noqa: BLE001 — shadow must not fail prep
        logger.info("qt2 smart shadow compile failed rev=%s: %s",
                    rev.get("id"), exc)
        smart_shadow = {"compiled": 0, "error": type(exc).__name__}

    return {
        "smart_shadow": smart_shadow,
        "pack_id": pack_id,
        "pack_name": pack_row.get("name") or "",
        "created": result["created"],
        "revision_id": rev["id"],
        "revision": rev["revision"],
        "questions": sum(1 for _ in pkg.iter_questions()),
        "asset_status": dict(statuses),
        "prepare_issues": [str(i)[:160] for i in
                           (getattr(prep, "issues", None) or [])[:10]],
        "preflight": preflight,
        "compat_status": rev.get("compat_status"),
        "parser_version": PREPARED_PARSER_VERSION,
    }
