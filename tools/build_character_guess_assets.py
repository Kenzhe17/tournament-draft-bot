#!/usr/bin/env python3
"""Generate KZ-edition whitelist JSON and gallery markdown from catalog."""
from __future__ import annotations

import json
import sys
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.character_guess import load_catalog
WHITELIST = ROOT / "content" / "events" / "character_guess_whitelist.json"
GALLERY = ROOT / "docs" / "CHARACTER_GUESS_KZ_GALLERY.md"

DIFF = {"easy": "лёгкий", "medium": "средний", "hard": "сложный"}
MEDIA = {"film": "фильм", "series": "сериал", "anime": "аниме",
         "cartoon": "мультфильм", "game": "игра"}


def main() -> int:
    data = load_catalog()
    entries = data["entries"]
    works: "OrderedDict[str, dict]" = OrderedDict()
    for e in entries:
        wid = e["work_id"]
        w = works.setdefault(wid, {
            "work_id": wid,
            "title": e["franchise"],
            "media_type": e["media_type"],
            "entries": 0,
            "canonical_sources": [f"official_{wid}"],
            "license_policy": "text_clues_only_until_licensed_media",
        })
        w["entries"] += 1
    whitelist = {
        "schema_version": 1,
        "game": data["game"],
        "locale": data["locale"],
        "content_version": data["content_version"],
        "audience": "KZ 14-22 RU/KK Discord Free Fire community",
        "works": list(works.values()),
    }
    WHITELIST.write_text(json.dumps(whitelist, ensure_ascii=False,
                                    indent=2) + "\n", encoding="utf-8")

    lines = [
        "# character_guess — Kazakhstan edition gallery",
        "",
        f"Content version: `{data['content_version']}` · entries: {len(entries)}",
        "Answers are hidden in `<details>`; sources are canonical work IDs.",
        "",
    ]
    for i, e in enumerate(entries, 1):
        lines += [
            f"## {i}. {DIFF[e['difficulty']]} · {MEDIA[e['media_type']]}",
            "",
            e["question"],
            "",
            f"- work_id: `{e['work_id']}`",
            f"- franchise: {e['franchise']}",
            f"- source_refs: {', '.join(e.get('source_refs') or [])}",
            "",
            "<details><summary>Ответ</summary>",
            "",
            f"**{e['answer']}**",
            "",
            "Accepted: " + ", ".join(e["accepted"]),
            "",
            "</details>",
            "",
        ]
    GALLERY.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {WHITELIST} and {GALLERY}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
