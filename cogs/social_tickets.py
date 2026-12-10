"""Optional ticket adapter. Register only after migration and guild-specific config.
No automatic activation, role changes, channel deletion or public transcript delivery.

Активация (fail-closed, по guild):
  discord.ticket_category_id + discord.ticket_log_channel_id +
  discord.ticket_staff_role_ids (settings_runtime) И активная
  привязка ui_panel_bindings slot 'ticket_panel'. Без любого из них
  сервис не создаётся и кнопки не регистрируются.
"""
import io
import logging
import discord
from discord.ext import commands
from services.social_ticket_policy import permitted, reason, transcript
from services.social_ticket_policy import Config as TicketConfig
from services.social_ticket_store import TicketStore, install_schema
from storage import ui_bindings_store

log = logging.getLogger(__name__)

TICKET_PANEL_SLOT = "ticket_panel"

# guild_id -> TicketService; заполняется ensure_service.
_services: dict[int, "TicketService"] = {}


def _resolve_config(guild_id: int):
    """Config из runtime-настроек; None — тикеты для guild не настроены."""
    from services import discord_cfg

    category_id = discord_cfg.channel_id(
        guild_id, "discord.ticket_category_id", 0)
    log_channel_id = discord_cfg.channel_id(
        guild_id, "discord.ticket_log_channel_id", 0)
    staff_ids = tuple(discord_cfg.role_ids(
        guild_id, "discord.ticket_staff_role_ids", []))
    if not (category_id and log_channel_id and staff_ids):
        return None
    try:
        return TicketConfig(
            guild_id=guild_id,
            category_id=category_id,
            log_channel_id=log_channel_id,
            staff_ids=staff_ids,
        )
    except ValueError:
        return None


async def _panel_binding(guild_id: int):
    try:
        binding = await ui_bindings_store.get(guild_id, TICKET_PANEL_SLOT)
    except Exception:  # noqa: BLE001
        return None
    if binding and binding.active:
        return binding
    return None


async def ensure_service(bot, guild) -> str:
    """Создать/переиспользовать TicketService для guild.

    Идемпотентно: существующий сервис не пересоздаётся. Возвращает
    короткий статус для лога.
    """
    gid = guild.id
    if gid in _services:
        return "exists"
    config = _resolve_config(gid)
    if config is None:
        return "not_configured"
    binding = await _panel_binding(gid)
    if binding is None:
        return "no_panel_binding"
    from storage import db as dbmod
    pool = await dbmod.get_pool()
    await install_schema(pool)
    service = TicketService(
        bot, pool, config,
        panel_channel_id=binding.channel_id,
        panel_message_id=binding.message_id,
    )
    await service.config_objects(guild)
    # Another ready/owner task may have restored the same service while
    # awaiting configuration validation. Register only once.
    if gid in _services:
        return "exists"
    service.register()
    _services[gid] = service
    log.info(
        "ticket service enabled guild=%s panel=%s/%s",
        gid, binding.channel_id, binding.message_id,
    )
    return "enabled"



async def publish_for_migration(bot, guild):
    """Bootstrap a verified ticket panel; no fake message IDs and no ticket creation."""
    from services import channel_routing, d8_panels
    config = _resolve_config(guild.id)
    channel_id = channel_routing.configured_id(guild.id, "tickets")
    if config is None or not channel_id:
        return "tickets_not_configured"
    service = _services.get(guild.id)
    created = service is None
    if created:
        from storage.db import get_pool
        pool = await get_pool()
        await install_schema(pool)
        service = TicketService(bot, pool, config,
                                panel_channel_id=channel_id, panel_message_id=None)
    elif service.config != config:
        return "ticket_config_changed"
    await service.config_objects(guild)
    if created:
        _services[guild.id] = service
    try:
        status = await d8_panels.publish_panel(bot, guild, TICKET_PANEL_SLOT)
        if status not in ("published", "updated"):
            if created:
                _services.pop(guild.id, None)
            return status
        binding = await _panel_binding(guild.id)
        if binding is None or binding.channel_id != channel_id:
            raise RuntimeError("ticket binding unverified")
        service.panel_channel_id = binding.channel_id
        service.panel_message_id = binding.message_id
        if created:
            service.register()
        return status
    except Exception:
        if created:
            _services.pop(guild.id, None)
        raise

