#!/usr/bin/env python3
"""Probe Commons categories for KZ-edition works: dump image file lists."""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import tools.build_movie_frame_catalog as B

B._CAT_OK_DROP.update({
    "soyuzmultfilm", "soyuz", "soyuzmult", "мультфильм", "мультсериал",
    "советский", "советская", "советское", "rsfsr",
})

TITLES = [
    "Dracula", "The Mummy", "The Invisible Man", "The General",
    "The Gold Rush", "City Lights", "It Happened One Night",
    "The Thing from Another World", "House on Haunted Hill",
    "The Little Shop of Horrors", "Invasion of the Body Snatchers",
    "The Fly", "I Spit on Your Grave", "Tormented", "Glen or Glenda",
    "The Mole People", "The Crawling Hand", "The Last Man on Earth",
    "The Brute Man", "The Seventh Victim", "I Walked with a Zombie",
    "The Ghost Ship", "The Leopard Man", "The Spiral Staircase",
    "The Picture of Dorian Gray", "Gilda", "The Bicycle Thief",
    "The Lost Weekend", "Mildred Pierce", "Laura", "The Stranger",
    "The Killers", "The Big Sleep", "Notorious", "The Third Man",
    "The Postman Always Rings Twice", "The Treasure of the Sierra Madre",
    "Sherlock Jr.", "The Kid", "Safety Last!", "Steamboat Bill Jr.",
    "Girl Shy", "Grandma's Boy", "The Freshman", "The Circus",
    "Attack of the 50 Foot Woman", "The Blob", "The Atom Age Vampire",
    "The Atomic Submarine", "The Leech Woman", "The Giant Claw",
    "The Monster That Challenged the World", "It! The Terror from Beyond Space",
    "Attack of the Puppet People", "Earth vs. the Flying Saucers",
    "It Conquered the World", "Girls in Prison", "Reform School Girls",
    "The Creeping Unknown", "Devil Doll", "Blood Feast", "Moon Men Return",
    "The Mutilator", "The Legend of Boggy Creek", "King Chicken",
    "Horror of the Blood Monsters", "Abbott and Costello Meet Frankenstein",
    "The Ghost of Frankenstein", "Son of Frankenstein",
    "Frankenstein Meets the Wolf Man", "The Mummy's Tomb",
    "The Mummy's Ghost", "The Mad Ghoul", "The Old Dark House",
    "Mystery of the Wax Museum", "The Uninvited", "Experiment Perilous",
    "The Woman in the Window", "None but the Lonely Heart",
    "The Spiral Staircase", "And Then There Were None", "Spellbound",
    "The Bells of St. Mary's", "The Corn Is Green", "Leave Her to Heaven",
    "The Razor's Edge", "The Heiress", "Adam's Rib", "Johnny Belinda",
    "The Snake Pit", "Letter from an Unknown Woman", "The Body Snatcher",
    "Dead of Night", "The Leopard Man", "House of Frankenstein",
    "House of Dracula", "The Wolf Man", "The Invisible Man Returns",
    "The Mad Monster", "The Ape", "The Vampire Bat", "The Ghoul",
    "The Cat and the Canary", "The Bat", "The Most Dangerous Game",
    "Island of Lost Souls", "The Little Stranger", "The Bat Whispers",
    "The Gorilla", "The Monster Walks", "The Unknown",
]


def main() -> int:
    c = B.Commons()
    out = {}
    for t in TITLES:
        cand = {"en": t, "year": 1950, "genre": "drama", "ru": t}
        try:
            def ok(cat: str) -> bool:
                # title match without the year clause (probe uses 1950)
                title = B.norm_text(t)
                ct = B.norm_text(cat)
                if ct.startswith("category "):
                    ct = ct[len("category "):]
                years = set(B._YEAR_RE.findall(ct))
                words = [w for w in ct.split()
                         if w not in B._CAT_OK_DROP
                         and not B._YEAR_RE.fullmatch(w)]
                if " ".join(words) != title:
                    return False
                # keep only cats whose year (if any) we will verify later
                return True
            direct = c.existing_categories(c.direct_categories(cand))
            cats = [cat for cat in direct if ok(cat)]
            if not cats:
                cats = [cat for cat in c.search_categories(cand)
                        if ok(cat)][:2]
            if not cats:
                out[t] = {"cats": [], "files": []}
                continue
            cat = cats[0]
            mem = c.category_files(cat)
            files = [f for f in mem
                     if f.lower().endswith((".jpg", ".jpeg", ".png"))]
            out[t] = {"cats": cats[:3], "cat": cat,
                      "files": files[:80]}
            print(f"{t}: {cat} -> {len(files)} imgs", flush=True)
        except Exception as exc:
            out[t] = {"error": str(exc), "files": []}
            print(f"{t}: ERR {exc}", flush=True)
        time.sleep(0.35)
    Path(ROOT / "tools" / "tmp_kz_probe2.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
