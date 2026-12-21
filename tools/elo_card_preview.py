"""Локальное превью карточки ELO Activity (ratings_elo).

Рендерит реальный ratings_board.render_card("elo", ...) без Discord
и БД: _rows/details_map/weekly_rewards подменены фейками, guild —
минимальный stub. HTML собирается тем же рендерером, что и
tools/tournament_preview.py (CV2 LayoutView → Discord-подобная
вёрстка, thumbnail резолвится из assets/panels в data-URI).

    python tools/elo_card_preview.py [out.html]
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# tournament_preview настраивает DATA_DIR и импортирует discord —
# его _render/_page/_components_of переиспользуем для идентичной
# вёрстки с остальными превью.
import tools.tournament_preview as tp  # noqa: E402

from services import ratings_board  # noqa: E402


class _FakeGuild:
    id = 1196165488565289012
    emojis = []
    members = []

    def get_member(self, uid):
        return None

    async def fetch_member(self, uid):
        raise Exception("NotFound")


async def _fake_rows(kind, guild_id, start, limit, offset):
    """Две страницы фейкового рейтинга ELO (12 строк)."""
    # NB: ≤8 строк — при 10 строках/страницу LayoutView упирается
    # в лимит Discord CV2 в 40 компонентов (pre-existing на
    # feat/elo-activity, к thumbnail отношения не имеет).
    base = [
        (880000000000000001 + i, 2400 - i * 35 - (i % 3) * 7)
        for i in range(8)
    ]
    return base[offset:offset + limit], len(base)


async def _noop(*args, **kwargs):
    return []


async def _details(*args, **kwargs):
    return {}


async def main() -> None:
    ratings_board._rows = _fake_rows  # type: ignore[assignment]
    import storage.weekly_elo_store as wes
    import storage.weekly_rewards_store as wrs
    wes.details_map = _details  # type: ignore[assignment]
    wrs.ensure_period = _noop  # type: ignore[assignment]
    wrs.holders = _noop  # type: ignore[assignment]

    view = await ratings_board.render_card("elo", _FakeGuild(), 0)
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        ROOT / "docs" / "elo_activity_preview.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(tp._page([("ELO Activity — ratings_elo", view)]),
                   encoding="utf-8")
    print(f"OK -> {out}".encode("ascii", "replace").decode())


if __name__ == "__main__":
    asyncio.run(main())
