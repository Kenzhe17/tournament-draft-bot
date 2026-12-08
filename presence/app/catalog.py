"""Каталог шаблонов Rich Presence — из утверждённого templates.json."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_TEMPLATES_JSON = Path(__file__).resolve().parent.parent / "templates.json"


# Discord activity types: 0=Playing, 2=Listening, 3=Watching, 5=Competing
_ACTIVITY_TYPES = {"playing": 0, "listening": 2, "watching": 3, "competing": 5}


@dataclass(frozen=True)
class Template:
    id: str
    order: int
    display_name: str
    activity_name: str
    activity_type: int
    details: str
    state: str | None
    image_key: str
    image_text: str
    timer: str  # "elapsed" | "none"
    button_label: str


@lru_cache(maxsize=1)
def _load() -> tuple[Template, ...]:
    data = json.loads(_TEMPLATES_JSON.read_text(encoding="utf-8"))
    out = []
    for t in sorted(data["templates"], key=lambda x: x["order"]):
        btn = (t.get("buttons") or [{}])[0]
        out.append(
            Template(
                id=t["id"],
                order=t["order"],
                display_name=t["display_name"],
                activity_name=t["activity_name"],
                activity_type=_ACTIVITY_TYPES.get(t.get("activity_type", "playing"), 0),
                details=t["details"],
                state=t.get("state"),
                image_key=t["large_image_asset_key"],
                image_text=t["large_image_text"],
                timer=t.get("timer", "none"),
                button_label=btn.get("label", ""),
            )
        )
    return tuple(out)


TEMPLATES: tuple[Template, ...] = _load()
_BY_ID = {t.id: t for t in TEMPLATES}
DEFAULT_TEMPLATE = TEMPLATES[0].id
PAGE_SIZE = 5


def get(template_id: str | None) -> Template:
    return _BY_ID.get(template_id or "", _BY_ID[DEFAULT_TEMPLATE])


def exists(template_id: str) -> bool:
    return template_id in _BY_ID


def public_list(public_url: str) -> list[dict]:
    return [
        {
            "id": t.id,
            "order": t.order,
            "display_name": t.display_name,
            "activity_name": t.activity_name,
            "activity_type": t.activity_type,
            "details": t.details,
            "state": t.state,
            "image": f"{public_url}/assets/{t.image_key}.png",
            "image_text": t.image_text,
            "timer": t.timer,
            "button_label": t.button_label,
        }
        for t in TEMPLATES
    ]
