"""D4: private profile settings. No direct storage mutation or cooldown bypass.
Native adapter requires caller-supplied, canonical edit service (shared with slash commands).
"""
from __future__ import annotations
from datetime import datetime, date
from dataclasses import dataclass
from typing import Literal
import re

FIELDS = ('description', 'birthday')
BIO_LIMIT = 256
@dataclass(frozen=True)
class Scope:
    guild_id: int
    owner_id: int
    invoker_id: int
    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for v in (self.guild_id,self.owner_id,self.invoker_id)):
            raise ValueError('invalid scope')
    def permits(self, guild_id, user_id):
        return type(guild_id) is int and type(user_id) is int and guild_id == self.guild_id and user_id == self.owner_id == self.invoker_id

def normalize(field: str, value: str, *, current_year: int | None = None) -> str:
    if not isinstance(value,str): raise ValueError('Некорректное значение.')
    raw = value.strip()
    if field == 'description':
        if not raw or len(raw)>BIO_LIMIT: raise ValueError('Описание должно содержать от 1 до 256 символов.')
        return raw
    if field != 'birthday': raise ValueError('Неизвестное поле.')
    if raw in ('-', '—', 'none', 'нет'): return ''
    for fmt in ('%d.%m.%Y','%Y-%m-%d'):
        try: d = datetime.strptime(raw,fmt).date(); break
        except ValueError: pass
    else: raise ValueError('Укажи дату в формате ДД.ММ.ГГГГ.')
    if not 1900 <= d.year <= (current_year if current_year is not None else date.today().year):
        raise ValueError('Некорректный год рождения.')
    return f'{d.day:02d}.{d.month:02d}.{d.year:04d}'

def safe(value):
    return re.sub(r'([\\`*_~|\[\]#!])',r'\\\1',' '.join(str(value or '').split()).replace('@','@\u200b').replace('<','‹').replace('>','›'))

MONTHS = ('января','февраля','марта','апреля','мая','июня','июля','августа','сентября','октября','ноября','декабря')
def public_date(value):
    if not value: return 'не указана'
    try:
        d = datetime.strptime(value,'%d.%m.%Y'); return f'{d.day} {MONTHS[d.month-1]}'
    except (ValueError,TypeError): return 'не указана'

def spec(scope: Scope, *, guild_id, user_id, description, birthday, readiness=None):
    if not scope.permits(guild_id,user_id): raise PermissionError('Настройки доступны только владельцу.')
    # Unknown cooldown state is not an authorization grant. Canonical service rechecks on submit.
    readiness = readiness or {}
    return {'title':'◜ настройки', 'description':safe(description) or 'не указано', 'birthday':public_date(birthday),
            'note':'публично видны только день и месяц', 'cooldown_note':'каждое поле можно менять раз в 7 дней',
            'fields':[{ 'key':f,'label':l,'enabled':readiness.get(f) is True} for f,l in zip(FIELDS,('Описание','Дата рождения'))]}

@dataclass(frozen=True)
class EditResult:
    status: Literal['saved','cooldown','denied','unknown','invalid']
    retry_at: int | None = None

def result_text(result: EditResult):
    if result.status=='saved': return 'Изменения сохранены.'
    if result.status=='cooldown': return 'Пока нельзя изменить это поле.' + (f' Повтори <t:{result.retry_at}:R>.' if type(result.retry_at) is int and result.retry_at>0 else '')
    if result.status=='denied': return 'Изменение недоступно.'
    if result.status=='invalid': return 'Проверь введённое значение.'
    return 'Не удалось подтвердить сохранение. Проверь настройки перед повторной попыткой.'

async def submit(scope, *, guild_id, user_id, field, raw, edit):
    if not scope.permits(guild_id,user_id): return EditResult('denied')
    try: value=normalize(field,raw)
    except ValueError: return EditResult('invalid')
    # Must be same authoritative mutation/check/cooldown transaction as command path.
    try: result=await edit(scope.guild_id,scope.owner_id,field,value)
    except Exception: return EditResult('unknown')
    return result if isinstance(result,EditResult) else EditResult('unknown')

async def send_private(interaction, scope, *, load, edit):
    """Optional native adapter. load returns fresh fields + readiness. Never edit public profile.
    edit must enforce guild membership, canonical policy, cooldown and atomic persistence.
    """
    import discord
    gid=getattr(interaction,'guild_id',None); uid=getattr(interaction.user,'id',None)
    if not scope.permits(gid,uid):
        await interaction.response.send_message('Настройки доступны только владельцу.',ephemeral=True); return
    await interaction.response.defer(ephemeral=True,thinking=True)
    try: data=await load(gid,uid)
    except Exception:
        await interaction.followup.send('Не удалось загрузить настройки.',ephemeral=True); return
    s=spec(scope,guild_id=gid,user_id=uid,description=data.get('description'),birthday=data.get('birthday'),readiness=data.get('readiness'))
    class FieldModal(discord.ui.Modal):
        def __init__(self, field):
            super().__init__(title='Описание' if field=='description' else 'Дата рождения')
            self.field=field
            self.value=discord.ui.TextInput(label='Описание' if field=='description' else 'Дата рождения',style=discord.TextStyle.paragraph if field=='description' else discord.TextStyle.short,max_length=256 if field=='description' else 10,placeholder=None if field=='description' else 'ДД.ММ.ГГГГ или - для удаления',required=True)
            self.add_item(self.value)
        async def on_submit(self,i):
            if not scope.permits(i.guild_id,i.user.id):
                await i.response.send_message('Настройки доступны только владельцу.',ephemeral=True);return
            await i.response.defer(ephemeral=True,thinking=True)
            r=await submit(scope,guild_id=i.guild_id,user_id=i.user.id,field=self.field,raw=self.value.value,edit=edit)
            await i.followup.send(result_text(r),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    view=discord.ui.LayoutView(timeout=180); c=discord.ui.Container()
    from services.social_member_style import discord_avatar
    display=discord.ui.TextDisplay(content=f"**{s['title']}**\nописание ・ {s['description']}\nдень рождения ・ {s['birthday']}\n-# {s['note']}\n-# {s['cooldown_note']}")
    avatar=discord_avatar(interaction.user)
    if avatar:
        c.add_item(discord.ui.Section(display, accessory=discord.ui.Thumbnail(media=avatar)))
    else:
        c.add_item(display)
    row=discord.ui.ActionRow()
    for f in s['fields']:
        b=discord.ui.Button(label=f['label'],style=discord.ButtonStyle.secondary,disabled=not f['enabled'])
        async def on_click(i,field=f['key']):
            if not scope.permits(i.guild_id,i.user.id):
                await i.response.send_message('Настройки доступны только владельцу.',ephemeral=True);return
            await i.response.send_modal(FieldModal(field))
        b.callback=on_click;row.add_item(b)
    c.add_item(row);view.add_item(c)
    await interaction.followup.send(view=view,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
