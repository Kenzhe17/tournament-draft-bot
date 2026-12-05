"""Corpus differential + canonical admission — BEFORE/AFTER runner.

--mode before  injects pre-fix automod modules (old separators, no
               phrase layer, no admission coverage gate) so results are
               comparable on the SAME corpus.
--mode after   uses deployed code (canonical coverage in
               preflight.classify_admission).

Reports per mode:
  - admission_report playable counts (canonical gate — what
    load_revision_plan / selection / preview / Library consume);
  - coverage misses among ADMITTED questions (engine-accept & !hide);
  - over-coverage BREAKDOWN by category x admitted/excluded;
  - excluded questions + reasons;
  - plan-exclusion proof: coverage-rejected keys absent from both
    playable_keys and supported_keys (cannot enter SessionPlan).

Run on Railway:  python /data/qt2probe/corpus_diff_ab.py --mode after
"""
import argparse
import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, "/app")

_MODE = "after"
_ap = argparse.ArgumentParser()
_ap.add_argument("--mode", choices=["before", "after"], default="after")
_ARGS = _ap.parse_args()
_MODE = _ARGS.mode

if _MODE == "before":
    # Fully initialise the REAL packages first (v2/__init__ imports
    # .automod eagerly), then swap in pre-fix modules and rebind the
    # package attributes so `from pkg import mod` resolves OLD code.
    import services.quiz_time  # noqa: F401
    import services.quiz_time.v2  # noqa: F401
    import services.quiz_time.v2.automod  # noqa: F401
    import services.quiz_time.v2.preflight  # noqa: F401
    import services.quiz_time.automod  # noqa: F401

    def _load(name: str, path: str):
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    _v1 = _load("services.quiz_time.automod",
                "/data/qt2probe/before_v1.py")
    sys.modules["services.quiz_time.automod"] = _v1
    setattr(sys.modules["services.quiz_time"], "automod", _v1)
    _v2 = _load("services.quiz_time.v2.automod",
                "/data/qt2probe/before_v2am.py")
    sys.modules["services.quiz_time.v2.automod"] = _v2
    setattr(sys.modules["services.quiz_time.v2"], "automod", _v2)
    _pf = _load("services.quiz_time.v2.preflight",
                "/data/qt2probe/before_pf.py")
    sys.modules["services.quiz_time.v2.preflight"] = _pf
    setattr(sys.modules["services.quiz_time.v2"], "preflight", _pf)

import asyncpg

from services.quiz_time.v2 import automod as AM
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import preflight as PF
from services.quiz_time.v2.session import match_answer_spec

PREPARED = Path("/data/quiz_time_v2/prepared")


def _battery(keys: list[str]) -> list[tuple[str, str]]:
    """(message, category) — categories map to the review taxonomy:
    canonical / case / punct_edge / punct_inner / interleave /
    surrounding_text / negation / cross_negative."""
    out: list[tuple[str, str]] = []
    for k in keys:
        out += [(k, "canonical"), (k.upper(), "case"),
                (k.lower(), "case"), (k + "!", "punct_edge"),
                ("  " + k + "  ", "punct_edge"),
                ("(" + k + ")", "punct_edge"),
                (k.replace(" ", "-"), "punct_inner"),
                ("не " + k, "negation")]
        w = k.split()
        if len(w) >= 2:
            out.append((w[0] + " x " + " ".join(w[1:]), "interleave"))
            out.append(("ответ: " + k, "surrounding_text"))
    return out


