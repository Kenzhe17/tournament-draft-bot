"""Synthetic previews Social Experience 3.0 карточек.

Собирает все социальные view без Discord-клиента и печатает
JSON-представление components (to_components) — для ревью
дизайна и проверки структуры без staging-окружения.

Запуск: python tools/social3_preview.py [out_dir]
"""

from __future__ import annotations

import json
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.social.birthdays import build_birthdays_view
from services.social.birthday_congrats import build_congrats_view
from services.social.divorce import build_divorce_view
from services.social.marriages import build_marriages_view
from services.social.proposal import build_proposal_view


def _member(uid: int, name: str):
    return types.SimpleNamespace(
        id=uid, mention=f"<@{uid}>", display_name=name,
        guild=types.SimpleNamespace(id=1),
    )


def dump(name: str, view) -> dict:
    return {"name": name, "components": view.to_components()}


def main() -> None:
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    previews = {
        "proposal_pending": build_proposal_view(
            _member(101, "Aida"), _member(202, "Timur"), guild_id=1),
        "proposal_accepted": build_proposal_view(
            _member(101, "Aida"), _member(202, "Timur"),
            state="accepted", guild_id=1),
        "divorce_confirm": build_divorce_view(_member(101, "Aida"), 202),
        "divorce_done": build_divorce_view(
            _member(101, "Aida"), 202, state="done"),
        "birthdays": build_birthdays_view([
            {"user_id": 1, "name": "Aida", "birthday": "03.12.2001",
             "days": 0, "mention": "<@1>"},
            {"user_id": 2, "name": "Timur", "birthday": "10.12.1999",
             "days": 7, "mention": "<@2>"},
            {"user_id": 3, "name": "Saltanat", "birthday": "29.02.2000",
             "days": 45, "mention": "<@3>"},
        ]),
        "birthday_congrats": build_congrats_view(_member(1, "Aida")),
        "marriages": build_marriages_view(
            [
                {"user_a": 1, "user_b": 2,
                 "married_at": datetime(2025, 6, 1, tzinfo=UTC)},
                {"user_a": 3, "user_b": 4,
                 "married_at": datetime(2026, 1, 15, tzinfo=UTC)},
            ],
            invoker_id=1, guild_id=1,
        ),
    }
    result = [dump(k, v) for k, v in previews.items()]
    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "social3_previews.json").write_text(
            text, encoding="utf-8")
        print(f"written: {out_dir / 'social3_previews.json'}")
    else:
        print(text)


if __name__ == "__main__":
    main()
