#!/usr/bin/env python3
"""Quiz Time V2 — migrate legacy pack -> PREPARED V2 revision (disk-backed).

В отличие от _canonical_import (все media_files в RAM -> OOM на
больших паках), использует import_siq_v2_file(media_dir=...) —
байты стримятся на volume, затем AssetPipeline.prepare_package
(ffmpeg) -> create_revision с prepared manifest.

Запуск внутри сервиса: python qt2mig.py --pack-id N
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/app")

import config
from services.quiz_time.v2 import assets as A
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import importer as imp
from services.quiz_time.v2.recovery import reimport_revision
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import QuizTimeV2Store


def _jsonable(v):
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if hasattr(v, "value"):
        return v.value
    if dataclasses.is_dataclass(v):
        return _jsonable(dataclasses.asdict(v))
    return v


async def migrate_prepared(pack_id: int, created_by):
    legacy = QuizTimeStore()
    v2 = QuizTimeV2Store()
    pack_row = await legacy.get_pack(pack_id)
    if pack_row is None:
        raise SystemExit(f"pack_not_found:{pack_id}")
    zp = Path(str(pack_row.get("zip_path") or ""))
    if not zp.is_file():
        raise SystemExit(f"archive_missing:{zp}")

    work = Path(tempfile.mkdtemp(prefix=f"qt2mig{pack_id}_",
                                 dir="/data"))
    media_dir = work / "media"
    media_dir.mkdir(parents=True, exist_ok=True)

    # disk-backed import: media -> media_dir/<storage_rel>
    res = await asyncio.to_thread(
        imp.import_siq_v2_file, zp, media_dir, None, None)
    pkg = res.package
    entries = list(res.assets or ())

    asset_store = A.AssetStore(Path(config.DATA_DIR) / "quiz_time_v2")
    pipe = A.AssetPipeline(asset_store)
    prep = await asyncio.to_thread(
        pipe.prepare_package, pkg, entries, media_dir)

    report = res.report
    rep_d = _jsonable(report) if report is not None else {}
    verdicts = rep_d.get("verdicts") if isinstance(rep_d, dict) else None
    if verdicts is None:
        verdicts = getattr(report, "verdicts", None)

    result = await reimport_revision(
        v2, pack_id=pack_id, ir=C.ir_package_to_dict(pkg),
        asset_manifest=[_jsonable(e) for e in prep.entries],
        compat_status=str(rep_d.get("status") or "unsupported"),
        compat_reasons=list(rep_d.get("issues") or []),
        compat_verdicts=_jsonable(verdicts) if verdicts else {},
        source_format=f"siq{pkg.siq_version}",
        source_digest=(pkg.source_digest
                       or hashlib.sha256(zp.read_bytes()).hexdigest()),
        parser_version=getattr(imp, "PARSER_VERSION", "siq-importer/1"),
        created_by=created_by)
    rev = result["revision"]
    from collections import Counter
    return {
        "pack_id": pack_id,
        "created": result["created"],
        "revision_id": rev["id"],
        "revision": rev["revision"],
        "questions": sum(1 for _ in pkg.iter_questions()),
        "asset_status": dict(Counter(
            getattr(e.status, "value", str(e.status))
            for e in prep.entries)),
        "prepare_issues": [str(i)[:160] for i in
                           (getattr(prep, "issues", None) or [])[:10]],
        "workdir": str(work),
    }


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack-id", type=int, required=True)
    ap.add_argument("--created-by", type=int, default=None)
    args = ap.parse_args()
    rep = await migrate_prepared(args.pack_id, args.created_by)
    print(json.dumps(rep, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
