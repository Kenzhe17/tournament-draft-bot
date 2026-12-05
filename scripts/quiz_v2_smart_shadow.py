"""Smart Answers P0 — shadow-diff report over real pack corpus.

For every V2 revision (or a single pack/revision), compiles
AcceptedAnswerSet artifacts in memory and diffs against the LEGACY
AnswerSpec coverage — WITHOUT writing artifacts or touching
consumers. Output: JSON report (per-question details) + stdout
summary (counts only; amendment H — answer content stays in the
JSON artifact for protected organizer review, never in logs).

Usage:
    python scripts/quiz_v2_smart_shadow.py [--pack ID] [--revision ID]
        [--out report.json] [--write-artifacts]

--write-artifacts persists compiled specs via
QuizTimeV2Store.put_acceptance_artifact (append-only, idempotent).
Without it the script is purely read-only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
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
from storage.quiz_time_v2_store import QuizTimeV2Store


def _legacy_verdict(spec: C.AnswerSpec) -> dict:
    try:
        cov = V2A.build_answer_coverage(spec)
        return {"playable": bool(cov.patterns) and not cov.rejected,
                "patterns": len(cov.patterns),
                "rejected": [r.reason for r in cov.rejected][:5]}
    except Exception as exc:  # noqa: BLE001
        return {"playable": False, "error": type(exc).__name__}


async def _revisions(store: QuizTimeV2Store, args) -> list[dict]:
    pool = await __import__("storage.db", fromlist=["get_pool"]).get_pool()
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
              "smart_full": 0, "smart_uncoverable": 0,
              "smart_budget_overflow": 0, "widening": 0,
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
                per_q.append({"question_key": q.question_key,
                              "error": "compile_failed"})
                continue
            cov = art.coverage
            widening = sum(1 for a in art.accepted
                           if a.provenance.layer != "L0")
            per_q.append({
                "question_key": q.question_key,
                "canonical": art.canonical,
                "answer_class": art.answer_class,
                "negation_sensitive": art.negation_sensitive,
                "matching_mode": art.matching_mode,
                "accepted": len(art.accepted),
                "accepted_l0": sum(1 for a in art.accepted
                                   if a.provenance.layer == "L0"),
                "accepted_l2": sum(1 for a in art.accepted
                                   if a.provenance.layer == "L2"),
                "rejected": len(art.rejected),
                "widening": widening,
                "coverage_status": cov.status,
                "regex_count": cov.regex_count,
                "pattern_lengths": list(cov.pattern_lengths),
                "uncovered_count": len(cov.uncovered),
                "overflow_count": len(cov.overflow_candidates),
                "fingerprint": art.compiler_fingerprint[:16],
                "legacy": leg,
                "display_aliases": list(art.display_aliases),
            })
            totals["accepted"] += len(art.accepted)
            totals["rejected"] += len(art.rejected)
            totals["widening"] += widening
            if cov.status == "full":
                totals["smart_full"] += 1
            elif cov.status == "budget_overflow":
                totals["smart_budget_overflow"] += 1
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
