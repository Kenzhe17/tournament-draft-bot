"""Offline synthetic preview community-баннера r!z3 (Session 18).

Рендерит PNG без guild/DB/Discord — для визуальной проверки до
финального asset'а. Использование:

    python tools/banner_community_preview.py [out_dir]

Пишет community_preview_{members}.png варианты в out_dir
(по умолчанию tools/banner_preview_out/).
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def main() -> None:
    from services.banner.community import render_synthetic_banner_png

    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        ROOT / "tools" / "banner_preview_out")
    out_dir.mkdir(parents=True, exist_ok=True)

    variants = [
        ("community_preview_128.png", 128, None),
        ("community_preview_1024.png", 1024, None),
        ("community_preview_online.png", 256, 37),
        ("community_preview_empty.png", 0, 0),
    ]
    for name, members, online in variants:
        png = await render_synthetic_banner_png(
            member_count=members, online_count=online)
        path = out_dir / name
        path.write_bytes(png)
        print(f"{path} ({len(png)} bytes)")


if __name__ == "__main__":
    asyncio.run(main())
