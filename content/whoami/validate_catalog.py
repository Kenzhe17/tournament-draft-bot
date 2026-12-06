from pathlib import Path
from collections import Counter
import json, re, unicodedata
root = Path(__file__).resolve().parent
rows = json.loads((root / "whoami_catalog.json").read_text(encoding="utf-8"))
config = json.loads((root / "whoami_config.json").read_text(encoding="utf-8"))
def norm(text):
    return re.sub(r"[^\w]+", "", unicodedata.normalize("NFKC", text).casefold().replace("ё", "е"))
assert isinstance(rows, list) and len(rows) == 2500
for row in rows:
    assert set(row) == {"id", "title", "description", "rarity", "category"}
    assert all(isinstance(v, str) and v.strip() for v in row.values())
    assert len(row["title"]) <= 64 and len(row["description"]) <= 200
    assert not re.search(r"@everyone|@here|<@", row["title"] + row["description"])
    assert row["rarity"] in config["rarities"] and row["category"] in config["categories"]
assert len({r["id"] for r in rows}) == len(rows)
for field in ("title", "description"):
    assert len({norm(r[field]) for r in rows}) == len(rows), field
assert Counter(r["rarity"] for r in rows) == Counter({k:v["count"] for k,v in config["rarities"].items()})
assert Counter(r["category"] for r in rows) == Counter({k:v["count"] for k,v in config["categories"].items()})
assert sum(v["weight"] for v in config["rarities"].values()) == config["weight_total"] == 10000
assert config["cooldown_seconds"] == 10800 and config["history_limit"] == 50
print("PASS: 2500 entries, unique IDs/titles/descriptions, rarity weights and counts, categories, schema, cooldown.")
