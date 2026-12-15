"""I1 rendering candidate. No sends, registration, permissions or mutations.
Existing publisher/dispatch must supply bound, authorized controls and nonce.
No new persistent custom IDs are allocated here. Art URLs only from approved assets.
"""
from __future__ import annotations
import re
from urllib.parse import urlsplit
from typing import Any


def _style():
    from utils.design import social_style
    return social_style


def channel_url(guild_id: int, channel_id: int) -> str:
    for value in (guild_id, channel_id):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError('expected verified guild/channel ID')
    return f'https://discord.com/channels/{guild_id}/{channel_id}'


def message_url(guild_id: int, channel_id: int, message_id: int) -> str:
    """Caller must resolve the actual same-guild ticket panel before supplying IDs."""
    if type(message_id) is not int or message_id <= 0:
        raise ValueError('expected verified message ID')
    return f'{channel_url(guild_id, channel_id)}/{message_id}'


def welcome_copy(member_count: int | None, *, rules_id: int | None, roles_id: int | None,
                 guild: Any = None, style=None) -> tuple[str, str]:
    s = style or _style()
    title = f'нас уже {member_count:,}!'.replace(',', ' ') if type(member_count) is int and member_count > 0 else 'добро пожаловать!'
    lines=[]
    if rules_id:
        channel_url(1, rules_id)
        lines.append(s.welcome_rules_line(f'[правила](https://discord.com/channels/{guild.id}/{rules_id})' if guild is not None else 'правила', guild=guild))
    if roles_id:
        channel_url(1, roles_id)
        ref=f'[роли](https://discord.com/channels/{guild.id}/{roles_id})' if guild is not None else 'роли'
        lines.append(s.line(f'выбери {ref}', s.icon('relationship', guild=guild)))
    lines.append(s.line('пригласи друзей!', s.icon('invite', guild=guild)))
    return title, '\n'.join(lines)


def _asset(value):
    if value is None:
        return None
    if not isinstance(value,str): raise ValueError('invalid asset')
    if re.fullmatch(r'attachment://[A-Za-z0-9_.-]+',value): return value
    u=urlsplit(value)
    if u.scheme=='https' and u.hostname in {'cdn.discordapp.com','media.discordapp.net'} and not u.username and not u.password:
        return value
    raise ValueError('asset must be approved Discord CDN or attachment')


def _fresh(item):
    if getattr(item,'parent',None) is not None or getattr(item,'view',None) is not None:
        raise ValueError('supply fresh, bound controls from existing dispatch')
    return item


def _button_row(buttons, labels):
    import discord
    buttons=tuple(buttons)
    if len(buttons)!=len(labels) or any(not isinstance(x,discord.ui.Button) for x in buttons):
        raise ValueError('incorrect action controls')
    row=discord.ui.ActionRow()
    for btn,label in zip(buttons,labels):
        _fresh(btn)
        btn.label=label
        row.add_item(btn)
    return row


def _clear_row(container, select):
    """Строка с persistent-кнопкой «очистить» под селектом ролей.

    custom_id ``{select.custom_id}:clear`` обрабатывает
    services.role_selects.RoleClearButton (rz3:roles:{gid}:{kind}:clear).
    Селекты без роли-диспетчера (нет префикса rz3:roles:) кнопки не получают.
    """
    import discord
    cid = getattr(select, 'custom_id', '') or ''
    if not cid.startswith('rz3:roles:'):
        return
    row = discord.ui.ActionRow()
    row.add_item(discord.ui.Button(
        label='очистить', style=discord.ButtonStyle.secondary,
        custom_id=f'{cid}:clear',
        disabled=bool(getattr(select, 'disabled', False))))
    container.add_item(row)


def _gallery(media):
    import discord
    return discord.ui.MediaGallery(discord.MediaGalleryItem(media=_asset(media)))


