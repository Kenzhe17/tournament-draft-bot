#!/usr/bin/env python3
"""Build final KZ-edition movie_frame catalog from hand-picked Commons stills.

Reads tools/tmp_kz_picks.json:
  {"<en title>": {"file": "File:...", "category": "Category:...",
                  "year": int, "genre": str, "difficulty": str,
                  "ru": str, "kk": str?, "aliases": [..]?}}

For each pick: fetch imageinfo, enforce license_ok + size, download the
960px thumb, re-encode JPEG, emit a builder-format entry (asset object)
into tools/tmp_kz_final_catalog.json + tools/tmp_kz_final_assets/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import tools.build_movie_frame_catalog as BMF  # noqa: E402
from tools.build_movie_frame_catalog import (  # noqa: E402
    Commons, BAD_DESC, BAD_LICENSE, BAD_NAME, GENRE_LABELS, GOOD_LICENSE,
    _YEAR_RE, build_entry, license_ok, norm_text, normalize, process_image,
    stable_hash, strip_html, thumb_url,
)

BMF._CAT_OK_DROP.update({
    "soyuzmultfilm", "soyuz", "soyuzmult", "мультфильм", "мультсериал",
    "советский", "советская", "советское", "rsfsr",
})

import re as _re  # noqa: E402

_BAN = _re.compile(
    r"poster|advert|lobby ?card|pressbook|booklet|one-?sheet|window ?card"
    r"|\bcover\b|stamp|coin|cosplay|monument|statue|mosaic|graffiti"
    r"|\blogo\b|title screen|behind the scenes|on the set|making of"
    r"|screenplay|\bscript\b|museum|figurine|plush|\btoy\b"
    r"|costume|\bprop\b|drive-?in|theat(?:er|re) ad|newspaper|handbill"
    r"|playbill|trivia|\bmap\b|diagram|soundtrack|\bvinyl\b|\brecord\b",
    _re.I)


def check_file(c: Commons, fname: str, year: int) -> dict | None:
    infos = c.imageinfo([fname])
    ii = infos.get(fname)
    if not ii:
        return None
    em = ii.get("extmetadata") or {}
    desc = strip_html(str((em.get("ImageDescription") or {}).get("value") or ""))
    lic = " | ".join(str((em.get(k) or {}).get("value") or "") for k in (
        "LicenseShortName", "UsageTerms", "License"))
    blob = fname + " " + desc
    if _YEAR_RE.search(blob):
        years = set(_YEAR_RE.findall(blob))
        if str(int(year)) not in years:
            return None
    if not license_ok(lic):
        return None
    # Curated picks were hand-verified as real film stills; the generic
    # BAD_* filters reject legitimate stills whose description mentions
    # trailers/screenshots/magazine pages. Keep a focused ban list for
    # obvious non-frame material instead.
    if _BAN.search(fname + " " + desc):
        return None
    if int(ii.get("width") or 0) < 300 or int(ii.get("height") or 0) < 200:
        return None
    if int(ii.get("size") or 0) > 15_000_000:
        return None
    return {"file_title": fname, "info": ii, "desc": desc,
            "license": str((em.get("LicenseShortName") or {}).get("value") or lic),
            "license_url": str((em.get("LicenseUrl") or {}).get("value") or ""),
            "artist": strip_html(str((em.get("Artist") or {}).get("value") or "")),
            "credit": strip_html(str((em.get("Credit") or {}).get("value") or "")),
            "category": "", "_pool": "strict"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--picks", default=str(ROOT / "tools" / "tmp_kz_picks.json"))
    ap.add_argument("--out-catalog",
                    default=str(ROOT / "tools" / "tmp_kz_final_catalog.json"))
    ap.add_argument("--asset-dir",
                    default=str(ROOT / "tools" / "tmp_kz_final_assets"))
    args = ap.parse_args()

    picks = json.loads(Path(args.picks).read_text(encoding="utf-8"))
    out_dir = Path(args.asset_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    c = Commons()
    entries, problems = [], []

    for title, p in picks.items():
        year = int(p["year"])
        item = check_file(c, p["file"], year)
        if item is None:
            problems.append(f"{title}: rejected {p['file']}")
            print(f"REJECT {title}: {p['file']}", flush=True)
            continue
        item["category"] = p.get("category", "")
        cand = {"en": title, "year": year, "genre": p["genre"],
                "difficulty": p.get("difficulty", "medium"),
                "ru": p.get("ru") or title,
                "aliases": p.get("aliases") or []}
        film_key = "film_" + stable_hash(normalize(title), str(year))[:16]
        try:
            blob, w, h = process_image(thumb_url(item, width=960))
        except Exception as exc:
            problems.append(f"{title}: download failed {exc}")
            print(f"DLFAIL {title}: {exc}", flush=True)
            continue
        if len(blob) > 2_500_000 or min(w, h) < 240:
            problems.append(f"{title}: size {len(blob)} {w}x{h}")
            continue
        e = build_entry(cand, film_key, 1, item, blob, w, h, out_dir)
        # curated accepted list: answer first, then ru/kk/en/aliases
        acc = []
        for a in [cand["ru"], p.get("kk"), title, *(p.get("aliases") or [])]:
            if a and normalize(a) not in {normalize(x) for x in acc}:
                acc.append(a)
        if acc:
            e["accepted"] = acc
            e["answer"] = cand["ru"]
        entries.append(e)
        print(f"OK {title} <- {p['file']}", flush=True)
        time.sleep(0.4)

    catalog = {"schema_version": 1, "content_version": "2.0.0",
               "game": "movie_frame", "locale": "ru",
               "source_note": "KZ edition picks",
               "entries": entries}
    Path(args.out_catalog).write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"\n{len(entries)} entries, {len(problems)} problems")
    for pr in problems:
        print(" -", pr)
    return 0 if entries else 1


if __name__ == "__main__":
    raise SystemExit(main())
