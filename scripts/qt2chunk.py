#!/usr/bin/env python3
"""Chunked V2 asset prepare for one legacy pack (OOM-safe).

Usage: python qt2chunk.py --pack-id 3 --zip <path> --workdir <dir>
       --start N --end M
Appends per-entry results to <workdir>/done.jsonl (key -> prepared entry
dict). Re-runnable: skips keys already in done.jsonl.
"""
import argparse, dataclasses, json, os, shutil, sys, time
import urllib.parse, unicodedata
from pathlib import Path

sys.path.insert(0, "/app")
import config
from services.quiz_time.v2 import importer as imp
from services.quiz_time.v2 import assets as A


def _enum(v):
    return getattr(v, "value", v)


def entry_dict(e):
    d = dataclasses.asdict(e) if dataclasses.is_dataclass(e) else dict(e)
    d["status"] = _enum(d.get("status"))
    d["kind"] = _enum(d.get("kind"))
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--end", type=int, default=10**9)
    a = ap.parse_args()

    work = Path(a.workdir)
    md = work / "media"
    mr = work / "mroot"
    done_path = work / "done.jsonl"
    log = open(work / "chunk.log", "a", buffering=1)

    def L(*x):
        print(*x, file=log, flush=True)

    t = time.time()
    if not md.exists():
        md.mkdir(parents=True)
        res = imp.import_siq_v2_file(a.zip, media_dir=md)
        (work / "ir.json").write_text(json.dumps(
            __import__("services.quiz_time.v2.contracts", fromlist=["x"])
            .ir_package_to_dict(res.package), default=str))
        (work / "report.json").write_text(json.dumps(
            {"status": _enum(res.report.status),
             "issues": [dataclasses.asdict(i) if dataclasses.is_dataclass(i) else i
                        for i in res.report.issues]}, default=str))
        (work / "source_digest").write_text(res.package.source_digest or "")
        L("imported", len(res.assets), "assets", round(time.time() - t, 1))
    else:
        res = imp.import_siq_v2_file(a.zip, media_dir=md)
        L("reimported", len(res.assets), "assets")

    # (re)build mroot links: media_dir/<storage_path> -> mroot/<archive_path>
    if not mr.exists():
        mr.mkdir(parents=True)
        n = 0
        for e in res.assets:
            sp = getattr(e, "storage_path", "") or ""
            src = md / sp
            if not src.is_file():
                continue
            dst = mr / e.archive_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
            n += 1
        L("linked", n)

    done = set()
    if done_path.exists():
        for line in done_path.read_text().splitlines():
            if line.strip():
                done.add(json.loads(line)["key"])
    L("resume_done", len(done))

    store = A.AssetStore(Path(config.DATA_DIR) / "quiz_time_v2")
    pipe = A.AssetPipeline(store)

    idx = -1
    for e in res.assets:
        idx += 1
        if idx < a.start or idx >= a.end:
            continue
        if e.key in done:
            continue
        try:
            r = pipe.prepare_entry(e, mr)
            rec = {"key": e.key, "entry": entry_dict(r)}
        except Exception as ex:  # noqa: BLE001
            rec = {"key": e.key, "entry": None,
                   "error": repr(ex)[:300]}
            L("EXC", idx, e.key[:50], rec["error"])
        with done_path.open("a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        L("entry", idx, getattr(r.status, "value", "?"),
          (getattr(r, "extra", None) or {}).get("reject_reason", ""))
    L("chunk_done", a.start, a.end, round(time.time() - t, 1))


if __name__ == "__main__":
    main()
