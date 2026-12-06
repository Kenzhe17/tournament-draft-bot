"""Каталог из шести фирменных шаблонов Rich Presence."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Template:
    id: str
    title: str
    tagline: str
    details: str
    state: str
    accent: str  # css-цвет для UI
    large_text: str
    small_text: str


TEMPLATES: tuple[Template, ...] = (
    Template(
        id="closer",
        title="Немного ближе",
        tagline="Мягкий лиловый",
        details="немного ближе ♡",
        state="маленькая вселенная",
        accent="#C9A8E8",
        large_text="Немного ближе",
        small_text="r!z3",
    ),
    Template(
        id="midnight",
        title="После полуночи",
        tagline="Тёмный сине-серый",
        details="после полуночи",
        state="на своей волне",
        accent="#8FA3BF",
        large_text="После полуночи",
        small_text="r!z3",
    ),
    Template(
        id="ownpeople",
        title="Свои люди",
        tagline="Шалфейный",
        details="в хорошей компании",
        state="среди своих",
        accent="#A8C6A2",
        large_text="Свои люди",
        small_text="r!z3",
    ),
    Template(
        id="together",
        title="Вместе",
        tagline="Пыльно-розовый",
        details="два сердца",
        state="одна маленькая вселенная",
        accent="#D8A7B1",
        large_text="Вместе",
        small_text="r!z3",
    ),
    Template(
        id="calm",
        title="Вне суеты",
        tagline="Серебристый, графит",
        details="вне суеты",
        state="здесь спокойно",
        accent="#C9CED6",
        large_text="Вне суеты",
        small_text="r!z3",
    ),
    Template(
        id="ingame",
        title="В игре",
        tagline="Тёплый песочный",
        details="ещё одну катку?",
        state="играем вместе",
        accent="#D9B98C",
        large_text="В игре",
        small_text="r!z3",
    ),
)

_BY_ID = {t.id: t for t in TEMPLATES}

DEFAULT_TEMPLATE = "closer"


def get(template_id: str | None) -> Template:
    return _BY_ID.get(template_id or "", _BY_ID[DEFAULT_TEMPLATE])


def exists(template_id: str) -> bool:
    return template_id in _BY_ID


def public_list(public_url: str) -> list[dict]:
    return [
        {
            "id": t.id,
            "title": t.title,
            "tagline": t.tagline,
            "details": t.details,
            "state": t.state,
            "accent": t.accent,
            "large_text": t.large_text,
            "small_text": t.small_text,
            "large_image": f"{public_url}/assets/{t.id}_large.png",
            "small_image": f"{public_url}/assets/{t.id}_small.png",
        }
        for t in TEMPLATES
    ]
