"""V2-карточка автоматического поздравления с днём рождения."""

from __future__ import annotations

import discord

from services.social.common import (
    BANNER_BIRTHDAY_CONGRATS, banner_file, social_view,
)


def build_congrats_view(member: discord.Member) -> discord.ui.LayoutView:
    """Персональное поздравление: баннер, аватар и ссылка на профиль."""
    view = social_view(BANNER_BIRTHDAY_CONGRATS, timeout=None)
    avatar = getattr(member, "display_avatar", None)
    avatar_url = getattr(avatar, "url", None) if avatar else None
    greeting = (
        f"**С днём рождения, {member.mention}!**\n"
        "Сегодня особенный день — твой день рождения!"
    )
    view.section_text(greeting, thumbnail=avatar_url)
    view.sep()
    view.text(
        "От всего сообщества **r!z3** желаем ярких моментов, "
        "хорошего настроения и незабываемых побед."
    )
    view.sep()
    view.text("*Пусть этот год принесёт тебе много приятных воспоминаний.*")
    view.row(discord.ui.Button(
        label="Открыть профиль",
        url=f"https://discord.com/users/{int(member.id)}",
    ))
    return view


def congrats_file() -> discord.File:
    return banner_file(BANNER_BIRTHDAY_CONGRATS)
