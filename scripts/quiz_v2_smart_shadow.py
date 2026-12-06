"""Smart Answers — shadow-diff report over real pack corpus (P0.3).

For every V2 revision (or a single pack/revision), compiles
AcceptedAnswerSet artifacts in memory and produces a TRUE
differential vs the LEGACY AnswerSpec coverage — WITHOUT writing
artifacts or touching consumers. Per question:

- legacy -> smart coverage transition;
- every original (L0) alias retained/lost;
- explicit acceptance widening (L2 texts) and narrowing;
- whole-message self-test outcomes (positive + negative corpus);
- preflight/admission verdict kept SEPARATE from regex compilability;
- compile failures and empty acceptance sets.

Output: JSON report (per-question details, organizer review) +
stdout summary (counts only; amendment H — answer content stays in
the JSON artifact, never in logs).

Usage:
    python scripts/quiz_v2_smart_shadow.py [--pack ID] [--revision ID]
        [--out report.json] [--write-artifacts]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

# Works both as a file and piped via stdin (`python - ... < script`)
# inside the Railway container where scripts/ is dockerignored.
_root = Path(__file__).resolve().parent.parent \
    if "__file__" in globals() else Path.cwd()
sys.path.insert(0, str(_root))

from services.quiz_time.v2 import automod as V2A
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.smart import compiler as SC
from services.quiz_time.v2.smart import normalize as N
from storage.quiz_time_v2_store import QuizTimeV2Store

_COMPACT_SAFE = {"free_text", "name_multi"}
_SEP_RE = __import__("re").compile(r"[\s\-]+")


def _sep_compact(surface: str) -> str:
    return _SEP_RE.sub("", surface)


def _legacy_verdict(spec: C.AnswerSpec) -> dict:
    try:
        cov = V2A.build_answer_coverage(spec)
        return {"playable": bool(cov.patterns) and not cov.rejected,
                "patterns": len(cov.patterns),
                "rejected": [r.reason for r in cov.rejected][:5]}
    except Exception as exc:  # noqa: BLE001
        return {"playable": False, "error": type(exc).__name__}


def _wm_accept(art, message: str) -> bool:
    """Whole-message acceptance (smart semantics): normalized key
    equality, compact equality only for separator-insensitive
    classes — mirrors compiler dedupe rules."""
    mn = N.normalize(message)
    if not mn.surface:
        return False
    msep = _sep_compact(mn.surface) \
        if mn.punct_class in _COMPACT_SAFE else ""
    for a in art.accepted:
        if a.norm.key == mn.key:
            return True
        asep = _sep_compact(a.norm.surface) \
            if a.norm.punct_class in _COMPACT_SAFE else ""
        if msep and asep and msep == asep:
            return True
    return False


_PAT_CACHE: dict[str, re.Pattern] = {}


def _pattern_match(art, message: str) -> bool:
    """Does any compiled coverage pattern match the message?
    Python re approximates Discord's Rust regex for the constructs
    we emit ((?i), \\A/\\z, char classes, (?:...))."""
    for p in (art.coverage.patterns or ()):
        rx = _PAT_CACHE.get(p)
        if rx is None:
            try:
                # Discord/Rust ``\z`` == Python ``\Z``; ``\p{Pd}``
                # -> explicit dash set for the Python approximation.
                rx = re.compile(p.replace(r"\z", r"\Z").replace(
                    r"\p{Pd}", "‐‑‒–—―−﹣－-"))
            except re.error:
                rx = False
            _PAT_CACHE[p] = rx
        if rx is not False and rx.search(message):
            return True
    return False


def _self_test(art) -> dict:
    """Positive/negative corpus per question (P0.2 verification)."""
    canon = art.canonical or (art.display_aliases[0]
                              if art.display_aliases else "")
    if not canon:
        return {"skipped": True}
    positives = [canon, canon.lower(), canon.upper(),
                 f"{canon}!", f"  {canon}  ", f"«{canon}»"]
    negatives = []
    if not art.negation_sensitive:
        negatives += [f"не {canon}", f"это не {canon}",
                      f"{canon} или другое", f"другое {canon}"]
    if len(canon) > 3:
        # Truncation negative: drop the last ALNUM char so edge
        # punctuation can't make the "truncated" form norm-equal to
        # the canonical (the old canon[:-1] leaked whenever canon
        # ended in !?.,;: — a fixture artifact, not a real leak).
        base = re.sub(r"[^\w]+$", "", canon)
        trunc = base[:-1] if base else ""
        if trunc and N.normalize(trunc).key != N.normalize(canon).key:
            negatives.append(trunc)
        for glued in (f"x{canon}", f"{canon}x", f"{canon} {canon}"):
            if N.normalize(glued).key != N.normalize(canon).key:
                negatives.append(glued)
    pos_ok = sum(_wm_accept(art, m) for m in positives)
    neg_ok = sum(not _wm_accept(art, m) for m in negatives)
    # pattern-level outcomes (what Discord would actually block)
    pat_pos_fail = [m for m in positives if not _pattern_match(art, m)]
    pat_neg_leak = [m for m in negatives if _pattern_match(art, m)]
    return {"positive": f"{pos_ok}/{len(positives)}",
            "negative": f"{neg_ok}/{len(negatives)}",
            "positive_failures": [m for m in positives
                                  if not _wm_accept(art, m)][:4],
            "negative_leaks": [m for m in negatives
                               if _wm_accept(art, m)][:4],
            "pattern_positive_failures": pat_pos_fail[:4],
            "pattern_negative_leaks": pat_neg_leak[:4],
            "pattern_positive": f"{len(positives)-len(pat_pos_fail)}"
                                f"/{len(positives)}",
            "pattern_negative": f"{len(negatives)-len(pat_neg_leak)}"
                                f"/{len(negatives)}"}


async def _revisions(store: QuizTimeV2Store, args) -> list[dict]:
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        if args.revision:
            rows = await conn.fetch(
                "SELECT * FROM quiz_v2_revisions WHERE id=$1",
                args.revision)
        elif args.pack:
            rows = await conn.fetch(
                "SELECT * FROM quiz_v2_revisions WHERE pack_id=$1 "
                "ORDER BY revision DESC", args.pack)
        else:
            rows = await conn.fetch(
                "SELECT * FROM quiz_v2_revisions ORDER BY id DESC "
                "LIMIT 50")
    return [dict(r) for r in rows]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", type=int, default=None)
    ap.add_argument("--revision", type=int, default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--write-artifacts", action="store_true")
    args = ap.parse_args()

    store = QuizTimeV2Store()
    revs = await _revisions(store, args)
    report = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                            time.gmtime()),
              "revisions": []}
    totals = {"revisions": 0, "questions": 0, "legacy_playable": 0,
              "smart_full": 0, "smart_partial": 0,
              "smart_uncoverable": 0, "smart_budget_overflow": 0,
              "compile_failures": 0, "empty_acceptance": 0,
              "widening_aliases": 0, "narrowing_aliases": 0,
              "selftest_pos_fail": 0, "selftest_neg_leak": 0,
              "accepted": 0, "rejected": 0, "compile_ms": 0.0}

    for rev in revs:
        rid = int(rev["id"])
        ir_raw = rev.get("ir")
        if isinstance(ir_raw, str):
            ir_raw = json.loads(ir_raw)
        try:
            pkg = C.ir_package_from_dict(ir_raw or {})
        except Exception as exc:  # noqa: BLE001
            report["revisions"].append(
                {"revision_id": rid, "error": f"ir_parse:{exc}"})
            continue
        artifacts, srep = SC.compile_package(pkg, revision_id=rid)
        per_q = []
        legacy_playable = 0
        for q in pkg.iter_questions():
            art = artifacts.get(q.question_key)
            leg = _legacy_verdict(q.answer)
            legacy_playable += int(leg.get("playable"))
            if art is None:
                totals["compile_failures"] += 1
                per_q.append({"question_key": q.question_key,
                              "error": "compile_failed",
                              "legacy": leg})
                continue
            cov = art.coverage
            l0_source = {str(x).strip() for x in q.answer.aliases}
            # retained: L0 source text still accepted (norm-equal)
            l0_norms = {a.norm.key for a in art.accepted
                        if a.provenance.layer == "L0"}
            l0_retained, l0_lost = [], []
            for src in sorted(l0_source):
                nk = N.normalize(src).key
                (l0_retained if nk in l0_norms else l0_lost).append(src)
            widening = [a.text for a in art.accepted
                        if a.provenance.layer != "L0"]
            st = _self_test(art)
            totals["selftest_pos_fail"] += (
                st.get("positive", "0/0").split("/")[0] !=
                st.get("positive", "0/0").split("/")[1])
            totals["selftest_neg_leak"] += bool(
                st.get("negative_leaks"))
            transition = ("legacy_playable" if leg.get("playable")
                          else "legacy_blocked") + "->" + cov.status
            per_q.append({
                "question_key": q.question_key,
                "canonical": art.canonical,
                "answer_kind": art.answer_kind,
                "answer_class": art.answer_class,
                "negation_sensitive": art.negation_sensitive,
                "matching_mode": art.matching_mode,
                "transition": transition,
                "accepted": len(art.accepted),
                "l0_retained": l0_retained,
                "l0_lost": l0_lost,
                "widening_aliases": widening,
                "rejected": [
                    {"candidate": r.candidate[:80], "reason": r.reason}
                    for r in art.rejected[:20]],
                "coverage_status": cov.status,
                "regex_count": cov.regex_count,
                "pattern_lengths": list(cov.pattern_lengths),
                "uncovered": list(cov.uncovered)[:10],
                "overflow_candidates":
                    list(cov.overflow_candidates)[:10],
                "fingerprint": art.compiler_fingerprint[:16],
                "legacy": leg,
                # admission verdict is SEPARATE from compilability:
                # preflight re-checks at session start; here we only
                # record whether legacy admission would pass today.
                "admission_legacy_playable": bool(leg.get("playable")),
                "self_test": st,
                "empty_acceptance": not art.accepted,
            })
            totals["accepted"] += len(art.accepted)
            totals["rejected"] += len(art.rejected)
            totals["widening_aliases"] += len(widening)
            totals["narrowing_aliases"] += len(l0_lost)
            totals["empty_acceptance"] += int(not art.accepted)
            if cov.status == "full":
                totals["smart_full"] += 1
            elif cov.status == "budget_overflow":
                totals["smart_budget_overflow"] += 1
            elif cov.status == "partial_budget":
                totals["smart_partial"] += 1
            else:
                totals["smart_uncoverable"] += 1
        totals["revisions"] += 1
        totals["questions"] += srep.questions_total
        totals["legacy_playable"] += legacy_playable
        totals["compile_ms"] += srep.elapsed_ms
        rev_entry = {
            "revision_id": rid, "pack_id": rev.get("pack_id"),
            "revision": rev.get("revision"),
            "parser_version": rev.get("parser_version"),
            "compile_report": srep.to_dict(),
            "per_question": per_q,
        }
        if args.write_artifacts:
            ins = 0
            for qkey, art in artifacts.items():
                ok = await store.put_acceptance_artifact(
                    revision_id=rid, question_key=qkey,
                    compiler_fingerprint=art.compiler_fingerprint,
                    spec_version=art.spec_version,
                    matching_mode=art.matching_mode,
                    artifact=art.to_dict())
                ins += int(bool(ok))
            rev_entry["artifacts_written"] = ins
        report["revisions"].append(rev_entry)

    report["totals"] = totals
    out = json.dumps(report, ensure_ascii=False, indent=1, default=str)
    if args.out:
        args.out.write_text(out, encoding="utf-8")
        print(f"report -> {args.out}")
    # stdout: counts only (amendment H)
    print(json.dumps({"totals": totals}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
