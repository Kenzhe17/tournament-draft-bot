"""Четыре семейства карточек Social Experience 5.0.

- ``social`` — компактные атмосферные карточки с небольшим thumbnail;
- ``utility`` — функциональные карточки без изображений и декора;
- ``competitive`` — турниры/BR/Ultimatum/CASH CUP, структурированная
  статистика и понятные действия;
- ``system`` — ошибки, подтверждения, предупреждения, ограничения и
  административные операции.

Это presentation-слой: бизнес-логика, права, custom_id и публичность
остаются в вызывающем коде.
"""

from __future__ import annotations

from collections.abc import Iterable

import discord

from utils.design import colors
from utils.design.containers import chunk_text
from utils.design.formatters import muted
from utils.design.layouts import DesignView

CARD_FAMILIES = frozenset({"social", "utility", "competitive", "system"})

FAMILY_ACCENTS = {
    "social": colors.SOCIAL,
    "utility": colors.UTILITY,
    "competitive": colors.COMPETITIVE,
    "system": colors.SYSTEM,
}

_KIND_ACCENT = {
    "success": colors.SUCCESS,
    "error": colors.ERROR,
    "warning": colors.WARNING,
    "info": colors.INFO,
    "neutral": colors.NEUTRAL,
}


def normalize_family(family: str | None, *, kind: str = "info") -> str:
    """Нормализовать семейство карточки; неизвестное -> system."""
    value = str(family or "system").strip().lower()
    if value in CARD_FAMILIES:
        return value
    return "system"


def _family_accent(family: str, kind: str, accent: int | None) -> int:
    if accent is not None:
        return accent
    # Семантический kind важнее семейного accent для success/error/warning.
    if kind in _KIND_ACCENT and kind != "info":
        return _KIND_ACCENT[kind]
    return FAMILY_ACCENTS.get(family, colors.NEUTRAL)


def family_view(
    *,
    family: str,
    kind: str = "info",
    title: str | None,
    message: str,
    thumbnail: str | None = None,
    rows: Iterable[discord.ui.ActionRow] | None = None,
    footer: str | None = None,
    accent: int | None = None,
    timeout: float | None = 180.0,
) -> DesignView:
    """Собрать DesignView для семейства карточек.

    ``social`` с ``thumbnail`` использует Section+Thumbnail (небольшое
    изображение справа). Остальные семейства — компактный текст без
    больших баннеров. ``accent`` — только семантический маркер для
    вызывающего кода/будущих тем: текущий ``DesignView`` не задаёт
    ``accent_color``, поэтому глобальной цветовой полосы карточки
    не появляется.
    """
    family = normalize_family(family, kind=kind)
    resolved_accent = _family_accent(family, kind, accent)
    body = message if message and message != "—" else "—"

    if family == "social" and thumbnail:
        view = DesignView(title=title, timeout=timeout)
        chunks = chunk_text(body)
        view.section_text(chunks[0], thumbnail=thumbnail)
        for chunk in chunks[1:]:
            view.text(chunk)
        if footer:
            view.sep()
            view.text(muted(footer))
        for row in rows or ():
            view.container.add_item(row)
        view._normalize_rows()
        return view

    parts = [body]
    if footer:
        parts.extend(["", muted(footer)])
    return DesignView.simple(
        title=title,
        body="\n".join(parts),
        accent=resolved_accent,
        rows=list(rows) if rows else None,
        timeout=timeout,
    )
