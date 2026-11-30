#!/usr/bin/env python3
"""Session-25 deep per-game content checks (game-aware invariants).

Complements audit_event_catalog.py with checks that need game semantics:
- missing_letters: mask must match word length, agree on visible chars,
  hide a sane number of letters; word charset/category sanity.
- association_quiz: hints must not contain the answer or aliases;
  answer uniqueness after normalization; accepted[0]==answer.
- speed_typing: per-lang distribution, phrase==accepted[0] invariant,
  phrase charset per lang, duplicate phrases.
- cross-catalog: normalized answer overlap vs bundled legacy catalogs
  and across the new catalogs (same answer string in 2+ games).

Usage: python tools/audit/deep_content_audit.py <dir-with-jsons> [legacy_dir]
Stdlib only. Prints findings as [P0|P1|P2] lines + stats JSON.
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path

CYR = re.compile(r"[а-яё]", re.I)
LAT = re.compile(r"[a-z]", re.I)
KK_EXTRA = set("әіңғүұқөһ")


def norm(t: str) -> str:
    t = unicodedata.normalize("NFKC", t or "").casefold()
    t = t.replace("ё", "е")
    return re.sub(r"\s+", " ", t).strip()


def strip_punct(t: str) -> str:
    return re.sub(r"[^\w\s]", "", t, flags=re.UNICODE)


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def check_missing_letters(d: dict, fn: str):
    out = []
    seen = {}
    hidden_hist = {}
    for i, e in enumerate(d.get("entries", [])):
        tag = f"{fn}:entries[{i}]({e.get('id')})"
        w, m = e.get("word"), e.get("mask")
        if not isinstance(w, str) or not isinstance(m, str):
            out.append(("P0", f"{tag}: missing word/mask"))
            continue
        if len(m) != len(w):
            out.append(("P0", f"{tag}: mask length {len(m)} != word {len(w)} ({w!r} vs {m!r})"))
            continue
        bad = [j for j, (wc, mc) in enumerate(zip(w, m))
               if mc != "_" and mc.lower() != wc.lower()]
        if bad:
            out.append(("P0", f"{tag}: mask reveals wrong chars at {bad}: {m!r} vs {w!r}"))
        hidden = sum(1 for mc in m if mc == "_")
        hidden_hist[hidden] = hidden_hist.get(hidden, 0) + 1
        if hidden == 0:
            out.append(("P0", f"{tag}: mask hides nothing: {m!r}"))
        if hidden == len(w):
            out.append(("P1", f"{tag}: mask hides everything: {m!r}"))
        # visible fraction sanity: >70% visible makes it trivial
        if hidden / len(w) < 0.25 and len(w) >= 5:
            out.append(("P2", f"{tag}: hides <25% of letters ({m!r})"))
        nw = norm(w)
        if nw in seen:
            out.append(("P0", f"{tag}: duplicate word of {seen[nw]}"))
        else:
            seen[nw] = e.get("id")
        if not CYR.search(w):
            out.append(("P1", f"{tag}: non-cyrillic word {w!r}"))
    out.append(("P2", f"{fn}: mask hidden-count histogram {dict(sorted(hidden_hist.items()))}"))
    return out


def check_association(d: dict, fn: str):
    out = []
    seen_ans, seen_hints = {}, {}
    for i, e in enumerate(d.get("entries", [])):
        tag = f"{fn}:entries[{i}]({e.get('id')})"
        ans = e.get("answer")
        hints = e.get("hints")
        acc = e.get("accepted") or []
        if not isinstance(ans, str) or not ans.strip():
            out.append(("P0", f"{tag}: missing answer"))
            continue
        if not isinstance(hints, list) or len(hints) < 2:
            out.append(("P1", f"{tag}: fewer than 2 hints"))
            hints = hints if isinstance(hints, list) else []
        na = strip_punct(norm(ans))
        for h in hints:
            nh = strip_punct(norm(str(h)))
            if na and na in nh:
                out.append(("P0", f"{tag}: hint leaks answer {h!r}"))
        if acc and norm(acc[0]) != norm(ans):
            out.append(("P1", f"{tag}: accepted[0] != answer"))
        for a in acc:
            na2 = strip_punct(norm(a))
            if na2 and any(na2 in strip_punct(norm(str(h))) for h in hints):
                out.append(("P0", f"{tag}: hint leaks alias {a!r}"))
        if na in seen_ans:
            out.append(("P2", f"{tag}: repeated answer of {seen_ans[na]}"))
        else:
            seen_ans[na] = e.get("id")
        hk = "|".join(sorted(strip_punct(norm(str(h))) for h in hints))
        if hk in seen_hints:
            out.append(("P1", f"{tag}: duplicate hint-set of {seen_hints[hk]}"))
        else:
            seen_hints[hk] = e.get("id")
    return out


def check_speed_typing(d: dict, fn: str):
    out = []
    seen = {}
    lang_stats = {}
    for i, e in enumerate(d.get("entries", [])):
        tag = f"{fn}:entries[{i}]({e.get('id')})"
        ph = e.get("phrase")
        acc = e.get("accepted") or []
        lang = e.get("lang")
        lang_stats[lang] = lang_stats.get(lang, 0) + 1
        if not isinstance(ph, str) or not ph.strip():
            out.append(("P0", f"{tag}: missing phrase"))
            continue
        if acc and norm(acc[0]) != norm(ph):
            out.append(("P1", f"{tag}: accepted[0] != phrase"))
        np_ = norm(ph)
        if np_ in seen:
            out.append(("P0", f"{tag}: duplicate phrase of {seen[np_]}"))
        else:
            seen[np_] = e.get("id")
        if lang == "ru" and not CYR.search(ph):
            out.append(("P1", f"{tag}: lang=ru but phrase lacks cyrillic: {ph!r}"))
        if lang == "en" and not LAT.search(ph):
            out.append(("P1", f"{tag}: lang=en but phrase lacks latin: {ph!r}"))
        if lang == "kk" and not (CYR.search(ph) or KK_EXTRA & set(ph.lower())):
            out.append(("P2", f"{tag}: lang=kk phrase looks non-kazakh: {ph!r}"))
        if len(ph) > 120:
            out.append(("P2", f"{tag}: phrase very long ({len(ph)} chars)"))
    out.append(("P2", f"{fn}: per-lang counts {lang_stats}"))
    return out


def main() -> int:
    root = Path(sys.argv[1])
    legacy = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    all_findings = []
    answer_owner = {}  # normalized answer -> (game, id)

    files = sorted(root.rglob("*.json"))
    # pass 1: per-game checks + collect answers
    for p in files:
        if "__pycache__" in p.parts:
            continue
        d = load(p)
        game = d.get("game") or p.stem
        if game == "missing_letters":
            f = check_missing_letters(d, p.name)
        elif game == "association_quiz":
            f = check_association(d, p.name)
        elif game == "speed_typing":
            f = check_speed_typing(d, p.name)
        else:
            f = [("P2", f"{p.name}: no deep checker for game {game!r}")]
        for sev, msg in f:
            print(f"[{sev}] {msg}")
            all_findings.append((sev, game, msg))
        for e in d.get("entries", []):
            if not isinstance(e, dict):
                continue
            ans = e.get("answer") or e.get("word") or e.get("phrase")
            if isinstance(ans, str) and ans.strip():
                key = strip_punct(norm(ans))
                if key:
                    if key in answer_owner and answer_owner[key][0] != game:
                        print(f"[P1] cross-game duplicate answer {ans!r}: "
                              f"{answer_owner[key]} vs {game}:{e.get('id')}")
                        all_findings.append(("P1", game,
                                             f"cross-game dup answer {ans!r}"))
                    else:
                        answer_owner[key] = (game, e.get("id"))

    # pass 2: overlap vs legacy bundled catalogs
    if legacy and legacy.is_dir():
        for lp in sorted(legacy.glob("*.json")):
            try:
                ld = load(lp)
            except Exception:
                continue
            lg = ld.get("game") or lp.stem
            for e in ld.get("entries", []):
                if not isinstance(e, dict):
                    continue
                ans = e.get("answer") or e.get("word")
                if isinstance(ans, str):
                    key = strip_punct(norm(ans))
                    if key in answer_owner:
                        g2, i2 = answer_owner[key]
                        print(f"[P2] new-game answer {ans!r} also in legacy "
                              f"{lg}:{e.get('id')} (as {g2}:{i2})")
                        all_findings.append(("P2", g2,
                                             f"overlap with legacy {lg}"))
    p0 = sum(1 for s, _, _ in all_findings if s == "P0")
    p1 = sum(1 for s, _, _ in all_findings if s == "P1")
    p2 = sum(1 for s, _, _ in all_findings if s == "P2")
    print(f"\nfindings: P0={p0} P1={p1} P2={p2}")
    return 1 if p0 or p1 else 0


if __name__ == "__main__":
    sys.exit(main())
