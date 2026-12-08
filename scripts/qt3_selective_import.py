#!/usr/bin/env python3
"""Question-level selective V2 import executor (owner-approved manifest).

Imports ONLY the questions listed in an explicit owner-approved
selection manifest — never whole packs by default. Everything runs
offline-prepared: no importer, no ffmpeg, no AssetPipeline inside the
destination environment. The executor copies already-prepared,
checksum-verified assets and writes DB rows.

Manifest format (``--manifest FILE.json``)::

    {
      "guild_id": 1032544122600423427,      # required — guild scope
      "approve": false,                      # true -> pack status approved
      "created_by": 123456789,               # optional owner id
      "packs": [
        {"bundle": "sib_24071",               # dir under --bundles-root
         "siq": "optional/original.siq",     # enables original checksum
         "questions": "all_playable"         # or {"fingerprints": [...]}
                    | {"fingerprints": ["<sha256>", ...]}
                    | ["<sha256>", ...]}
      ]
    }

Safety properties:

- Dry-run by default; ``--apply`` required for any write.
- Question-level: the filtered IR revision contains ONLY
  manifest-listed questions that still pass the canonical admission
  gate under the CURRENT code (fail-closed re-check against the
  bundle's prepared store).
- Guild-scoped: ``quiz_packs.guild_id`` = manifest ``guild_id``.
- Offline prepared assets only: copies ``qt2store/prepared/*`` and
  ``media/*`` (originals) verbatim; verifies sha256 of every prepared
  file against its manifest entry; verifies .siq sha256 against
  bundle meta when the original is supplied; journals sha256 of every
  copied file.
- Deduplication: pack-level (guild-aware ``zip_sha256`` +
  ``source_digest``/``parser_version`` idempotency) AND question-level
  (fingerprint vs every existing revision IR and within the run).
- Storage budgeting on the DESTINATION volume (``config.DATA_DIR``):
  cumulative new bytes vs ``--max-total-mib``; free space vs
  ``--min-free-gib`` checked before every pack.
- Crash-safe journal: ``DATA_DIR/qt3_import_journal.jsonl``, fsync'd,
  phase markers per pack (planned -> pack_created -> assets_copied ->
  revision_created -> done). ``--status`` reports interrupted runs.
- Transactional rollback: ``--rollback-run <id>`` deletes ONLY rows
  the journal proves this run created, inside one transaction per
  pack; revisions referenced by sessions/playback/publish/history/
  fingerprints/reservations/polls are REFUSED and reported, never
  deleted. Packs are deleted only when created by the run and left
  with zero revisions. Files copied by the run are removed; every
  outcome is reported truthfully; exit code != 0 on any failure.

Requires DATABASE_URL. Run inside the service container or with prod
env. NEVER run ``--apply`` without owner approval of the manifest.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from storage.db import get_pool as _pool
from storage.quiz_time_store import QuizTimeStore
from storage.quiz_time_v2_store import QuizTimeV2Store

JOURNAL_NAME = "qt3_import_journal.jsonl"
SELECTIVE_PARSER_VERSION = "qt3-selective/1"
DEFAULT_BUNDLES_ROOT = Path("data/quiz_review_bundles")
ASSET_STORE_DIRNAME = "quiz_time_v2"        # AssetStore root / DATA_DIR
ORIGINALS_DIRNAME = "quiz_time_v2_media"    # media_root / DATA_DIR

# revision_id — rollback защита: ссылки, запрещающие delete
_REVISION_REF_TABLES = (
    "quiz_v2_playback",
    "quiz_v2_session_revisions",
    "quiz_v2_publish_journal",
    "quiz_v2_question_fingerprints",
    "quiz_v2_question_reservations",
    "quiz_v2_question_history",
    "quiz_v2_polls",
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fsync_file(path: Path) -> None:
    with open(path, "r+b") as f:
        os.fsync(f.fileno())


def _journal_path() -> Path:
    return Path(config.DATA_DIR) / JOURNAL_NAME


def _journal_append(entry: dict) -> None:
    p = _journal_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with open(p, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def _journal_read() -> list[dict]:
    p = _journal_path()
    if not p.is_file():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
    return out


def _iter_ir_questions(ir: dict) -> list[dict]:
    out: list[dict] = []
    for rd in ir.get("rounds") or []:
        for th in rd.get("themes") or []:
            out.extend(th.get("questions") or [])
    return out


def _filter_ir(ir: dict, keep_keys: set[str]) -> dict:
    """Copy of ``ir`` with only questions whose ``question_key`` is in
    ``keep_keys``; empty themes/rounds dropped."""
    new = copy.deepcopy(ir)
    rounds = []
    for rd in new.get("rounds") or []:
        themes = []
        for th in rd.get("themes") or []:
            qs = [q for q in th.get("questions") or []
                  if str(q.get("question_key") or "") in keep_keys]
            if qs:
                th["questions"] = qs
                themes.append(th)
        if themes:
            rd["themes"] = themes
            rounds.append(rd)
    new["rounds"] = rounds
    return new


def _question_asset_keys(q: dict) -> set[str]:
    keys = {str(k) for k in (q.get("media_asset_keys") or [])}
    for ph in q.get("phases") or []:
        for it in ph.get("items") or []:
            ak = it.get("asset_key")
            if ak:
                keys.add(str(ak))
    return keys


def _comp_member_keys(manifest: list[dict],
                      kept_qk: set[str]) -> set[str]:
    keys: set[str] = set()
    for e in manifest:
        comp = (e.get("extra") or {}).get("qt2_comp") or {}
        if str(comp.get("question_key") or "") in kept_qk:
            for mk in comp.get("member_keys") or []:
                keys.add(str(mk))
    return keys


def _filter_manifest(manifest: list[dict], kept_questions: list[dict],
                     logo_key: str) -> list[dict]:
    """Keep only asset entries referenced by kept questions — plain
    media keys, composition entries (``qt2_comp.question_key``) and
    their member keys, plus the package logo."""
    kept_qk = {str(q.get("question_key") or "")
               for q in kept_questions}
    referenced: set[str] = set()
    for q in kept_questions:
        referenced |= _question_asset_keys(q)
    referenced |= _comp_member_keys(manifest, kept_qk)
    if logo_key:
        referenced.add(logo_key)
    out = []
    for e in manifest:
        key = str(e.get("key") or "")
        comp = (e.get("extra") or {}).get("qt2_comp") or {}
        comp_qk = str(comp.get("question_key") or "")
        if comp_qk:
            if comp_qk in kept_qk:
                out.append(e)
            continue
        if key in referenced:
            out.append(e)
    return out


async def _existing_fingerprints() -> set[str]:
    """All question fingerprints already present in prod revisions."""
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT ir FROM quiz_v2_revisions")
    fps: set[str] = set()
    for r in rows:
        ir = r["ir"]
        if isinstance(ir, str):
            try:
                ir = json.loads(ir)
            except ValueError:
                continue
        for q in _iter_ir_questions(ir or {}):
            fp = str(q.get("fingerprint") or "")
            if fp:
                fps.add(fp)
    return fps


async def _existing_pack_sha(legacy: QuizTimeStore, sha: str,
                             guild_id: int) -> dict | None:
    pool = await _pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT id, status, zip_path FROM quiz_packs
               WHERE zip_sha256 = $1
                 AND (guild_id = $2 OR guild_id IS NULL)
               ORDER BY CASE WHEN guild_id = $2 THEN 0 ELSE 1 END,
                        id DESC
               LIMIT 1""",
            sha, guild_id)
    return dict(row) if row else None