def ticket_panel_view(guild, channel_id: int):
    """CV2 карточка тикетов — та же семья, что profile/shop hubs.

    Кнопка сохраняет custom_id ``rz3:ticket:v1:create``: persistent
    dispatcher TicketService (service.register) обрабатывает
    modal-flow без изменений. Иллюстрация — assets/panels/ticket.png
    через тот же attachment:// + File механизм, что у остальных
    постоянных карточек; без файла thumbnail отсутствует.
    (view, reason|None) — контракт build_slot_view.
    """
    service = _services.get(guild.id)
    if service is None:
        return None, "tickets_not_configured"
    from services import d8_panels, social_panel_style
    button = discord.ui.Button(
        label="Создать тикет",
        custom_id="rz3:ticket:v1:create",
        style=discord.ButtonStyle.primary)

    async def _create(interaction):
        await service.click(interaction, "create")
    button.callback = _create
    view = social_panel_style.build_hub(
        "tickets", (button,),
        thumb=d8_panels._art_ref("ticket.png"),
        nonce=f"ticket_panel:{guild.id}")
    return view, None

def mentions_none(): return discord.AllowedMentions.none()

class ReasonModal(discord.ui.Modal):
    def __init__(self, service, action, title, owner, guild, channel):
        super().__init__(title=title,timeout=180)
        self.service,self.action,self.owner,self.guild,self.channel=service,action,owner,guild,channel
        self.detail=discord.ui.TextInput(label='Причина',style=discord.TextStyle.paragraph,max_length=1000,required=True)
        self.add_item(self.detail)
    async def on_submit(self, i):
        if i.guild_id!=self.guild or i.user.id!=self.owner or i.channel_id!=self.channel:
            return await i.response.send_message('Недоступно.',ephemeral=True)
        try: detail=reason(str(self.detail.value))
        except ValueError as e: return await i.response.send_message(str(e),ephemeral=True)
        await self.service.execute(i,self.action,detail,modal=True)

class TicketView(discord.ui.View):
    def __init__(self, service, *, panel=False, row=None):
        super().__init__(timeout=None)
        actions=[('create','Создать тикет')] if panel else [('claim','Принять'),('unclaim','Освободить'),('close','Закрыть'),('reopen','Открыть снова')]
        for action,label in actions:
            button=discord.ui.Button(label=label,custom_id=f'rz3:ticket:v1:{action}',style=discord.ButtonStyle.secondary if action!='create' else discord.ButtonStyle.primary)
            if row is not None:
                closed=row['state']=='closed'
                button.disabled=(action=='reopen' and not closed) or (action!='reopen' and closed) or (action=='claim' and row['claimed_by'] is not None) or (action=='unclaim' and row['claimed_by'] is None)
            async def cb(i,a=action): await service.click(i,a)
            button.callback=cb
            self.add_item(button)

