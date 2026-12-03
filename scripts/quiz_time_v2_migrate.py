#!/usr/bin/env python3
"""Quiz Time V2 — миграция legacy quiz_packs в V2-ревизии.

Читает ``quiz_packs`` из PostgreSQL (DATABASE_URL), находит локальный
.siq-архив по ``zip_path`` и создаёт immutable V2-ревизию через
``services.quiz_time.v2.recovery.migrate_pack_archive``. Файл
загружать повторно НЕ нужно; оригинал и media не изменяются;
legacy ``quiz_questions`` сохраняются.

Использование:
    python scripts/quiz_time_v2_migrate.py --pack-id 1
    python scripts/quiz_time_v2_migrate.py --all
    python scripts/quiz_time_v2_migrate.py --pack-id 1 --created-by 123
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.quiz_time.siq import SiqImportError
from services.quiz_time.v2.recovery import migrate_pack_archive
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import QuizTimeV2Store


async def _migrate_one(legacy, v2, pack_id: int,
                       created_by: int | None, asset_root) -> dict:
    return await migrate_pack_archive(
        legacy, v2, pack_id=pack_id, created_by=created_by,
        asset_root=asset_root)


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pack-id", type=int, default=None,
                    help="мигрировать конкретный quiz_packs.id")
    ap.add_argument("--all", action="store_true",
                    help="мигрировать все пакеты (включая archived)")
    ap.add_argument("--created-by", type=int, default=None,
                    help="user id для created_by ревизии")
    ap.add_argument("--asset-root", default=None,
                    help="staging-каталог для media_files canonical "
                         "импорта (default: байты отбрасываются, "
                         "воспроизводимы из .siq)")
    args = ap.parse_args()
    if not args.all and args.pack_id is None:
        ap.error("укажите --pack-id N или --all")

    legacy = QuizTimeStore()
    v2 = QuizTimeV2Store()
    results = []
    if args.all:
        packs = await legacy.list_packs(include_archived=True)
        pack_ids = [int(p["id"]) for p in packs]
    else:
        pack_ids = [args.pack_id]

    for pid in pack_ids:
        try:
            res = await _migrate_one(legacy, v2, pid, args.created_by,
                                     args.asset_root)
            results.append({"ok": True, **res})
            print(f"[ok] pack {pid}: revision={res['revision']} "
                  f"created={res['created']} "
                  f"questions={res['questions']} assets={res['assets']} "
                  f"compat={res['compat_status']}")
        except SiqImportError as e:
            results.append({"ok": False, "pack_id": pid,
                            "error": str(e)})
            print(f"[fail] pack {pid}: {e}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 — CLI отчёт обо всех
            results.append({"ok": False, "pack_id": pid,
                            "error": f"{type(e).__name__}: {e}"})
            print(f"[fail] pack {pid}: {type(e).__name__}: {e}",
                  file=sys.stderr)

    print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
    return 0 if all(r.get("ok") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