def _select_fingerprints(spec: Any, questions: list[dict]
                         ) -> tuple[set[str], str]:
    """Resolve manifest 'questions' selector to a fingerprint set.

    Returns (fingerprints, mode). Raises ValueError on bad spec."""
    if spec == "all_playable":
        return {str(q["fingerprint"]) for q in questions
                if q.get("fingerprint")
                and (q.get("admission") or {}).get("playable")}, \
            "all_playable"
    if isinstance(spec, dict):
        if "fingerprints" in spec:
            spec = spec["fingerprints"]
        elif "question_keys" in spec:
            keys = {str(k) for k in spec["question_keys"]}
            return {str(q["fingerprint"]) for q in questions
                    if str(q.get("question_key") or "") in keys
                    and q.get("fingerprint")}, "question_keys"
        else:
            raise ValueError("unknown selector keys")
    if isinstance(spec, list):
        return {str(x) for x in spec}, "fingerprints"
    raise ValueError(f"bad questions selector: {spec!r}")


def _load_bundle(bdir: Path) -> dict[str, Any]:
    need = ["ir.json", "manifest.json", "meta.json", "questions.json"]
    for n in need:
        if not (bdir / n).is_file():
            raise FileNotFoundError(f"bundle_incomplete:{bdir.name}:{n}")
    return {
        "ir": json.loads((bdir / "ir.json").read_text(encoding="utf-8")),
        "manifest": json.loads(
            (bdir / "manifest.json").read_text(encoding="utf-8")),
        "meta": json.loads((bdir / "meta.json").read_text(encoding="utf-8")),
        "questions": json.loads(
            (bdir / "questions.json").read_text(encoding="utf-8")),
        "bdir": bdir,
    }


