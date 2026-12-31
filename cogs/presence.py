"""Presence shared private UI + постоянная карточка статусов (#статусы).

Система Discord Presence activities: 16 шаблонов из presence-сервиса.
Переключение бесплатное — вся экономика/REP-логика удалена.
Кнопка `/status` удалена; вход — через постоянную карточку в канале
статусов (StatusCardView) и D8-навигацию (status_message_kwargs).
"""
from __future__ import annotations
import asyncio
import logging
import os
import time
import weakref
from contextlib import contextmanager

import aiohttp
import discord
from discord.ext import commands, tasks
from services.presence_status_policy import (validate_catalog, validate_state,
    template_by_id, activity_heading, oauth_url, state_fingerprint)

logger = logging.getLogger(__name__)
_SERVICE_URL = os.getenv('PRESENCE_SERVICE_URL','').rstrip('/')
_INTERNAL_TOKEN = os.getenv('PRESENCE_INTERNAL_TOKEN','')
_LOCKS = weakref.WeakValueDictionary()

# Единый заголовок Status Card — как у рейтинговых карточек.
STATUS_HEADING = '## 🪽 ) ノライズ // статусы'
# Постоянная монохромная манга-иллюстрация (presence web assets).
STATUS_ART_URL = (f'{_SERVICE_URL}/assets/manga_panel.png'
                  if _SERVICE_URL else '')
# Пользовательский emoji-префикс описания статус-карточки.
STATUS_CARD_EMOJI = '<:002_mwhite:1582518913646723133>'
# Ссылка на веб-редактор Presence (тот же presence-сервис).
EDITOR_URL = f'{_SERVICE_URL}/editor' if _SERVICE_URL else ''

# custom_id SelectMenu на постоянной карточке — идентификатор
# структуры StatusCardView при поиске в истории канала.
CARD_SELECT_CUSTOM_ID = 'st:card:select'
# Сколько сообщений истории канала сканируем при восстановлении
# карточки после потери state-файла. Глубокая история добирается
# через pins(): закреплённая карточка находится на любой глубине.
CARD_HISTORY_SCAN_LIMIT = 500
# Lock-файл живого процесса публикации старше этого — stale
# (упал контейнер). Rolling deploy Railway держит старый и новый
# инстансы core одновременно — без lock оба могут отправить
# карточку в окне между fetch и save_state.
CARD_LOCK_STALE_SECONDS = 300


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


def _emoji_map(guild, catalog):
    """template_id -> custom emoji гильдии по имени pz_<id>.

    Select Menu не принимает внешние URL — превью шаблонов это
    загруженные custom emoji. Отсутствующие emoji просто
    пропускаются (option без картинки).
    """
    if guild is None:
        return {}
    by_name = {e.name: e for e in guild.emojis}
    return {
        t['id']: by_name[t['emoji_name']]
        for t in catalog['templates']
        if t.get('emoji_name') and t['emoji_name'] in by_name
    }


async def _set_status_text(discord_id, text):
    result=await _api('POST','/status-text',{'discord_id':str(discord_id),'text':text})
    return _ok(result)


