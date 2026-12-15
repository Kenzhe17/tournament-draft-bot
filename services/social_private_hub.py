"""Opt-in private entry points. No publication or DB changes.
Factories receive the real invoking interaction, must perform read-only rendering
and supply a fresh view with authorized callbacks. Discord owns ephemeral visibility.
"""
from __future__ import annotations
from collections.abc import Mapping

ROUTES={'bots':('profile','stats','shop','wallet','inventory'),
        'social':('status','rep','birthdays','relationships'),
        'info':('faq','rules','status'),
        'tickets':('open',)}

async def open_private(interaction, *, guild_id, channel_id, route, surface, factories, authorize, mentions):
    if surface not in ROUTES or route not in ROUTES[surface]: raise ValueError('unknown private route')
    # Defer до любых PG/Discord проверок — Discord даёт 3 секунды на ответ.
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        # Authoritative binding + authorization before generating data.
        allowed = (interaction.guild_id == guild_id and interaction.channel_id == channel_id
                   and await authorize(interaction, route))
    except Exception:
        allowed = False
    if not allowed:
        await interaction.followup.send('Недоступно.',ephemeral=True,allowed_mentions=mentions)
        return False
    try:
        kwargs=await factories[route](interaction)
        if not isinstance(kwargs,Mapping): raise TypeError('renderer must return message kwargs')
        if not set(kwargs)<= {'content','embed','embeds','view','file','files'}: raise ValueError('unexpected message kwargs')
        await interaction.followup.send(**kwargs,ephemeral=True,allowed_mentions=mentions)
    except Exception:
        # Never send into a public channel as fallback or claim an action succeeded.
        await interaction.followup.send('Не удалось открыть карточку.',ephemeral=True,allowed_mentions=mentions)
        return False
    return True


def private_button(label, route, *, guild_id, channel_id, surface, factories, authorize):
    import discord
    if surface not in ROUTES or route not in ROUTES[surface]: raise ValueError('unknown route')
    if type(guild_id) is not int or guild_id<=0 or type(channel_id) is not int or channel_id<=0: raise ValueError('verified guild/channel IDs required')
    # guild_id в custom_id: иначе кнопки разных гильдий с одним
    # surface:route коллидируют при persistent dispatch после рестарта.
    btn=discord.ui.Button(label=label,custom_id=f'rz3:hub:v2:{guild_id}:{surface}:{route}',style=discord.ButtonStyle.secondary)
    async def callback(i):
        await open_private(i,guild_id=guild_id,channel_id=channel_id,route=route,surface=surface,factories=factories,authorize=authorize,mentions=discord.AllowedMentions.none())
    btn.callback=callback
    return btn
