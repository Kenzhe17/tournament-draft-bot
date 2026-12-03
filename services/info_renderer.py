"""Рендер карточек информационного центра (Components V2).

Структура сообщения: MediaGallery(баннер) → сепаратор → заголовок
раздела → по каждому блоку контента «> ## Заголовок» + текст.
Отправка: channel.send(view=view, file=discord.File(banner)) — banner
подставляется через attachment://.

Навигационная кнопка «Навигация» (custom_id ``info:nav``) добавляется
через ``services.info_panel.add_nav_row`` — только когда включён
feature.info_panel_enabled.
"""

from __future__ import annotations

import discord

from services.info_content import InfoSection, parse_blocks
from utils.design.containers import separator
from utils.design.layouts import DesignView


def banner_filename(section: InfoSection) -> str:
    return section.banner


def build_info_view(section: InfoSection) -> discord.ui.LayoutView:
    """Собрать V2-карточку раздела (без файла — он крепится к сообщению)."""
    view = DesignView(timeout=None)
    view.component(
        discord.ui.MediaGallery(
            discord.MediaGalleryItem(
                media=f"attachment://{banner_filename(section)}"
            )
        )
    )
    view.container.add_item(separator(large=True))

    view.text(f"> ### {section.title[:80]}")
    view.container.add_item(separator())

    for heading, body in parse_blocks(section):
        view.text(f"> ## {heading[:80]}")
        view.text(body)
        view.container.add_item(separator())
    return view
