"""Read-only A/B evaluation: current legacy coverage policy vs the
proposed whole-message contract (answer-contract/wm-1).

For every question of every V2 revision, on the SAME message battery
(plus adversarial negatives and numeric/identifier collisions),
reports for each policy:

  - admission (coverage playable), misses among admitted,
    over-coverage / false blocks (categorized),
  - source-alias preservation,
  - regex budgets (pattern count, max length, budget rejections),
  - intentional behaviour changes (old-engine accepts XOR
    new-engine accepts; new-accepts-old-rejects would be a defect).

No runtime module is wired: ``answer_contract`` is imported only by
this script. Run on Railway:
  PYTHONPATH=/app python /data/qt2probe/policy_ab.py
"""
import asyncio
import json
import os
import re
import sys

sys.path.insert(0, "/app")

import asyncpg

from services.quiz_time import automod as V1
from services.quiz_time.v2 import answer_contract as AC
from services.quiz_time.v2 import answer_contract_wm2 as W2
from services.quiz_time.v2 import automod as AM
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.session import match_answer_spec

PLAYABLE = C.PLAYABLE_ANSWER_KINDS


def _hide(content: str, patterns: list[str]) -> bool:
    py = [p.replace("\\z", "\\Z") for p in patterns]
    return V1.content_matches_any(content, py)


def _hide_current(content: str, cov) -> bool:
    return AM.match_hidden_answer(content, cov) is not None


def _battery(keys: list[str], spec: C.AnswerSpec) -> set[str]:
    """Positive + adversarial-negative message battery per question."""
    out: set[str] = set()
    aliases = [str(a) for a in (getattr(spec, "aliases", None) or [])
               if str(a).strip()]
    for k in keys + aliases:
        if not k:
            continue
        out.update({
            k, k.upper(), k.lower(), k.title(),
            "  " + k + "  ", "(" + k + ")", k + "!", "?" + k,
            k.replace(" ", "-"), k.replace(" ", "_"),
            k.replace(" ", "."),
        })
        words = k.split()
        if len(words) >= 2:
            out.add(words[0] + " " + " ".join(words[1:]).upper())
            # spaced letters for short single tokens
        if len(k) <= 12 and " " not in k:
            out.add(" ".join(k))          # п а р и ж style
            out.add("-".join(k))
        # script-mix: first token native, rest transliterated
        wk_n, _ = AC.contract_keys(k, transliterate=False)
        wk_t, _ = AC.contract_keys(k, transliterate=True)
        nt, tt = wk_n.split(), wk_t.split()
        if len(nt) >= 2 and nt != tt:
            mixed = " ".join([nt[0]] + tt[1:])
            out.add(mixed)
            mixed2 = " ".join(tt[:1] + nt[1:])
            out.add(mixed2)
        # adversarial negatives — whole-message contract must reject
        out.update({
            "не " + k, "not " + k, k + " или " + (aliases[0] or "x"),
            "ответ: " + k, "ответ - " + k, "это " + k + " точно",
            k + " 2024", "2024 " + k, "а) " + k + " б) x",
            "x" + k, k + "x", k + " " + k,
            "думаю что " + k, "мой ответ " + k,
        })
        # numeric / identifier collisions on protected spans
        for m in re.finditer(r"[0-9a-z]+(?:[.,:/\\_+\-][0-9a-z]+)+", k.lower()):
            span = m.group(0)
            if not any(c.isdigit() for c in span):
                continue
            variants = {
                span.replace(".", ""), span.replace(".", " "),
                span.replace(".", ","), span.replace(".", "-"),
                span.replace("-", ""), span.replace("-", " "),
                span.replace(":", ""), span.replace("/", ""),
                span.replace("_", ""),
            }
            for v in variants:
                out.add(k[:m.start()] + v + k[m.end():])
    # composite: lone parts must NOT be accepted
    comp = getattr(spec, "composite", None) or ()
    for p in comp:
        if str(p).strip():
            out.add(str(p).strip())
    return {m for m in out if m}


