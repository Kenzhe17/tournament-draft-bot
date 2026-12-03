"""Social 3.0 — автоматическое поздравление с днём рождения.

Компактная social-карточка без баннера. Отправляется фоновым
циклом bot.birthday_loop; дедупликация — birthday_greet_store
(одна запись на участника в календарную дату, рестарт не
дублирует отправку).
"""

from __future__ import annotations

import discord

from services.social.cards import em
from utils.design.containers import CardBuilder


def build_congrats_view(member) -> discord.ui.LayoutView:
    """Персональное поздравление имениннику."""
    card = CardBuilder(title=f"{em('cake')} С днём рождения!")
    card.text(
        f"**{member.mention}**, сегодня особенный день — твой "
        "день рождения!"
    )
    card.sep()
    card.text(
        "От всего сообщества **r!z3** желаем ярких моментов, "
        "хорошего настроения и незабываемых побед."
    )
    card.sep()
    card.text("*Пусть этот год принесёт тебе много приятных воспоминаний.*")
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(card.build())
    return view