class StatusTextModal(discord.ui.Modal):
    """Modal редактирования пользовательского текста статус-карточки."""
    def __init__(self, view:'StatusView'):
        super().__init__(title='Текст статуса',custom_id='st:text:modal')
        self.view=view
        self.text_input=discord.ui.TextInput(
            label='Твой статус',
            placeholder='Например: ищу команду на турнир',
            default=(view.user or {}).get('status_text') or '',
            max_length=140,required=False,style=discord.TextStyle.paragraph)
        self.add_item(self.text_input)

    async def on_submit(self, interaction):
        v=self.view
        if interaction.user.id!=v.discord_id or interaction.guild_id!=v.guild_id:
            await interaction.response.send_message('Это не твоя карточка.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
            return
        ok=await _set_status_text(v.discord_id,(self.text_input.value or '').strip())
        fresh=await _status(v.discord_id)
        catalog=await _catalog() or v.catalog
        new=StatusView(v.discord_id,catalog,fresh if fresh is not None else v.user,
                       guild_id=v.guild_id,selected=v.selected,
                       notice='Статус обновлён.' if ok else 'Не удалось обновить статус.',
                       emoji_map=v.emoji_map)
        # stop() до edit — иначе remove_view сносит dispatch нового view
        # (те же custom_id), см. StatusView._replace.
        v.stop()
        try:
            await interaction.response.edit_message(view=new,allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            await interaction.response.send_message(view=new,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


class StatusView(discord.ui.LayoutView):
    """Ephemeral per-user presence UI. Бесплатное переключение активностей."""
    def __init__(self, discord_id:int, catalog:dict, user:dict|None, *, guild_id=None,
                 selected=None, notice=None, manage=False, confirm_revoke=False, link=None,
                 emoji_map=None):
        super().__init__(timeout=600)
        self.discord_id=discord_id
        self.guild_id=guild_id
        self.catalog=catalog
        self.user=user
        self.emoji_map=emoji_map or {}
        self.selected=(template_by_id(catalog,selected) or template_by_id(catalog,(user or {}).get('template_id')) or catalog['templates'][0])['id']
        self.notice=notice
        self.manage=manage
        self.confirm_revoke=confirm_revoke
        self.link=link
        self._render()

    async def interaction_check(self, interaction):
        if interaction.user.id!=self.discord_id or interaction.guild_id!=self.guild_id:
            await interaction.response.send_message('Это не твоя карточка.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
            return False
        return True

    def _button(self,label,cid,callback,*,style=None,disabled=False):
        btn=discord.ui.Button(label=label,custom_id=f'st:v4:{cid}',style=style or discord.ButtonStyle.secondary,disabled=disabled)
        btn.callback=callback
        return btn

    def _row(self,*items):
        row=discord.ui.ActionRow()
        for item in items: row.add_item(item)
        return row

    def _render(self):
        c=discord.ui.Container()
        tpl=template_by_id(self.catalog,self.selected)
        # Текущая активность пользователя (установленная), иначе выбранная.
        active_tpl=None
        if self.user and self.user.get('template_id'):
            active_tpl=template_by_id(self.catalog,self.user['template_id'])
        activity=(active_tpl or tpl)['display_name']
        head=f'{STATUS_HEADING}\n<@{self.discord_id}> — {activity}'
        note=(self.user or {}).get('status_text')
        if note: head+=f'\n> {note}'
        upd=(self.user or {}).get('status_updated_at')
        if upd: head+=f'\n-# обновлено <t:{int(upd)}:R>'
        c.add_item(discord.ui.TextDisplay(content=head))
        if self.notice: c.add_item(discord.ui.TextDisplay(content=f'-# {self.notice}'))
        kill=self.catalog['kill_switch']
        if kill: c.add_item(discord.ui.TextDisplay(content='-# Установка временно недоступна.'))
        def text(value): c.add_item(discord.ui.TextDisplay(content=value))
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
            lines=[f'-# {activity_heading(tpl)}']
            if tpl.get('details'): lines.append(f"**{tpl['details']}**")
            if tpl.get('state'): lines.append(tpl['state'])
            # URL is the existing server-hosted HTTPS image, not attachment://.
            c.add_item(discord.ui.Section(discord.ui.TextDisplay(content='\n'.join(lines)),accessory=discord.ui.Thumbnail(media=tpl['image'])))
            emap=self.emoji_map or {}
            opts=[discord.SelectOption(label=t['display_name'],value=t['id'],default=t['id']==self.selected,
                    description=(f"Используют: {t['users']}" if 'users' in t else None),
                    emoji=emap.get(t['id'])) for t in self.catalog['templates']]
            select=discord.ui.Select(placeholder=': : : : : :',custom_id='st:v4:select',options=opts,min_values=1,max_values=1)
            select.callback=self._select
            c.add_item(self._row(select))
            linked=bool(self.user and self.user['linked'])
            needs_reauth=bool(self.user and self.user.get('needs_reauth'))
            # «Установлено» — только при фактически применённом статусе:
            # сохранённый template_id без connected (custom активен,
            # disabled/error-парковка, нет сессии) — не установка,
            # иначе кнопка блокирует повторное применение.
            current=self.user is not None and bool(self.user.get('connected')) and self.user.get('template_id')==self.selected
            if needs_reauth:
                # OAuth отозван: установка бесполезна — вместо неё
                # предлагаем переподключение аккаунта.
                install_btn=self._button('Переподключить Discord','auth',self._auth_start,style=discord.ButtonStyle.success,disabled=kill or self.user is None)
            elif current:
                install_btn=self._button('Установлено','installed',self._install,style=discord.ButtonStyle.success,disabled=True)
            else:
                install_btn=self._button('Установить' if linked else 'Подключить Discord','install' if linked else 'auth',self._install if linked else self._auth_start,style=discord.ButtonStyle.success,disabled=kill or self.user is None)
            controls=[install_btn]
            if linked:
                if self.user.get('enabled'):
                    controls.append(self._button('Отключить','disable',self._disable))
                controls.append(self._button('Доступ','manage',self._manage))
            if needs_reauth:
                c.add_item(discord.ui.TextDisplay(content='-# Доступ Discord истёк — переподключи аккаунт, оформление и таймер сохранятся.'))
            c.add_item(self._row(*controls))
        self.add_item(c)

    async def _replace(self,i,**kw):
        args=dict(guild_id=self.guild_id,selected=self.selected,emoji_map=self.emoji_map)
        args.update(kw)
        view=StatusView(self.discord_id,self.catalog,self.user,**args)
        # stop() ДО edit: remove_view старого view сносит dispatch-записи
        # по тем же custom_id — если остановить после edit_message,
        # только что зарегистрированный новый view теряет обработчики
        # и следующее нажатие уходит в «приложение не отвечает».
        self.stop()
        if i.response.is_done():
            await i.edit_original_response(view=view,allowed_mentions=discord.AllowedMentions.none())
        else:
            await i.response.edit_message(view=view,allowed_mentions=discord.AllowedMentions.none())

    async def _select(self,i):
        values=(i.data or {}).get('values') or []
        if len(values)!=1 or not template_by_id(self.catalog,values[0]):
            await i.response.send_message('Оформление недоступно.',ephemeral=True);return
        await self._replace(i,selected=values[0])

    async def _manage(self,i): await self._replace(i,manage=True)
    async def _confirm(self,i): await self._replace(i,manage=True,confirm_revoke=True)
    async def _back(self,i): await self._replace(i)

    async def _edit_text(self,i):
        await i.response.send_modal(StatusTextModal(self))

    async def _clear_text(self,i):
        lock=_lock(self.discord_id)
        if lock.locked():
            await i.response.send_message('Дождись окончания предыдущего действия.',ephemeral=True);return
        async with lock:
            await i.response.defer()
            ok=await _set_status_text(self.discord_id,'')
            fresh=await _status(self.discord_id)
            if fresh is not None: self.user=fresh
            await self._replace(i,notice='Статус очищен.' if ok else 'Не удалось обновить статус.')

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
                # linked=True блокирует повторную авторизацию, КРОМЕ
                # случая мёртвого OAuth (needs_reauth) — там reconnect
                # является единственным способом восстановить доступ.
                if fresh['linked'] and not fresh.get('needs_reauth'):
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
                    await self._replace(i,notice='Аккаунт подключён · выбери «Установить».' if self.user and self.user['linked'] else 'Не удалось подтвердить подключение.');return
                if r and r[1].get('detail')=='account_mismatch':
                    await self._replace(i,notice='Выбран другой аккаунт. Подключи нужный.');return
                await self._replace(i,link=self.link,notice='Авторизация ещё не подтверждена.');return
            if not fresh['linked']:
                await self._replace(i,notice='Сначала подключи Discord.');return
            if action=='install':
                r=await _api('POST','/publish',{**body,'template_id':self.selected})
            elif action=='disable':
                r=await _api('POST','/toggle',{**body,'enabled':False})
            elif action=='revoke' and self.confirm_revoke:
                r=await _api('POST','/revoke',body)
            else:
                await self._replace(i,notice='Действие недоступно.');return
            self.user=await _status(self.discord_id)
            confirmed=_ok(r) and self.user is not None
            # Custom Presence подавляет шаблон: /publish возвращает
            # custom_active (или status-ответ показывает живой custom).
            # Шаблон при этом сохранён (template_id обновлён), но
            # connected остаётся False — это не «не подтверждено»,
            # а ожидаемое состояние до остановки custom.
            custom_active=bool(
                (r and r[1].get('custom_active'))
                or (_ok(r)
                    and (self.user or {}).get('custom_state')
                        in ('active','publishing','paused_offline')))
            if action=='install' and confirmed and self.user.get('connected') and self.user.get('template_id')==self.selected:
                notice='Активность установлена · проверь профиль Discord.'
                if r and r[1].get('custom_stopped'):
                    notice='Status do редактор foi desligado · atividade instalada · проверь perfil Discord.'
            elif action=='install' and custom_active:
                notice='Сейчас активен статус из веб-редактора — оформление сохранено и включится после его остановки.'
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


async def status_message_kwargs(interaction, selected=None):
    """Read-only factory для карточки статусов и D8-навигации. No send/defer."""
    if interaction.guild_id is None:
        return {'content':'Статус доступен на сервере r!z3.'}
    catalog=await _catalog()
    if catalog is None:
        return {'content':'Сервис статусов временно недоступен.'}
    user=await _status(interaction.user.id)
    return {'view':StatusView(interaction.user.id,catalog,user,guild_id=interaction.guild_id,selected=selected,
                              emoji_map=_emoji_map(interaction.guild,catalog))}


class StatusCardSelect(discord.ui.Select):
    """Постоянное меню оформлений на карточке #статусы."""
    def __init__(self, catalog: dict, emoji_map=None):
        emap=emoji_map or {}
        opts=[discord.SelectOption(label=t['display_name'],value=t['id'],
                description=(f"Используют: {t['users']}" if 'users' in t else None),
                emoji=emap.get(t['id']))
              for t in catalog['templates']]
        super().__init__(placeholder=': : : : : :',custom_id='st:card:select',options=opts,min_values=1,max_values=1)

    async def callback(self, interaction: discord.Interaction):
        values=(interaction.data or {}).get('values') or []
        if not values:
            await interaction.response.send_message('Оформление недоступно.',ephemeral=True);return
        kwargs=await status_message_kwargs(interaction,selected=values[0])
        view=kwargs.get('view')
        if view is None:
            await interaction.response.send_message(kwargs.get('content','Сервис статусов временно недоступен.'),ephemeral=True)
            return
        await interaction.response.send_message(view=view,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


class StatusCardView(discord.ui.LayoutView):
    """Постоянная карточка управления статусами (одна на канал)."""
    def __init__(self, catalog: dict, emoji_map=None):
        super().__init__(timeout=None)
        c=discord.ui.Container()
        with_users=[t for t in catalog['templates'] if 'users' in t]
        head=(f'{STATUS_HEADING}\n'
              f'-# Выбери оформление в меню или собери свой в веб-редакторе {STATUS_CARD_EMOJI}')
        if with_users:
            # total_users — distinct-пользователи с активной сессией
            # из /catalog (включая шаблоны вне текущего каталога);
            # fallback — сумма по отображаемым шаблонам.
            total=catalog.get('total_users')
            if total is None:
                total=sum(int(t.get('users') or 0) for t in with_users)
            head+=f'\n-# Участников с активным статусом: {total}'
        if STATUS_ART_URL:
            c.add_item(discord.ui.Section(
                discord.ui.TextDisplay(content=head),
                accessory=discord.ui.Thumbnail(media=STATUS_ART_URL)))
        else:
            c.add_item(discord.ui.TextDisplay(content=head))
        c.add_item(discord.ui.Separator(visible=True))
        row=discord.ui.ActionRow()
        row.add_item(StatusCardSelect(catalog,emoji_map))
        c.add_item(row)
        if EDITOR_URL:
            # ActionRow вмещает суммарную ширину 5: Select занимает её
            # целиком, поэтому ссылка на редактор — отдельным рядом.
            # Иначе Discord отвечает 50035 «component exceeds the
            # maximum width» и карточка не обновляется.
            btn_row=discord.ui.ActionRow()
            btn_row.add_item(discord.ui.Button(
                label='Веб-редактор',url=EDITOR_URL,
                style=discord.ButtonStyle.link))
            c.add_item(btn_row)
        self.add_item(c)


class PresenceCog(commands.Cog):
    """Фоновая задача: публикация/восстановление карточки статусов."""
    CARD_CUSTOM_ID='status_card_v1'

    def __init__(self,bot):
        self.bot=bot
        # In-process сериализация тика: ручной вызов из cog_load
        # и тик tasks.loop не должны публиковать параллельно.
        self._publish_inproc_lock=asyncio.Lock()

    async def cog_load(self):
        from config import STATUS_CHANNEL_ID
        self._status_card = tasks.loop(seconds=60)(self._status_card_once)
        self._status_card.start()
        self._sync_ticks = 0
        await self._status_card_once(STATUS_CHANNEL_ID)

    async def cog_unload(self):
        task=getattr(self,'_status_card',None)
        if task is not None:
            task.cancel()

    # ------------------------------------------- online/offline репорт
    #
    # Presence-сервис не видит gateway: бот сообщать ему статусы,
    # чтобы elapsed-таймер копил минуты только в онлайне, а сессия
    # удалялась на оффлайне. Первичная синхронизация — on_ready,
    # дальше — on_presence_update + периодический bulk-ресинк.

    @staticmethod
    def _member_online(member) -> bool:
        # invisible считается оффлайном — активность не должна
        # показываться «скрытым» пользователям.
        return member.status not in (
            discord.Status.offline, discord.Status.invisible)

    async def _report_presence(self, member) -> None:
        try:
            if member is None or getattr(member, 'bot', False):
                return
            await _api('POST', '/presence-state', {
                'discord_id': str(member.id),
                'online': self._member_online(member)})
        except Exception:  # noqa: BLE001
            logger.debug('presence-state report failed')

    async def _sync_presence_states(self) -> None:
        states = {}
        for guild in self.bot.guilds:
            for member in guild.members:
                if member.bot:
                    continue
                states[str(member.id)] = self._member_online(member)
        if states:
            await _api('POST', '/presence-state/bulk',
                       {'states': states})

    @commands.Cog.listener()
    async def on_ready(self):
        await self._sync_presence_states()

    @commands.Cog.listener()
    async def on_presence_update(self, before, after):
        await self._report_presence(after)

    @staticmethod
    def _state_path():
        import os
        from config import DATA_DIR
        return os.path.join(DATA_DIR,'status_card.json')

    @staticmethod
    def _load_state():
        import json
        try:
            with open(PresenceCog._state_path(),encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    @staticmethod
    def _save_state(data):
        import json,os
        path=PresenceCog._state_path()
        os.makedirs(os.path.dirname(path),exist_ok=True)
        tmp=path+'.tmp'
        with open(tmp,'w',encoding='utf-8') as f:
            json.dump(data,f)
        os.replace(tmp,path)

    # ------------------------------------------- статус-карточка: helpers

    @staticmethod
    def _lock_path():
        from config import DATA_DIR
        return DATA_DIR / 'status_card_publish.lock'

    @contextmanager
    def _publish_file_lock(self):
        """Межпроцессный lock публикации карточки.

        Основной механизм — fcntl.flock (Linux/Railway prod):
        блокировка держится ядром на open file description всё
        время публикации и АВТОМАТИЧЕСКИ снимается при смерти
        процесса — stale-lock сценарии и TOCTOU при снятии
        не существуют. Lock-файл НЕ удаляется: unlink между
        close и чужим open создал бы новый inode и сломал бы
        взаимное исключение.

        На платформах без fcntl (Windows dev) — fallback на
        O_EXCL-файл с atomic-rename stale-break. В обоих случаях
        занятый/недоступный lock → yield False → тик пропускается:
        карточка без защиты не отправляется.
        """
        path = self._lock_path()
        try:
            import fcntl
        except ImportError:
            fcntl = None
        if fcntl is not None:
            fd = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(str(path), os.O_CREAT | os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    os.close(fd)
                    fd = None
                    logger.info('status card publish lock busy '
                                'path=%s', path)
                    yield False
                    return
                try:
                    yield True
                finally:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                return
            except OSError as exc:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                logger.warning('status card publish lock '
                               'unavailable path=%s err=%r -> '
                               'tick skipped', path, exc)
                yield False
                return
        # Fallback (Windows dev): O_EXCL + atomic-rename stale.
        acquired = False
        fd = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(path),
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            acquired = True
        except FileExistsError:
            try:
                st = path.stat()
                stale = (time.time() - st.st_mtime
                         > CARD_LOCK_STALE_SECONDS)
            except OSError:
                stale = False
            if stale:
                # TOCTOU-guard: re-stat st_mtime_ns перед rename —
                # не сдвинуть свежий lock конкурента.
                try:
                    if path.stat().st_mtime_ns != st.st_mtime_ns:
                        stale = False
                except OSError:
                    stale = False
            if stale:
                stale_path = path.with_name(
                    f'{path.name}.stale.{os.getpid()}.'
                    f'{int(time.time() * 1000)}')
                try:
                    os.rename(path, stale_path)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
                else:
                    try:
                        os.unlink(stale_path)
                    except OSError:
                        pass
                    try:
                        fd = os.open(
                            str(path),
                            os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                        acquired = True
                    except OSError:
                        pass
        except OSError as exc:
            logger.warning('status card publish lock unavailable '
                           'path=%s err=%r -> tick skipped', path, exc)
        try:
            yield acquired
        finally:
            if acquired and fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                try:
                    path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _has_select_custom_id(components, custom_id):
        """Рекурсивный поиск компонента с custom_id в дереве
        распарсенных компонентов сообщения (Container → children)."""
        for comp in components or []:
            if getattr(comp, 'custom_id', None) == custom_id:
                return True
            children = getattr(comp, 'children', None)
            if children and PresenceCog._has_select_custom_id(
                    children, custom_id):
                return True
        return False

    def _is_status_card_message(self, msg) -> bool:
        """Идентификация Status Card по СТРУКТУРЕ, не по тексту:
        сообщение этого бота, верхнеуровневый Container (CV2) и
        внутри SelectMenu с custom_id 'st:card:select'."""
        author = getattr(msg, 'author', None)
        bot_user = getattr(self.bot, 'user', None)
        if (author is None or bot_user is None
                or getattr(author, 'id', None) != bot_user.id):
            return False
        comps = getattr(msg, 'components', None) or []
        try:
            from discord.components import Container as _ParsedContainer
        except Exception:
            return False
        has_container = any(
            isinstance(c, _ParsedContainer) for c in comps)
        return (has_container
                and self._has_select_custom_id(comps,
                                               CARD_SELECT_CUSTOM_ID))

    async def _find_status_cards(self, channel):
        """Все Status Card в канале, новые → старые.

        Источники: channel.pins() (карточка находится на любой
        глубине истории) + channel.history (глубина
        CARD_HISTORY_SCAN_LIMIT). Дедуп по message id.

        None — история не прочитана (неопределённость):
        вызывающий код НЕ должен создавать новую карточку.
        """
        found = {}
        # Pins — без них карточка старше лимита истории потерялась
        # бы при утрате state-файла → дубль. Сбой pins не фатален:
        # история всё ещё даёт покрытие.
        try:
            async for msg in channel.pins():
                try:
                    if self._is_status_card_message(msg):
                        found[msg.id] = msg
                except Exception:
                    continue
        except Exception as exc:
            logger.warning('status card pins scan failed '
                           'channel=%s err=%r',
                           getattr(channel, 'id', '?'), exc)
        try:
            async for msg in channel.history(
                    limit=CARD_HISTORY_SCAN_LIMIT):
                try:
                    if msg.id not in found \
                            and self._is_status_card_message(msg):
                        found[msg.id] = msg
                except Exception:
                    continue
        except Exception as exc:
            logger.warning(
                'status card history scan failed channel=%s err=%r',
                getattr(channel, 'id', '?'), exc)
            if not found:
                return None
        # Snowflake id ↑ = новее; deterministic «newest».
        return [found[k] for k in sorted(found, reverse=True)]

    async def _edit_card_message(self, msg, fresh_view):
        """Edit карточки. Возвращает:
        'ok' — отредактировано; 'gone' — NotFound (можно публиковать);
        'error' — прочая ошибка (НЕ публиковать, повтор позже)."""
        try:
            await msg.edit(view=fresh_view,
                           allowed_mentions=discord.AllowedMentions.none())
            return 'ok'
        except discord.NotFound:
            return 'gone'
        except Exception as exc:
            logger.warning(
                'status card edit failed channel_msg=%s err=%r',
                getattr(msg, 'id', '?'), exc)
            return 'error'

    async def _register_card_view(self, bot, view, message_id):
        try:
            bot.add_view(view, message_id=message_id)
        except Exception:
            pass

    async def _publish_card(self, channel, cid, catalog):
        """Ровно одна Status Card в канале. Все решения логируются:
        fetch/edit/send, тип ошибки, channel_id, message_id."""
        state = self._load_state()
        msg_id = int(state.get('message_id') or 0)
        channel_ok = int(state.get('channel_id') or 0) == cid
        existing = None
        if msg_id and channel_ok:
            try:
                existing = await channel.fetch_message(msg_id)
                logger.info('status card fetch ok channel=%s msg=%s',
                            cid, msg_id)
            except discord.NotFound:
                logger.info('status card missing channel=%s msg=%s '
                            '-> republish path', cid, msg_id)
            except Exception as exc:
                # Forbidden/HTTPException/сеть — карточка может
                # существовать: НЕ создаём дубль, ретрай на тике.
                logger.warning(
                    'status card fetch failed channel=%s msg=%s '
                    'err=%r -> keep state, retry next tick',
                    cid, msg_id, exc)
                return
        emap = _emoji_map(getattr(channel, 'guild', None), catalog)
        fresh_view = StatusCardView(catalog, emap)
        if existing is not None:
            result = await self._edit_card_message(existing, fresh_view)
            if result == 'ok':
                await self._register_card_view(
                    self.bot, fresh_view, existing.id)
                return
            if result == 'error':
                return  # state не трогаем — повтор на следующем тике
            existing = None  # 'gone' → путь публикации ниже

        # Путь публикации: сначала ищем существующую карточку в
        # истории — покрывает потерю status_card.json, смену
        # channel_id и NotFound tracked-сообщения.
        found = await self._find_status_cards(channel)
        if found is None:
            logger.warning('status card publish skipped channel=%s: '
                           'history scan failed', cid)
            return
        if found:
            newest, extras = found[0], found[1:]
            if extras:
                # Дубли не удаляем автоматически — только лог.
                logger.warning(
                    'multiple status cards channel=%s ids=%s — '
                    'adopting newest %s, others left in place',
                    cid, [m.id for m in found], newest.id)
            result = await self._edit_card_message(newest, fresh_view)
            if result == 'ok':
                self._save_state({'channel_id': cid,
                                  'message_id': newest.id})
                await self._register_card_view(
                    self.bot, fresh_view, newest.id)
                logger.info('status card restored from history '
                            'channel=%s msg=%s', cid, newest.id)
                return
            if result == 'error':
                return
            # 'gone' — найденная карточка исчезла: публикуем новую.

        msg = await channel.send(
            view=StatusCardView(catalog, emap),
            allowed_mentions=discord.AllowedMentions.none())
        self._save_state({'channel_id': cid, 'message_id': msg.id})
        await self._register_card_view(
            self.bot, StatusCardView(catalog, emap), msg.id)
        logger.info('status card published channel=%s msg=%s',
                    cid, msg.id)

    async def _status_card_once(self, channel_id=None):
        """Публикует ровно одну карточку в #статусы; при рестарте
        переиспользует существующее сообщение (state-файл + persistent view)."""
        try:
            # Периодический ресинк online-статусов (~каждые 30 мин):
            # подстраховка от пропущенных presence_update.
            self._sync_ticks = getattr(self, '_sync_ticks', 0) + 1
            if self._sync_ticks % 30 == 0:
                await self._sync_presence_states()
            from config import STATUS_CHANNEL_ID
            cid = channel_id or STATUS_CHANNEL_ID
            if not cid:
                return
            channel = self.bot.get_channel(cid)
            if channel is None:
                channel = await self.bot.fetch_channel(cid)
            catalog = await _catalog()
            if catalog is None:
                return
            async with self._publish_inproc_lock:
                with self._publish_file_lock() as acquired:
                    if not acquired:
                        logger.info('status card tick skipped '
                                    'channel=%s: publish lock busy',
                                    cid)
                        return
                    await self._publish_card(channel, cid, catalog)
        except Exception:
            logger.exception('status card publish failed')


async def setup(bot):
    await bot.add_cog(PresenceCog(bot))
