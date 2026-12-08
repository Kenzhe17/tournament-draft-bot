"""Presence shared private UI for /status and D8 social navigation.
Candidate for guarded replacement at 24aa6db5; no backend mutation changes."""
from __future__ import annotations
import asyncio
import logging
import os
import weakref
from typing import Any

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from services.presence_status_policy import (validate_catalog, validate_state,
    template_by_id, state_text, activity_heading, oauth_url, state_fingerprint,
    install_cost, is_current_install, INSTALL_COST_REP)

logger = logging.getLogger(__name__)
_SERVICE_URL = os.getenv('PRESENCE_SERVICE_URL','').rstrip('/')
_INTERNAL_TOKEN = os.getenv('PRESENCE_INTERNAL_TOKEN','')
_LOCKS = weakref.WeakValueDictionary()


def _lock(uid):
    lock = _LOCKS.get(uid)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[uid] = lock
    return lock


async def _api(method, path, payload=None):
    if not _SERVICE_URL or not _INTERNAL_TOKEN:
        return None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            async with session.request(method, f'{_SERVICE_URL}/api/internal{path}',
                     json=payload, headers={'X-Internal-Token':_INTERNAL_TOKEN}) as resp:
                data = await resp.json(content_type=None)
                return (resp.status,data) if isinstance(data,dict) else None
    except Exception:
        # No API paths containing user IDs, OAuth URLs or raw responses in logs.
        logger.debug('Presence internal request failed')
        return None


async def _catalog():
    result = await _api('GET','/catalog')
    try:
        return validate_catalog(result[1]) if result and result[0]==200 else None
    except (ValueError,TypeError):
        return None


async def _status(discord_id):
    result=await _api('GET',f'/status/{discord_id}')
    try:
        return validate_state(result[1]) if result and result[0]==200 else None
    except (ValueError,TypeError):
        return None


def _ok(result):
    return bool(result and result[0]==200 and result[1].get('ok') is True)


async def _rep_balance(guild_id, user_id):
    """Текущий REP-баланс; None при недоступности — UI без ложных нулей."""
    if not guild_id:
        return None
    try:
        from storage.rep_balance_store import rep_balance_store
        info = await rep_balance_store.get_info(guild_id, user_id)
        return int(info.get('balance', 0))
    except Exception:
        logger.debug('rep balance unavailable')
        return None


