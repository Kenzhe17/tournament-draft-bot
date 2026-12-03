"""Social Experience 3.0 — общие строители социальных карточек.

Единый Soft Dark Social стиль для браков, дней рождения,
репутации, приглашений и серверного тега:

- публичные социальные сообщения — family="social"
  (compact thumbnail, без MediaGallery-баннеров);
- личные действия/настройки — family="utility";
- отказы, cooldown и ошибки — family="system";
- эмодзи — только через ``rz_em``/``emoji_component`` (104-ключевой
  registry), без хардкода unicode в новых интерфейсах;
- кнопки — ``btn``/``UiAction`` с emoji через ``emoji_component``;
  custom_id не хардкодятся (callback-кнопки LayoutView получают
  auto-id, persistent dispatch не требуется).
"""

from __future__ import annotations

from collections.abc import Iterable

import discord

from services.response_renderer import (
    UiAction,
    social_result,
    status_result,
    system_result,
    utility_result,
)
from utils.design import colors
from utils.design.components import btn
from utils.design.emojis import emoji_component, rz_em


def em(key: str) -> str:
    """Текстовый emoji из rz_-registry (Unicode fallback гарантирован)."""
    return rz_em(key)


def ecomp(key: str):
    """Emoji для кнопок/select: PartialEmoji | unicode | None."""
    return emoji_component(key)


def ui_button(
    label: str,
    *,
    emoji_key: str | None = None,
    style: str = "secondary",
    custom_id: str | None = None,
    disabled: bool = False,
) -> discord.ui.Button:
    """Кнопка соц-дизайна: русская метка + registry emoji."""
    return btn(
        label,
        style=style,
        custom_id=custom_id,
        emoji=ecomp(emoji_key) if emoji_key else None,
        disabled=disabled,
    )


# ---------------------------------------------------------------------------
# Карточки по семействам
# ---------------------------------------------------------------------------


def social_card(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    thumbnail: str | None = None,
    footer: str | None = None,
    kind: str = "info",
) -> discord.ui.LayoutView:
    """Публичная социальная карточка (social family)."""
    return social_result(
        title=title,
        body=body,
        thumbnail=thumbnail,
        footer=footer,
        kind=kind,
    ).view


def utility_card(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    footer: str | None = None,
    kind: str = "info",
) -> discord.ui.LayoutView:
    """Личная utility-карточка (действия/настройки)."""
    return utility_result(
        title=title, body=body, footer=footer, kind=kind
    ).view


def system_card(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    tone: str = "info",
    footer: str | None = None,
) -> discord.ui.LayoutView:
    """Системная карточка: отказы, cooldown, ошибки, admin-операции."""
    return system_result(
        title=title, body=body, tone=tone, footer=footer
    ).view


def status_card(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    tone: str = "info",
    footer: str | None = None,
) -> discord.ui.LayoutView:
    """Единый status template (алиас system_result)."""
    return status_result(
        title=title, body=body, tone=tone, footer=footer
    ).view


def error_card(title: str, text: str) -> discord.ui.LayoutView:
    """Шаблон отказа/ошибки (system family, ephemeral на отправке)."""
    return system_card(title=title, body=text, tone="error")


def cooldown_card(remaining_text: str, *, title: str = "Подожди немного") -> discord.ui.LayoutView:
    """Карточка cooldown — единый тон для всех соц-функций."""
    return system_card(title=title, body=remaining_text, tone="warning")


# ---------------------------------------------------------------------------
# Действия → UiAction для render_result/соц-карточек
# ---------------------------------------------------------------------------


def action(
    label: str,
    *,
    emoji_key: str | None = None,
    style: str = "secondary",
    custom_id: str | None = None,
    disabled: bool = False,
    reason: str | None = None,
) -> UiAction:
    """UiAction с registry-emoji (без хардкода custom_id)."""
    return UiAction(
        label=label,
        custom_id=custom_id,
        style=style,
        disabled=disabled,
        reason=reason,
        emoji=ecomp(emoji_key) if emoji_key else None,
    )


def rep_amount(amount: int) -> str:
    """Форматирование дельты REP: '+5 REP' / '-3 REP'."""
    sign = "+" if amount >= 0 else ""
    return f"{sign}{amount} REP"


def muted(text: str) -> str:
    """Приглушённая строка (fmt-стиль design-системы)."""
    from utils.design.formatters import muted as _muted

    return _muted(text)