async def main() -> int:
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"])
    async with pool.acquire() as conn:
        revs = await conn.fetch(
            """SELECT id, pack_id, revision, compat_status, ir,
                      asset_manifest
               FROM quiz_v2_revisions ORDER BY pack_id, revision""")
    stats = {"questions": 0, "coverage_admitted": 0,
             "admission_playable": 0, "engine_accept": 0,
             "automod_hide": 0, "coverage_miss": 0,
             "misses_admitted": 0, "over_coverage": 0,
             "excluded_reasons": {}, "overs_by_cat": {},
             "plan_violations": 0}
    misses, overs, excluded = [], [], []
    per_rev = []

    for rev in revs:
        ir = rev["ir"] if isinstance(rev["ir"], dict) else json.loads(
            rev["ir"])
        man_raw = rev["asset_manifest"]
        man = man_raw if isinstance(man_raw, list) else json.loads(
            man_raw or "[]")
        manifest = [C.AssetManifestEntry.from_dict(a) for a in man]
        try:
            pkg = C.ir_package_from_dict(ir)
        except Exception:  # noqa: BLE001
            pkg = None
        questions = []
        for rd in ir.get("rounds") or []:
            for th in rd.get("themes") or []:
                questions.extend(th.get("questions") or [])

        # ---- canonical admission (what all consumers share) ----
        playable_keys: set[str] = set()
        supported_keys: set[str] = set()
        verdicts: dict[str, PF.QuestionAdmission] = {}
        if pkg is not None:
            try:
                adm = PF.admission_report(
                    pkg, manifest,
                    revision_id=int(rev["id"]), prepared_dir=PREPARED)
                for v in adm.questions:
                    verdicts[v.question_key] = v
                    if v.playable:
                        playable_keys.add(v.question_key)
                    elif v.status == PF.AdmissionStatus.SUPPORTED:
                        supported_keys.add(v.question_key)
            except Exception as exc:  # noqa: BLE001
                stats.setdefault("admission_errors", []).append(
                    {"rev": int(rev["id"]),
                     "err": f"{type(exc).__name__}:{exc}"[:100]})

        # cross-question negatives
        specs, keys_per_q = [], []
        for q in questions:
            try:
                spec = C.AnswerSpec.from_dict(q.get("answer") or {})
            except Exception:  # noqa: BLE001
                spec = None
            specs.append(spec)
            keys = AM.accepted_answer_keys(spec) if spec else []
            keys_per_q.append(keys)
        other_aliases = [k[0] for k in keys_per_q if k]

        rv = {"rev": int(rev["id"]), "compat": rev["compat_status"],
              "questions": 0, "admitted": 0, "misses": 0, "overs": 0,
              "excluded": {}}
        for qi, (q, spec, keys) in enumerate(
                zip(questions, specs, keys_per_q)):
            if spec is None:
                continue
            qkey = q.get("question_key") or f"#{qi}"
            stats["questions"] += 1
            rv["questions"] += 1
            cov = AM.build_answer_coverage(spec)
            cov_admitted = bool(cov.patterns) and not cov.rejected
            # canonical admission verdict for THIS question
            v = verdicts.get(qkey)
            canon_playable = bool(v is not None and v.playable)
            plan_admitted = qkey in playable_keys \
                or qkey in supported_keys
            if canon_playable:
                stats["admission_playable"] += 1
            if cov_admitted:
                stats["coverage_admitted"] += 1
            # ---- plan-exclusion proof (after-mode) ----
            if _MODE == "after" and not cov_admitted and plan_admitted:
                stats["plan_violations"] += 1
            if not cov_admitted:
                reasons = [r.reason for r in cov.rejected] or [
                    "no_patterns"]
                for r in reasons:
                    stats["excluded_reasons"][r] = \
                        stats["excluded_reasons"].get(r, 0) + 1
                    rv["excluded"][r] = rv["excluded"].get(r, 0) + 1
                excluded.append({"rev": int(rev["id"]), "q": qkey,
                                 "canon_status":
                                     v.status if v else "?",
                                 "canon_reason":
                                     v.primary_reason if v else "?"})
            if cov_admitted:
                stats_q_admitted = True
                rv["admitted"] += 1
            else:
                stats_q_admitted = False
            battery = _battery(keys)
            for oa in other_aliases:
                if oa not in keys:
                    battery.append((oa, "cross_negative"))
            for msg, cat in battery:
                eng = match_answer_spec(spec, msg)
                hide = AM.match_hidden_answer(msg, cov) is not None
                if eng is not None:
                    stats["engine_accept"] += 1
                    if hide:
                        stats["automod_hide"] += 1
                    else:
                        stats["coverage_miss"] += 1
                        if stats_q_admitted:
                            stats["misses_admitted"] += 1
                        rv["misses"] += 1
                        misses.append({"rev": int(rev["id"]),
                                       "q": qkey, "cat": cat,
                                       "admitted": stats_q_admitted,
                                       "msg": msg[:60]})
                elif hide:
                    stats["over_coverage"] += 1
                    rv["overs"] += 1
                    slot = stats["overs_by_cat"].setdefault(
                        cat, {"admitted": 0, "excluded": 0})
                    slot["admitted" if stats_q_admitted
                         else "excluded"] += 1
                    overs.append({"rev": int(rev["id"]), "q": qkey,
                                  "cat": cat, "msg": msg[:60]})
        per_rev.append(rv)
    await pool.close()

    eligible = stats["questions"]
    out = {"mode": _MODE, "revisions": len(revs),
           "admission_rate_canonical":
               round(stats["admission_playable"] / eligible, 4)
               if eligible else None,
           "coverage_admission_rate":
               round(stats["coverage_admitted"] / eligible, 4)
               if eligible else None,
           **stats, "per_revision": per_rev}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    print("MISSES(admitted only):",
          json.dumps([m for m in misses if m["admitted"]][:40],
                     ensure_ascii=False))
    print("OVERS by cat:", json.dumps(stats["overs_by_cat"],
                                      ensure_ascii=False))
    print("EXCLUDED:", json.dumps(excluded[:40], ensure_ascii=False))
    return 0 if stats["misses_admitted"] == 0 \
        and stats["plan_violations"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
