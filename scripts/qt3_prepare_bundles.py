#!/usr/bin/env python3
"""Prepare qt2store assets for review bundles that only have
ir/manifest/meta/questions + media (no prepared store).

Runs the SAME offline pipeline production uses, minus DB and minus
the .siq import (IR is already canonical in ``ir.json``)::

    ir_package_from_dict -> AssetPipeline.prepare_package
    -> admission_report (canonical playable verdicts)
    -> rewrite manifest.json (prepared entries + compositions),
       questions.json (fresh admission), meta.json (playable counts)

After this, every bundle dir is consumable by
``scripts/qt3_selective_import.py`` (offline prepared assets only —
no ffmpeg ever runs in production).

Usage:
    python scripts/qt3_prepare_bundles.py [--only a,b] [--skip-existing]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import services.quiz_library as QL
from services.quiz_time.v2 import assets as A
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import preflight as PF

BUNDLES = Path("data/quiz_review_bundles")
REQUIRED = ("ir.json", "manifest.json", "meta.json", "questions.json")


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


def _needs_prepare(bdir: Path) -> bool:
    prepared = bdir / "qt2store" / "prepared"
    return not prepared.is_dir() or not any(prepared.iterdir())


async def prepare_one(bdir: Path) -> dict:
    t0 = time.time()
    ir_dict = json.loads((bdir / "ir.json").read_text(encoding="utf-8"))
    manifest = json.loads(
        (bdir / "manifest.json").read_text(encoding="utf-8"))
    meta = json.loads((bdir / "meta.json").read_text(encoding="utf-8"))

    pkg = C.ir_package_from_dict(ir_dict)
    entries = [C.AssetManifestEntry.from_dict(e) for e in manifest]
    store = A.AssetStore(bdir / "qt2store")
    pipe = A.AssetPipeline(store)
    prep = await asyncio.to_thread(
        pipe.prepare_package, pkg, entries, bdir / "media")

    manifest_out = [_jsonable(e) for e in prep.entries]
    manifest_out += A.composition_manifest_entries(
        prep.compositions or {}, prep.composition_groups or {})
    (bdir / "manifest.json").write_text(
        json.dumps(manifest_out, ensure_ascii=False), encoding="utf-8")

    # Canonical admission against the REAL prepared store —
    # media questions previously unverifiable now get true verdicts.
    manifest_entries = [C.AssetManifestEntry.from_dict(a)
                        for a in manifest_out]
    adm = await asyncio.to_thread(
        PF.admission_report, pkg, manifest_entries,
        prepared_dir=store.prepared_dir)
    flat = QL.flatten_ir_questions(ir_dict)
    QL.merge_admission(flat, adm.to_dict())
    (bdir / "questions.json").write_text(
        json.dumps(flat, ensure_ascii=False), encoding="utf-8")

    adm_d = adm.to_dict()
    counts = adm_d.get("counts") or {}
    meta["playable"] = int(counts.get("playable") or 0)
    meta["admission_status"] = str(adm_d.get("status") or "")
    meta["reason_counts"] = adm_d.get("reason_counts") or {}
    meta["prepare_issues"] = list(prep.issues or ())
    (bdir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return {"bundle": bdir.name, "status": "prepared",
            "questions": len(flat), "playable": meta["playable"],
            "seconds": round(time.time() - t0, 1)}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--skip-existing", action="store_true")
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",") if s.strip()}

    dirs = []
    for d in sorted(BUNDLES.iterdir()):
        if not d.is_dir() or not all((d / f).is_file()
                                     for f in REQUIRED):
            continue
        if only and d.name not in only:
            continue
        if args.skip_existing and not _needs_prepare(d):
            continue
        dirs.append(d)

    print(f"{len(dirs)} bundles to prepare", flush=True)
    ok = fail = 0
    for d in dirs:
        try:
            rec = await prepare_one(d)
            ok += 1
            print(f"  {rec['bundle']}: playable={rec['playable']} "
                  f"qs={rec['questions']} {rec['seconds']}s",
                  flush=True)
        except Exception as e:  # noqa: BLE001 — per-bundle isolation
            fail += 1
            print(f"  {d.name}: FAILED {type(e).__name__}: {e}",
                  flush=True)
    print(f"done: {ok} prepared, {fail} failed")
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
