#!/usr/bin/env python3
"""Quiz Time V2 — manual prepared-revision migration.

Runtime path is the durable prepare-job worker in ``cogs/quiz_time.py``;
this script remains for ops/recovery inside the service container:

    python scripts/quiz_time_v2_prepare_migrate.py --pack-id 1

Idempotent: same (source_digest, parser_version) returns the existing
revision instead of duplicating it.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from services.quiz_time.v2.preparation import migrate_prepared


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pack-id", type=int, required=True)
    ap.add_argument("--asset-root", default=None,
                    help="persistent originals root "
                         "(default: <DATA_DIR>/quiz_time_v2_media)")
    ap.add_argument("--created-by", type=int, default=None)
    args = ap.parse_args()
    asset_root = args.asset_root or str(
        Path(config.DATA_DIR) / "quiz_time_v2_media")
    rep = await migrate_prepared(
        args.pack_id, asset_root=asset_root,
        created_by=args.created_by)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
