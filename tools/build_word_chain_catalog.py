#!/usr/bin/env python3
"""Build content/events/word_chain_ru.json from OpenRussian nouns.csv.

Usage:
    python tools/build_word_chain_catalog.py PATH_TO_nouns.csv \
        [--output content/events/word_chain_ru.json] [--count 5000]

Source dataset: https://github.com/Badestrand/russian-dictionary
License: CC BY-SA 4.0. The generated catalog keeps only normalized
nominative singular nouns and stores provenance in the JSON root.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

GAME_ID = "word_chain"
CONTENT_VERSION = "wc_ru_openrussian_v1"
SOURCE_URL = (
    "https://github.com/Badestrand/russian-dictionary/blob/master/nouns.csv"
)
SOURCE_COMMIT = "50e210c4803237779cb562bc1abcea529066031c"
LICENSE_NAME = "CC BY-SA 4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
ATTRIBUTION = (
    "OpenRussian.org dictionary data, Badestrand/russian-dictionary "
    "(fork of jenh/russian-dictionary), CC BY-SA 4.0."
)

_WORD_RE = re.compile(r"^[а-яё]+$")
_ID_RE = re.compile(r"^wc_[a-f0-9]{16}$")

# Точные нормализованные слова, исключённые из «нейтрального» словаря:
# грубая нецензурная лексика, секс/проституция, наркотики, терроризм/
# нацизм, самоубийство и откровенно маргинальные значения. Проверка
# точная (не подстрока), чтобы не резать «гребень», «колебание» и т.п.
BLOCKED_WORDS = {
    "блядь", "говно", "долбоеб", "залупа", "мудак", "обосранный",
    "обоссанный", "пидар", "пидор", "пизда", "пиздец", "проститутка",
    "секс", "сука", "хер", "хуй", "жопа", "шлюха", "шлюшка",
    "амфетамин", "гангрен", "героин", "гашиш", "каннабис", "кокаин",
    "марихуана", "наркотик", "опиум", "экстази",
    "нацист", "нацизм", "расизм", "фашизм", "фашист", "гитлеровец",
    "терроризм", "террорист",
    "самоубийство", "самоубийца",
    "изнасилование", "мазохист", "мертвец", "педофил", "покойник",
    "садист", "труп", "убийца", "убийство",
}

_CATEGORY_RULES = (
    ("Транспорт и город", (
        "car", "bus", "train", "plane", "ship", "boat", "vehicle",
        "truck", "bicycle", "motorcycle", "tram", "metro", "taxi",
        "road", "street", "city", "village", "station", "airport",
        "port", "bridge", "tunnel", "railway", "wagon", "cart",
    )),
    ("Технологии и интернет", (
        "computer", "phone", "internet", "software", "program",
        "robot", "machine", "engine", "device", "screen", "keyboard",
        "mouse", "server", "website", "app", "digital", "electronic",
        "television", "radio", "camera", "video", "data", "network",
        "satellite", "rocket", "spacecraft",
    )),
    ("Спорт и игры", (
        "game", "sport", "ball", "team", "player", "match", "race",
        "tournament", "championship", "football", "hockey", "chess",
        "card", "dice", "puzzle", "toy", "play", "gym", "stadium",
        "olympic", "coach", "referee",
    )),
    ("Еда и напитки", (
        "food", "bread", "meat", "fish", "fruit", "vegetable", "drink",
        "beer", "wine", "milk", "cheese", "sugar", "salt", "tea",
        "coffee", "juice", "soup", "cake", "candy", "meal", "dish",
        "rice", "potato", "apple", "bread", "butter", "egg", "honey",
        "oil", "sauce", "salad", "porridge", "noodle", "sausage",
    )),
    ("Животные", (
        "animal", "dog", "cat", "horse", "cow", "pig", "sheep", "goat",
        "chicken", "duck", "goose", "bird", "beast", "bull", "calf",
        "foal", "lamb", "piglet", "rabbit", "mouse", "rat", "wolf",
        "fox", "bear", "deer", "elephant", "lion", "tiger", "monkey",
        "snake", "insect", "butterfly", "bee", "ant", "spider",
        "fish", "shark", "whale", "dolphin", "eagle", "owl", "crow",
    )),
    ("Растения и сад", (
        "plant", "flower", "grass", "leaf", "bush", "tree", "root",
        "seed", "fruit", "berry", "mushroom", "garden", "forest",
        "rose", "tulip", "daisy", "herb", "weed", "vine", "branch",
        "bark", "petal", "thorn", "acorn", "pine", "oak", "birch",
    )),
    ("Природа и география", (
        "river", "mountain", "sea", "ocean", "lake", "land", "earth",
        "sky", "sun", "moon", "star", "weather", "rain", "snow",
        "wind", "storm", "cloud", "fire", "water", "air", "soil",
        "sand", "stone", "rock", "country", "region", "area", "island",
        "desert", "valley", "hill", "cliff", "cave", "field", "meadow",
    )),
    ("Наука и культура", (
        "science", "art", "music", "book", "language", "word", "letter",
        "history", "culture", "theatre", "theater", "film", "movie",
        "museum", "library", "school", "university", "student", "teacher",
        "writer", "poet", "artist", "actor", "singer", "dance", "song",
        "novel", "story", "poem", "journal", "newspaper", "magazine",
    )),
    ("Профессии и общество", (
        "person", "man", "woman", "child", "doctor", "nurse", "teacher",
        "soldier", "worker", "farmer", "driver", "cook", "waiter",
        "police", "lawyer", "judge", "engineer", "scientist", "artist",
        "writer", "actor", "singer", "dancer", "athlete", "player",
        "leader", "president", "king", "queen", "prince", "priest",
        "monk", "nurse", "pilot", "captain", "officer", "guard",
        "manager", "director", "boss", "chief", "worker", "peasant",
        "citizen", "people", "nation", "society", "family", "friend",
    )),
)


def normalize_word(raw: str) -> str | None:
    if not isinstance(raw, str):
        return None
    w = unicodedata.normalize("NFKC", raw).strip().casefold()
    w = w.replace("ё", "е")
    if not _WORD_RE.fullmatch(w):
        return None
    if not (3 <= len(w) <= 24):
        return None
    return w


def categorize(en: str) -> str:
    text = en.lower()
    for category, words in _CATEGORY_RULES:
        if any(word in text for word in words):
            return category
    return "Нейтральные существительные"


def difficulty_for(index: int, total: int) -> str:
    # index — позиция в выбранной частотной выборке (0-based).
    easy_end = min(1500, total // 3)
    medium_end = min(3500, max(easy_end + 1, (total * 7) // 10))
    if index < easy_end:
        return "easy"
    if index < medium_end:
        return "medium"
    return "hard"


def entry_id(word: str) -> str:
    return "wc_" + hashlib.sha256(word.encode("utf-8")).hexdigest()[:16]


def iter_candidates(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        for row_index, row in enumerate(reader):
            bare = (row.get("bare") or "").strip()
            sg_nom = (row.get("sg_nom") or "").strip()
            en = (row.get("translations_en") or "").strip()
            if row.get("gender") not in ("m", "f", "n"):
                continue
            if row.get("pl_only") != "0":
                continue
            if not en:
                continue
            if sg_nom.replace("'", "") != bare:
                continue
            word = normalize_word(bare)
            if word is None or word in BLOCKED_WORDS:
                continue
            yield row_index, word, en


def build(source: Path, count: int) -> dict:
    seen: set[str] = set()
    selected: list[tuple[int, str, str]] = []
    for row_index, word, en in iter_candidates(source):
        if word in seen:
            continue
        seen.add(word)
        selected.append((row_index, word, en))
        if len(selected) >= count:
            break
    if len(selected) < 3000:
        raise SystemExit(
            f"only {len(selected)} candidates; need at least 3000")

    total = len(selected)
    entries = []
    ids: set[str] = set()
    for idx, (_, word, en) in enumerate(selected):
        eid = entry_id(word)
        if eid in ids:
            raise SystemExit(f"duplicate generated id for {word}")
        ids.add(eid)
        entries.append({
            "id": eid,
            "word": word,
            "category": categorize(en),
            "difficulty": difficulty_for(idx, total),
            "enabled": True,
        })

    return {
        "schema_version": 1,
        "content_version": CONTENT_VERSION,
        "locale": "ru",
        "game": GAME_ID,
        "provenance": {
            "source": SOURCE_URL,
            "source_file": "nouns.csv",
            "source_commit": SOURCE_COMMIT,
            "license": LICENSE_NAME,
            "license_url": LICENSE_URL,
            "attribution": ATTRIBUTION,
            "selection": (
                "frequency-ordered nominative singular nouns; "
                "normalized ё→е; blocked unsafe/obscene subset; "
                "difficulty by rank; categories heuristic from "
                "English glosses"
            ),
        },
        "entries": entries,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path, help="path to nouns.csv")
    ap.add_argument("--output", type=Path,
                    default=Path("content/events/word_chain_ru.json"))
    ap.add_argument("--count", type=int, default=5000)
    args = ap.parse_args()

    data = build(args.source, args.count)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8")
    print(f"wrote {len(data['entries'])} entries -> {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