def _panel(text, *, thumb=None, rows=(), art_top=None, art_bottom=None, nonce=None):
    import discord
    c=discord.ui.Container()
    if art_top: c.add_item(_gallery(art_top))
    t=discord.ui.TextDisplay(content=text)
    c.add_item(discord.ui.Section(t,accessory=discord.ui.Thumbnail(media=_asset(thumb))) if thumb else t)
    for row in rows:
        c.add_item(row)
    if art_bottom: c.add_item(_gallery(art_bottom))
    if nonce: c.add_item(discord.ui.TextDisplay(content=f'-# {nonce}'))
    v=discord.ui.LayoutView(timeout=None); v.add_item(c); return v


def build_welcome(member, *, count=None, rules_id=None, roles_id=None, social_id=None, chat_id=None):
    """Returns kwargs only; caller retains existing welcome routing/feature gate.
    IDs supplied only after same-guild channel resolution. No fallback cross-guild send.
    """
    import discord
    title,body=welcome_copy(count,rules_id=rules_id,roles_id=roles_id,guild=member.guild)
    embed=discord.Embed(title=title,description=body,color=0x454545)
    avatar=getattr(member,'display_avatar',None)
    if avatar: embed.set_thumbnail(url=avatar.url)
    # Discord embed footer text does not render custom emoji markup.
    embed.set_footer(text='рады видеть тебя здесь')
    view=discord.ui.View(timeout=None)
    for label,cid in [('социальное',social_id),('чат',chat_id)]:
        if cid: view.add_item(discord.ui.Button(label=label,url=channel_url(member.guild.id,cid)))
    return dict(content=f'welcome {member.mention}!',embed=embed,view=view,
                allowed_mentions=discord.AllowedMentions(users=[member],roles=False,everyone=False,replied_user=False))


def build_roles(color_select, notification_select, *, booster_select=None, guild_id=None, chat_id=None, top=None,bottom=None,nonce=None, gender_select=None, interactive=False):
    """Only render vetted selects. Mutual exclusion and allowlist handled outside.
    interactive=False (default) keeps the owner freeze — все select disabled.
    interactive=True разрешает клики: назначение ролей выполняет
    persistent dispatcher (services/role_catalog) с проверками прав
    при каждом взаимодействии. gender_select — взаимоисключающая
    пара пола, независима от цвета и уведомлений.
    """
    import discord
    selects=(color_select,notification_select) + ((booster_select,) if booster_select is not None else ()) + ((gender_select,) if gender_select is not None else ())
    for item in selects:
        if not isinstance(item,discord.ui.Select): raise TypeError('expected authorized StringSelect')
        _fresh(item)
        if not interactive: item.disabled=True  # owner freeze unless I8.8 role map configured
        if not 1<=len(item.options)<=25: raise ValueError('invalid option count')
    if color_select.max_values!=1: raise ValueError('color must be single-select')
    if not 0<=notification_select.min_values<=notification_select.max_values<=len(notification_select.options):
        raise ValueError('invalid notification selection limits')
    _style().style_select(color_select);_style().style_select(notification_select)
    if booster_select is not None:
        if not 0<=booster_select.min_values<=booster_select.max_values<=len(booster_select.options):
            raise ValueError('invalid booster selection limits')
        _style().style_select(booster_select)
    if gender_select is not None:
        if not 0<=gender_select.min_values<=gender_select.max_values<=len(gender_select.options):
            raise ValueError('invalid gender selection limits')
        _style().style_select(gender_select)
    c=discord.ui.Container()
    if top: c.add_item(_gallery(top))
    sections=[('цвет ника','один оттенок для твоего ника',color_select),('уведомления','выбери, о чём хочешь получать уведомления',notification_select)]
    if gender_select is not None:
        sections.append(('пол','укажи свой пол — роли взаимоисключающие',gender_select))
    for title,desc,item in sections:
        c.add_item(discord.ui.Separator())
        c.add_item(discord.ui.TextDisplay(content=f'◜ {title}\n-# {desc}'))
        row=discord.ui.ActionRow();row.add_item(item);c.add_item(row)
        _clear_row(c,item)
    c.add_item(discord.ui.Separator())
    c.add_item(discord.ui.TextDisplay(content='◜ роли бустеров\n-# доступны только бустерам сервера'))
    if booster_select is not None:
        row=discord.ui.ActionRow();row.add_item(booster_select);c.add_item(row)
        _clear_row(c,booster_select)
    else:
        c.add_item(discord.ui.TextDisplay(content='-# роли пока не настроены'))
    if bottom: c.add_item(discord.ui.Separator());c.add_item(_gallery(bottom))
    c.add_item(discord.ui.Separator())
    hint=discord.ui.TextDisplay(content='-# <id:customize> — здесь тоже можно менять роли.')
    if chat_id is not None:
        c.add_item(discord.ui.Section(hint, accessory=discord.ui.Button(label='Чат',url=channel_url(guild_id,chat_id))))
    else:
        c.add_item(hint)
    if nonce: c.add_item(discord.ui.TextDisplay(content=f'-# {nonce}'))
    v=discord.ui.LayoutView(timeout=None);v.add_item(c);return v