def _over_cat(msg: str) -> str:
    m = msg.lower()
    if m.startswith(("не ", "not ")):
        return "negation"
    if " или " in m or " or " in m:
        return "cross_negative"
    if " ответ" in m or m.startswith(
            ("ответ", "это ", "думаю", "мой ", "2024", "а)")):
        return "surrounding_text"
    if re.match(r"^\S+\s+\S+", m) and " " in m.strip():
        return "interleave"
    return "punct_ws"


async def main() -> int:
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"])
    async with pool.acquire() as conn:
        revs = await conn.fetch(
            """SELECT id, pack_id, revision, compat_status, ir
               FROM quiz_v2_revisions ORDER BY pack_id, revision""")

    pol = {p: {"questions": 0, "admitted": 0, "engine_accept": 0,
               "automod_hide": 0, "misses": 0, "misses_admitted": 0,
               "over_coverage": 0, "over_by_cat": {},
               "patterns_total": 0, "max_pat_len": 0,
               "rejected": {}, "alias_src": 0, "alias_kept": 0,
               "adm_rate": None, "omitted_variants": 0}
           for p in ("current", "wm1", "wm2")}
    changes = {"old_accept_new_reject": 0, "new_accept_old_reject": 0,
               "both": 0, "neither": 0}
    changes_wm2 = {"old_accept_new_reject": 0,
                   "new_accept_old_reject": 0, "both": 0, "neither": 0}
    change_samples = {"tighten": [], "loosen": []}
    change_samples_wm2 = {"tighten": [], "loosen": []}
    per_kind = {}
    wm_miss_samples, wm_over_samples = [], []

    for rev in revs:
        ir = rev["ir"] if isinstance(rev["ir"], dict) else json.loads(
            rev["ir"])
        questions = []
        for rd in ir.get("rounds") or []:
            for th in rd.get("themes") or []:
                questions.extend(th.get("questions") or [])
        for q in questions:
            try:
                spec = C.AnswerSpec.from_dict(q.get("answer") or {})
            except Exception:  # noqa: BLE001
                spec = None
            if spec is None or spec.kind not in PLAYABLE:
                continue
            keys = AM.accepted_answer_keys(spec)
            src_aliases = [str(a).strip() for a in
                           (getattr(spec, "aliases", None) or [])
                           if str(a).strip()] or \
                ([" + ".join(str(p) for p in spec.composite
                             if str(p).strip())]
                 if spec.kind == C.AnswerKind.COMPOSITE else [])
            battery = _battery(keys, spec)
            kind = spec.kind.value
            per_kind.setdefault(
                kind, {"current": 0, "wm1": 0, "wm2": 0})

            cov_c = AM.build_answer_coverage(spec)
            cov_w = AC.contract_coverage(spec)
            art_2 = W2.compile_wm2(spec)
            adm_c = bool(cov_c.patterns) and not cov_c.rejected
            adm_w = cov_w.playable
            adm_2 = art_2.playable
            for p, adm in (("current", adm_c), ("wm1", adm_w),
                           ("wm2", adm_2)):
                pol[p]["questions"] += 1
                per_kind[kind][p] += 1
                if adm:
                    pol[p]["admitted"] += 1
                else:
                    if p == "wm2":
                        for rs in art_2.rejected:
                            pol[p]["rejected"][rs] = \
                                pol[p]["rejected"].get(rs, 0) + 1
                    else:
                        cov = cov_c if p == "current" else cov_w
                        for r in cov.rejected:
                            rs = r.reason if hasattr(r, "reason") \
                                else str(r)
                            pol[p]["rejected"][rs] = \
                                pol[p]["rejected"].get(rs, 0) + 1
            # alias preservation — scoped to each policy's admitted
            # questions (excluded questions cannot lose playable
            # aliases by definition).
            for p, adm in (("current", adm_c), ("wm1", adm_w),
                           ("wm2", adm_2)):
                if not adm:
                    continue
                pol[p]["alias_src"] += len(src_aliases)
                if p == "current":
                    pol[p]["alias_kept"] += len(keys)
                elif p == "wm1":
                    if all(any(AC.contract_keys(a)[0] == f.word_key
                               for f in AC.accepted_forms(spec))
                           for a in src_aliases):
                        pol[p]["alias_kept"] += len(src_aliases)
                else:
                    cov2 = set(art_2.covered)
                    if spec.kind == C.AnswerKind.COMPOSITE:
                        comp_src = "".join(
                            str(pp).strip() for pp in spec.composite
                            if str(pp).strip())
                        ok2 = comp_src in cov2
                    else:
                        ok2 = all(a in cov2 for a in src_aliases)
                    if ok2:
                        pol[p]["alias_kept"] += len(src_aliases)

            # pattern budgets (admitted questions only)
            for p, cov, adm in (("current", cov_c, adm_c),
                                ("wm1", cov_w, adm_w),
                                ("wm2", art_2, adm_2)):
                if not adm:
                    continue
                pats = cov.patterns
                pol[p]["patterns_total"] += len(pats)
                for pat in pats:
                    pol[p]["max_pat_len"] = max(
                        pol[p]["max_pat_len"], len(pat))
                if p == "wm2":
                    pol[p]["omitted_variants"] += len(art_2.omitted)

            # per-message differential
            for msg in battery:
                eng_c = match_answer_spec(spec, msg)
                eng_w = AC.contract_match(spec, msg)
                eng_2 = W2.wm2_match(art_2, msg)
                # wm2 match IS a pattern hit — hide == match by
                # construction (single artifact).
                if eng_c and eng_w:
                    changes["both"] += 1
                elif eng_c and not eng_w:
                    changes["old_accept_new_reject"] += 1
                    if len(change_samples["tighten"]) < 15:
                        change_samples["tighten"].append(
                            {"kind": kind, "msg": msg[:70]})
                elif eng_w and not eng_c:
                    changes["new_accept_old_reject"] += 1
                    if len(change_samples["loosen"]) < 15:
                        change_samples["loosen"].append(
                            {"kind": kind, "msg": msg[:70]})
                else:
                    changes["neither"] += 1
                # wm2 vs current engine differential
                if eng_c and eng_2:
                    changes_wm2["both"] += 1
                elif eng_c and not eng_2:
                    changes_wm2["old_accept_new_reject"] += 1
                    if len(change_samples_wm2["tighten"]) < 15:
                        change_samples_wm2["tighten"].append(
                            {"kind": kind, "msg": msg[:70]})
                elif eng_2 and not eng_c:
                    changes_wm2["new_accept_old_reject"] += 1
                    if len(change_samples_wm2["loosen"]) < 15:
                        change_samples_wm2["loosen"].append(
                            {"kind": kind, "msg": msg[:70]})
                else:
                    changes_wm2["neither"] += 1
                hid_c = _hide_current(msg, cov_c)
                hid_w = _hide(msg, cov_w.patterns)
                hid_2 = eng_2 is not None
                for p, eng, hid, adm in (
                        ("current", eng_c, hid_c, adm_c),
                        ("wm1", eng_w, hid_w, adm_w),
                        ("wm2", eng_2, hid_2, adm_2)):
                    if eng is not None:
                        pol[p]["engine_accept"] += 1
                        if hid:
                            pol[p]["automod_hide"] += 1
                        else:
                            pol[p]["misses"] += 1
                            if adm:
                                pol[p]["misses_admitted"] += 1
                            if p == "wm1" and len(wm_miss_samples) < 20:
                                wm_miss_samples.append(
                                    {"kind": kind, "msg": msg[:70]})
                    elif hid:
                        pol[p]["over_coverage"] += 1
                        cat = _over_cat(msg)
                        pol[p]["over_by_cat"][cat] = \
                            pol[p]["over_by_cat"].get(cat, 0) + 1
                        if p == "wm1" and len(wm_over_samples) < 20:
                            wm_over_samples.append(
                                {"kind": kind, "cat": cat,
                                 "msg": msg[:70]})

    for p, pv in pol.items():
        q = pv["questions"]
        pv["adm_rate"] = round(pv["admitted"] / q, 4) if q else None

    out = {
        "contract_version": AC.CONTRACT_VERSION,
        "policies": pol,
        "engine_behavior_changes": changes,
        "engine_behavior_changes_wm2": changes_wm2,
        "change_samples": change_samples,
        "change_samples_wm2": change_samples_wm2,
        "per_kind_questions": per_kind,
        "wm1_miss_samples": wm_miss_samples,
        "wm1_over_samples": wm_over_samples,
    }
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
