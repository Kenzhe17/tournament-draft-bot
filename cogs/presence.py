"""Cog Presence: команда /presence — вход в сервис Rich Presence r!z3.

Показывает компактную карточку со статусом подключения и кнопками
«Открыть галерею» / «Моя активность». Статус запрашивается у
presence-сервиса через внутренний API (PRESENCE_SERVICE_URL +
PRESENCE_INTERNAL_TOKEN). Сервис не влияет на работу бота: все
ошибки гасятся, команда всегда отвечает.
"""

from __future__ import annotations

import logging
import os
import time
from typing import TYPE_CHECKING

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from utils.design.adapter import compose
from utils.design.emojis import em

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)

_PUBLIC_URL = os.getenv("PRESENCE_PUBLIC_URL", "").rstrip("/")
_SERVICE_URL = os.getenv("PRESENCE_SERVICE_URL", "").rstrip("/")
_INTERNAL_TOKEN = os.getenv("PRESENCE_INTERNAL_TOKEN", "")

_STATUS_TTL = 20  # секунд — кэш статуса, чтобы не дёргать сервис на каждый вызов
_status_cache: dict[int, tuple[float, dict]] = {}


async def _fetch_status(discord_id: int) -> dict | None:
    """Статус подключения пользователя. None — сервис недоступен."""
    cached = _status_cache.get(discord_id)
    if cached and time.time() - cached[0] < _STATUS_TTL:
        return cached[1]
    if not _SERVICE_URL or not _INTERNAL_TOKEN:
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=4)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                f"{_SERVICE_URL}/api/internal/status/{discord_id}",
                headers={"X-Internal-Token": _INTERNAL_TOKEN},
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
    except Exception:  # noqa: BLE001 — статус опционален
        return None
    _status_cache[discord_id] = (time.time(), data)
    return data


def _build_view(gallery_url: str, manage_url: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            label="Открыть галерею",
            style=discord.ButtonStyle.link,
            url=gallery_url,
        )
    )
    view.add_item(
        discord.ui.Button(
            label="Моя активность",
            style=discord.ButtonStyle.link,
            url=manage_url,
        )
    )
    return view


class PresenceCog(commands.Cog):
    def __init__(self, bot: "TournamentBot"):
        self.bot = bot

    @app_commands.command(
        name="presence",
        description="Оформить профиль в Discord: активность r!z3",
    )
    async def presence(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        if not _PUBLIC_URL:
            await interaction.followup.send(
                "Сервис Presence пока не настроен.", ephemeral=True
            )
            return

        status = await _fetch_status(interaction.user.id)
        gallery_url = _PUBLIC_URL
        manage_url = f"{_PUBLIC_URL}/#/manage"

        lines = [
            "Красивая активность r!z3 в твоём Discord-профиле — ",
            "без программ и ручных настроек.",
            "",
        ]
        if status is None:
            lines.append("Статус подключения временно недоступен.")
        elif status.get("connected"):
            lines.append(f"{em('success')} **Активность подключена** — шаблон `{status.get('template_id', '—')}`.")
        elif status.get("enabled"):
            lines.append(f"{em('clock')} Активность включена, подключение восстанавливается.")
        else:
            lines.append(f"{em('info')} Активность ещё не подключена — выбери оформление в галерее.")

        embed = discord.Embed(
            title="r!z3 Presence",
            description="\n".join(lines),
            color=discord.Color.from_rgb(185, 162, 219),
        )
        view = _build_view(gallery_url, manage_url)
        await interaction.followup.send(
            view=compose(embed, view), ephemeral=True
        )


async def setup(bot: "TournamentBot") -> None:
    await bot.add_cog(PresenceCog(bot))