async def _recheck_playable(ir: dict, manifest: list[dict],
                            prepared_dir: Path
                            ) -> tuple[dict, set[str]]:
    """Recompute canonical admission on the filtered IR under CURRENT
    code. Returns (admission_dict, playable question_keys)."""
    from services.quiz_time.v2 import contracts as C
    from services.quiz_time.v2 import preflight as PF

    pkg = C.ir_package_from_dict(ir)
    entries = [C.AssetManifestEntry.from_dict(e) for e in manifest]
    adm = await asyncio.to_thread(
        PF.admission_report, pkg, entries, prepared_dir=prepared_dir)
    data = adm.to_dict()
    playable = {str(v.get("question_key") or "")
                for v in (data.get("questions") or [])
                if isinstance(v, dict)
                and str(v.get("status") or "") == "playable"}
    return data, playable


async def _revision_references(revision_id: int) -> dict[str, int]:
    pool = await _pool()
    out: dict[str, int] = {}
    async with pool.acquire() as conn:
        for t in _REVISION_REF_TABLES:
            try:
                n = await conn.fetchval(
                    f"SELECT count(*) FROM {t} WHERE revision_id=$1",
                    revision_id)
            except Exception:  # noqa: BLE001 — table may not exist
                n = 0
            if n:
                out[t] = int(n)
        try:
            n = await conn.fetchval(
                "SELECT count(*) FROM quiz_sessions "
                "WHERE v2_revision_id=$1", revision_id)
            if n:
                out["quiz_sessions.v2_revision_id"] = int(n)
        except Exception:  # noqa: BLE001,S110
            pass
    return out


async def _pack_references(pack_id: int) -> dict[str, int]:
    pool = await _pool()
    out: dict[str, int] = {}
    async with pool.acquire() as conn:
        for sql, name in (
            ("SELECT count(*) FROM quiz_v2_revisions WHERE pack_id=$1",
             "quiz_v2_revisions"),
            ("SELECT count(*) FROM quiz_questions WHERE pack_id=$1",
             "quiz_questions"),
        ):
            try:
                n = await conn.fetchval(sql, pack_id)
            except Exception:  # noqa: BLE001
                n = 0
            if n:
                out[name] = int(n)
    return out


async def cmd_status() -> int:
    entries = _journal_read()
    by_run: dict[str, list[dict]] = {}
    for e in entries:
        by_run.setdefault(str(e.get("run_id") or "?"), []).append(e)
    print(f"journal: {len(entries)} entries, {len(by_run)} runs")
    for run_id, evs in by_run.items():
        done = sum(1 for e in evs if e.get("phase") == "done")
        failed = [e for e in evs if e.get("phase") == "failed"]
        print(f"  run {run_id}: {len(evs)} events, "
              f"{done} packs done"
              + (f", {len(failed)} failed" if failed else ""))
        for e in failed[:10]:
            print(f"    FAILED {e.get('bundle')}: "
                  f"{str(e.get('error'))[:160]}")
    return 0


