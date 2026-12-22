"""Каталог /ктоя — 400 фраз из content/ktoya/ktoya_phrases.json.

Распределение категорий: троллинг 160, ирония 120, эпичность 80,
милота 40. Выбор — равномерный random по всем 400 фразам;
категории сохранены в JSON для проверки целостности.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

_CATALOG_PATH = (
    Path(__file__).resolve().parents[1]
    / "content" / "ktoya" / "ktoya_phrases.json")

EXPECTED_TOTAL = 400
EXPECTED_CATEGORIES = {
    "троллинг": 160,
    "ирония": 120,
    "эпичность": 80,
    "милота": 40,
}


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    """Загрузить и проверить каталог (один раз на процесс)."""
    data = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    cats = data["categories"]
    phrases = data["phrases"]
    assert len(phrases) == EXPECTED_TOTAL, len(phrases)
    assert set(phrases) == set().union(*map(set, cats.values()))
    for name, expected in EXPECTED_CATEGORIES.items():
        assert len(cats[name]) == expected, (name, len(cats[name]))
    assert len(set(phrases)) == EXPECTED_TOTAL
    return data


def pick(rng) -> str:
    """Равномерный выбор одной фразы из 400."""
    phrases = load_catalog()["phrases"]
    return phrases[rng.randrange(len(phrases))]
