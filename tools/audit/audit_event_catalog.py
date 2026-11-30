#!/usr/bin/env python3
"""Independent content/media validator for Spontaneous Events catalogs.

Session 25 (audit/events-content). Validates catalog JSON files and media
manifests against the criteria from session prompts 01-23 and the approved
EVENT_EXTENSION_CONTRACT.md (when available).

Usage:
    python tools/audit/audit_event_catalog.py <catalog.json> [more.json ...]
    python tools/audit/audit_event_catalog.py --manifest <manifest.json> --root <dir>
    python tools/audit/audit_event_catalog.py --scan content/events

Exit codes: 0 = no P0/P1 findings, 1 = findings present, 2 = usage/IO error.
Severity model:
    P0 - breaks correctness/safety (dup ids, answer in prompt, bad schema)
    P1 - spec violation likely to fail review (missing source/rights, bad media meta)
    P2 - quality/coverage warning (low counts, difficulty skew, missing aliases)

Stdlib only. Deterministic. No network access.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

SCHEMA_KEYS = {"schema_version", "content_version", "locale", "game", "entries"}
DIFFICULTIES = {"easy", "medium", "hard"}
LOCALES = {"ru", "en", "kk", "ru-RU", "en-US", "kk-KZ", "mixed"}
MEDIA_MIME = {
    "image/png", "image/jpeg", "image/webp", "image/gif",
    "video/mp4", "audio/mpeg", "audio/ogg",
}
MIN_ENTRIES_DEFAULT = 30  # floor used for P2 coverage warning

# Content Quality Gate 2.0: recommended difficulty weights.
DIFFICULTY_TARGET = {"easy": 0.50, "medium": 0.35, "hard": 0.15}
DIFFICULTY_TOLERANCE = 0.10  # ±10pp before P2 warning

_WS_RE = re.compile(r"\s+")


def norm(text: Any) -> str:
    """Aggressive normalization for duplicate/answer-leak checks."""
    if not isinstance(text, str):
        return ""
    t = unicodedata.normalize("NFKC", text).casefold()
    t = t.replace("ё", "е")
    t = _WS_RE.sub(" ", t).strip()
    return t


def strip_punct(text: str) -> str:
    return re.sub(r"[^\w\s]", "", text, flags=re.UNICODE)


def near_dup_key(text: str) -> str:
    """Key for near-duplicate detection: sorted significant tokens."""
    toks = [t for t in strip_punct(norm(text)).split() if len(t) > 2]
    return " ".join(sorted(toks))


def levenshtein(a: str, b: str, cap: int = 3) -> bool:
    """True if edit distance <= cap (bounded)."""
    if abs(len(a) - len(b)) > cap:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        row_min = i
        for j, cb in enumerate(b, 1):
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            cur.append(v)
            row_min = min(row_min, v)
        if row_min > cap:
            return False
        prev = cur
    return prev[-1] <= cap


def check_str_field(e: dict, key: str, errors: list, tag: str,
                    min_len: int = 1) -> str | None:
    v = e.get(key)
    if not isinstance(v, str) or len(v.strip()) < min_len:
        errors.append(("P0", f"{tag}: missing/empty '{key}'"))
        return None
    return v


def validate_catalog_file(path: Path, game_hint: str | None = None,
                          min_entries: int = MIN_ENTRIES_DEFAULT
                          ) -> tuple[list[tuple[str, str]], dict]:
    """Return (findings, stats). findings = list[(severity, message)]."""
    findings: list[tuple[str, str]] = []
    stats: dict[str, Any] = {"file": str(path), "entries": 0}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report any parse failure
        return [("P0", f"unreadable/invalid JSON: {exc}")], stats
    if not isinstance(data, dict):
        return [("P0", "catalog root is not an object")], stats

    missing_keys = SCHEMA_KEYS - set(data)
    extra_keys = set(data) - SCHEMA_KEYS - {"media", "sources", "notes"}
    if missing_keys:
        findings.append(("P0", f"missing root keys: {sorted(missing_keys)}"))
    if extra_keys:
        findings.append(("P2", f"unexpected root keys: {sorted(extra_keys)}"))

    game = data.get("game") or game_hint or path.stem
    stats["game"] = game
    stats["schema_version"] = data.get("schema_version")
    stats["content_version"] = data.get("content_version")
    stats["locale"] = data.get("locale")

    if data.get("locale") not in LOCALES:
        findings.append(("P1", f"locale {data.get('locale')!r} not in {sorted(LOCALES)}"))
    if not data.get("schema_version"):
        findings.append(("P1", "schema_version missing/empty"))
    if not data.get("content_version"):
        findings.append(("P2", "content_version missing"))

    entries = data.get("entries")
    if not isinstance(entries, list):
        findings.append(("P0", "entries is not a list"))
        return findings, stats
    stats["entries"] = len(entries)
    if len(entries) < min_entries:
        findings.append(("P2", f"only {len(entries)} entries (< {min_entries})"))

    seen_ids: set[str] = set()
    seen_answers: dict[str, str] = {}
    seen_prompts: dict[str, str] = {}
    seen_near: dict[str, str] = {}
    seen_prompts: dict[str, str] = {}
    diff_count: dict[str, int] = {}
    enabled_count = 0
    # provenance: root-level sources/provenance block OR per-entry fields
    has_sources = bool(data.get("sources") or data.get("provenance")
                       or data.get("license"))
    lang_fields = {"ru": 0, "en": 0, "kk": 0}

    for idx, e in enumerate(entries):
        if not isinstance(e, dict):
            findings.append(("P0", f"entries[{idx}]: not an object"))
            continue
        eid = e.get("id")
        tag = f"entries[{idx}]({eid})" if isinstance(eid, str) else f"entries[{idx}]"

        if not isinstance(eid, str) or not eid.strip():
            findings.append(("P0", f"{tag}: missing stable id"))
        elif eid in seen_ids:
            findings.append(("P0", f"{tag}: duplicate id {eid!r}"))
        else:
            seen_ids.add(eid)
            if not re.fullmatch(r"[a-z0-9][a-z0-9_\-]*", eid):
                findings.append(("P2", f"{tag}: id not slug-safe: {eid!r}"))

        if "enabled" in e and not isinstance(e.get("enabled"), bool):
            findings.append(("P1", f"{tag}: enabled not bool"))
        if e.get("enabled", True):
            enabled_count += 1

        diff = e.get("difficulty")
        if diff not in DIFFICULTIES:
            findings.append(("P1", f"{tag}: bad difficulty {diff!r}"))
        else:
            diff_count[diff] = diff_count.get(diff, 0) + 1

        # prompt/answer fields: accept common spellings
        prompt = None
        for k in ("prompt", "question", "clue", "text", "phrase", "setup",
                  "caption"):
            if isinstance(e.get(k), str) and e[k].strip():
                prompt = e[k]
                break
        answer = None
        aliases: list[str] = []
        for k in ("answer", "answers", "accepted", "correct", "solution",
                  "word", "title"):
            v = e.get(k)
            if isinstance(v, str) and v.strip():
                answer = v
                break
            if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
                answer = v[0]
                aliases = [x for x in v if x != v[0]]
                break
        # word-game entries carry the answer in 'word' and have no separate
        # prompt (clue is generated at runtime) — don't treat it as a leak.
        if answer is not None and prompt == answer:
            prompt = None
        if prompt is None:
            if not any(isinstance(e.get(k), str) and e[k].strip()
                       for k in ("prompt", "question", "clue", "text",
                                 "phrase", "setup", "caption")):
                # entries like word-game legitimately have no prompt field
                if answer is None:
                    findings.append(("P0", f"{tag}: no prompt/question field found"))
        if answer is None:
            findings.append(("P1", f"{tag}: no answer/accepted field found"))

        if answer:
            np_ = norm(prompt) if prompt else ""
            na = norm(answer)
            sp = strip_punct(np_)
            # answer leak: full answer string or its core inside prompt.
            # Short answers (<4 chars) are checked on word boundaries only —
            # substring matching on 2-3 letter words is pure noise.
            def leaks(text_norm: str) -> bool:
                t = strip_punct(text_norm)
                if not t:
                    return False
                if len(t) >= 4:
                    return t in sp
                return re.search(rf"(?<!\w){re.escape(t)}(?!\w)", sp) is not None
            if prompt and na and leaks(na):
                findings.append(("P0", f"{tag}: prompt leaks answer {answer!r}"))
            if prompt:
                for a in aliases:
                    if leaks(norm(a)):
                        findings.append(("P0", f"{tag}: prompt leaks alias {a!r}"))
            # duplicate normalized prompts are P0; repeated answers across
            # different questions are only a P2 warning (legit in quiz games
            # where the question disambiguates, e.g. shared years/names).
            key = strip_punct(na)
            if key:
                if key in seen_answers:
                    findings.append(("P2", f"{tag}: repeated answer of {seen_answers[key]!r}"))
                else:
                    seen_answers[key] = str(eid)
                    # near-duplicate answer (edit distance <=2 on len>=6)
                    for prev_key, prev_id in list(seen_answers.items()):
                        if prev_id == str(eid):
                            continue
                        if len(key) >= 6 and len(prev_key) >= 6 and \
                                levenshtein(key, prev_key, cap=2):
                            findings.append(("P2", f"{tag}: near-dup answer of {prev_id}"))
                            break
            if prompt:
                pexact = norm(prompt)
                if pexact:
                    if pexact in seen_prompts:
                        findings.append(("P0", f"{tag}: exact duplicate prompt of {seen_prompts[pexact]}"))
                    else:
                        seen_prompts[pexact] = str(eid)
                pkey = near_dup_key(prompt)
                if pkey:
                    if pkey in seen_near:
                        findings.append(("P1", f"{tag}: near-duplicate prompt of {seen_near[pkey]}"))
                    else:
                        seen_near[pkey] = str(eid)
                        for prev_key, prev_id in list(seen_near.items()):
                            if prev_id == str(eid):
                                continue
                            if levenshtein(pkey, prev_key, cap=3) and \
                                    abs(len(pkey) - len(prev_key)) <= 3:
                                findings.append(("P2", f"{tag}: similar prompt to {prev_id}"))
                                break

        # multilingual alias coverage
        for lang in ("ru", "en", "kk"):
            v = e.get(f"answer_{lang}") or e.get(f"{lang}") or {}
            if isinstance(v, dict):
                v = v.get("answer") or v.get("text")
            if isinstance(v, str) and v.strip():
                lang_fields[lang] += 1
        cat = e.get("category")
        if cat is not None and not isinstance(cat, str):
            findings.append(("P1", f"{tag}: category not str"))

        # media reference sanity
        media = e.get("media") or e.get("asset") or e.get("image")
        if media is not None:
            if isinstance(media, str):
                if not re.fullmatch(r"[a-z0-9][a-z0-9_\-./]*", media):
                    findings.append(("P1", f"{tag}: suspicious media ref {media!r}"))
            elif isinstance(media, dict):
                for mk in ("file", "path", "url", "src"):
                    mv = media.get(mk)
                    if isinstance(mv, str) and mv.lower().startswith("http"):
                        findings.append(("P1", f"{tag}: runtime URL media forbidden: {mv!r}"))

    stats["enabled"] = enabled_count
    stats["difficulty"] = diff_count
    stats["lang_fields"] = lang_fields
    # provenance: root-level 'sources' block OR per-entry source fields
    entry_prov = 0
    for e in entries[:50]:
        if isinstance(e, dict) and any(
                e.get(k) for k in
                ("source_refs", "sources", "origin", "review_status",
                 "source", "license")):
            entry_prov += 1
    stats["has_sources"] = has_sources or entry_prov > 0
    stats["entry_provenance_sample"] = entry_prov
    if not stats["has_sources"]:
        findings.append(("P1", "catalog has no provenance (root 'sources' "
                                "or per-entry source_refs/origin)"))
    total = max(len(entries), 1)
    for d in DIFFICULTIES:
        share = diff_count.get(d, 0) / total
        if entries and share > 0.7:
            findings.append(("P2", f"difficulty '{d}' dominates ({share:.0%})"))
        target = DIFFICULTY_TARGET.get(d)
        if target is not None and entries and \
                abs(share - target) > DIFFICULTY_TOLERANCE:
            findings.append(("P2", f"difficulty '{d}' share {share:.0%} "
                                  f"deviates from gate target "
                                  f"{target:.0%} (±{DIFFICULTY_TOLERANCE:.0%})"))
    return findings, stats


def validate_manifest(manifest_path: Path, root: Path
                      ) -> tuple[list[tuple[str, str]], dict]:
    """Validate a media manifest: rights, hash, MIME, size, opaque names."""
    findings: list[tuple[str, str]] = []
    stats: dict[str, Any] = {"manifest": str(manifest_path), "assets": 0}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [("P0", f"unreadable manifest: {exc}")], stats
    raw = data.get("assets", data if isinstance(data, list) else None)
    if raw is None and isinstance(data, dict):
        # contract v1 form: {"assets": {asset_id: {file,mime,bytes,sha256,rights}}}
        amap = data.get("assets")
        if isinstance(amap, dict):
            assets = []
            for aid, spec in amap.items():
                if isinstance(spec, dict):
                    assets.append({"id": aid, **spec})
            stats["assets"] = len(assets)
        else:
            return [("P0", "manifest 'assets' neither list nor dict")], stats
    else:
        assets = raw
    if not isinstance(assets, list):
        return [("P0", "manifest 'assets' is not a list")], stats
    stats["assets"] = len(assets)

    for idx, a in enumerate(assets):
        if not isinstance(a, dict):
            findings.append(("P0", f"assets[{idx}]: not an object"))
            continue
        tag = a.get("id") or a.get("file") or f"assets[{idx}]"
        # provenance / rights
        for rk in ("source", "origin", "rights", "license", "attribution"):
            if rk in a and a[rk]:
                break
        else:
            findings.append(("P1", f"{tag}: no source/rights/attribution field"))
        # opaque filename check: must not contain answer/title-like words
        fname = str(a.get("file") or a.get("path") or "")
        base = Path(fname).name
        if not base or base in {".", ".."}:
            findings.append(("P0", f"{tag}: missing file name"))
        elif not re.fullmatch(r"[a-z0-9][a-z0-9_\-]*\.[a-z0-9]+", base):
            findings.append(("P1", f"{tag}: non-opaque filename {base!r}"))
        if re.search(r"(answer|title|name|logo|flag)[^/]*\.(png|jpe?g|webp)",
                     base, re.I):
            findings.append(("P2", f"{tag}: filename may reveal content: {base!r}"))
        # hash / mime / size
        sha = a.get("sha256") or a.get("hash") or a.get("checksum")
        if not sha:
            findings.append(("P1", f"{tag}: missing sha256/hash"))
        elif not re.fullmatch(r"[0-9a-fA-F]{64}", str(sha)):
            findings.append(("P2", f"{tag}: hash not sha256 hex: {sha!r}"))
        mime = a.get("mime") or a.get("content_type")
        if not mime:
            findings.append(("P1", f"{tag}: missing MIME type"))
        elif str(mime).lower() not in MEDIA_MIME:
            findings.append(("P2", f"{tag}: unusual MIME {mime!r}"))
        size = a.get("size") or a.get("bytes")
        if size is None:
            findings.append(("P1", f"{tag}: missing size"))
        elif not isinstance(size, int) or size <= 0:
            findings.append(("P1", f"{tag}: bad size {size!r}"))
        # file existence + hash verification when root given
        if fname:
            fpath = root / fname
            if not fpath.is_file():
                fpath = root / "assets" / base
            if fpath.is_file():
                stats["files_present"] = stats.get("files_present", 0) + 1
                if sha:
                    actual = hashlib.sha256(fpath.read_bytes()).hexdigest()
                    if actual.lower() != str(sha).lower():
                        findings.append(("P0", f"{tag}: sha256 mismatch for {base}"))
            else:
                findings.append(("P1", f"{tag}: referenced file missing: {fname}"))
    return findings, stats


def scan_dir(root: Path) -> int:
    all_findings: list[tuple[str, str, str]] = []
    stats_rows: list[dict] = []
    for p in sorted(root.rglob("*.json")):
        if "__pycache__" in p.parts:
            continue
        f, s = validate_catalog_file(p)
        stats_rows.append(s)
        for sev, msg in f:
            all_findings.append((sev, s.get("game", p.stem), msg))
    for sev, msg in sorted(all_findings, key=lambda x: x[0]):
        print(f"[{sev}] {msg}")
    print("\n--- stats ---")
    for s in stats_rows:
        print(json.dumps(s, ensure_ascii=False))
    p0 = sum(1 for s, _, _ in all_findings if s == "P0")
    p1 = sum(1 for s, _, _ in all_findings if s == "P1")
    p2 = sum(1 for s, _, _ in all_findings if s == "P2")
    print(f"\nfindings: P0={p0} P1={p1} P2={p2}")
    return 1 if (p0 or p1) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--manifest", type=Path)
    ap.add_argument("--root", type=Path, default=Path("."))
    ap.add_argument("--scan", type=Path)
    ap.add_argument("--min-entries", type=int, default=MIN_ENTRIES_DEFAULT)
    args = ap.parse_args(argv)

    if args.scan:
        return scan_dir(args.scan)
    if args.manifest:
        findings, stats = validate_manifest(args.manifest, args.root)
        for sev, msg in findings:
            print(f"[{sev}] {msg}")
        print(json.dumps(stats, ensure_ascii=False))
        return 1 if any(s in ("P0", "P1") for s, _ in findings) else 0
    if not args.files:
        ap.error("no input")
    rc = 0
    for p in args.files:
        findings, stats = validate_catalog_file(p, min_entries=args.min_entries)
        for sev, msg in findings:
            print(f"[{sev}] {p.name}: {msg}")
        print(json.dumps(stats, ensure_ascii=False))
        if any(s in ("P0", "P1") for s, _ in findings):
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
