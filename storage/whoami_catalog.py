"""Каталог Whoami 2.0 — статические 2500 ответов + выбор по редкости.

Загружается один раз при первом обращении (лениво, потокобезопасно
через импорт-lock не нужен — GIL + идемпотентная запись).
Веса редкостей и цвета — из ``content/whoami/whoami_config.json``.

Алгоритм выбора:
1. Редкость — по целочисленным весам (сумма 10000), НЕ по размеру
   пула. Вероятности не зависят от ELO/SR/REP/ролей/активности.
2. Запись — равномерно внутри редкости, исключая последние
   ``history_limit`` ID пользователя.
3. Если пул редкости исчерпан — наименее недавняя запись этой
   редкости (нет в истории = самая давняя).

Хранение истории и кулдауна — ``storage/whoami_store`` (PostgreSQL).
"""

from __future__ import annotations

import json
import logging
import random
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_CONTENT_DIR = Path(__file__).resolve().parents[1] / "content" / "whoami"
_CATALOG_PATH = _CONTENT_DIR / "whoami_catalog.json"
_CONFIG_PATH = _CONTENT_DIR / "whoami_config.json"

EXPECTED_ENTRIES = 2500
EXPECTED_WEIGHTS_TOTAL = 10000


@dataclass(frozen=True)
class WhoamiEntry:
    id: str
    title: str
    description: str
    rarity: str
    category: str


@dataclass(frozen=True)
class RaritySpec:
    key: str
    label: str
    weight: int
    probability_percent: float
    color: int  # 0xRRGGBB для Container.accent_color


class WhoamiCatalog:
    """Распарсенный каталог: индекс по редкостям + веса."""

    def __init__(self, entries: list[WhoamiEntry],
                 rarities: dict[str, RaritySpec],
                 weight_total: int,
                 history_limit: int,
                 categories: dict[str, Any] | None = None) -> None:
        self.entries = entries
        self.rarities = rarities
        self.weight_total = weight_total
        self.history_limit = history_limit
        # Лейблы категорий коллекции (для карточки) — из конфига.
        self.categories = categories or {}
        self._by_rarity: dict[str, list[WhoamiEntry]] = {}
        for e in entries:
            self._by_rarity.setdefault(e.rarity, []).append(e)
        # Кумулятивные веса для weighted choice без random.choices
        # overhead на каждый вызов — список мал, но сделаем явно.
        self._rarity_order = list(rarities.values())

    # ---------------------------------------------------------- load

    @classmethod
    def load(cls, catalog_path: Path | None = None,
             config_path: Path | None = None) -> WhoamiCatalog:
        cat_path = catalog_path or _CATALOG_PATH
        cfg_path = config_path or _CONFIG_PATH
        raw = json.loads(cat_path.read_text(encoding="utf-8"))
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

        rarities: dict[str, RaritySpec] = {}
        for key, spec in (cfg.get("rarities") or {}).items():
            color = spec.get("color", "#9CA3AF")
            rarities[key] = RaritySpec(
                key=key,
                label=str(spec.get("label") or key),
                weight=int(spec.get("weight") or 0),
                probability_percent=float(
                    spec.get("probability_percent") or 0.0),
                color=int(str(color).lstrip("#"), 16),
            )

        entries = [
            WhoamiEntry(
                id=str(r["id"]),
                title=str(r["title"]),
                description=str(r["description"]),
                rarity=str(r["rarity"]),
                category=str(r["category"]),
            )
            for r in raw
        ]
        cat = cls(
            entries=entries,
            rarities=rarities,
            weight_total=int(cfg.get("weight_total") or 0),
            history_limit=int(cfg.get("history_limit") or 50),
            categories=cfg.get("categories") or {},
        )
        cat.validate()
        return cat

    def validate(self) -> None:
        """Структурная проверка при старте — fail-fast на битом
        каталоге, а не молчаливая деградация в рантайме."""
        ids = [e.id for e in self.entries]
        if len(ids) != len(set(ids)):
            raise ValueError("whoami catalog: duplicate ids")
        if len(self.entries) != EXPECTED_ENTRIES:
            raise ValueError(
                f"whoami catalog: expected {EXPECTED_ENTRIES} entries, "
                f"got {len(self.entries)}")
        if self.weight_total != EXPECTED_WEIGHTS_TOTAL:
            raise ValueError(
                f"whoami config: weight_total={self.weight_total}, "
                f"expected {EXPECTED_WEIGHTS_TOTAL}")
        for e in self.entries:
            if e.rarity not in self.rarities:
                raise ValueError(
                    f"whoami catalog: unknown rarity {e.rarity!r}")
            if not e.title.strip() or not e.description.strip():
                raise ValueError(f"whoami catalog: empty fields in {e.id}")

    # ---------------------------------------------------------- pick

    def pick_rarity(self, rng: random.Random) -> RaritySpec:
        """Редкость по весам. Размер пула на вероятность не влияет."""
        roll = rng.randrange(self.weight_total)
        acc = 0
        for spec in self._rarity_order:
            acc += spec.weight
            if roll < acc:
                return spec
        return self._rarity_order[-1]

    def pick(self, rng: random.Random,
             recent: Iterable[tuple[str, Any]] = ()) -> WhoamiEntry:
        """Выбрать запись с учётом anti-repeat.

        ``recent`` — пары ``(entry_id, picked_at)`` последних
        ``history_limit`` ответов пользователя (новые первыми или
        любые — порядок не важен, важно наличие и picked_at для
        fallback «наименее недавняя»).
        """
        recent_list = list(recent)
        recent_ids = {eid for eid, _ in recent_list}
        last_seen: dict[str, Any] = {}
        for eid, ts in recent_list:
            # при дублях (теоретически) оставляем самую позднюю метку
            if eid not in last_seen or (ts is not None and
                                        (last_seen[eid] is None or
                                         ts > last_seen[eid])):
                last_seen[eid] = ts

        spec = self.pick_rarity(rng)
        pool = self._by_rarity.get(spec.key) or []
        candidates = [e for e in pool if e.id not in recent_ids]
        if candidates:
            return rng.choice(candidates)
        # Пул исчерпан историей — наименее недавняя запись редкости.
        # Отсутствие в истории = самая давняя (вне окна 50).
        # None сравнивать с datetime нельзя — разводим явно:
        unseen = [e for e in pool if e.id not in last_seen]
        if unseen:
            return rng.choice(unseen)
        oldest_ts = min(last_seen[e.id] for e in pool)
        oldest = [e for e in pool if last_seen[e.id] == oldest_ts]
        return rng.choice(oldest)


_catalog: WhoamiCatalog | None = None
_catalog_lock = threading.Lock()


def get_catalog() -> WhoamiCatalog:
    """Ленивый синглтон — каталог читается с диска один раз."""
    global _catalog
    if _catalog is None:
        with _catalog_lock:
            if _catalog is None:
                _catalog = WhoamiCatalog.load()
                logger.info(
                    "whoami catalog loaded: %d entries, %d rarities",
                    len(_catalog.entries), len(_catalog.rarities))
    return _catalog


def reset_catalog_for_tests() -> None:
    """Сброс синглтона (только для тестов)."""
    global _catalog
    with _catalog_lock:
        _catalog = None
