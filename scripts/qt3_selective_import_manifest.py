"""Build the owner-approval manifest for selective import wave 1.

Selects PLAYABLE questions whose ``quiz_categories`` classification
(same taxonomy as ``/quiz start categories=...``) intersects the
requested category slugs, deduplicates by question fingerprint
across bundles (first bundle wins — same order the runtime
cross-pack dedup uses), and writes::

    {
      "guild_id": ...,
      "approve": true|false,
      "created_by": ...,
      "packs": [{"bundle": "...", "questions": {"fingerprints": [...]}}]
    }

plus a JSON report with per-category/per-bundle counts and the
bundle storage footprint (upper bound — the importer copies only
referenced prepared assets).

Read-only: never touches a database or Discord.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.quiz_categories import question_categories
BUNDLES = ROOT / "data" / "quiz_review_bundles"


def _dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


# ---- asset-reference helpers (mirror qt3_selective_import) ----------

def _iter_ir_questions(ir: dict) -> list[dict]:
    out: list[dict] = []
    for rd in ir.get("rounds") or []:
        for th in rd.get("themes") or []:
            out.extend(th.get("questions") or [])
    return out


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


def _estimated_bytes(fmanifest: list[dict], bdir: Path) -> tuple[int, int]:
    """(prepared_bytes, original_bytes) — same files _plan_copies
    would write to the destination volume."""
    prepared = bdir / "qt2store" / "prepared"
    p_bytes = o_bytes = 0
    for e in fmanifest:
        pp = str(e.get("prepared_path") or "")
        if pp:
            src = prepared / pp
            if src.is_file():
                p_bytes += src.stat().st_size
        sp = str(e.get("storage_path") or "")
        if sp:
            src = bdir / "media" / sp
            if src.is_file():
                o_bytes += src.stat().st_size
    return p_bytes, o_bytes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--categories", default="anime,doramas,kpop",
                    help="quiz_categories slugs, comma-separated")
    ap.add_argument("--guild-id", type=int, required=True)
    ap.add_argument("--created-by", type=int, default=0)
    ap.add_argument("--approve", action="store_true",
                    help="mark resulting packs approved")
    ap.add_argument("--out", required=True,
                    help="manifest output path (.json)")
    ap.add_argument("--report", default="",
                    help="optional report output path (.json)")
    ap.add_argument("--exclude-bundles", default="",
                    help="comma-separated bundle ids to skip "
                         "(e.g. oversized packs deferred to a "
                         "later wave)")
    args = ap.parse_args()

    want = {c.strip() for c in args.categories.split(",") if c.strip()}
    exclude = {b.strip() for b in args.exclude_bundles.split(",")
               if b.strip()}
    build_log = json.loads(
        (BUNDLES / "_discovery_build.json").read_text(encoding="utf-8"))

    seen_fp: set[str] = set()
    packs: list[dict] = []
    report_packs: list[dict] = []
    cat_counts: dict[str, int] = {c: 0 for c in sorted(want)}
    total_bytes = total_prepared = total_originals = 0
    bundles_used = 0

    for entry in build_log:
        if entry.get("status") != "built":
            continue
        bname = entry["bundle"]
        if bname in exclude:
            continue
        bdir = BUNDLES / bname
        qpath = bdir / "questions.json"
        if not qpath.is_file():
            continue
        ir = json.loads((bdir / "ir.json").read_text(encoding="utf-8"))
        tags = [str(t) for t in (ir.get("tags") or []) if str(t).strip()]
        questions = json.loads(qpath.read_text(encoding="utf-8"))

        fps: list[str] = []
        fp_to_qk: dict[str, str] = {}
        n_play = n_sel = n_dup = 0
        sel_cats: dict[str, int] = {}
        for q in questions:
            adm = q.get("admission") or {}
            if not adm.get("playable"):
                continue
            n_play += 1
            fp = str(q.get("fingerprint") or "")
            if not fp:
                continue
            if fp in seen_fp:
                n_dup += 1
                continue
            c = question_categories(q, tags)
            cats = set(c.get("cats") or ())
            hit = cats & want
            if not hit:
                continue
            # fingerprint только после category-match: dedup не должен
            # «съедать» вопрос, который не входит в волну.
            seen_fp.add(fp)
            fps.append(fp)
            fp_to_qk[fp] = str(q.get("question_key") or "")
            n_sel += 1
            for slug in sorted(hit):
                sel_cats[slug] = sel_cats.get(slug, 0) + 1
                if slug in cat_counts:
                    cat_counts[slug] += 1
        if not fps:
            continue
        packs.append({"bundle": bname,
                      "questions": {"fingerprints": fps}})
        bundles_used += 1

        # ---- точная оценка storage: только референснутые ассеты
        keep_qk = {fp_to_qk[f] for f in fps} - {""}
        kept_qs = [q for q in _iter_ir_questions(ir)
                   if str(q.get("question_key") or "") in keep_qk]
        manifest_entries = json.loads(
            (bdir / "manifest.json").read_text(encoding="utf-8"))
        fmanifest = _filter_manifest(
            manifest_entries, kept_qs,
            str(ir.get("logo_asset_key") or ""))
        p_bytes, o_bytes = _estimated_bytes(fmanifest, bdir)
        est_bytes = p_bytes + o_bytes
        total_bytes += est_bytes
        total_prepared += p_bytes
        total_originals += o_bytes
        report_packs.append({
            "bundle": bname, "source_file": entry.get("file"),
            "playable": n_play, "selected": n_sel,
            "dup_skipped": n_dup, "cats": sel_cats,
            "assets_kept": len(fmanifest),
            "prepared_bytes": p_bytes,
            "original_bytes": o_bytes,
            "bundle_dir_bytes": _dir_size(bdir)})

    manifest = {
        "guild_id": int(args.guild_id),
        "approve": bool(args.approve),
        "created_by": int(args.created_by),
        "packs": packs,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                   encoding="utf-8")

    report = {
        "categories": sorted(want),
        "guild_id": int(args.guild_id),
        "approve": bool(args.approve),
        "bundles": bundles_used,
        "questions_selected": sum(p["selected"]
                                  for p in report_packs),
        "per_category": cat_counts,
        "prepared_bytes_total": total_prepared,
        "original_bytes_total": total_originals,
        "storage_bytes_total": total_bytes,
        "storage_mib_total": round(total_bytes / 1048576, 1),
        "storage_mib_prepared": round(total_prepared / 1048576, 1),
        "storage_mib_originals": round(total_originals / 1048576, 1),
        "packs": report_packs,
    }
    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=1),
                      encoding="utf-8")
    print(json.dumps({k: report[k] for k in (
        "categories", "bundles", "questions_selected",
        "per_category", "storage_mib_total",
        "storage_mib_prepared", "storage_mib_originals")},
        ensure_ascii=False, indent=1))
    print(f"manifest -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
