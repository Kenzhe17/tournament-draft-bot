"""Candidate CV2 private navigator; attach to existing command group only in staging."""
from __future__ import annotations
import asyncio
import logging
import discord
from config import guild_allowed
from services.tournament_navigation import normalize,visible_entries,paginate

log=logging.getLogger(__name__)
NO_MENTIONS=discord.AllowedMentions.none()

async def collect(guild_id,history=False):
    rows=[]; errors=[]
    async def source(label,loader):
        try:
            result=await asyncio.wait_for(loader(),timeout=8)
            rows.extend(e for e in result if e is not None)
        except Exception:
            log.warning('tournament navigator source unavailable: %s',label,exc_info=True)
            errors.append(label)
    async def classic():
        from storage.json_store import store
        return [normalize(t,'classic',guild_id) for t in store.get_by_guild(guild_id)]
    async def br():
        from storage.br_store import br_store
        seq=br_store.get_history_by_guild(guild_id) if history else br_store.get_by_guild(guild_id)
        return [normalize(t,'br',guild_id,archive=history) for t in seq]
    async def ult():
        from ultimatum.store import ultimatum_store
        from ultimatum.bracket import Format
        result=[]
        for fmt,kind in ((Format.SOLO,'ult_solo'),(Format.DUO,'ult_duo')):
            if history:
                seq=await ultimatum_store.list_history(guild_id,fmt,limit=10)
            else:
                t=await ultimatum_store.get_active_tournament(guild_id,fmt)
                seq=[t] if t is not None else []
            result.extend(normalize(t,kind,guild_id,archive=history) for t in seq)
        return result
    jobs=[source('BR',br),source('Ультиматум',ult)]
    if not history: jobs.append(source('Classic',classic))
    await asyncio.gather(*jobs)
    return rows,errors

async def load(interaction,history):
    guild=interaction.guild
    if guild is None or not guild_allowed(guild.id):
        raise PermissionError('guild')
    # Do not trust a stale interaction member or cached fallback on fetch failure.
    member=await asyncio.wait_for(guild.fetch_member(interaction.user.id),timeout=5)
    rows,errors=await collect(guild.id,history)
    allowed=set()
    # Use a fresh channel snapshot; no message fetch or write per list item.
    channels={c.id:c for c in await asyncio.wait_for(guild.fetch_channels(),timeout=6)}
    for channel_id in {e.channel_id for e in rows}:
        ch=channels.get(channel_id)
        if not isinstance(ch,discord.TextChannel) or ch.guild.id!=guild.id:
            continue  # threads not listed without separate membership verification
        perms=ch.permissions_for(member)
        if perms.view_channel and perms.read_message_history:
            allowed.add(channel_id)
    return visible_entries(rows,allowed,guild.id,history=history),errors

class Navigator(discord.ui.LayoutView):
    def __init__(self,interaction,rows,errors,*,history=False,page=0):
        super().__init__(timeout=180)
        self.owner_id=interaction.user.id; self.guild_id=interaction.guild_id
        self.history=history
        items,self.page,pages=paginate(rows,page)
        container=discord.ui.Container(accent_color=0x303136)
        container.add_item(discord.ui.TextDisplay('### ◜ турниры\n'+('история ・ BR и Ультиматум' if history else 'активные турниры')))
        if errors:
            container.add_item(discord.ui.TextDisplay('-# Часть источников недоступна : '+', '.join(errors)))
        for entry in items:
            container.add_item(discord.ui.TextDisplay(f'**{entry.title}**\n{entry.status} ・ [Открыть карточку]({entry.url})'))
        if not items:
            container.add_item(discord.ui.TextDisplay('Доступных карточек не найдено.' if not errors else 'Нет доступных данных для отображения.'))
        if history:
            container.add_item(discord.ui.TextDisplay('-# Личная история матчей : `/player history`'))
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(discord.ui.TextDisplay(f'-# Страница : {self.page+1}/{pages}'))
        row=discord.ui.ActionRow()
        def add(label,target,disabled=False):
            b=discord.ui.Button(label=label,style=discord.ButtonStyle.secondary,disabled=disabled)
            async def cb(i):
                if i.user.id!=self.owner_id or i.guild_id!=self.guild_id:
                    await i.response.send_message('Недостаточно прав.',ephemeral=True); return
                await refresh(i,*target,edit=True)
            b.callback=cb; row.add_item(b)
        add('◁',(history,self.page-1),self.page==0)
        add('▷',(history,self.page+1),self.page+1>=pages)
        add('Обновить',(history,self.page))
        add('Активные' if history else 'История',(not history,0))
        container.add_item(row); self.add_item(container)

async def refresh(interaction,history=False,page=0,*,edit=False):
    await interaction.response.defer(ephemeral=True,thinking=not edit)
    try:
        rows,errors=await load(interaction,history)
        view=Navigator(interaction,rows,errors,history=history,page=page)
    except Exception:
        log.warning('tournament navigator denied/unavailable',exc_info=True)
        view=discord.ui.LayoutView(timeout=180)
        view.add_item(discord.ui.Container(discord.ui.TextDisplay('### ◜ турниры\nНе удалось проверить доступ или загрузить данные.')))
    await interaction.edit_original_response(view=view,allowed_mentions=NO_MENTIONS)
