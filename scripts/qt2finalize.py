#!/usr/bin/env python3
"""Finalize V2 revision from chunked prepare results (done.jsonl)."""
import argparse, dataclasses, hashlib, json, sys
from pathlib import Path

sys.path.insert(0, "/app")
import config
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import importer as imp
from services.quiz_time.v2.recovery import reimport_revision
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import QuizTimeV2Store


def _j(v):
    if isinstance(v, dict):
        return {str(k): _j(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_j(x) for x in v]
    if dataclasses.is_dataclass(v):
        return _j(dataclasses.asdict(v))
    if hasattr(v, "value"):
        return v.value
    return v


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack-id", type=int, required=True)
    ap.add_argument("--zip", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--created-by", type=int, default=None)
    a = ap.parse_args()

    work = Path(a.workdir)
    res = imp.import_siq_v2_file(a.zip, media_dir=work / "media_f")
    pkg = res.package

    manifest = []
    skipped = 0
    for line in (work / "done.jsonl").read_text().splitlines():
        rec = json.loads(line)
        e = rec.get("entry")
        if e is None:
            skipped += 1
            continue
        manifest.append(e)
    print("manifest entries:", len(manifest), "skipped:", skipped)

    report = res.report
    rep = _j(report) if report is not None else {}
    verdicts = rep.get("verdicts") if isinstance(rep, dict) else None
    if verdicts is None:
        verdicts = getattr(report, "verdicts", None)

    v2 = QuizTimeV2Store()
    result = await reimport_revision(
        v2, pack_id=a.pack_id, ir=C.ir_package_to_dict(pkg),
        asset_manifest=manifest,
        compat_status=str(rep.get("status") or "unsupported"),
        compat_reasons=list(rep.get("issues") or []),
        compat_verdicts=_j(verdicts) if verdicts else {},
        source_format=f"siq{pkg.siq_version}",
        source_digest=(pkg.source_digest
                       or hashlib.sha256(Path(a.zip).read_bytes()).hexdigest()),
        parser_version="siq-importer/1",
        created_by=a.created_by)
    rev = result["revision"]
    from collections import Counter
    st = Counter(e.get("status") for e in manifest)
    print(json.dumps({
        "pack_id": a.pack_id, "created": result["created"],
        "revision_id": rev["id"], "revision": rev["revision"],
        "questions": sum(1 for _ in pkg.iter_questions()),
        "asset_status": dict(st),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
