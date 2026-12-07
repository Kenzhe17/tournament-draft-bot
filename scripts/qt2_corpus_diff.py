"""Full-corpus differential validation: Answer Engine vs AutoMod regex
coverage for every eligible question of every V2 revision.

Contract under test (per question, per accepted answer key):
    engine-accept  ==>  automod-hide    (coverage miss — P0 if admitted)
    automod-hide   ==>  engine-accept   NOT required; over-coverage is
    safe-direction (dual scoring gate: engine matcher is authoritative)
    and is reported separately, never counted as a miss.

Reports, per mandate:
  - legacy and Smart Answers coverage separately;
  - coverage misses among ADMITTED questions (coverage.playable);
  - over-coverage;
  - excluded questions with reasons;
  - admission rate (eligible -> admitted);
  - alias preservation (source aliases vs accepted keys).

Questions from ALL revisions are scanned; compat_status is reported
per revision so partially-supported revisions' playable questions are
included. Run on Railway:
  PYTHONPATH=/app python /data/qt2probe/corpus_diff.py
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, "/app")

import asyncpg

from services.quiz_time import automod as V1
from services.quiz_time.v2 import automod as AM
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.session import match_answer_spec
from services.quiz_time.v2.smart import compiler as SC
from services.quiz_time.v2.smart import normalize as SN

# \p{Pd} -> explicit Pd dash set for Python re. The ASCII hyphen MUST
# be escaped (\-): unescaped it forms an invalid range with the
# neighbouring U+2212 minus already present in smart separator
# classes, which silently killed every pattern match.
_SMART_PD = "\\-‐‑‒–—―⸺⸻﹣－"


def _py_smart_pat(p: str) -> str:
    return p.replace("\\p{Pd}", _SMART_PD).replace("\\z", "\\Z")


def _battery(keys: list[str]) -> set[str]:
    """Variant battery per accepted key: case, edge whitespace,
    punctuation wrap, separator mutation, interleaved word (engine
    <=6-word subsequence path) and negation."""
    out: set[str] = set()
    for k in keys:
        out.add(k)
        out.add(k.upper())
        out.add(k.lower())
        out.add(k + "!")
        out.add("  " + k + "  ")
        out.add("(" + k + ")")
        out.add(k.replace(" ", "-"))
        words = k.split()
        if len(words) >= 2:
            out.add(words[0] + " x " + " ".join(words[1:]))
            out.add("ответ: " + k)
        out.add("не " + k)
    return out


async def main() -> int:
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"])
    async with pool.acquire() as conn:
        revs = await conn.fetch(
            """SELECT id, pack_id, revision, compat_status, ir
               FROM quiz_v2_revisions ORDER BY pack_id, revision""")
    legacy = {"questions": 0, "admitted": 0, "engine_accept": 0,
              "automod_hide": 0, "coverage_miss": 0, "over_coverage": 0,
              "misses_admitted": 0, "excluded": {}}
    smart = {"questions": 0, "compiled": 0, "accepted_total": 0,
             "rejected_total": 0, "coverage_full": 0,
             "coverage_budget_overflow": 0,
             "coverage_uncoverable": 0, "issues": 0,
             "alias_miss": 0, "alias_over": 0, "alias_checked": 0}
    misses, overs, excluded, smart_misses = [], [], [], []
    alias_src = alias_kept = 0
    rev_report = []

    for rev in revs:
        status = rev["compat_status"] or "?"
        ir = rev["ir"] if isinstance(rev["ir"], dict) else json.loads(
            rev["ir"])
        try:
            pkg = C.ir_package_from_dict(ir)
        except Exception:  # noqa: BLE001 — malformed IR is data, skip
            pkg = None
        questions = []
        for rd in ir.get("rounds") or []:
            for th in rd.get("themes") or []:
                questions.extend(th.get("questions") or [])
        specs, keys_per_q = [], []
        for q in questions:
            try:
                spec = C.AnswerSpec.from_dict(q.get("answer") or {})
            except Exception:  # noqa: BLE001 — malformed spec is data
                spec = None
            specs.append(spec)
            keys = AM.accepted_answer_keys(spec) if spec else []
            keys_per_q.append(keys)
        other_aliases = [k[0] for k in keys_per_q if k]

        # ---- legacy differential ----
        rev_stats = {"rev": int(rev["id"]), "pack": int(rev["pack_id"]),
                     "compat": status, "questions": 0, "admitted": 0,
                     "misses": 0, "overs": 0, "excluded": {}}
        for qi, (q, spec, keys) in enumerate(
                zip(questions, specs, keys_per_q)):
            if spec is None:
                continue
            legacy["questions"] += 1
            rev_stats["questions"] += 1
            src_aliases = [str(a).strip() for a in
                           (getattr(spec, "aliases", None) or [])
                           if str(a).strip()]
            alias_src += len(src_aliases)
            alias_kept += len(keys)
            cov = AM.build_answer_coverage(spec)
            admitted = bool(cov.patterns) and not cov.rejected
            if admitted:
                legacy["admitted"] += 1
                rev_stats["admitted"] += 1
            else:
                reasons = [r.reason for r in cov.rejected] or [
                    "no_patterns"]
                for r in reasons:
                    legacy["excluded"][r] = \
                        legacy["excluded"].get(r, 0) + 1
                    rev_stats["excluded"][r] = \
                        rev_stats["excluded"].get(r, 0) + 1
                    excluded.append({"rev": int(rev["id"]),
                                     "q": qi, "reason": r})
            battery = _battery(keys)
            for oa in other_aliases:
                if oa not in keys:
                    battery.add(oa)
            q_miss = q_over = 0
            for msg in battery:
                eng = match_answer_spec(spec, msg)
                hide = AM.match_hidden_answer(msg, cov) is not None
                if eng is not None:
                    legacy["engine_accept"] += 1
                    if hide:
                        legacy["automod_hide"] += 1
                    else:
                        legacy["coverage_miss"] += 1
                        q_miss += 1
                        if admitted:
                            legacy["misses_admitted"] += 1
                        misses.append({"rev": int(rev["id"]), "q": qi,
                                       "admitted": admitted,
                                       "msg": msg[:60]})
                elif hide:
                    legacy["over_coverage"] += 1
                    q_over += 1
                    overs.append({"rev": int(rev["id"]), "q": qi,
                                  "msg": msg[:60]})
            rev_stats["misses"] += q_miss
            rev_stats["overs"] += q_over

        # ---- smart differential (shadow approximation) ----
        if pkg is not None:
            try:
                artifacts, rep = SC.compile_package(
                    pkg, revision_id=int(rev["id"]))
                smart["questions"] += rep.questions_total
                smart["compiled"] += rep.compiled
                smart["accepted_total"] += rep.accepted_total
                smart["rejected_total"] += rep.rejected_total
                smart["coverage_full"] += rep.coverage_full
                smart["coverage_budget_overflow"] += \
                    rep.coverage_budget_overflow
                smart["coverage_uncoverable"] += \
                    rep.coverage_uncoverable
                smart["issues"] += len(rep.issues)
                for qkey, art in artifacts.items():
                    for acc in art.accepted:
                        atext = acc.text
                        alias_pats = list(
                            art.coverage.by_alias.get(atext, ()))
                        if not alias_pats:
                            smart.setdefault("uncovered_aliases", 0)
                            smart["uncovered_aliases"] += 1
                            continue
                        for msg in _battery([atext]):
                            smart["alias_checked"] += 1
                            # Python-re approximation: \z -> \Z and
                            # \p{Pd} -> explicit dash set (Rust regex
                            # accepts \p natively; Python re does not).
                            hid = V1.content_matches_any(
                                msg, [_py_smart_pat(p)
                                      for p in alias_pats])
                            # Smart matching_mode="whole_message": the
                            # engine accepts iff smart normalize/1 keys
                            # (or compact forms) are equal — precise via
                            # same_answer, not an approximation. Class
                            # guards (negation_sensitive etc.) are not
                            # replayed here — documented residual.
                            eng_accept = SN.same_answer(msg, acc.norm)
                            if eng_accept:
                                if not hid:
                                    smart["alias_miss"] += 1
                                    smart_misses.append(
                                        {"rev": int(rev["id"]),
                                         "q": qkey, "msg": msg[:60]})
                            elif hid:
                                smart["alias_over"] += 1
            except Exception as exc:  # noqa: BLE001 — report, don't abort
                smart.setdefault("compile_errors", []).append(
                    {"rev": int(rev["id"]),
                     "err": f"{type(exc).__name__}:{exc}"[:120]})
        rev_report.append(rev_stats)

    out = {
        "revisions": len(revs),
        "by_compat_status": {},
        "legacy": legacy,
        "smart": smart,
        "alias_preservation": {
            "source_aliases": alias_src,
            "accepted_keys": alias_kept},
        "smart_misses_sample": smart_misses[:40],
        "per_revision": rev_report,
    }
    for r in revs:
        s = r["compat_status"] or "?"
        out["by_compat_status"].setdefault(s, 0)
        out["by_compat_status"][s] += 1
    eligible = legacy["questions"]
    out["admission_rate"] = (
        round(legacy["admitted"] / eligible, 4) if eligible else None)
    miss_file = os.environ.get("QT2_DIFF_MISS_FILE")
    if miss_file:
        with open(miss_file, "w", encoding="utf-8") as f:
            json.dump({"misses_admitted": [m for m in misses
                                           if m["admitted"]],
                       "misses_total": len(misses),
                       "overs_total": len(overs)}, f,
                      ensure_ascii=False)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if misses:
        print("COVERAGE MISSES (first 40):",
              json.dumps(misses[:40], ensure_ascii=False))
    if overs:
        print("OVER-COVERAGE (first 20):",
              json.dumps(overs[:20], ensure_ascii=False))
    if excluded:
        print("EXCLUDED (first 40):",
              json.dumps(excluded[:40], ensure_ascii=False))
    await pool.close()
    ok = (legacy["misses_admitted"] == 0
          and not smart.get("compile_errors"))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
