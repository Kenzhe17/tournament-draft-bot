"""Explicit guild-scoped routes. Never guess a channel from its name.
Keep existing config sources; no new settings or public panels are created.
"""
from __future__ import annotations

ROUTE_SETTINGS = {
    'squad': 'discord.squad_hub_channel_id',
    'recruitment': 'discord.recruitment_channel_id',
    'welcome': 'discord.welcome_channel_id',
    'notifications': 'discord.notification_channel_id',
    'logs': 'discord.log_channel_id',
    'rep_logs': 'discord.rep_log_channel_id',
    'social': 'discord.social_channel_id',
    'info': 'discord.info_panel_channel_id',
    'roles': 'discord.roles_panel_channel_id',
    'bots': 'discord.bots_panel_channel_id',
    'tickets': 'discord.tickets_panel_channel_id',
    'ratings': 'discord.ratings_panel_channel_id',
    'org': 'discord.org_panel_channel_id',
    'rules': 'discord.rules_channel_id',
    'status': 'discord.status_channel_id',
    'chat': 'discord.chat_channel_id',
    'ticket': 'discord.ticket_channel_id',
    'files': 'discord.files_channel_id',
}

def valid_id(value):
    return type(value) is int and 0 < value < 2**63

def configured_id(guild_id, route, *, default=0):
    if not valid_id(guild_id) or route not in ROUTE_SETTINGS:
        return 0
    try:
        from services.discord_cfg import channel_id
        value = channel_id(guild_id, ROUTE_SETTINGS[route], default)
        return value if valid_id(value) else 0
    except Exception:
        return 0

async def resolve_explicit(guild, channel_id, *, send=False):
    """Validate cached/fetched channel, server and bot permission. No send."""
    import discord
    if guild is None or not valid_id(channel_id):
        return None
    try:
        channel = guild.get_channel(channel_id)
        if channel is None:
            channel = await guild.fetch_channel(channel_id)
        if (not isinstance(channel, discord.TextChannel)
                or channel.id != channel_id or channel.guild.id != guild.id):
            return None
        member = guild.me
        if member is None:
            return None
        perms = channel.permissions_for(member)
        if not perms.view_channel or (send and not perms.send_messages):
            return None
        return channel
    except Exception:
        return None
