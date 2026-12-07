#!/usr/bin/env python3
"""Build the owner-approval manifest for selective V2 import.

Selects PLAYABLE questions from EVERY validated local bundle
(``data/quiz_review_bundles/*`` with ir/manifest/meta/questions +
non-empty ``qt2store/prepared``), classifies them with the SAME
``quiz_categories`` taxonomy as ``/quiz start categories=...``,
deduplicates by question fingerprint across the whole library
(first bundle in sorted order wins), and writes::

    {
      "guild_id": ...,
      "approve": true|false,
      "created_by": ...,
      "packs": [{"bundle": "...", "questions": {"fingerprints": [...]}}]
    }

plus a JSON report with exact per-category/per-bundle question
counts and byte-precise storage estimates (same files
``qt3_selective_import._plan_copies`` would write: prepared assets
+ original media, per referenced asset only).

Selection modes:

- ``--categories a,b,c`` — every playable question matching those
  slugs (``all`` = every category incl. the ``general`` catch-all).
- ``--budget-mib N`` — greedy fill up to N MiB of estimated
  destination storage: category priority tiers first
  (kpop/doramas/anime/memes/mobile > games/music/movies >
  kz/general), round-robin across bundles inside a tier so no
  single pack dominates; questions keep pack order.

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
REQUIRED = ("ir.json", "manifest.json", "meta.json", "questions.json")

# Category priority for budgeted selection — audience-first order.
# ``unclassified`` is a report-only pseudo-slug for questions with
# NO category signals (honest bucket — NOT folded into ``general``).
CAT_PRIORITY = {
    "kpop": 4, "doramas": 4,
    "kz": 3, "anime": 3, "memes": 3, "mobile": 3,
    "games": 2, "music": 2, "movies": 2,
    "general": 1, "unclassified": 0,
}
# Expensive unclassified questions never displace verified
# thematic content — they only fill leftover budget, and only
# when lightweight (text/simple-media). 512 KiB marginal cap.
UNCLASSIFIED_MAX_COST = 512 * 1024
ALL_SLUGS = tuple(c for c in CAT_PRIORITY if c != "unclassified")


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


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


class BundleInfo:
    """Per-bundle precomputed selection data."""

    def __init__(self, bdir: Path, prepared_only: bool = False
                 ) -> None:
        self.name = bdir.name
        self.prepared_only = prepared_only
        self.bdir = bdir
        self.ir = json.loads(
            (bdir / "ir.json").read_text(encoding="utf-8"))
        self.manifest = json.loads(
            (bdir / "manifest.json").read_text(encoding="utf-8"))
        self.meta = json.loads(
            (bdir / "meta.json").read_text(encoding="utf-8"))
        self.questions = json.loads(
            (bdir / "questions.json").read_text(encoding="utf-8"))
        self.tags = [str(t) for t in (self.ir.get("tags") or [])
                     if str(t).strip()]
        self.logo_key = str(self.ir.get("logo_asset_key") or "")
        # asset key -> byte cost (prepared + original), cached
        self._cost_cache: dict[str, int] = {}
        self._entry_by_key = {
            str(e.get("key") or ""): e for e in self.manifest}
        self.logo_cost = (self.asset_cost(self.logo_key)
                          if self.logo_key else 0)
        # qk -> referenced asset keys (own + comp members)
        self.qk_asset_keys: dict[str, set[str]] = {}
        comp_members: dict[str, set[str]] = {}
        for e in self.manifest:
            comp = (e.get("extra") or {}).get("qt2_comp") or {}
            qk = str(comp.get("question_key") or "")
            if qk:
                comp_members.setdefault(qk, set()).update(
                    str(m) for m in comp.get("member_keys") or [])
        for q in _iter_ir_questions(self.ir):
            qk = str(q.get("question_key") or "")
            keys = _question_asset_keys(q) | comp_members.get(qk, set())
            # composition entry itself belongs to this question
            for e in self.manifest:
                comp = (e.get("extra") or {}).get("qt2_comp") or {}
                if str(comp.get("question_key") or "") == qk:
                    keys.add(str(e.get("key") or ""))
            self.qk_asset_keys[qk] = keys

    def asset_cost(self, key: str) -> int:
        if key in self._cost_cache:
            return self._cost_cache[key]
        e = self._entry_by_key.get(key) or {}
        cost = 0
        pp = str(e.get("prepared_path") or "")
        if pp:
            cost += _file_size(self.bdir / "qt2store" / "prepared" / pp)
        if not self.prepared_only:
            sp = str(e.get("storage_path") or "")
            if sp:
                cost += _file_size(self.bdir / "media" / sp)
        self._cost_cache[key] = cost
        return cost

    def question_cost(self, qk: str) -> int:
        # Approximation: assets rarely shared between questions of
        # one pack; per-question sum is conservative (may double
        # count a shared asset — estimate stays an upper bound).
        return sum(self.asset_cost(k)
                   for k in self.qk_asset_keys.get(qk, ()))


def _iter_bundle_dirs() -> list[Path]:
    out = []
    for d in sorted(BUNDLES.iterdir()):
        if not d.is_dir():
            continue
        if not all((d / f).is_file() for f in REQUIRED):
            continue
        prepared = d / "qt2store" / "prepared"
        if not prepared.is_dir() or not any(prepared.iterdir()):
            continue
        out.append(d)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--categories", default="all",
                    help="quiz_categories slugs or 'all'")
    ap.add_argument("--guild-id", type=int, required=True)
    ap.add_argument("--created-by", type=int, default=0)
    ap.add_argument("--approve", action="store_true")
    ap.add_argument("--out", required=True)
    ap.add_argument("--report", default="")
    ap.add_argument("--exclude-bundles", default="")
    ap.add_argument("--budget-mib", type=float, default=0.0,
                    help="greedy storage budget in MiB "
                         "(0 = no limit)")
    ap.add_argument("--per-bundle-cap", type=int, default=0,
                    help="max questions per bundle (0 = no cap)")
    ap.add_argument("--prepared-only", action="store_true",
                    help="estimate/copy prepared assets only "
                         "(originals stay local — matches "
                         "qt3_selective_import --prepared-only)")
    ap.add_argument("--prod-free-mib", type=float, default=0.0,
                    help="known free MiB on the prod volume; report "
                         "adds remaining-after-import estimate")
    args = ap.parse_args()

    all_cats = args.categories.strip().lower() == "all"
    if all_cats:
        want = set(ALL_SLUGS) | {"unclassified"}
    else:
        want = {c.strip() for c in args.categories.split(",")
                if c.strip()}
    exclude = {b.strip() for b in args.exclude_bundles.split(",")
               if b.strip()}
    budget = int(args.budget_mib * 1048576) if args.budget_mib else 0
    cap = int(args.per_bundle_cap or 0)

    bundles = []
    for d in _iter_bundle_dirs():
        if d.name in exclude:
            continue
        try:
            bundles.append(BundleInfo(d, prepared_only=args.prepared_only))
        except Exception as e:  # noqa: BLE001
            print(f"  skip {d.name}: bundle load failed: {e}",
                  file=sys.stderr)

    # ---- candidates: playable questions matching wanted cats ------
    # cand = dict(bundle, fp, qk, cats, cost, pri)
    candidates: list[dict] = []
    cat_pool: dict[str, int] = {c: 0 for c in sorted(want)}
    bundle_playable: dict[str, int] = {}
    for b in bundles:
        n_play = 0
        for q in b.questions:
            adm = q.get("admission") or {}
            if not adm.get("playable"):
                continue
            n_play += 1
            fp = str(q.get("fingerprint") or "")
            qk = str(q.get("question_key") or "")
            if not fp or not qk:
                continue
            c = question_categories(q, b.tags)
            cats = set(c.get("cats") or ())
            hit = cats & want
            if not cats and "unclassified" in want:
                # honest bucket — questions with zero category
                # signals, NOT relabelled as verified general
                # knowledge.
                hit = {"unclassified"}
            if not hit:
                continue
            cost = b.question_cost(qk)
            if hit == {"unclassified"} \
                    and cost > UNCLASSIFIED_MAX_COST:
                continue
            for slug in hit:
                if slug in cat_pool:
                    cat_pool[slug] += 1
            pri = max(CAT_PRIORITY.get(s, 0) for s in hit)
            candidates.append({
                "bundle": b, "fp": fp, "qk": qk, "cats": cats,
                "hit": hit, "pri": pri, "q": q,
                "cost": cost,
                "preview": str(q.get("text")
                               or q.get("text_preview") or "")[:120]})
        bundle_playable[b.name] = n_play

    # ---- dedup by fingerprint (first bundle in sorted order) -----
    seen_fp: set[str] = set()
    uniq: list[dict] = []
    n_dup = 0
    for cand in candidates:
        if cand["fp"] in seen_fp:
            n_dup += 1
            continue
        seen_fp.add(cand["fp"])
        uniq.append(cand)

    # ---- ordering: priority tier desc, then bundle round-robin ---
    # Within a tier: cheaper questions first would starve media-rich
    # packs; round-robin across bundles keeps diversity. Sort each
    # bundle's list by original question order (stable), then
    # interleave bundles cyclically.
    by_pri: dict[int, list[dict]] = {}
    for cand in uniq:
        by_pri.setdefault(cand["pri"], []).append(cand)
    ordered: list[dict] = []
    for pri in sorted(by_pri, reverse=True):
        tier = by_pri[pri]
        # stable per-bundle queues preserving questions.json order
        queues: dict[str, list[dict]] = {}
        for cand in tier:
            queues.setdefault(cand["bundle"].name, []).append(cand)
        names = sorted(queues)
        idx = {n: 0 for n in names}
        remaining = sum(len(q) for q in queues.values())
        while remaining:
            progressed = False
            for n in names:
                q = queues[n]
                if idx[n] < len(q):
                    ordered.append(q[idx[n]])
                    idx[n] += 1
                    remaining -= 1
                    progressed = True
            if not progressed:
                break

    # ---- greedy selection under budget / caps --------------------
    selected: list[dict] = []
    used = 0
    per_bundle: dict[str, int] = {}
    n_budget_skip = 0
    for cand in ordered:
        bname = cand["bundle"].name
        if cap and per_bundle.get(bname, 0) >= cap:
            continue
        # logo пакета копируется один раз — при первом вопросе бандла
        marginal = cand["cost"] + (
            cand["bundle"].logo_cost
            if per_bundle.get(bname, 0) == 0 else 0)
        if budget and used + marginal > budget:
            n_budget_skip += 1
            continue
        selected.append(cand)
        used += marginal
        per_bundle[bname] = per_bundle.get(bname, 0) + 1

    # ---- emit manifest -------------------------------------------
    packs: list[dict] = []
    sel_by_bundle: dict[str, list[dict]] = {}
    for cand in selected:
        sel_by_bundle.setdefault(cand["bundle"].name, []).append(cand)
    for b in bundles:
        cands = sel_by_bundle.get(b.name)
        if not cands:
            continue
        packs.append({"bundle": b.name,
                      "questions": {"fingerprints":
                                    [c["fp"] for c in cands]}})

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

    # ---- report --------------------------------------------------
    sel_cat: dict[str, int] = {c: 0 for c in sorted(want)}
    cat_samples: dict[str, list[str]] = {c: [] for c in sorted(want)}
    for cand in selected:
        for slug in cand["hit"]:
            if slug in sel_cat:
                sel_cat[slug] += 1
                if len(cat_samples[slug]) < 3 \
                        and cand.get("preview"):
                    cat_samples[slug].append(
                        f"{cand['bundle'].name}: "
                        f"{cand['preview']}")
    # ---- exact prepared-storage estimate -------------------------
    # The importer's prepared dir is FLAT and content-addressed:
    # identical prepared_path across packs = one file on prod.
    # Union referenced prepared files across the whole selection.
    prep_files: dict[str, dict] = {}
    orig_bytes_skipped = 0
    sel_by_bundle_qk: dict[str, set[str]] = {}
    for cand in selected:
        sel_by_bundle_qk.setdefault(cand["bundle"].name, set()).add(
            cand["qk"])
    for b in bundles:
        qks = sel_by_bundle_qk.get(b.name)
        if not qks:
            continue
        referenced: set[str] = set()
        for qk in qks:
            referenced |= b.qk_asset_keys.get(qk, set())
        if b.logo_key:
            referenced.add(b.logo_key)
        for key in referenced:
            e = b._entry_by_key.get(key) or {}
            pp = str(e.get("prepared_path") or "")
            if pp:
                p = b.bdir / "qt2store" / "prepared" / pp
                sz = _file_size(p)
                cur = prep_files.get(pp)
                if cur is None or sz > cur["bytes"]:
                    prep_files[pp] = {
                        "bytes": sz,
                        "kind": str(e.get("kind")
                                    or str(e.get("mime") or "")
                                    .split("/")[0] or "other"),
                    }
            if args.prepared_only:
                sp = str(e.get("storage_path") or "")
                if sp:
                    orig_bytes_skipped += _file_size(
                        b.bdir / "media" / sp)
    exact_prepared_bytes = sum(f["bytes"] for f in prep_files.values())
    media_kinds: dict[str, dict] = {}
    for f in prep_files.values():
        k = f["kind"] or "other"
        slot = media_kinds.setdefault(k, {"files": 0, "bytes": 0})
        slot["files"] += 1
        slot["bytes"] += f["bytes"]

    # ---- vote-topic counts (quiz_taxonomy axis, same thresholds)
    vote_topics: dict[str, int] = {}
    vote_unclassified = 0
    try:
        from services.quiz_taxonomy import TOPICS as _VT
        from services.quiz_taxonomy import classify_question as _vclass
        from services.quiz_time.v2.vote import VOTE_TOPIC_MIN_SCORE
    except Exception:  # noqa: BLE001
        _VT, _vclass, VOTE_TOPIC_MIN_SCORE = {}, None, 4
    if _vclass is not None:
        for cand in selected:
            q = cand.get("q") or {}
            tax = _vclass(
                text=str(q.get("text") or ""),
                theme_name=str(q.get("theme_name") or ""),
                round_name=str(q.get("round_name") or ""),
                question_type=str(q.get("question_type") or ""),
                answer_display=str(q.get("answer") or ""),
                media_kinds=[str(m) for m in
                             (q.get("media_kinds") or [])],
                has_media=bool(q.get("has_media")),
                pack_tags=cand["bundle"].tags)
            scores = tax.get("scores") or {}
            topics = [t for t in (tax.get("topics") or [])
                      if t in _VT
                      and int(scores.get(t) or 0)
                      >= VOTE_TOPIC_MIN_SCORE]
            if not topics and tax.get("primary_topic"):
                topics = [str(tax["primary_topic"])]
            if not topics:
                vote_unclassified += 1
            for t in topics:
                vote_topics[t] = vote_topics.get(t, 0) + 1

    report_packs = []
    for b in bundles:
        cands = sel_by_bundle.get(b.name)
        if not cands:
            continue
        report_packs.append({
            "bundle": b.name,
            "playable": bundle_playable.get(b.name, 0),
            "selected": len(cands),
            "est_bytes": (sum(c["cost"] for c in cands)
                          + b.logo_cost),
            "cats": sorted({s for c in cands for s in c["hit"]}),
        })
    multi_cat = sum(1 for c in selected if len(c["cats"]) > 1)
    report = {
        "categories": sorted(want),
        "guild_id": int(args.guild_id),
        "approve": bool(args.approve),
        "bundles_scanned": len(bundles),
        "bundles_used": len(packs),
        "questions_pool": len(uniq),
        "duplicates_skipped": n_dup,
        "questions_selected": len(selected),
        "budget_mib": args.budget_mib,
        "budget_skip_count": n_budget_skip,
        "per_category_pool": cat_pool,
        "per_category_selected": sel_cat,
        "category_samples": cat_samples,
        "storage_bytes_est": used,
        "storage_mib_est": round(used / 1048576, 1),
        "prepared_only": bool(args.prepared_only),
        "exact_prepared_files": len(prep_files),
        "exact_prepared_bytes": exact_prepared_bytes,
        "exact_prepared_mib": round(exact_prepared_bytes / 1048576, 1),
        "originals_skipped_bytes": orig_bytes_skipped,
        "originals_skipped_mib": round(
            orig_bytes_skipped / 1048576, 1),
        "media_kinds": media_kinds,
        "multi_category_questions": multi_cat,
        "vote_topics_selected": dict(
            sorted(vote_topics.items(),
                   key=lambda kv: -kv[1])),
        "vote_unclassified_selected": vote_unclassified,
        "prod_free_mib": args.prod_free_mib,
        "remaining_after_import_mib": (
            round(args.prod_free_mib
                  - exact_prepared_bytes / 1048576, 1)
            if args.prod_free_mib else None),
        "per_bundle_playable": bundle_playable,
        "packs": report_packs,
    }
    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=1),
                      encoding="utf-8")
    print(json.dumps({k: report[k] for k in (
        "bundles_scanned", "bundles_used", "questions_pool",
        "duplicates_skipped", "questions_selected",
        "per_category_selected", "storage_mib_est")},
        ensure_ascii=False, indent=1))
    print(f"manifest -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