class TicketService:
    def __init__(self,bot,pool,config,*,panel_channel_id,panel_message_id,bots_channel_id=None):
        self.bot,self.store,self.config=bot,TicketStore(pool),config
        self.panel_channel_id,self.panel_message_id=panel_channel_id,panel_message_id
        if (type(panel_channel_id) is not int or panel_channel_id <= 0 or
                (panel_message_id is not None and (type(panel_message_id) is not int or panel_message_id <= 0))):
            raise ValueError('panel binding required')
        if bots_channel_id is not None and (type(bots_channel_id) is not int or bots_channel_id != panel_channel_id):
            raise ValueError('ticket panel must be bound to the verified bots channel')
    def register(self):
        self.bot.add_view(TicketView(self,panel=True))
        self.bot.add_view(TicketView(self))
    async def member(self,i):
        if i.guild_id!=self.config.guild_id or i.guild is None: raise PermissionError('Недоступно.')
        m=await i.guild.fetch_member(i.user.id)
        if m.bot: raise PermissionError('Недоступно.')
        return m
    def staff(self,m): return any(r.id in self.config.staff_ids for r in m.roles)
    def panel_bound(self,i):
        return i.channel_id==self.panel_channel_id and i.message is not None and i.message.id==self.panel_message_id
    async def row(self,i,*,modal=False):
        r=await self.store.by_channel(i.guild_id,i.channel_id)
        if not r or (not modal and (i.message is None or i.message.id!=r['control_message_id'])): raise PermissionError('Карточка недоступна.')
        # Modal derives channel from the verified control click; channel ownership rechecked below.
        return r
    async def click(self,i,action):
        try:
            member=await self.member(i)
            if action=='create':
                if not self.panel_bound(i): raise PermissionError('Карточка устарела.')
                return await i.response.send_modal(ReasonModal(self,action,'Создать тикет',member.id,i.guild_id,i.channel_id))
            r=await self.row(i)
            if not permitted(action,r['state'],owner=member.id==r['owner_id'],staff=self.staff(member),claimed=r['claimed_by'] is not None): raise PermissionError('Действие недоступно.')
            if action=='close': return await i.response.send_modal(ReasonModal(self,action,'Закрыть тикет',member.id,i.guild_id,i.channel_id))
            await self.execute(i,action)
        except PermissionError as e:
            if not i.response.is_done(): await i.response.send_message(str(e),ephemeral=True)
        except Exception:
            log.exception('ticket click failure')
            if not i.response.is_done(): await i.response.send_message('Не удалось проверить доступ.',ephemeral=True)
    async def execute(self,i,action,detail='',modal=False):
        await i.response.defer(ephemeral=True,thinking=True)
        try:
            m=await self.member(i)
            if action=='create':
                if self.panel_message_id is None or i.channel_id!=self.panel_channel_id: raise PermissionError('Карточка устарела.')
                msg=await self.create(i,m,reason(detail))
            else:
                r=await self.row(i,modal=modal)
                if not permitted(action,r['state'],owner=m.id==r['owner_id'],staff=self.staff(m),claimed=r['claimed_by'] is not None): raise PermissionError('Действие недоступно.')
                if action in ('claim','unclaim'):
                    if action=='unclaim' and r['claimed_by']!=m.id: raise PermissionError('Освободить тикет может принявший сотрудник.')
                    updated=await self.store.claim(r,m.id,release=action=='unclaim')
                    if not updated: raise PermissionError('Состояние изменилось. Попробуй ещё раз.')
                    await self.refresh(i.channel,updated)
                    msg='Тикет принят.' if action=='claim' else 'Тикет освобождён.'
                elif action=='close': msg=await self.close(i,r,m,reason(detail))
                elif action=='reopen': msg=await self.reopen(i,r,m)
                else: raise PermissionError('Действие недоступно.')
        except PermissionError as e: msg=str(e)
        except Exception:
            log.exception('ticket operation failed; inspect durable state before retry')
            msg='Не удалось подтвердить операцию. Обратись к администрации; не повторяй создание до проверки.'
        await i.followup.send(msg,ephemeral=True,allowed_mentions=mentions_none())
    async def config_objects(self,guild):
        cat=await guild.fetch_channel(self.config.category_id)
        archive=await guild.fetch_channel(self.config.log_channel_id)
        staff=[guild.get_role(rid) for rid in self.config.staff_ids]
        if not isinstance(cat,discord.CategoryChannel) or not isinstance(archive,discord.TextChannel) or any(r is None or r.is_default() for r in staff): raise PermissionError('Тикеты пока не настроены.')
        if cat.guild.id!=guild.id or archive.guild.id!=guild.id: raise PermissionError('Некорректная конфигурация.')
        # Conservative archive ACL: explicit everyone deny and only configured support/bot allows.
        if archive.overwrites_for(guild.default_role).view_channel is not False: raise PermissionError('Журнал тикетов не защищён.')
        allowed=set(self.config.staff_ids)|{guild.me.id}
        for target,ow in archive.overwrites.items():
            if target.id!=guild.default_role.id and target.id not in allowed and ow.view_channel is not False:
                raise PermissionError('Проверь доступ к журналу тикетов.')
        if guild.me is None or not all(getattr(archive.permissions_for(guild.me),p) for p in ('view_channel','send_messages','attach_files')): raise PermissionError('Бот не может сохранить архив.')
        if not self.bot.intents.message_content: raise PermissionError('Архив переписки не настроен.')
        return cat,archive,staff
    def overwrites(self,guild,owner,staff,*,write):
        def participant(): return discord.PermissionOverwrite(view_channel=True,send_messages=write,read_message_history=True,attach_files=write,create_public_threads=False,create_private_threads=False,send_messages_in_threads=False)
        return {guild.default_role:discord.PermissionOverwrite(view_channel=False),guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,manage_channels=True,attach_files=True),owner:participant(),**{r:participant() for r in staff}}
    def content(self,r):
        state={'open':'открыт','closed':'закрыт'}.get(r['state'],'обработка')
        return f"◜ тикет #{r['id']:04d} · {state}\nАвтор : <@{r['owner_id']}>\nПричина : {discord.utils.escape_markdown(r['reason'][:600]) + ('…' if len(r['reason'])>600 else '')}\n"+(f"Принял : <@{r['claimed_by']}>\n" if r['claimed_by'] else '')+('Опиши вопрос подробнее — администрация ответит здесь.' if r['state']=='open' else 'Обращение завершено.')
    async def refresh(self,channel,r):
        try:
            msg=await channel.fetch_message(r['control_message_id'])
            await msg.edit(content=self.content(r),view=TicketView(self,row=r),allowed_mentions=mentions_none())
        except Exception: log.exception('ticket card refresh failed')
    async def create(self,i,m,detail):
        cat,archive,staff=await self.config_objects(i.guild)
        r=await self.store.reserve(i.guild_id,m.id,detail)
        if not r:
            active=await self.store.active(i.guild_id,m.id)
            return f"У тебя уже есть тикет: <#{active['channel_id']}>" if active and active['state']=='open' and active['channel_id'] else 'У тебя уже есть обращение в обработке.'
        ch=None
        try:
            ch=await i.guild.create_text_channel(f"тикет-{r['id']:04d}",category=cat,topic=f"rz3-ticket:{r['id']}",overwrites=self.overwrites(i.guild,m,staff,write=True),reason='r!z3 ticket create')
            msg=await ch.send(self.content({**dict(r),'state':'open'}),view=TicketView(self,row={**dict(r),'state':'open'}),allowed_mentions=mentions_none())
            updated=await self.store.transition(r,m.id,'creating','open',channel_id=ch.id,control_message_id=msg.id)
            if not updated: raise RuntimeError('reservation lost')
            await self.refresh(ch,updated)
            return f'Тикет создан: {ch.mention}'
        except Exception:
            # Unknown delivery: keep reservation; never blindly retry/create a duplicate.
            await self.store.transition(r,m.id,'creating','review',**({'channel_id':ch.id} if ch else {}))
            raise
    async def close(self,i,r,m,detail):
        cat,archive,staff=await self.config_objects(i.guild)
        owner=await i.guild.fetch_member(r['owner_id'])
        pending=await self.store.transition(r,m.id,'open','closing',close_reason=detail,closed_by=m.id)
        if not pending: raise PermissionError('Тикет уже изменился.')
        try:
            await i.channel.edit(overwrites=self.overwrites(i.guild,owner,staff,write=False),reason='ticket freeze for archive')
            rows=[]
            async for x in i.channel.history(limit=10001,oldest_first=True):
                rows.append({'author':f'{x.author} ({x.author.id})','timestamp':x.created_at.isoformat(),'content':x.content,'attachments':[{'name':a.filename,'size':a.size} for a in x.attachments]})
                if len(rows)>10000: raise RuntimeError('archive exceeds message cap; manual review')
            data=transcript(r['id'],[{'author':'Система · причина обращения','timestamp':r['created_at'].isoformat(),'content':r['reason']},*rows,{'author':'Система · причина закрытия','timestamp':pending['updated_at'].isoformat(),'content':detail}])
            if len(data)>min(8*1024*1024,i.guild.filesize_limit): raise RuntimeError('archive too large; manual review')
            report=await archive.send(f"◜ тикет #{r['id']:04d}\nАвтор : <@{r['owner_id']}>\nЗакрыл : <@{m.id}>\nПричина : {discord.utils.escape_markdown(detail[:600])}",file=discord.File(io.BytesIO(data),filename=f"ticket-{r['id']}.html"),allowed_mentions=mentions_none())
            closed=await self.store.transition(pending,m.id,'closing','closed',transcript_message_id=report.id)
            if not closed: raise RuntimeError('close state lost')
            await self.refresh(i.channel,closed)
            return 'Тикет закрыт. Переписка сохранена.'
        except Exception:
            await self.store.transition(pending,m.id,'closing','review')
            raise
    async def reopen(self,i,r,m):
        cat,archive,staff=await self.config_objects(i.guild)
        owner=await i.guild.fetch_member(r['owner_id'])
        if await self.store.active(i.guild_id,owner.id): raise PermissionError('У автора уже есть активный тикет.')
        pending=await self.store.transition(r,m.id,'closed','reopening')
        if not pending: raise PermissionError('Тикет уже изменился.')
        try:
            await i.channel.edit(overwrites=self.overwrites(i.guild,owner,staff,write=True),reason='ticket reopen')
            opened=await self.store.transition(pending,m.id,'reopening','open',claimed_by=None)
            if not opened: raise RuntimeError('reopen state lost')
            await self.refresh(i.channel,opened)
            return 'Тикет открыт снова.'
        except Exception:
            await self.store.transition(pending,m.id,'reopening','review')
            raise


class SocialTicketsCog(commands.Cog):
    """Lifecycle: активация TicketService по guild при полной конфигурации.

    Никакой авто-активации: без category/log/staff-настроек и без
    опубликованной карточки ticket_panel сервис остаётся выключенным.
    """

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        await self.restore_services()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # Guild cache can be empty during extension loading.
        await self.restore_services()

    async def restore_services(self) -> None:
        for guild in self.bot.guilds:
            try:
                status = await ensure_service(self.bot, guild)
            except Exception:  # noqa: BLE001
                log.exception("ticket service init failed guild=%s",
                              guild.id)
                continue
            if status not in ("exists", "not_configured"):
                log.info("ticket service guild=%s: %s", guild.id, status)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SocialTicketsCog(bot))
