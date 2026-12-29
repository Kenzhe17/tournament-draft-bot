"""Каталог шаблонов Rich Presence — из утверждённого templates.json."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

_TEMPLATES_JSON = Path(__file__).resolve().parent.parent / "templates.json"


# Discord activity types: 0=Playing, 1=Streaming, 2=Listening, 3=Watching, 5=Competing
_ACTIVITY_TYPES = {"playing": 0, "streaming": 1, "listening": 2, "watching": 3, "competing": 5}


def _image_file(t: dict, kind: str) -> str | None:
    """Имя файла ассета (basename) для large/small изображения.

    Новая схема хранит large_image_file/small_image_file вида
    "assets/name.ext"; legacy — large_image_asset_key (+ .png).
    """
    direct = t.get(f"{kind}_image_file")
    if direct:
        return str(direct).rsplit("/", 1)[-1]
    key = t.get(f"{kind}_image_asset_key")
    return f"{key}.png" if key else None


@dataclass(frozen=True)
class Template:
    id: str
    order: int
    display_name: str
    activity_name: str
    activity_type: int
    details: str
    state: str | None
    image_file: str
    image_text: str
    timer: str  # "elapsed" | "progress" | "none"
    button_labels: tuple[str, ...] = field(default_factory=tuple)
    small_image_file: str | None = None
    small_image_text: str | None = None
    platform: str = "desktop"
    timer_duration_secs: int | None = None
    timer_offset_mins: int = 0
    party_current: int | None = None
    party_max: int | None = None
    emoji_name: str | None = None


@lru_cache(maxsize=1)
def _load() -> tuple[Template, ...]:
    data = json.loads(_TEMPLATES_JSON.read_text(encoding="utf-8"))
    out = []
    for t in sorted(data["templates"], key=lambda x: x["order"]):
        buttons = t.get("buttons") or []
        out.append(
            Template(
                id=t["id"],
                order=t["order"],
                display_name=t["display_name"],
                activity_name=t["activity_name"],
                activity_type=_ACTIVITY_TYPES.get(t.get("activity_type", "playing"), 0),
                details=t.get("details", ""),
                state=t.get("state"),
                image_file=_image_file(t, "large") or "",
                image_text=t.get("large_image_text", ""),
                timer=t.get("timer", "none"),
                button_labels=tuple(b.get("label", "") for b in buttons if b.get("label")),
                small_image_file=_image_file(t, "small"),
                small_image_text=t.get("small_image_text"),
                platform=t.get("platform") or "desktop",
                timer_duration_secs=t.get("timer_duration_secs"),
                timer_offset_mins=int(t.get("timer_offset_mins") or 0),
                party_current=t.get("party_current"),
                party_max=t.get("party_max"),
                emoji_name=t.get("emoji_name"),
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
            "image": f"{public_url}/assets/{t.image_file}",
            "image_text": t.image_text,
            "small_image": (
                f"{public_url}/assets/{t.small_image_file}"
                if t.small_image_file else None
            ),
            "timer": t.timer,
            "platform": t.platform,
            "button_labels": list(t.button_labels),
            "emoji_name": t.emoji_name,
        }
        for t in TEMPLATES
    ]


# Discord activity type int → имя, понятное PresenceConfig редактора.
_ACTIVITY_TYPE_NAMES = {
    0: "playing",
    1: "streaming",
    2: "listening",
    3: "watching",
    5: "competing",
}


def editor_templates(public_url: str) -> list[dict]:
    """16 официальных шаблонов в конфиге Presence Editor.

    Только маппинг — определения шаблонов не меняются. Семантика
    повторяет build_activity: elapsed-таймер с offset →
    custom_elapsed (старт «как уже отсчитано»), progress →
    progress_bar на длительность трека (циклический якорь Discord
    в редакторе не воспроизводится — одно прохождение), none → off.
    Картинки — публичные /assets/ того же сервиса. Кнопки — только
    label: URL подставляется при публикации (инвайт сервера).
    """
    out: list[dict] = []
    for t in TEMPLATES:
        if t.timer == "elapsed":
            timer = {
                "mode": "custom_elapsed",
                "elapsedSeconds": t.timer_offset_mins * 60,
                "durationSeconds": 0,
                "endAt": "",
            }
        elif t.timer == "progress" and t.timer_duration_secs:
            timer = {
                "mode": "progress_bar",
                "elapsedSeconds": 0,
                "durationSeconds": t.timer_duration_secs,
                "endAt": "",
            }
        else:
            timer = {
                "mode": "off",
                "elapsedSeconds": 0,
                "durationSeconds": 0,
                "endAt": "",
            }
        buttons = [{"label": label[:32]} for label in t.button_labels[:2]]
        while len(buttons) < 2:
            buttons.append({"label": ""})
        out.append(
            {
                "id": t.id,
                "name": t.display_name,
                "order": t.order,
                "config": {
                    "activityType": _ACTIVITY_TYPE_NAMES.get(
                        t.activity_type, "playing"
                    ),
                    "platform": t.platform or "desktop",
                    "timer": timer,
                    "name": t.activity_name[:128],
                    "details": (t.details or "")[:128],
                    "state": (t.state or "")[:128],
                    "partyCurrent": t.party_current,
                    "partyMax": t.party_max,
                    "statusDisplay": "name",
                    "largeImage": {
                        "url": f"{public_url}/assets/{t.image_file}",
                        "upload": None,
                    },
                    "largeText": (t.image_text or "")[:128],
                    "smallImage": {
                        "url": (
                            f"{public_url}/assets/{t.small_image_file}"
                            if t.small_image_file
                            else ""
                        ),
                        "upload": None,
                    },
                    "smallText": (t.small_image_text or "")[:128],
                    "buttons": buttons,
                },
            }
        )
    return out