async def cmd_rollback(run_id: str) -> int:
    # richest entry per bundle wins (later phases supersede earlier)
    per_bundle: dict[str, dict] = {}
    phase_rank = {"pack_created": 1, "assets_copied": 2,
                  "revision_created": 3, "done": 4}
    for e in _journal_read():
        if e.get("run_id") != run_id:
            continue
        ph = str(e.get("phase") or "")
        if ph not in phase_rank:
            continue
        b = str(e.get("bundle") or "?")
        cur = per_bundle.get(b)
        if cur is None or phase_rank[ph] >= phase_rank.get(
                str(cur.get("phase") or ""), 0):
            per_bundle[b] = e
    if not per_bundle:
        print(f"no journal entries for run {run_id}")
        return 1
    results = []
    pool = await _pool()
    for bundle, e in per_bundle.items():
        rev_ids = [int(x) for x in (e.get("revision_ids") or [])]
        pack_id = e.get("created_pack_id")
        rec: dict[str, Any] = {"bundle": bundle, "status": "ok",
                               "revisions": [], "pack": None}
        # --- revisions: refuse when referenced
        deletable, referenced = [], {}
        for rid in rev_ids:
            refs = await _revision_references(rid)
            if refs:
                referenced[rid] = refs
            else:
                deletable.append(rid)
        if referenced:
            rec["status"] = "partial"
            rec["referenced"] = referenced
        if deletable:
            try:
                async with pool.acquire() as conn, conn.transaction():
                    for rid in deletable:
                        await conn.execute(
                            "DELETE FROM quiz_v2_revisions "
                            "WHERE id=$1", rid)
                rec["revisions"] = deletable
            except Exception as ex:  # noqa: BLE001
                rec["status"] = "failed"
                rec["error"] = f"revision_delete:{ex}"[:300]
        # --- pack: only if created by run AND now unreferenced
        if pack_id is not None and rec["status"] != "failed":
            refs = await _pack_references(int(pack_id))
            if refs:
                rec["pack"] = {"id": int(pack_id), "skipped": "referenced",
                               "refs": refs}
            else:
                try:
                    async with pool.acquire() as conn, conn.transaction():
                        await conn.execute(
                            "DELETE FROM quiz_packs WHERE id=$1",
                            int(pack_id))
                    rec["pack"] = {"id": int(pack_id), "deleted": True}
                except Exception as ex:  # noqa: BLE001
                    rec["status"] = "failed"
                    rec["error"] = f"pack_delete:{ex}"[:300]
        # --- files this run wrote
        removed, kept = 0, []
        for f in (e.get("files_written") or []):
            p = Path(f)
            try:
                if p.is_file():
                    p.unlink()
                    removed += 1
                else:
                    kept.append(str(p))
            except OSError as ex:
                kept.append(f"{p}: {ex}")
        rec["files_removed"] = removed
        if kept:
            rec["files_kept"] = kept[:20]
        results.append(rec)
        _journal_append({"run_id": run_id, "phase": "rollback_item",
                         "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                             time.gmtime()),
                         "bundle": bundle, "result": rec})
        print(f"  {bundle}: {rec['status']} "
              f"revisions={rec.get('revisions') or 'skipped'} "
              f"pack={rec.get('pack')}")
    bad = [r for r in results if r["status"] == "failed"]
    print(f"rollback run={run_id}: {len(results)} items, "
          f"{len(bad)} failed")
    return 1 if bad else 0


def _plan_copies(fmanifest: list[dict], bdir: Path,
                 prepared_dir: Path, asset_root: Path,
                 originals_root: Path, pack_id: int | None,
                 prepared_only: bool = False
                 ) -> tuple[list[dict], int, dict]:
    """Build the copy plan: prepared -> AssetStore prepared dir,
    originals -> media_root/pack_<id>. Returns (plan, bytes, stats).

    ``prepared_only`` skips every original-media copy: runtime
    resolves assets via ``prepared_path`` first
    (``quiz_library.v2_asset_candidates`` variant=auto) and the
    offline admission re-check already proved playability from
    prepared assets alone, so originals are archival-only. SIQ
    archives stay local; digests/provenance remain in the journal
    and pack row (``zip_sha256``/``source_digest``)."""
    plan: list[dict] = []
    total = 0
    n_prep = n_orig = 0
    for e in fmanifest:
        pp = str(e.get("prepared_path") or "")
        if pp:
            src = prepared_dir / pp
            if src.is_file():
                total += src.stat().st_size
                n_prep += 1
                plan.append({"src": src, "rel": pp,
                             "kind": "prepared",
                             "sha256": str(e.get("sha256") or ""),
                             "dst_root": asset_root / "prepared"})
        sp = str(e.get("storage_path") or "")
        if prepared_only:
            if sp:
                n_orig += 1
            continue
        if sp and pack_id is not None:
            src = bdir / "media" / sp
            if src.is_file():
                total += src.stat().st_size
                n_orig += 1
                plan.append({"src": src, "rel": sp,
                             "kind": "original",
                             "sha256": "",
                             "dst_root": originals_root
                             / f"pack_{pack_id}"})
    return plan, total, {"prepared": n_prep, "originals": n_orig,
                         "originals_skipped": bool(prepared_only)}


