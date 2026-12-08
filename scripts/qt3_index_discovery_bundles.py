#!/usr/bin/env python3
"""Index discovery-built review bundles into a LOCAL Review Center DB.

 Spins up a throwaway pgserver (same pattern as
 ``qt3_corpus_gate_local.py``), ensures the review-store DDL, and runs
 ``services.quiz_review_index.index_bundle`` for every bundle listed in
 ``data/quiz_review_bundles/_discovery_build.json``. Nothing touches
 production — the pgdata dir is deleted on exit unless ``--keep``.

    python scripts/qt3_index_discovery_bundles.py [--guild-id 0] [--keep]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pgserver

BUNDLES = Path("data/quiz_review_bundles")
PGDATA = Path(".qt3-review-pgdata")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--guild-id", type=int, default=0)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    build_file = BUNDLES / "_discovery_build.json"
    built = [r["bundle"] for r in json.loads(
        build_file.read_text(encoding="utf-8"))
        if r.get("status") == "built"] if build_file.is_file() else []
    if not built:
        print("no built bundles in _discovery_build.json")
        return 2
    print(f"indexing {len(built)} bundles")

    srv = pgserver.get_server(str(PGDATA))
    uri = srv.get_uri()
    pool = await __import__("asyncpg").create_pool(uri, min_size=1,
                                                    max_size=4)
    import storage.db as dbmod
    dbmod.DATABASE_URL = uri
    dbmod._pool = pool

    from services.quiz_review_index import index_bundle
    ok = fail = 0
    for bid in built:
        try:
            r = await index_bundle(guild_id=args.guild_id,
                                   bundle_id=bid)
            print(f"  {bid}: questions={r['questions']} "
                  f"playable={r['playable']}")
            ok += 1
        except Exception as e:  # noqa: BLE001
            print(f"  {bid}: FAIL {type(e).__name__}: {e}")
            fail += 1
    print(f"indexed={ok} failed={fail}")
    await pool.close()
    if not args.keep:
        shutil.rmtree(PGDATA, ignore_errors=True)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
