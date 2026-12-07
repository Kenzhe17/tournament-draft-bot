#!/usr/bin/env python3
"""Selective V2 import executor for approved review bundles.

Imports owner-approved packs into production Quiz Time V2 — STAGED,
never automatic. One pack at a time through the canonical path:

    quiz_packs row -> services.quiz_time.v2.preparation.migrate_prepared
    -> quiz_v2_revisions (idempotent on source_digest+parser_version)

Safety properties:

- ``--dry-run`` (default ON without ``--apply``): reports per-pack
  verdicts — dedup hits, storage estimate, checksum status — and
  writes NOTHING.
- Deduplication: zip_sha256 against ``quiz_packs`` AND
  ``source_digest`` against ``quiz_v2_revisions`` — already-imported
  content is skipped, never duplicated.
- Storage budgeting: ``--max-total-mib`` caps cumulative NEW media;
  disk-free is checked before every pack.
- Checksums: every source file is sha256-verified; when a review
  bundle exists its ``meta.zip_sha256`` must match the file.
- Idempotency: re-running skips packs whose digest already has a
  revision; per-pack ledger appended to
  ``DATA_DIR/qt3_import_ledger.jsonl``.
- Rollback: ``--rollback-run <run_id>`` deletes revisions + pack rows
  created by that run (newest-first), then marks the ledger entry
  rolled_back. Packs that pre-existed are never touched.

Requires DATABASE_URL (production or staging). Run inside the service
container or with prod env:

    python scripts/qt3_selective_import.py \
        --siq sib_24071.siq sib_25086.siq --apply
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from storage.db import get_pool as _pool
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import QuizTimeV2Store

LEDGER_NAME = "qt3_import_ledger.jsonl"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _ledger_path() -> Path:
    return Path(config.DATA_DIR) / LEDGER_NAME


def _ledger_append(entry: dict) -> None:
    p = _ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _ledger_read() -> list[dict]:
    p = _ledger_path()
    if not p.is_file():
        return []
    return [json.loads(l) for l in
            p.read_text(encoding="utf-8").splitlines() if l.strip()]


async def _existing_digests(v2: QuizTimeV2Store) -> set[str]:
    """source_digest всех существующих ревизий."""
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT DISTINCT source_digest FROM quiz_v2_revisions")
    return {str(r["source_digest"]) for r in rows if r["source_digest"]}


async def _pack_by_sha(legacy: QuizTimeStore, sha: str) -> dict | None:
    pool = await _pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, status, zip_path FROM quiz_packs "
            "WHERE zip_sha256 = $1 ORDER BY id DESC LIMIT 1", sha)
    return dict(row) if row else None


async def _disk_free(path: Path) -> int:
    return int(shutil.disk_usage(path).free)


async def _delete_revision(v2: QuizTimeV2Store, revision_id: int) -> None:
    pool = await _pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM quiz_v2_revisions WHERE id = $1", revision_id)


async def _delete_pack(legacy: QuizTimeStore, pack_id: int) -> None:
    pool = await _pool()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM quiz_packs WHERE id = $1", pack_id)


async def cmd_rollback(run_id: str) -> int:
    entries = [e for e in _ledger_read()
               if e.get("run_id") == run_id
               and e.get("status") == "imported"]
    if not entries:
        print(f"no imported entries for run {run_id}")
        return 1
    v2, legacy = QuizTimeV2Store(), QuizTimeStore()
    for e in reversed(entries):
        for rev_id in e.get("revision_ids", []):
            try:
                await _delete_revision(v2, int(rev_id))
                print(f"  deleted revision {rev_id} ({e['file']})")
            except Exception as ex:  # noqa: BLE001
                print(f"  revision {rev_id} delete failed: {ex}")
        if e.get("created_pack_id"):
            try:
                await _delete_pack(legacy, int(e["created_pack_id"]))
                print(f"  deleted pack {e['created_pack_id']} "
                      f"({e['file']})")
            except Exception as ex:  # noqa: BLE001
                print(f"  pack delete failed: {ex}")
        e["status"] = "rolled_back"
    # rewrite ledger with rolled_back markers
    seen = {(e.get("run_id"), e.get("file"), e.get("ts"))
            for e in entries}
    rest = [e for e in _ledger_read()
            if (e.get("run_id"), e.get("file"), e.get("ts")) not in seen]
    _ledger_path().write_text(
        "\n".join(json.dumps(e, ensure_ascii=False)
                  for e in rest + entries) + "\n",
        encoding="utf-8")
    print(f"rollback complete for run {run_id} "
          f"({len(entries)} packs)")
    return 0


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="*", help=".siq filenames")
    ap.add_argument("--siq-dir", default="",
                    help="directory with .siq files "
                         "(default: cwd)")
    ap.add_argument("--apply", action="store_true",
                    help="actually import (default: dry-run)")
    ap.add_argument("--max-total-mib", type=int, default=4096,
                    help="cap on cumulative new pack bytes")
    ap.add_argument("--min-free-gib", type=int, default=10,
                    help="abort if disk free drops below this")
    ap.add_argument("--rollback-run", default="",
                    help="rollback a previous run_id and exit")
    args = ap.parse_args()

    if args.rollback_run:
        return await cmd_rollback(args.rollback_run)
    if not args.files:
        ap.error("no .siq files given")

    siq_dir = Path(args.siq_dir) if args.siq_dir else Path.cwd()
    legacy, v2 = QuizTimeStore(), QuizTimeV2Store()
    existing_rev = await _existing_digests(v2)
    run_id = uuid.uuid4().hex[:12]
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    total_bytes = 0
    results = []
    for name in args.files:
        f = siq_dir / name
        rec = {"run_id": run_id, "ts": ts, "file": name,
               "status": "dry_run"}
        if not f.is_file():
            rec["status"] = "missing"
            results.append(rec)
            continue
        digest = _sha256(f)
        rec["sha256"] = digest
        rec["size_bytes"] = f.stat().st_size
        # --- checksums vs review bundle meta (if present)
        bmeta = Path("data/quiz_review_bundles") / f.stem / "meta.json"
        if bmeta.is_file():
            want = json.loads(bmeta.read_text(
                encoding="utf-8")).get("zip_sha256")
            if want and want != digest:
                rec["status"] = "checksum_mismatch"
                results.append(rec)
                continue
        # --- dedup
        if digest in existing_rev:
            rec["status"] = "already_revised"
            results.append(rec)
            continue
        pack = await _pack_by_sha(legacy, digest)
        if pack is not None and pack.get("status") == "approved":
            rec["status"] = "already_approved_pack"
            rec["pack_id"] = pack["id"]
            results.append(rec)
            continue
        # --- storage budget
        total_bytes += rec["size_bytes"]
        if total_bytes > args.max_total_mib * 1024 * 1024:
            rec["status"] = "budget_exceeded"
            results.append(rec)
            continue
        free = await _disk_free(siq_dir)
        if free < args.min_free_gib * 1024 ** 3:
            rec["status"] = "low_disk"
            results.append(rec)
            continue
        if not args.apply:
            rec["status"] = "would_import"
            results.append(rec)
            continue
        # --- real import: stage file under DATA_DIR, register pack,
        #     run canonical prepare->revision path.
        try:
            stage_dir = Path(config.DATA_DIR) / "qt3_import_staging"
            stage_dir.mkdir(parents=True, exist_ok=True)
            staged = stage_dir / f.name
            if not staged.exists() or _sha256(staged) != digest:
                shutil.copy2(f, staged)
            import services.quiz_time.v2.preparation as prep_mod
            if pack is None:
                # minimal quiz_packs row for migrate_prepared
                pool = await _pool()
                async with pool.acquire() as conn:
                    await legacy._ensure_ddl(conn)
                    row = await conn.fetchrow(
                        """INSERT INTO quiz_packs
                           (guild_id,name,version,package_id,language,
                            zip_sha256,zip_size,zip_path,media_dir,
                            status)
                           VALUES (NULL,$1,5,'',$2,$3,$4,$5,'','staged')
                           RETURNING id""",
                        f.stem, "ru", digest, rec["size_bytes"],
                        str(staged))
                    pack_id = int(row["id"])
                rec["created_pack_id"] = pack_id
            else:
                pack_id = int(pack["id"])
            rep = await prep_mod.migrate_prepared(
                pack_id, asset_root=str(
                    Path(config.DATA_DIR) / "quiz_time_v2_media"))
            rev = rep.get("revision") or {}
            rec["status"] = "imported"
            rec["pack_id"] = pack_id
            rec["revision_ids"] = [int(rev["id"])] \
                if rev.get("id") else []
        except Exception as e:  # noqa: BLE001
            rec["status"] = "failed"
            rec["error"] = f"{type(e).__name__}: {e}"[:300]
        results.append(rec)
        _ledger_append(rec)

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"== selective import {mode} run={run_id} ==")
    for r in results:
        print(f"  {r['status']:>22}  {r['file']}"
              + (f"  ({r.get('error','')})" if r.get("error") else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
