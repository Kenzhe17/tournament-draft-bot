"""Opt-in private entry points. No publication or DB changes.
Factories receive the real invoking interaction, must perform read-only rendering
and supply a fresh view with authorized callbacks. Discord owns ephemeral visibility.
"""
from __future__ import annotations
from collections.abc import Mapping

ROUTES={'bots':('profile','stats','shop','wallet'), 'social':('status','rep','birthdays','relationships')}

async def open_private(interaction, *, guild_id, channel_id, route, surface, factories, authorize, mentions):
    if surface not in ROUTES or route not in ROUTES[surface]: raise ValueError('unknown private route')
    # Check authoritative binding and authorization before generating data.
    if interaction.guild_id != guild_id or interaction.channel_id != channel_id or not await authorize(interaction,route):
        await interaction.response.send_message('Недоступно.',ephemeral=True,allowed_mentions=mentions)
        return False
    await interaction.response.defer(ephemeral=True,thinking=True)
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
    btn=discord.ui.Button(label=label,custom_id=f'rz3:hub:v2:{surface}:{route}',style=discord.ButtonStyle.secondary)
    async def callback(i):
        await open_private(i,guild_id=guild_id,channel_id=channel_id,route=route,surface=surface,factories=factories,authorize=authorize,mentions=discord.AllowedMentions.none())
    btn.callback=callback
    return btn
