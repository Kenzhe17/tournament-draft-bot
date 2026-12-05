"""Full-corpus differential validation: engine matcher vs AutoMod
regex coverage for every question of every supported V2 revision.

For each question we generate a message battery (accepted aliases +
case/punct/negation/near-miss variants + cross-question negatives)
and assert the contract:
    engine-accept  ==>  automod-hide   (no coverage miss)
    automod-hide   ==>  engine-accept  is NOT required (over-block is
    safe but recorded as over_coverage for review)

Run on Railway:  PYTHONPATH=/app python /data/qt2probe/corpus_diff.py
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, "/app")

import asyncpg  # noqa: E402

from services.quiz_time.v2 import automod as AM  # noqa: E402
from services.quiz_time.v2 import contracts as C  # noqa: E402
from services.quiz_time.v2.session import (  # noqa: E402
    match_answer_spec)


async def main() -> int:
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"])
    async with pool.acquire() as conn:
        revs = await conn.fetch(
            """SELECT id, pack_id, revision, ir FROM quiz_v2_revisions
               WHERE compat_status='supported' ORDER BY pack_id""")
    total_q = 0
    stats = {"engine_accept": 0, "automod_hide": 0,
             "coverage_miss": 0, "over_coverage": 0,
             "rejected_specs": 0, "questions": 0,
             "no_patterns": 0}
    misses = []
    overs = []
    for rev in revs:
        ir = rev["ir"] if isinstance(rev["ir"], dict) else json.loads(
            rev["ir"])
        questions = []
        for rd in ir.get("rounds") or []:
            for th in rd.get("themes") or []:
                questions.extend(th.get("questions") or [])
        # cross-question negatives: first alias of each other question
        other_aliases = []
        specs = []
        for q in questions:
            try:
                spec = C.AnswerSpec.from_dict(q.get("answer") or {})
            except Exception:
                spec = None
            specs.append(spec)
            keys = AM.accepted_answer_keys(spec) if spec else []
            if keys:
                other_aliases.append(str(keys[0]))
        for qi, (q, spec) in enumerate(zip(questions, specs)):
            if spec is None:
                continue
            stats["questions"] += 1
            total_q += 1
            cov = AM.build_answer_coverage(spec)
            pats = list(cov.patterns or [])
            if cov.rejected or not pats:
                stats["rejected_specs"] += 1
                if not pats:
                    stats["no_patterns"] += 1
            keys = AM.accepted_answer_keys(spec)
            battery = set()
            for k in keys:
                battery.add(k)
                battery.add(k.upper())
                battery.add(k.lower())
                battery.add(k + "!")
                battery.add("  " + k + "  ")
            battery.add("не " + (keys[0] if keys else "x"))
            for oa in other_aliases:
                if oa not in keys:
                    battery.add(oa)
            for msg in battery:
                eng = match_answer_spec(spec, msg)
                # match_hidden_answer handles the \z -> \Z Rust/Python
                # regex translation and per-answer pattern groups.
                hide = AM.match_hidden_answer(msg, cov) is not None
                if eng is not None:
                    stats["engine_accept"] += 1
                    if not hide:
                        stats["coverage_miss"] += 1
                        misses.append({
                            "rev": int(rev["id"]), "q": qi,
                            "msg": msg[:60]})
                elif hide:
                    stats["over_coverage"] += 1
                    overs.append({"rev": int(rev["id"]), "q": qi,
                                  "msg": msg[:60]})
            if hide:
                stats["automod_hide"] += 1
    print(json.dumps({"revisions": len(revs), "questions": total_q,
                      **stats}, ensure_ascii=False, indent=1))
    if misses:
        print("COVERAGE MISSES:", json.dumps(misses[:30],
                                              ensure_ascii=False))
    if overs:
        print("OVER-COVERAGE:", json.dumps(overs[:30],
                                            ensure_ascii=False))
    await pool.close()
    return 0 if stats["coverage_miss"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
