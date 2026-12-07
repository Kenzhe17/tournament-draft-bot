#!/usr/bin/env python3
"""Offline review-bundle builder for newly discovered .siq packs.

Runs the SAME pipeline production uses, minus the DB:

    import_siq_v2_file -> AssetPipeline.prepare_package
    -> admission_report (canonical playable verdicts, WM-2 contract)
    -> data/quiz_review_bundles/<bundle_id>/{ir,manifest,meta,questions}.json
       + media/ (originals) + qt2store/ (prepared assets)

Bundles are then picked up by the local Review Center via
``services.quiz_review_index.index_bundle`` — no production import.

Usage:
    python scripts/qt3_build_review_bundles.py \
        --packs-dir ../qt3-vote/data/qt3_content_discovery/packs \
        [--only sib_24071,fp_13691] [--skip-existing]
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.quiz_time.v2 import assets as A
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import importer as imp
from services.quiz_time.v2 import preflight as PF
from services.quiz_time.v2.importer import SiqV2ImportError

BUNDLES = Path("data/quiz_review_bundles")


def _jsonable(v):
    import dataclasses
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return {f.name: _jsonable(getattr(v, f.name))
                for f in dataclasses.fields(v)}
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    ev = getattr(v, "value", v)
    if isinstance(ev, (str, int, float, bool)) or ev is None:
        return ev
    return str(ev)


async def build_one(siq: Path, *, skip_existing: bool) -> dict:
    bundle_id = siq.stem
    bdir = BUNDLES / bundle_id
    if skip_existing and (bdir / "ir.json").is_file():
        return {"file": siq.name, "status": "skipped_existing"}
    t0 = time.time()
    media_dir = bdir / "media"
    store_root = bdir / "qt2store"
    try:
        res = await asyncio.to_thread(
            imp.import_siq_v2_file, siq, media_dir=media_dir)
    except SiqV2ImportError as e:
        return {"file": siq.name, "status": "import_failed",
                "reason": str(e)[:200]}
    pkg = res.package
    entries = list(res.assets or ())
    store = A.AssetStore(store_root)
    pipe = A.AssetPipeline(store)
    prep = await asyncio.to_thread(
        pipe.prepare_package, pkg, entries, media_dir)

    manifest = [_jsonable(e) for e in prep.entries]
    manifest += A.composition_manifest_entries(
        prep.compositions or {}, prep.composition_groups or {})
    ir_dict = C.ir_package_to_dict(pkg)

    # Canonical admission — same gate the runtime selection uses.
    manifest_entries = [C.AssetManifestEntry.from_dict(a)
                        for a in manifest]
    adm = await asyncio.to_thread(
        PF.admission_report, pkg, manifest_entries,
        prepared_dir=store.prepared_dir)
    import services.quiz_library as QL
    questions = QL.flatten_ir_questions(ir_dict)
    QL.merge_admission(questions, adm.to_dict())

    adm_d = adm.to_dict()
    counts = adm_d.get("counts") or {}
    meta = {
        "name": getattr(pkg, "name", "") or siq.stem,
        "author": getattr(pkg, "author", "") or "",
        "source_url": "",
        "source_kind": "discovery",
        "discovery_file": siq.name,
        "zip_sha256": hashlib.sha256(siq.read_bytes()).hexdigest(),
        "size_bytes": siq.stat().st_size,
        "questions_total": len(questions),
        "playable": int(counts.get("playable") or 0),
        "unsupported": sum(int(counts.get(s) or 0) for s in (
            "unsupported", "invalid", "runtime_blocked", "pending")),
        "admission_status": str(adm_d.get("status") or ""),
        "reason_counts": adm_d.get("reason_counts") or {},
        "compat_status": str(getattr(res.report.status, "value",
                                     res.report.status))
        if res.report is not None else "",
        "prepare_issues": list(prep.issues or ()),
    }
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / "ir.json").write_text(
        json.dumps(ir_dict, ensure_ascii=False), encoding="utf-8")
    (bdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (bdir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1),
        encoding="utf-8")
    (bdir / "questions.json").write_text(
        json.dumps(questions, ensure_ascii=False), encoding="utf-8")
    return {"file": siq.name, "status": "built",
            "bundle": bundle_id, "questions": len(questions),
            "playable": meta["playable"],
            "seconds": round(time.time() - t0, 1)}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--packs-dir", required=True)
    ap.add_argument("--only", default="",
                    help="comma-separated file stems")
    ap.add_argument("--skip-existing", action="store_true")
    args = ap.parse_args()

    packs_dir = Path(args.packs_dir)
    files = sorted(packs_dir.glob("*.siq"))
    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        files = [f for f in files if f.stem in wanted]
    print(f"building {len(files)} bundles -> {BUNDLES}")
    results = []
    for i, f in enumerate(files, 1):
        r = await build_one(f, skip_existing=args.skip_existing)
        results.append(r)
        print(f"[{i}/{len(files)}] {r}", flush=True)
    ok = sum(1 for r in results if r.get("status") == "built")
    print(f"done: built={ok} total={len(results)}")
    (BUNDLES / "_discovery_build.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
