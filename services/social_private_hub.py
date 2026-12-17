"""Opt-in private entry points. No publication or DB changes.
Factories receive the real invoking interaction, must perform read-only rendering
and supply a fresh view with authorized callbacks. Discord owns ephemeral visibility.
"""
from __future__ import annotations
from collections.abc import Mapping
import re

import discord

ROUTES={'bots':('profile','stats','shop','wallet','inventory'),
        'social':('status','rep','birthdays','relationships'),
        'info':('faq','rules','status'),
        'tickets':('open',)}

# Persistent dispatch для кнопок rz3:hub:v2:{gid}:{surface}:{route}.
# Обычные Button с closure-callback теряют обработчик после рестарта
# (add_view по привязкам не всегда отрабатывает до READY) — поэтому
# те же custom_id обслуживает stateless DynamicItem.
_HUB_RE = re.compile(
    r"rz3:hub:v2:(?P<gid>\d+):(?P<surface>[a-z]+):(?P<route>[a-z0-9_]+)\Z")

async def open_private(interaction, *, guild_id, channel_id, route, surface, factories, authorize, mentions):
    if surface not in ROUTES or route not in ROUTES[surface]: raise ValueError('unknown private route')
    # Defer до любых PG/Discord проверок — Discord даёт 3 секунды на ответ.
    # Один custom_id может быть обслужен и closure-кнопкой view, и
    # persistent DynamicItem — второй обработчик обязан тихо выйти,
    # иначе defer падает с 40060 «already acknowledged».
    if interaction.response.is_done():
        return False
    try:
        await interaction.response.defer(ephemeral=True, thinking=True)
    except discord.HTTPException as exc:
        if getattr(exc, 'code', None) == 40060 or getattr(exc, 'status', None) == 400:
            return False
        raise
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


def _factories_for(surface: str):
    """Реестр фабрик поверхности. 'social' живёт в cogs.social_panels,
    остальные — в services.panel_factories."""
    if surface == 'social':
        try:
            from cogs import social_panels
            return social_panels.FACTORIES
        except Exception:  # noqa: BLE001
            return None
    try:
        from services import panel_factories
        return panel_factories.FACTORIES.get(surface)
    except Exception:  # noqa: BLE001
        return None


async def _dispatch(interaction, *, guild_id: int, surface: str,
                    route: str) -> None:
    """Persistent-обработчик hub-кнопки: те же проверки, что у
    private_button (guild, surface/route, живая привязка сообщения),
    затем обычный open_private flow."""
    import discord
    guild = interaction.guild
    if (guild is None or guild.id != guild_id or interaction.user.bot
            or surface not in ROUTES or route not in ROUTES[surface]):
        await interaction.response.send_message(
            'Недоступно.', ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    factories = _factories_for(surface)
    if not factories or route not in factories:
        await interaction.response.send_message(
            'Недоступно.', ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return

    async def authorize(inter, _route):
        """Fail-closed: member + активная привязка именно этого
        сообщения в ui_panel_bindings (канал и message_id из binding)."""
        try:
            if inter.user.bot:
                return False
            g = inter.guild
            if g is None or g.id != guild_id:
                return False
            member = g.get_member(inter.user.id)
            if member is None:
                member = await g.fetch_member(inter.user.id)
            if member is None:
                return False
            from storage import ui_bindings_store
            b = await ui_bindings_store.find_by_message(
                guild_id, inter.channel_id, inter.message.id)
            return bool(b and b.active)
        except Exception:  # noqa: BLE001
            return False

    await open_private(
        interaction, guild_id=guild_id,
        channel_id=interaction.channel_id, route=route, surface=surface,
        factories=factories, authorize=authorize,
        mentions=discord.AllowedMentions.none())


class HubPrivateButton(
    discord.ui.DynamicItem[discord.ui.Button], template=_HUB_RE
):
    """Persistent DynamicItem для кнопок rz3:hub:v2:* — dispatch
    по custom_id после рестарта без add_view."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        import discord
        gid = int(match.group('gid'))
        surface = match.group('surface')
        route = match.group('route')
        button = discord.ui.Button(
            label=item.label or '…',
            style=item.style,
            custom_id=item.custom_id,
            disabled=item.disabled,
            emoji=item.emoji,
            url=getattr(item, 'url', None),
        )

        async def callback(inter: discord.Interaction) -> None:
            await _dispatch(inter, guild_id=gid, surface=surface,
                            route=route)

        button.callback = callback
        return cls(button)