class StatusView(discord.ui.LayoutView):
    def __init__(self, discord_id:int, catalog:dict, user:dict|None, *, guild_id=None,
                 selected=None, notice=None, manage=False, confirm_revoke=False, link=None,
                 rep_balance=None, confirm_cost=False):
        super().__init__(timeout=600)
        self.discord_id=discord_id
        self.guild_id=guild_id
        self.catalog=catalog
        self.user=user
        self.selected=(template_by_id(catalog,selected) or template_by_id(catalog,(user or {}).get('template_id')) or catalog['templates'][0])['id']
        self.notice=notice
        self.manage=manage
        self.confirm_revoke=confirm_revoke
        self.link=link
        self.rep_balance=rep_balance
        self.confirm_cost=confirm_cost
        # Цена, показанная пользователю при рендере — ожидание для
        # commit_install: фактическая выше → требуется новое подтверждение.
        self.shown_cost=install_cost(user,self.selected) if user and user.get('linked') else 0
        self._render()

    async def interaction_check(self, interaction):
        if interaction.user.id!=self.discord_id or interaction.guild_id!=self.guild_id:
            await interaction.response.send_message('Это не твоя карточка.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
            return False
        return True

    def _button(self,label,cid,callback,*,style=None,disabled=False):
        btn=discord.ui.Button(label=label,custom_id=f'st:v3:{cid}',style=style or discord.ButtonStyle.secondary,disabled=disabled)
        btn.callback=callback
        return btn

    def _row(self,*items):
        row=discord.ui.ActionRow()
        for item in items: row.add_item(item)
        return row

    def _render(self):
        c=discord.ui.Container(accent_color=0x74747D)
        def text(value): c.add_item(discord.ui.TextDisplay(content=value))
        text('◜ статус\n-# бесплатное оформление активности в Discord')
        if self.notice: text(f'-# {self.notice}')
        text('-# '+state_text(self.user,self.catalog))
        tpl=template_by_id(self.catalog,self.selected)
        kill=self.catalog['kill_switch']
        if kill: text('-# Установка временно недоступна.')
        if self.link:
            text('Подтверди доступ на официальной странице Discord. Затем вернись сюда.')
            c.add_item(self._row(discord.ui.Button(label='Авторизоваться в Discord',url=self.link['url']),
                self._button('Я авторизовался','authok',self._auth_finish,style=discord.ButtonStyle.success),
                self._button('Отмена','back',self._back)))
        elif self.manage:
            text('◜ управление доступом')
            if self.confirm_revoke:
                text('Отозвать доступ и удалить данные Presence? Оформление будет отключено.')
                c.add_item(self._row(self._button('Отозвать','revok',self._revoke,style=discord.ButtonStyle.danger),self._button('Отмена','manage',self._manage)))
            else:
                c.add_item(self._row(self._button('Отозвать доступ','rev',self._confirm,style=discord.ButtonStyle.danger,disabled=not bool(self.user and self.user['linked'])),self._button('К оформлению','back',self._back)))
        else:
            lines=[f'-# {activity_heading(tpl)}',f"**{tpl['details']}**"]
            if tpl.get('state'): lines.append(tpl['state'])
            if tpl.get('timer')=='elapsed': lines.append('-# с таймером')
            if 'users' in tpl: lines.append(f"-# Используют : {tpl['users']}")
            # URL is the existing server-hosted HTTPS image, not attachment://.
            c.add_item(discord.ui.Section(discord.ui.TextDisplay(content='\n'.join(lines)),accessory=discord.ui.Thumbnail(media=tpl['image'])))
            if tpl.get('button_label'): text(f"-# Ссылка в активности : {tpl['button_label']} · r!z3")
            opts=[discord.SelectOption(label=t['display_name'],value=t['id'],default=t['id']==self.selected,
                    description=(f"Используют: {t['users']}" if 'users' in t else None)) for t in self.catalog['templates']]
            select=discord.ui.Select(placeholder='Выбери оформление',custom_id='st:v3:select',options=opts,min_values=1,max_values=1)
            select.callback=self._select
            c.add_item(self._row(select))
            linked=bool(self.user and self.user['linked'])
            cost=install_cost(self.user,self.selected) if linked else 0
            current=is_current_install(self.user,self.selected) if linked else False
            poor=bool(linked and cost and self.rep_balance is not None and self.rep_balance<cost)
            if self.confirm_cost and linked and cost and not poor and not current:
                after=(self.rep_balance-cost) if self.rep_balance is not None else None
                bal_line=f' · баланс: {self.rep_balance} → {after}' if self.rep_balance is not None else ''
                text(f'◜ подтверждение\n-# Смена оформления · {cost} REP{bal_line}')
                c.add_item(self._row(
                    self._button(f'Подтвердить · {cost} REP','confirm',self._install,style=discord.ButtonStyle.success),
                    self._button('Отмена','cancel',self._back)))
            else:
                if linked and self.rep_balance is not None:
                    text(f'-# REP: {self.rep_balance}')
                if current:
                    install_btn=self._button('Установлено','installed',self._install,style=discord.ButtonStyle.success,disabled=True)
                elif poor:
                    install_btn=self._button('Недостаточно репутации','poor',self._install,style=discord.ButtonStyle.success,disabled=True)
                elif cost:
                    install_btn=self._button(f'Установить · {cost} REP','install',self._install,style=discord.ButtonStyle.success,disabled=kill or self.user is None)
                else:
                    install_btn=self._button('Установить · Бесплатно' if linked else 'Подключить Discord','install' if linked else 'auth',self._install if linked else self._auth_start,style=discord.ButtonStyle.success,disabled=kill or self.user is None)
                controls=[install_btn]
                if linked:
                    if self.user.get('enabled'):
                        controls.append(self._button('Отключить','disable',self._disable))
                    controls.append(self._button('Доступ','manage',self._manage))
                c.add_item(self._row(*controls))
            text('-# Активность видна при разрешённом показе активности в Discord.')
        self.add_item(c)

    async def _replace(self,i,**kw):
        args=dict(guild_id=self.guild_id,selected=self.selected,rep_balance=self.rep_balance)
        args.update(kw)
        view=StatusView(self.discord_id,self.catalog,self.user,**args)
        # ACK the component interaction before any message edit. A direct
        # response.edit_message() can miss Discord's 3s deadline when the
        # gateway/REST request is slow; this is especially visible on a
        # second template selection from the freshly replaced LayoutView.
        if not i.response.is_done():
            await i.response.defer()
        await i.edit_original_response(
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.stop()

    async def _select(self,i):
        values=(i.data or {}).get('values') or []
        if len(values)!=1 or not template_by_id(self.catalog,values[0]):
            await i.response.send_message('Оформление недоступно.',ephemeral=True);return
        await self._replace(i,selected=values[0])

    async def _manage(self,i): await self._replace(i,manage=True)
    async def _confirm(self,i): await self._replace(i,manage=True,confirm_revoke=True)
    async def _back(self,i): await self._replace(i)

    async def _mutate(self,i,action):
        # Owner + guild enforced by interaction_check. Per-process serialization;
        # backend still owns durable correctness and cross-process races.
        lock=_lock(self.discord_id)
        if lock.locked():
            await i.response.send_message('Дождись окончания предыдущего действия.',ephemeral=True);return
        async with lock:
            await i.response.defer()
            fresh=await _status(self.discord_id)
            if fresh is None:
                self.user=None
                await self._replace(i,notice='Сервис временно недоступен.');return
            if action!='authok' and state_fingerprint(fresh)!=state_fingerprint(self.user):
                self.user=fresh
                await self._replace(i,notice='Состояние изменилось · проверь и повтори действие.');return
            self.user=fresh
            body={'discord_id':str(self.discord_id)}
            if action in ('auth','install','authok'):
                catalog=await _catalog()
                if catalog is None or catalog['kill_switch'] or not template_by_id(catalog,self.selected):
                    await self._replace(i,notice='Установка временно недоступна.');return
                self.catalog=catalog
            if action=='auth':
                if fresh['linked']:
                    await self._replace(i,notice='Аккаунт уже подключён.');return
                r=await _api('POST','/link/start',body)
                if r and r[0]==200 and oauth_url(r[1].get('url')) and isinstance(r[1].get('link_id'),str) and 10<=len(r[1]['link_id'])<=100:
                    await self._replace(i,link={'url':r[1]['url'],'link_id':r[1]['link_id']});return
                await self._replace(i,notice='Не удалось начать авторизацию.');return
            if action=='authok':
                if not self.link:
                    await self._replace(i,notice='Начни подключение заново.');return
                r=await _api('POST','/link/finish',{**body,'link_id':self.link['link_id']})
                if r and r[0]==200:
                    self.user=await _status(self.discord_id)
                    # Точечная инициализация presence из gateway-кэша:
                    # уже онлайн-пользователь не ждёт следующего
                    # presence event — timer стартует сразу.
                    try:
                        from cogs.presence_tracker import refresh_member_presence
                        await refresh_member_presence(i.client,self.discord_id)
                    except Exception:
                        pass
                    await self._replace(i,notice='Аккаунт подключён · выбери «Установить».' if self.user and self.user['linked'] else 'Не удалось подтвердить подключение.');return
                if r and r[1].get('detail')=='account_mismatch':
                    await self._replace(i,notice='Выбран другой аккаунт. Подключи нужный.');return
                await self._replace(i,link=self.link,notice='Авторизация ещё не подтверждена.');return
            if not fresh['linked']:
                await self._replace(i,notice='Сначала подключи Discord.');return
            if action=='install':
                # Подтверждение показываем до любых списаний; финальную
                # цену авторитетно пересчитывает commit_install внутри
                # транзакции (row-lock presence.users, все процессы).
                cost=install_cost(fresh,self.selected)
                if cost and not self.confirm_cost:
                    self.user=fresh
                    self.rep_balance=await _rep_balance(self.guild_id,self.discord_id)
                    await self._replace(i,confirm_cost=True);return
                # Deployment gate: платные переключения требуют API с
                # install_ops — иначе recovery не отличит успешную
                # установку и может вернуть REP за неё.
                if (cost or self.shown_cost) and not (
                    (self.catalog.get('features') or {}).get('install_ops')
                ):
                    await self._replace(i,notice='Платные переключения временно недоступны.');return
                if self.guild_id is None:
                    await self._replace(i,notice='Оплата недоступна вне сервера.');return
                from storage import presence_cost_store
                op_id=presence_cost_store.new_op_id()
                try:
                    res=await presence_cost_store.commit_install(
                        op_id=op_id,guild_id=self.guild_id,user_id=self.discord_id,
                        discord_id=str(self.discord_id),template_id=self.selected,
                        expected_cost=self.shown_cost)
                except Exception:
                    logger.exception('presence rep commit failed')
                    await self._replace(i,notice='Не удалось проверить оплату. Повтори позже.');return
                st=res.get('status')
                if st=='changed':
                    self.user=fresh
                    self.rep_balance=await _rep_balance(self.guild_id,self.discord_id)
                    await self._replace(i,notice='Условия изменились · проверь и подтверди заново.');return
                if st=='insufficient_rep':
                    self.rep_balance=res.get('balance')
                    await self._replace(i,notice='Недостаточно репутации.');return
                if st=='not_connected':
                    await self._replace(i,notice='Сначала подключи Discord.');return
                if st!='charged':
                    await self._replace(i,notice='Не удалось проверить оплату. Повтори позже.');return
                cost=res['cost']; claimed=res['claimed_first']
                r=await _api('POST','/publish',{**body,'template_id':self.selected,'op_id':op_id})
                try:
                    if _ok(r):
                        await presence_cost_store.settle(op_id,self.selected)
                    else:
                        await presence_cost_store.fail_install(
                            op_id=op_id,guild_id=self.guild_id,user_id=self.discord_id,
                            discord_id=str(self.discord_id),cost=cost,claimed_first=claimed)
                except Exception:
                    logger.exception('presence rep settle/fail failed op=%s',op_id)
                self.rep_balance=await _rep_balance(self.guild_id,self.discord_id)
            elif action=='disable':
                r=await _api('POST','/toggle',{**body,'enabled':False})
            elif action=='revoke' and self.confirm_revoke:
                r=await _api('POST','/revoke',body)
            else:
                await self._replace(i,notice='Действие недоступно.');return
            self.user=await _status(self.discord_id)
            confirmed=_ok(r) and self.user is not None
            deferred=bool(r and isinstance(r[1],dict) and r[1].get('deferred'))
            if action=='install' and confirmed and deferred:
                notice='Оформление сохранено · опубликуется при входе в Discord.'
            elif action=='install' and confirmed and self.user.get('connected') and self.user.get('template_id')==self.selected:
                notice='Сервис подтвердил публикацию · проверь профиль Discord.'
            elif action=='disable' and confirmed and self.user.get('enabled') is False:
                notice='Активность отключена в сервисе.'
            elif action=='revoke' and confirmed and self.user['linked'] is False:
                notice='Сервис подтвердил отзыв доступа.'
            else:
                notice='Результат не подтверждён. Проверь состояние перед повтором.'
            await self._replace(i,notice=notice)

    async def _auth_start(self,i): await self._mutate(i,'auth')
    async def _auth_finish(self,i): await self._mutate(i,'authok')
    async def _install(self,i): await self._mutate(i,'install')
    async def _disable(self,i): await self._mutate(i,'disable')
    async def _revoke(self,i): await self._mutate(i,'revoke')


async def status_message_kwargs(interaction):
    """Read-only factory for D8 private hub AND slash command. No send/defer here."""
    if interaction.guild_id is None:
        return {'content':'Статус доступен на сервере r!z3.'}
    catalog=await _catalog()
    if catalog is None:
        return {'content':'Сервис статусов временно недоступен.'}
    user=await _status(interaction.user.id)
    rep_balance=await _rep_balance(interaction.guild_id,interaction.user.id) if user and user.get('linked') else None
    return {'view':StatusView(interaction.user.id,catalog,user,guild_id=interaction.guild_id,rep_balance=rep_balance)}


class PresenceCog(commands.Cog):
    def __init__(self,bot): self.bot=bot

    async def cog_load(self):
        # Периодическое восстановление брошенных REP-операций:
        # cog_load (после рестарта) + каждые 10 минут. Идемпотентно.
        self._rep_recovery = tasks.loop(minutes=10)(self._rep_recovery_once)
        self._rep_recovery.start()
        await self._rep_recovery_once()

    async def cog_unload(self):
        task=getattr(self,'_rep_recovery',None)
        if task is not None:
            task.cancel()

    async def _rep_recovery_once(self):
        try:
            from storage import presence_cost_store
            stats=await presence_cost_store.recover_stale()
            if any(stats.values()):
                logger.info('presence rep recovery: %s',stats)
        except Exception:
            logger.warning('presence rep recovery failed',exc_info=True)

    @app_commands.command(name='presenceops',description='Неопределённые REP-операции Presence')
    @app_commands.default_permissions(administrator=True)
    async def presenceops(self,interaction:discord.Interaction):
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            from storage import presence_cost_store
            ops=await presence_cost_store.list_unknown()
        except Exception:
            logger.exception('presence ops list failed')
            ops=None
        if ops is None:
            await interaction.followup.send('Не удалось получить операции.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none());return
        if not ops:
            await interaction.followup.send('Неопределённых операций нет.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none());return
        lines=[f'`{o["op_id"]}` · {o["status"]} · install:{o["install_op"] or "—"} · {o["template_id"]} · {o["rep_amount"]} REP' for o in ops]
        await interaction.followup.send('◜ операции Presence\n'+'\n'.join(lines[:15]),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='presenceopresolve',description='Разрешить неопределённую REP-операцию Presence')
    @app_commands.describe(op_id='ID операции из /presenceops',action='refund — вернуть REP; settle — подтвердить установку')
    @app_commands.choices(action=[app_commands.Choice(name='refund',value='refund'),app_commands.Choice(name='settle',value='settle')])
    @app_commands.default_permissions(administrator=True)
    async def presenceopresolve(self,interaction:discord.Interaction,op_id:str,action:str):
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            from storage import presence_cost_store
            res=await presence_cost_store.resolve_op(op_id,action,actor_id=interaction.user.id)
        except Exception:
            logger.exception('presence op resolve failed')
            res={'ok':False}
        if res.get('ok'):
            extra=f' · возвращено {res["rep_repaid"]} REP' if action=='refund' else ''
            await interaction.followup.send(f'Операция {op_id}: {action} — выполнено{extra}.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        else:
            await interaction.followup.send(f'Операция {op_id}: {res.get("reason","недоступна")}.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='status',description='Оформление активности в Discord')
    async def status_cmd(self,interaction:discord.Interaction):
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            kwargs=await status_message_kwargs(interaction)
        except Exception:
            logger.exception('Presence UI failed')
            kwargs={'content':'Не удалось открыть статус.'}
        await interaction.followup.send(**kwargs,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


async def setup(bot): await bot.add_cog(PresenceCog(bot))