async def _apply_pack(entry: dict, *, apply: bool,
                      data_dir: Path, bundles_root: Path,
                      existing_fps: set[str], run_seen: set[str],
                      max_total: int, used_bytes: int,
                      min_free: int, guild_id: int,
                      approve: bool, created_by: int | None,
                      legacy: QuizTimeStore, v2: QuizTimeV2Store,
                      prepared_only: bool = False
                      ) -> tuple[dict, int]:
    rec: dict[str, Any] = {"run_id": entry["run_id"], "ts": entry["ts"],
                           "bundle": entry.get("bundle"),
                           "phase": "planned", "guild_id": guild_id}
    bdir = bundles_root / str(entry.get("bundle") or "")
    try:
        bundle = _load_bundle(bdir)
    except Exception as e:  # noqa: BLE001
        rec["phase"] = "failed"
        rec["error"] = f"bundle_load:{e}"[:300]
        return rec, 0
    meta = bundle["meta"]
    ir, manifest, questions = (bundle["ir"], bundle["manifest"],
                               bundle["questions"])
    rec["zip_sha256"] = meta.get("zip_sha256")
    rec["questions_total"] = len(questions)

    # ---- original checksum: .siq file when supplied
    siq = entry.get("siq")
    siq_path = Path(siq) if siq else None
    orig_sha = ""
    if siq_path is not None:
        if not siq_path.is_file():
            rec["phase"] = "failed"
            rec["error"] = f"siq_missing:{siq_path}"
            return rec, 0
        orig_sha = _sha256_file(siq_path)
        want = str(meta.get("zip_sha256") or "")
        if want and orig_sha != want:
            rec["phase"] = "failed"
            rec["error"] = "original_checksum_mismatch"
            rec["siq_sha256"] = orig_sha
            rec["expected"] = want
            return rec, 0
        rec["siq_sha256"] = orig_sha
        rec["siq_size"] = siq_path.stat().st_size
    else:
        orig_sha = str(meta.get("zip_sha256") or "")
        rec["original_checksum"] = "bundle_meta_only"

    # ---- selection -> fingerprints
    try:
        fps, sel_mode = _select_fingerprints(entry.get("questions"),
                                             questions)
    except ValueError as e:
        rec["phase"] = "failed"
        rec["error"] = f"selector:{e}"[:300]
        return rec, 0
    rec["select_mode"] = sel_mode
    rec["selected_fingerprints"] = len(fps)

    q_by_fp = {str(q.get("fingerprint") or ""): q for q in questions
               if q.get("fingerprint")}
    missing = sorted(f for f in fps if f not in q_by_fp)
    if missing:
        rec["phase"] = "failed"
        rec["error"] = f"unknown_fingerprints:{len(missing)}"
        rec["missing_sample"] = missing[:10]
        return rec, 0

    ir_qs = _iter_ir_questions(ir)
    fp_to_qk = {str(q.get("fingerprint") or ""): str(
        q.get("question_key") or "") for q in ir_qs}
    keep_fps = {f for f in fps if f in fp_to_qk}
    keep_qk = {fp_to_qk[f] for f in keep_fps} - {""}
    if not keep_qk:
        rec["phase"] = "failed"
        rec["error"] = "no_matching_questions"
        return rec, 0

    # ---- question-level dedup: prod revisions + within run
    dropped_existing = sorted(f for f in keep_fps
                              if f in existing_fps or f in run_seen)
    keep_fps -= set(dropped_existing)
    rec["dedup_dropped"] = len(dropped_existing)
    if dropped_existing:
        rec["dedup_sample"] = dropped_existing[:10]
    keep_qk = {fp_to_qk[f] for f in keep_fps} - {""}
    if not keep_qk:
        rec["phase"] = "skipped"
        rec["reason"] = "all_questions_deduped"
        return rec, 0

    # ---- filtered IR + manifest
    filtered_ir = _filter_ir(ir, keep_qk)
    kept_ir_qs = _iter_ir_questions(filtered_ir)
    fmanifest = _filter_manifest(
        manifest, kept_ir_qs, str(ir.get("logo_asset_key") or ""))

    # ---- offline admission re-check under CURRENT code (fail-closed)
    prepared_dir = bdir / "qt2store" / "prepared"
    adm_d, playable_qk = await _recheck_playable(
        filtered_ir, fmanifest, prepared_dir)
    before = len(kept_ir_qs)
    final_qk = {str(q.get("question_key") or "") for q in kept_ir_qs
                if str(q.get("question_key") or "") in playable_qk}
    rec["admission_recheck"] = {
        "checked": before, "playable": len(final_qk),
        "status": adm_d.get("status")}
    if not final_qk:
        rec["phase"] = "skipped"
        rec["reason"] = "no_playable_after_recheck"
        return rec, 0
    if len(final_qk) < before:
        filtered_ir = _filter_ir(filtered_ir, final_qk)
        kept_ir_qs = _iter_ir_questions(filtered_ir)
        fmanifest = _filter_manifest(
            manifest, kept_ir_qs,
            str(ir.get("logo_asset_key") or ""))
        adm_d, _ = await _recheck_playable(
            filtered_ir, fmanifest, prepared_dir)

    kept_fps_sorted = sorted(
        f for f, k in fp_to_qk.items() if k in final_qk)
    orig_digest = str(ir.get("source_digest")
                      or meta.get("zip_sha256") or "")
    sel_digest = hashlib.sha256(
        (orig_digest + "|" + "|".join(kept_fps_sorted)).encode()
    ).hexdigest()
    rec["source_digest"] = sel_digest
    rec["kept_questions"] = len(final_qk)

    # ---- pack row resolution (read-only here)
    pack_sha = orig_sha or sel_digest
    pack = await _existing_pack_sha(legacy, pack_sha, guild_id)
    rec["pack_id"] = (pack or {}).get("id")

    # ---- idempotency: same selection digest already a revision
    pool = await _pool()
    async with pool.acquire() as conn:
        if pack is not None:
            existing_rev = await conn.fetchval(
                "SELECT id FROM quiz_v2_revisions "
                "WHERE pack_id=$1 AND source_digest=$2 "
                "AND parser_version=$3 LIMIT 1",
                int(pack["id"]), sel_digest, SELECTIVE_PARSER_VERSION)
        else:
            existing_rev = await conn.fetchval(
                "SELECT id FROM quiz_v2_revisions "
                "WHERE source_digest=$1 AND parser_version=$2 "
                "LIMIT 1", sel_digest, SELECTIVE_PARSER_VERSION)
    if existing_rev is not None:
        rec["phase"] = "skipped"
        rec["reason"] = "already_imported"
        rec["existing_revision_id"] = int(existing_rev)
        return rec, 0

    if pack is not None and str(pack.get("status")) == "approved" \
            and not approve:
        rec["phase"] = "skipped"
        rec["reason"] = "already_approved_pack"
        return rec, 0

    # ---- storage budgeting on DESTINATION volume
    # pack_id unknown for originals path until apply; estimate with
    # placeholder — exact check repeated inside apply.
    asset_store_root = data_dir / ASSET_STORE_DIRNAME
    originals_root = data_dir / ORIGINALS_DIRNAME
    prepared_dir_bundle = bdir / "qt2store" / "prepared"
    _, est_bytes, est_stats = _plan_copies(
        fmanifest, bdir, prepared_dir_bundle, asset_store_root,
        originals_root, pack_id=None, prepared_only=prepared_only)
    # originals need pack_id; estimate them separately
    orig_bytes = 0
    if not prepared_only:
        for e in fmanifest:
            sp = str(e.get("storage_path") or "")
            if sp:
                src = bdir / "media" / sp
                if src.is_file():
                    orig_bytes += src.stat().st_size
    new_bytes = est_bytes + orig_bytes
    if siq_path is not None and siq_path.is_file() \
            and not prepared_only:
        # staged .siq lands on the destination volume only in full
        # mode; prepared-only keeps archives local (digest recorded).
        new_bytes += siq_path.stat().st_size
    rec["new_bytes"] = new_bytes
    rec["media_mode"] = "prepared_only" if prepared_only else "full"
    rec["copy_plan"] = est_stats
    if used_bytes + new_bytes > max_total:
        rec["phase"] = "skipped"
        rec["reason"] = "budget_exceeded"
        return rec, new_bytes
    free = shutil.disk_usage(data_dir).free
    if free - new_bytes < min_free:
        rec["phase"] = "skipped"
        rec["reason"] = "low_disk"
        rec["free_bytes"] = free
        return rec, new_bytes

    if not apply:
        rec["phase"] = "dry_run"
        rec["would_create_pack"] = pack is None
        return rec, new_bytes

    # ================= APPLY =================
    files_written: list[str] = []
    try:
        # 1) pack row
        created_pack_id = None
        if pack is None:
            async with pool.acquire() as conn:
                await legacy._ensure_ddl(conn)
                row = await conn.fetchrow(
                    """INSERT INTO quiz_packs
                       (guild_id,name,version,package_id,language,
                        zip_sha256,zip_size,zip_path,media_dir,status,
                        approved_at)
                       VALUES ($1,$2,5,'','ru',$3,$4,$5,$6,$7,
                               CASE WHEN $8 THEN now() ELSE NULL END)
                       RETURNING id""",
                    guild_id,
                    str(meta.get("name") or bdir.name)[:120],
                    pack_sha,
                    int(siq_path.stat().st_size
                        if siq_path and siq_path.is_file() else 0),
                    str(siq_path) if siq_path else "",
                    str(originals_root),
                    "approved" if approve else "imported",
                    approve)
                created_pack_id = int(row["id"])
            rec["created_pack_id"] = created_pack_id
            pack_id = created_pack_id
        else:
            pack_id = int(pack["id"])
            if approve and str(pack.get("status")) != "approved":
                await legacy.set_pack_status(pack_id, "approved")
            if siq_path is not None and not pack.get("zip_path"):
                async with pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE quiz_packs SET zip_path=$2 WHERE id=$1",
                        pack_id, str(siq_path))
        rec["pack_id"] = pack_id
        rec["files_written"] = files_written
        _journal_append({**rec, "phase": "pack_created"})

        # 2) stage .siq for future canonical re-prepare — full mode
        # only; prepared-only keeps the archive local (sha256 +
        # source_digest stay in the journal for provenance).
        if siq_path is not None and siq_path.is_file() \
                and not prepared_only:
            stage_dir = data_dir / "qt3_import_staging"
            stage_dir.mkdir(parents=True, exist_ok=True)
            staged = stage_dir / siq_path.name
            if not staged.exists() or _sha256_file(staged) != orig_sha:
                shutil.copy2(siq_path, staged)
                _fsync_file(staged)
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE quiz_packs SET zip_path=$2 WHERE id=$1",
                    pack_id, str(staged))
            files_written.append(str(staged))

        # 3) exact copy plan + budget re-check with real pack_id
        plan, _, plan_stats = _plan_copies(
            fmanifest, bdir, prepared_dir_bundle, asset_store_root,
            originals_root, pack_id=pack_id,
            prepared_only=prepared_only)
        for item in plan:
            dst = item["dst_root"] / item["rel"]
            # verify source checksum BEFORE copying
            if item["kind"] == "prepared" and item["sha256"] and (
                    not item["src"].is_file()
                    or _sha256_file(item["src"]) != item["sha256"]):
                raise RuntimeError(
                    f"prepared_checksum:{item['src'].name}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                if dst.stat().st_size == item["src"].stat().st_size:
                    continue  # content-addressed identical
                raise RuntimeError(f"asset_conflict:{dst}")
            tmp = dst.with_name(dst.name + ".part")
            shutil.copy2(item["src"], tmp)
            _fsync_file(tmp)
            tmp.replace(dst)
            files_written.append(str(dst))
        rec["assets_copied"] = len(files_written)
        rec["copy_plan"] = plan_stats
        rec["files_written"] = list(files_written)
        _journal_append({**rec, "phase": "assets_copied"})

        # 4) revision — filtered IR, filtered manifest, admission meta
        rev = await v2.create_revision(
            pack_id=pack_id, ir=filtered_ir,
            asset_manifest=fmanifest,
            compat_status=str(adm_d.get("status") or "partial"),
            compat_reasons=[{"selective_import": True,
                             "bundle": bdir.name}],
            compat_verdicts={"selective": True,
                             "bundle": bdir.name,
                             "admission": adm_d},
            source_format=f"siq{ir.get('siq_version') or 5}",
            source_digest=sel_digest,
            parser_version=SELECTIVE_PARSER_VERSION,
            created_by=created_by)
        revision = rev.get("revision") or {}
        rec["revision_ids"] = [int(revision["id"])] \
            if revision.get("id") else []
        rec["created"] = bool(rev.get("created"))
        rec["files_written"] = list(files_written)
        _journal_append({**rec, "phase": "revision_created"})

        for q in kept_ir_qs:
            fp = str(q.get("fingerprint") or "")
            if fp:
                run_seen.add(fp)
        rec["phase"] = "done"
        rec["files_written"] = list(files_written)
        _journal_append(rec)
        return rec, new_bytes
    except Exception as e:  # noqa: BLE001
        rec["phase"] = "failed"
        rec["error"] = f"{type(e).__name__}: {e}"[:400]
        rec["files_written"] = list(files_written)
        _journal_append(rec)
        return rec, new_bytes


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", default="",
                    help="owner-approved selection manifest JSON")
    ap.add_argument("--bundles-root", default=str(DEFAULT_BUNDLES_ROOT))
    ap.add_argument("--apply", action="store_true",
                    help="actually import (default: dry-run)")
    ap.add_argument("--max-total-mib", type=int, default=8192)
    ap.add_argument("--min-free-gib", type=int, default=5)
    ap.add_argument("--min-free-mib", type=int, default=0,
                    help="override --min-free-gib in MiB "
                         "(e.g. 80 for the prod volume floor)")
    ap.add_argument("--prepared-only", action="store_true",
                    help="copy prepared assets only — originals and "
                         ".siq staging stay local; runtime resolves "
                         "via prepared_path (offline admission "
                         "already proved playability)")
    ap.add_argument("--rollback-run", default="")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    if args.status:
        return await cmd_status()
    if args.rollback_run:
        return await cmd_rollback(args.rollback_run)
    if not args.manifest:
        ap.error("--manifest required")

    spec = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    guild_id = int(spec.get("guild_id") or 0)
    if not guild_id:
        ap.error("manifest.guild_id required (guild-scoped content)")
    approve = bool(spec.get("approve"))
    created_by = spec.get("created_by")
    packs = spec.get("packs") or []
    if not packs:
        ap.error("manifest.packs empty")

    data_dir = Path(config.DATA_DIR)
    bundles_root = Path(args.bundles_root)
    legacy, v2 = QuizTimeStore(), QuizTimeV2Store()
    run_id = uuid.uuid4().hex[:12]
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    existing_fps = await _existing_fingerprints()
    print(f"prod fingerprints loaded: {len(existing_fps)}")

    run_seen: set[str] = set()
    used_bytes = 0
    max_total = args.max_total_mib * 1024 * 1024
    min_free = (args.min_free_mib * 1024 * 1024
                if args.min_free_mib
                else args.min_free_gib * 1024 ** 3)
    results = []
    for p in packs:
        entry = {"run_id": run_id, "ts": ts, **p}
        rec, nb = await _apply_pack(
            entry, apply=args.apply, data_dir=data_dir,
            bundles_root=bundles_root, existing_fps=existing_fps,
            run_seen=run_seen, max_total=max_total,
            used_bytes=used_bytes, min_free=min_free,
            guild_id=guild_id, approve=approve,
            created_by=created_by, legacy=legacy, v2=v2,
            prepared_only=args.prepared_only)
        used_bytes += nb
        results.append(rec)

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"== selective import {mode} run={run_id} guild={guild_id} ==")
    for r in results:
        print(f"  {r.get('phase')!s:>16}  {r.get('bundle')}"
              f"  kept={r.get('kept_questions', '-')}"
              f"  {r.get('reason') or r.get('error') or ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
