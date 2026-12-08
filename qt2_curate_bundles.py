"""Build Quiz Review bundles from qt2-curate validation results.

For each validated pack (results.jsonl with per-question verdicts):
re-import the .siq (media_dir=bundle/media -> originals on disk),
dump ir.json + manifest.json + meta.json into
DATA_DIR/quiz_review_bundles/{bundle_id}/.

Admission verdicts are REUSED from results.jsonl (they were computed
with the real prepared-asset pipeline) — no ffmpeg re-run.

Run: DATA_DIR=qt2-review-data python qt2_curate_bundles.py [--only id,id]
"""
import asyncio
import json
import sys
from dataclasses import asdict, is_dataclass
from pathlib import Path

BASE = Path(__file__).parent / "qt2-curate"
SIQ_DIR = BASE / "siq"
RESULTS = BASE / "results.jsonl"


def _jsonable(x):
    if is_dataclass(x):
        return {k: _jsonable(v) for k, v in asdict(x).items()}
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if hasattr(x, "value"):
        return x.value
    return x


def norm_text(s: str) -> str:
    import re
    s = (s or "").casefold()
    s = re.sub(r"[^\w]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


async def build_one(rec: dict, bundle_root: Path,
                    seen_texts: dict[str, int]) -> dict | None:
    pid = rec.get("id")
    siq = SIQ_DIR / f"{pid}.siq"
    if not siq.is_file() or not rec.get("questions"):
        return None
    import config  # noqa: F401
    from services import quiz_library as QL
    from services.quiz_review_index import bundles_root
    from services.quiz_time.v2 import contracts as C
    from services.quiz_time.v2 import importer as imp

    bundle_id = f"sib{pid}"
    bdir = bundles_root() / bundle_id
    (bdir / "media").mkdir(parents=True, exist_ok=True)

    res = imp.import_siq_v2_file(siq, media_dir=bdir / "media",
                                 source_name=siq.name)
    pkg = res.package
    ir = C.ir_package_to_dict(pkg)
    # enum round-trip: ItemKind.X str-enum ломает kind-матчинг в
    # flatten (str(ItemKind.IMAGE) != "image"); JSON dump даёт
    # чистые строки — как в проде (IR всегда идёт через JSON/DB).
    ir = json.loads(json.dumps(ir, ensure_ascii=False))
    (bdir / "ir.json").write_text(
        json.dumps(ir, ensure_ascii=False), encoding="utf-8")

    # manifest: importer AssetManifestEntry (storage_path = rel to
    # bundle/media, files already committed by commit_media)
    entries = []
    asset_map = {}
    for e in (getattr(res, "assets", None) or []):
        d = _jsonable(e)
        entries.append(d)
        key = str(d.get("key") or "")
        sp = str(d.get("storage_path") or "")
        if key and sp:
            asset_map[key] = sp
    (bdir / "manifest.json").write_text(
        json.dumps(entries, ensure_ascii=False), encoding="utf-8")

    questions = QL.flatten_ir_questions(ir)
    # verdicts from validation run
    verdicts = {}
    for q in (rec.get("questions") or []):
        v = q.get("verdict") or {}
        verdicts[str(q.get("key") or "")] = {
            "question_key": str(q.get("key") or ""),
            "playable": bool(v.get("playable")),
            "status": ("playable" if v.get("playable")
                       else "unsupported"),
            "primary_reason": str(v.get("reason") or "")[:300],
            "media_kinds": list(v.get("media_kinds") or []),
        }
    adm = {"questions": list(verdicts.values()), "status": "partial"}
    QL.merge_admission(questions, adm)
    # fallback: questions without verdict -> unknown/not playable
    for q in questions:
        if not q.get("admission") or \
                q["admission"].get("status") == "unknown":
            q["admission"] = {"status": "not_validated",
                              "playable": False,
                              "primary_reason": "no admission verdict"}
    # cross-pack text dedup
    for q in questions:
        k = norm_text(q.get("text") or "")
        if len(k) >= 12:
            q["is_duplicate"] = k in seen_texts
            seen_texts.setdefault(k, 1)
        else:
            q["is_duplicate"] = False
    # flattened questions with REAL admission verdicts — indexer
    # prefers this over recomputing admission without prepared assets
    (bdir / "questions.json").write_text(
        json.dumps(questions, ensure_ascii=False, default=str),
        encoding="utf-8")
    playable = sum(1 for q in questions
                   if (q.get("admission") or {}).get("playable"))
    unsupported = len(questions) - playable
    acc = (rec.get("admission") or {}).get("counts") or {}
    meta = {
        "name": rec.get("name"), "author": rec.get("author"),
        "source_url": rec.get("url"), "dl_url": rec.get("dl_url"),
        "tags": rec.get("tags") or [], "sources": rec.get("sources") or [],
        "fp_id": rec.get("fp_id"), "level": rec.get("level"),
        "levelName": rec.get("levelName"), "plays": rec.get("plays"),
        "primaryTopic": rec.get("primaryTopic"),
        "topicShares": rec.get("topicShares"),
        "contentStat": rec.get("contentStat"),
        "summary": rec.get("summary"), "audience": rec.get("audience"),
        "steam": rec.get("steam"), "score": rec.get("score"),
        "size_bytes": int(rec.get("size_bytes") or 0),
        "zip_sha256": rec.get("zip_sha256"),
        "questions_total": len(questions),
        "playable": playable, "unsupported": unsupported,
        "invalid": int(acc.get("invalid") or 0),
        "dup_playable": sum(1 for q in questions
                            if q.get("is_duplicate")
                            and (q.get("admission") or {}).get("playable")),
        "admission_status": (rec.get("admission") or {}).get("status"),
        "reason_counts": (rec.get("admission") or {})
        .get("reason_counts") or {},
        "asset_map": asset_map,
        "bundle_id": bundle_id,
    }
    (bdir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return {"bundle_id": bundle_id, "questions": len(questions),
            "playable": playable, "dir": str(bdir)}


async def main() -> int:
    only = None
    if "--only" in sys.argv:
        i = sys.argv.index("--only")
        only = {int(x) for x in sys.argv[i + 1].split(",")}
    recs = []
    for line in RESULTS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        if r.get("questions") and not r.get("error"):
            recs.append(r)
    # dedup by id (results.jsonl may have retries)
    seen = {}
    for r in recs:
        seen[int(r["id"])] = r
    recs = [seen[k] for k in sorted(seen)]
    if only is not None:
        recs = [r for r in recs if int(r["id"]) in only]
    print(f"bundles to build: {len(recs)}")
    from services.quiz_review_index import bundles_root
    bundles_root().mkdir(parents=True, exist_ok=True)
    seen_texts: dict[str, int] = {}
    ok = fail = 0
    for i, rec in enumerate(recs):
        try:
            r = await build_one(rec, bundles_root(), seen_texts)
            ok += 1
            if r:
                print(f"[{i+1}/{len(recs)}] {r['bundle_id']}: "
                      f"{r['questions']}q {r['playable']} playable")
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"[{i+1}/{len(recs)}] id={rec.get('id')} FAIL "
                  f"{type(e).__name__}: {e}")
    print(f"done ok={ok} fail={fail} root={bundles_root()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
