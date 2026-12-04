#!/usr/bin/env python3
"""Quiz Time V2 — migrate legacy pack -> PREPARED V2 revision.

Канонический путь §5.1/контракт: import -> AssetPipeline.prepare
(ffmpeg) -> create_revision с prepared manifest. В отличие от
``quiz_time_v2_migrate.py`` (unprepared manifest — media-вопросы
будут asset_not_ready в runtime), здесь revision создаётся сразу
с prepared_path/storage_path/status=STORED — resolver в игре
сразу отдаёт файлы из AssetStore (config.DATA_DIR/quiz_time_v2).

Запускать ВНУТРИ сервиса (DATABASE_URL приватный), например:
    railway ssh --service tournament-draft-bot-bot \
        -- python scripts/quiz_time_v2_prepare_migrate.py --pack-id 1

Повторный запуск идемпотентен (тот же digest+parser_version ->
created=False, существующая ревизия не перезаписывается).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.recovery import (
    _canonical_import, _canonical_importer_available, reimport_revision)
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import QuizTimeV2Store


def _jsonable(v):
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if hasattr(v, "value"):
        return v.value
    if hasattr(v, "__dataclass_fields__"):
        import dataclasses
        return _jsonable(dataclasses.asdict(v))
    return v


async def _write_media(media_files: dict, media_root: Path,
                       entries) -> int:
    """Разложить blob'ы по archive_path (zip-internal rel-пути)."""
    import urllib.parse as up
    by_storage = dict(media_files)
    written = 0
    wanted = {e.archive_path or e.source_ref: e for e in entries}
    for rel in wanted:
        data = by_storage.get(rel)
        if data is None:
            dec = up.unquote(str(rel))
            data = by_storage.get(dec) or next(
                (d for a, d in by_storage.items()
                 if a.endswith("/" + dec)
                 or a.endswith("/" + str(rel))), None)
        if data is None:
            continue
        dest = media_root / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            written += 1
        except OSError:
            continue
    return written


async def migrate_prepared(pack_id: int, *, asset_root,
                           created_by: int | None) -> dict:
    legacy = QuizTimeStore()
    v2 = QuizTimeV2Store()
    pack_row = await legacy.get_pack(pack_id)
    if pack_row is None:
        raise SystemExit(f"pack_not_found:{pack_id}")
    zp = Path(str(pack_row.get("zip_path") or ""))
    if not zp.is_file():
        raise SystemExit(f"archive_missing:{zp}")
    if not _canonical_importer_available():
        raise SystemExit("canonical importer unavailable")

    imported = await asyncio.to_thread(_canonical_import, zp)

    # media_root: временный staging внутри asset_root/pack_id —
    # исходные байлы; prepared-файлы уходят в AssetStore
    # (config.DATA_DIR/quiz_time_v2 — тот же, что у host).
    import tempfile
    media_root = Path(asset_root) / f"pack_{pack_id}"
    media_root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="qt2prep_", dir=str(media_root)))
    entries = [C.AssetManifestEntry.from_dict(a)
               for a in (imported.get("asset_manifest") or [])]
    n_written = await _write_media(
        dict(imported.get("media_files") or {}), tmp, entries)

    from services.quiz_time.v2 import assets as A
    asset_store_root = Path(config.DATA_DIR) / "quiz_time_v2"
    store = A.AssetStore(asset_store_root)
    pipe = A.AssetPipeline(store)
    pkg = C.ir_package_from_dict(imported["ir"])
    prep = await asyncio.to_thread(
        pipe.prepare_package, pkg, entries, tmp)

    manifest = [_jsonable(e) for e in prep.entries]
    result = await reimport_revision(
        v2, pack_id=pack_id, ir=imported["ir"],
        asset_manifest=manifest,
        compat_status=imported["compat_status"],
        compat_reasons=imported.get("compat_reasons"),
        compat_verdicts=imported.get("compat_verdicts"),
        source_format=imported["source_format"],
        source_digest=imported["source_digest"],
        parser_version=imported["parser_version"],
        created_by=created_by)
    rev = result["revision"]
    from collections import Counter
    statuses = Counter(
        getattr(e.status, "value", str(e.status))
        for e in prep.entries)
    return {
        "pack_id": pack_id,
        "created": result["created"],
        "revision_id": rev["id"],
        "revision": rev["revision"],
        "media_written": n_written,
        "asset_status": dict(statuses),
        "prepare_issues": [str(i)[:160] for i in
                           (getattr(prep, "issues", None) or [])[:10]],
    }


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pack-id", type=int, required=True)
    ap.add_argument("--asset-root", default=None,
                    help="staging root для media blobs "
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
