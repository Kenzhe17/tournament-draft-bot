"""Player Hub — persistent dispatch для ``phub:*`` custom_id.

Публичная карточка «Игровой центр» — обычное CV2-сообщение с
кнопками ``phub:<section>:open`` (``phub:daily:claim`` для награды,
``phub:menu:open`` для «Назад»). После рестарта dispatch работает
через ``discord.ui.DynamicItem`` — регистрируется одной строкой
``bot.add_dynamic_items(PlayerHubButton)`` (patch request 08 → S1).

Вся авторизация — в ``services.player_hub.handle_action``: guild +
allowlist, binding/version для публичных сообщений, feature flag
в каждом callback. Здесь только шаблон и делегирование.
"""

from __future__ import annotations

import discord

from services.player_hub import PHUB_CUSTOM_ID_RE, handle_action


class PlayerHubButton(
    discord.ui.DynamicItem[discord.ui.Button], template=PHUB_CUSTOM_ID_RE
):
    """Persistent dispatch всех кнопок Player Hub.

    ``from_custom_id`` пересобирает кнопку по шаблону — label/style
    не важны (компонент уже отрендерен в сообщении), важен только
    callback и custom_id.
    """

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        section = match.group("section")
        action = match.group("action")
        button = discord.ui.Button(
            label=section,
            style=discord.ButtonStyle.secondary,
            custom_id=item.custom_id,
        )

        async def callback(inter: discord.Interaction) -> None:
            await handle_action(inter, section, action)

        button.callback = callback
        return cls(button)
