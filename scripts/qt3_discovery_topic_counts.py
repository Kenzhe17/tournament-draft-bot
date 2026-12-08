#!/usr/bin/env python3
"""Per-topic playable counts for discovery-built review bundles.

Reads ``data/quiz_review_bundles/_discovery_build.json`` (written by
``qt3_build_review_bundles.py``), classifies each question with the
production taxonomy, and reports per voting-topic:

    raw / playable / unique_playable (fingerprint-deduped within the
    new set) / already_in_catalog (fingerprint seen in pre-existing
    bundles) / NEW unique playable.

Usage:
    python scripts/qt3_discovery_topic_counts.py [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.quiz_taxonomy import classify_question, slim_taxonomy

BUNDLES = Path("data/quiz_review_bundles")


def _annotate(q: dict) -> dict:
    ans = q.get("answer") or {}
    if not isinstance(ans, dict):
        ans = {}
    aliases = [str(a) for a in (ans.get("aliases") or [])]
    aliases += [str(a) for a in (ans.get("composite") or [])]
    for ch in (ans.get("choices") or []):
        if isinstance(ch, dict) and ch.get("text"):
            aliases.append(str(ch["text"]))
    return classify_question(
        text=str(q.get("text") or ""),
        theme_name=str(q.get("theme_name") or ""),
        round_name=str(q.get("round_name") or ""),
        question_type=str(q.get("question_type") or ""),
        answer_display=str(ans.get("display") or ""),
        aliases=aliases,
        media_kinds=list(q.get("media_kinds") or []),
        has_media=bool(q.get("has_media")),
        pack_tags=[], pack_meta={})


def _existing_fingerprints(new_ids: set[str]) -> set[str]:
    """Fingerprints of playable questions in PRE-EXISTING bundles —
    cross-catalog duplicate detection for 'new unique playable'."""
    fps: set[str] = set()
    for qpath in BUNDLES.glob("*/questions.json"):
        bid = qpath.parent.name
        if bid in new_ids:
            continue
        try:
            for q in json.loads(qpath.read_text(encoding="utf-8")):
                adm = q.get("admission") or {}
                if adm.get("playable") and q.get("fingerprint"):
                    fps.add(str(q["fingerprint"]))
        except Exception:  # noqa: BLE001
            continue
    return fps


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    build_file = BUNDLES / "_discovery_build.json"
    built = [r["bundle"] for r in json.loads(
        build_file.read_text(encoding="utf-8"))
        if r.get("status") == "built"] if build_file.is_file() else []
    new_ids = set(built)
    print(f"discovery bundles: {len(built)}")

    cat_fps = _existing_fingerprints(new_ids)
    print(f"existing catalog playable fingerprints: {len(cat_fps)}")

    per_topic: dict[str, dict[str, int]] = {}
    seen_new: set[str] = set()
    totals = {"questions": 0, "playable": 0, "unique_playable_new": 0}
    per_bundle = []
    for bid in sorted(new_ids):
        qpath = BUNDLES / bid / "questions.json"
        if not qpath.is_file():
            continue
        qs = json.loads(qpath.read_text(encoding="utf-8"))
        b_play = b_uniq = 0
        for q in qs:
            totals["questions"] += 1
            adm = q.get("admission") or {}
            playable = bool(adm.get("playable"))
            if playable:
                totals["playable"] += 1
                b_play += 1
            tax = _annotate(q)
            fp = str(q.get("fingerprint") or "")
            is_new_unique = playable and fp and fp not in cat_fps \
                and fp not in seen_new
            if is_new_unique:
                seen_new.add(fp)
                totals["unique_playable_new"] += 1
                b_uniq += 1
            topics = [tax.get("primary_topic")] + [
                t for t in (tax.get("topics") or [])
                if t != tax.get("primary_topic")]
            for t in set(topics):
                if not t:
                    continue
                d = per_topic.setdefault(t, {
                    "raw": 0, "playable": 0,
                    "unique_playable": 0, "new_unique_playable": 0})
                d["raw"] += 1
                if playable:
                    d["playable"] += 1
                if playable and fp and fp not in seen_new | cat_fps:
                    pass  # counted once below via is_new_unique only
                if is_new_unique:
                    d["new_unique_playable"] += 1
                if playable and fp:
                    d["unique_playable"] += 1  # upper bound; dedup below
        per_bundle.append({"bundle": bid, "questions": len(qs),
                           "playable": b_play, "new_unique": b_uniq})

    # unique_playable per topic needs fingerprint-level dedup — recompute
    # properly: per topic, set of fps among playable new questions.
    topic_fps: dict[str, set[str]] = {}
    topic_new_fps: dict[str, set[str]] = {}
    for bid in sorted(new_ids):
        qpath = BUNDLES / bid / "questions.json"
        if not qpath.is_file():
            continue
        for q in json.loads(qpath.read_text(encoding="utf-8")):
            adm = q.get("admission") or {}
            if not adm.get("playable"):
                continue
            tax = _annotate(q)
            fp = str(q.get("fingerprint") or q.get("question_key") or "")
            for t in set(([tax.get("primary_topic")]
                          + list(tax.get("topics") or []))):
                if not t:
                    continue
                topic_fps.setdefault(t, set()).add(fp)
                if fp not in cat_fps:
                    topic_new_fps.setdefault(t, set()).add(fp)
    for t, d in per_topic.items():
        d["unique_playable"] = len(topic_fps.get(t, ()))
        d["new_unique_playable"] = len(topic_new_fps.get(t, ()))

    ranked = sorted(per_topic.items(),
                    key=lambda kv: -kv[1]["new_unique_playable"])
    print(f"\ntotals: questions={totals['questions']} "
          f"playable={totals['playable']} "
          f"new_unique_playable={totals['unique_playable_new']}")
    print(f"\n{'topic':<22}{'raw':>6}{'play':>6}{'uniq':>6}"
          f"{'new_uniq':>9}")
    for t, d in ranked:
        print(f"{t:<22}{d['raw']:>6}{d['playable']:>6}"
              f"{d['unique_playable']:>6}{d['new_unique_playable']:>9}")
    for b in per_bundle:
        print(f"  {b['bundle']:<14} q={b['questions']:>4} "
              f"play={b['playable']:>4} new_uniq={b['new_unique']:>4}")

    if args.json:
        out = {
            "totals": totals,
            "topics": {t: d for t, d in ranked},
            "bundles": per_bundle,
        }
        Path(args.json).write_text(
            json.dumps(out, ensure_ascii=False, indent=1),
            encoding="utf-8")
        print(f"\nwrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