def build_info(rules_button, roles_button, status_button, *,description,art=None,nonce=None):
    """Info Card: ровно три кнопки — Правила (ephemeral),
    Роли и Статус (ссылки на каналы). Остальных контролов нет."""
    import discord
    if not description.strip(): raise ValueError('provide approved description before publication')
    buttons=[rules_button,roles_button,status_button]
    labels=['Правила','Роли','Статус']
    if any(not isinstance(b,discord.ui.Button) for b in buttons):
        raise ValueError('incorrect action controls')
    row=_button_row(buttons,labels)
    v=_panel(description,art_top=art,nonce=nonce);v.add_item(row);return v


def build_social_guide(buttons, *,art=None,nonce=None,status_button=None):
    """Original vertical guide. Existing bound callbacks handle ephemeral routing."""
    import discord
    sections=(('репутация','твой вклад в сообщество'),
              ('дни рождения','ближайшие праздники'),
              ('отношения','пары нашего сообщества'))
    buttons=tuple(buttons)
    if len(buttons)!=len(sections): raise ValueError('expected three social buttons')
    c=discord.ui.Container()
    if art: c.add_item(_gallery(art))
    c.add_item(discord.ui.TextDisplay(content='наше сообщество немного ближе ♡\n-# благодарность участника сообщества'))
    if status_button is not None:
        c.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        c.add_item(discord.ui.TextDisplay(content='◜ статус\n-# Оформления активности в профиле'))
        c.add_item(_button_row([status_button],['Выбрать статус']))
    for (label,desc),btn in zip(sections,buttons):
        c.add_item(discord.ui.Separator())
        c.add_item(discord.ui.TextDisplay(content=f'◜ {label}\n-# {desc}'))
        c.add_item(_button_row([btn],[label]))
    if nonce: c.add_item(discord.ui.TextDisplay(content=f'-# {nonce}'))
    v=discord.ui.LayoutView(timeout=None);v.add_item(c);return v


def build_hub(kind, buttons, *,thumb=None,nonce=None,status_button=None):
    if kind=='social':
        return build_social_guide(buttons,art=thumb,nonce=nonce,status_button=status_button)
    data={'profile':('◜ профиль\n-# твоя личная карточка',['Мой профиль','Статистика']),
          'shop':('◜ магазин\n-# коллекция, четыре вида кейсов и кошелёк',['Магазин','Кошелёк','Инвентарь']),
          'tickets':('◜ нужна помощь?\nСоздай тикет, если хочешь обратиться к администрации.',['Создать тикет'])}
    text,labels=data[kind]
    return _panel(text,thumb=thumb,rows=[_button_row(buttons,labels)],nonce=nonce)


def build_boost(member, *, perks_url=None):
    """Render only. No reward, event registration or duplicate send."""
    guild=member.guild
    heart=_style().decorative_icon('heart',guild=guild)
    body=f'{member.mention}, спасибо за поддержку нашего сервера {heart}'.rstrip()
    if perks_url:
        # Only verified same-guild Discord channel links. No dangling URL.
        if not re.fullmatch(rf'https://discord\.com/channels/{int(guild.id)}/[1-9]\d*(?:/[1-9]\d*)?',perks_url):
            raise ValueError('unverified perks destination')
        body+=f'\n-# [ознакомься с привилегиями]({perks_url})'
    avatar=getattr(member,'display_avatar',None)
    return _panel(body,thumb=avatar.url if avatar else None)
