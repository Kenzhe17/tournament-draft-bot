"""I2 additive rendering layer; never reads/writes storage or sends messages.
Caller owns authorization, actual data, callback routing, privacy and fresh controls.
"""
from __future__ import annotations
from datetime import date, datetime, timezone
from math import isfinite
import re
from typing import Any, Iterable
from utils.design import social_style as S
from services.social_panel_style import _asset, _fresh

MONTHS = ('января','февраля','марта','апреля','мая','июня','июля','августа','сентября','октября','ноября','декабря')
RECORD_CATEGORIES = ('combat','results','rating','tournaments','economy','community')
HELP_CATEGORIES = ('profile','social','economy','shop','games','tournaments')


def safe(value: Any, limit: int = 100) -> str:
    # Neutralize mention syntax, markdown, control characters and embedded links.
    raw = ' '.join(str(value if value is not None else '').split())[:limit]
    raw = raw.replace('@','@\u200b').replace('<','‹').replace('>','›')
    return re.sub(r'([\\`*_~|\[\]#!])', r'\\\1', raw)


def integer(v: Any) -> str:
    return f'{v:,}'.replace(',',' ') if type(v) is int else '—'


def ratio(v: Any) -> str:
    return f'{v:.2f}' if type(v) in (int,float) and isfinite(v) else '—'


def public_birthday(raw: Any) -> str | None:
    if isinstance(raw,(date,datetime)):
        d,m=raw.day,raw.month
    elif isinstance(raw,str):
        match=re.fullmatch(r'(\d{1,2})\.(\d{1,2})(?:\.\d{4})?',raw.strip())
        if not match: return None
        d,m=map(int,match.groups())
    else: return None
    try: date(2000,m,d)
    except ValueError: return None
    return f'{d} {MONTHS[m-1]}'


def page_of(entries: Iterable[Any], page: int, size: int):
    if type(page) is not int or type(size) is not int or size<=0: raise ValueError('invalid page')
    entries=tuple(entries); pages=max(1,(len(entries)+size-1)//size)
    page=max(1,min(page,pages))
    return entries[(page-1)*size:page*size],page,pages,len(entries)


def progress(xp, target):
    if type(xp) is not int or type(target) is not int or target<=0: return '—'
    fill=min(10,max(0,xp*10//target))
    return '▰'*fill+'▱'*(10-fill)


def card(title, blocks, *, thumbnail=None, footer=None, page=None, pages=None):
    # Semantic data for both native renderer and preview. No invented data.
    return {'title':title,'blocks':list(blocks),'thumbnail':thumbnail,'footer':footer,'page':page,'pages':pages}


def discord_avatar(user):
    """Use the actual Discord display avatar (including the default avatar)."""
    value = getattr(getattr(user, 'display_avatar', None), 'url', None)
    return str(value) if value else None


def rating_summary(data):
    delta = data.get('last_elo_change')
    # Unknown != zero; the supplied delta is authoritative.
    change = f'{delta:+d}' if type(delta) is int and delta else ('0' if type(delta) is int else '—')
    sr = data.get('skill_rating')
    rating = f'{sr:.1f}' if type(sr) in (int, float) and isfinite(sr) else '—'
    return f"**{integer(data.get('elo'))} ELO** ({change}) ・ **SR {rating}**"


def profile(data, *, rank_label=None, avatar=None, guild=None):
    title=safe(data.get('name') or 'Участник',80)
    personal=[]; joined=data.get('joined_at')
    if isinstance(joined,(date,datetime)):
        personal.append(f'-# на нашем сервере с {joined.day} {MONTHS[joined.month-1]} {joined.year}')
    if data.get('description'): personal.append(safe(data['description'],350))
    details=[]
    if data.get('partner'): details.append(f"{S.icon('relationship',guild=guild)} отношения ・ {safe(data['partner'])}")
    b=public_birthday(data.get('birthday'))
    if b: details.append(f"{S.icon('flower',guild=guild)} день рождения ・ {b}")
    if data.get('server_tag'): details.append('тег сервера ・ установлен')
    activity=[f"уровень ・ **{integer(data.get('level'))}**"+(f' ・ {safe(rank_label)}' if rank_label else ''),f"репутация ・ **{integer(data.get('reputation'))} REP**"]
    if type(data.get('xp')) is int and type(data.get('xp_to_next_level')) is int and data['xp_to_next_level']>0:
        activity.extend([progress(data['xp'],data['xp_to_next_level']),f"-# {integer(data['xp'])} / {integer(data['xp_to_next_level'])} XP"])
    blocks=[rating_summary(data) + ('\n' + '\n'.join(personal) if personal else '')]
    if details: blocks.append('◜ личное\n'+'\n'.join(details))
    blocks.append('◜ активность\n'+'\n'.join(activity))
    return card(title,blocks,thumbnail=avatar)


def stats(data, *, avatar=None, rank_label=None):
    return card('◜ статистика 4×4',[
        rating_summary(data)+(f'\n{safe(rank_label)}' if rank_label else ''),
        f"матчи ・ {integer(data.get('matches'))}\nпобеды ・ {integer(data.get('wins'))} ・ поражения {integer(data.get('losses'))}\nwinrate ・ {ratio(data.get('winrate'))}%\nфиналы ・ {integer(data.get('finals'))}",
        f"K/D ・ **{ratio(data.get('kd'))}** ・ AVG {ratio(data.get('avg_kills'))}\nубийства ・ {integer(data.get('kills'))} ・ смерти {integer(data.get('deaths'))}\nсерия ・ {integer(data.get('current_streak'))}\nлучшая серия побед ・ {integer(data.get('best_win_streak'))}\nсерия поражений ・ {integer(data.get('best_loss_streak'))}"
    ],thumbnail=avatar)


def list_card(title, entries, *, page=1, size=3, empty='пока ничего нет', formatter, footer=None):
    batch,p,pages,total=page_of(entries,page,size)
    return card(title,[formatter(e) for e in batch] or [empty],footer=(footer+' ・ ' if footer else '')+f'{p}/{pages} ・ всего {total}',page=p,pages=pages)


def history(entries, *, page, pages, total):
    # Entries are an existing server-side page. Never slice/filter it again.
    lines=[]
    for e in entries:
        if e.get('kind','classic') != 'classic': raise ValueError('history requires a classic-only source page')
        label={'win':'победа','loss':'поражение'}.get(e.get('result'),'матч')
        d=e.get('date'); ds=d.strftime('%d.%m.%Y') if isinstance(d,(date,datetime)) else safe(d or '',20)
        delta=e.get('elo_change'); suffix=f' ・ ELO {delta:+d}' if type(delta) is int else ''
        lines.append(f"**{label}** ・ {safe(e.get('type') or 'матч')}\n{safe(e.get('team') or '—')} — {safe(e.get('opponent') or '—')} ・ {integer(e.get('kills'))}/{integer(e.get('deaths'))}{suffix}\n-# {ds}")
    return card('◜ история матчей',lines or ['матчей пока нет'],footer=f'{page}/{pages} ・ всего {total}',page=page,pages=pages)


def collection(entries, *, page,pages,total):
    lines=[f"**{safe(e.get('name') or e.get('item_id'))}** ・ {safe(e.get('rarity') or '')}"+(' ・ экипировано' if e.get('equipped') else '') for e in entries]
    return card('◜ коллекция',lines or ['предметов пока нет'],footer=f'{page}/{pages} ・ всего {total}',page=page,pages=pages)


def birthdays(entries, *, page=1, command='/player set birthday', guild=None):
    if not re.fullmatch(r'/[\w-]+(?: [\w-]+){0,2}',command): raise ValueError('invalid birthday command')
    valid=[(e,public_birthday(e.get('birthday'))) for e in entries]
    valid=[(e,b) for e,b in valid if b and type(e.get('days')) is int and e['days']>=0]
    valid.sort(key=lambda pair:pair[0]['days'])
    def fmt(pair):
        e,b=pair; days=e['days']; when='сегодня' if days==0 else 'завтра' if days==1 else f'через {days} дн.'
        return f"**{safe(e.get('name') or 'Участник')}**\n{b} ・ {when}"
    return list_card(f"{S.icon('flower',guild=guild)} ◜ дни рождения",valid,page=page,formatter=fmt,empty='сохранённых дат пока нет',footer=f'добавить дату ・ `{command}`')


def marriages(entries, *, page=1, names, now=None, guild=None):
    now=now or datetime.now(timezone.utc)
    if now.tzinfo is None: raise ValueError('timezone required')
    def fmt(e):
        a,b=(safe(names.get(e[k]) or 'Участник') for k in ('user_a','user_b'))
        dt=e.get('married_at'); duration='дата неизвестна'
        if isinstance(dt,datetime):
            if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
            duration=f'вместе {max(0,(now-dt).days)} дн. ・ с {dt:%d.%m.%Y}'
        return f"**{a} {S.icon('relationship',guild=guild)} {b}**\n{duration}"
    return list_card('◜ отношения',entries,page=page,formatter=fmt,empty='пар пока нет',footer='предложение ・ `/marry`')


def marriage_result(state, a, b, *, guild=None):
    if state not in {'pending','accepted','declined','expired'}: raise ValueError('unknown state')
    title={'pending':'предложение','accepted':'предложение принято','declined':'предложение отклонено','expired':'время вышло'}[state]
    return card('◜ '+title,[f"**{safe(a)} {S.icon('relationship',guild=guild)} {safe(b)}**"],footer='ожидаем ответ' if state=='pending' else None)


def reputation(*, total=None, balance=None, tag=None, boost=None, invite=None):
    # Rewards supplied by authoritative settings, not hardcoded assumptions.
    lines=[]
    for label,v in [('установи тег сервера',tag),('поддержи сервер бустом',boost),('пригласи друга',invite)]:
        lines.append(label+(f' ・ +{integer(v)} REP' if type(v) is int and v>=0 else ''))
    return card('◜ репутация',[f'всего ・ **{integer(total)} REP**\nдоступно ・ {integer(balance)} REP','\n'.join(lines)])


def help_page(category, commands, *, page=1):
    if category not in HELP_CATEGORIES: raise ValueError('unsupported help category')
    # Caller passes only registered/visible/authorized command names from a live registry.
    commands=tuple(commands)
    for cmd,description in commands:
        if not re.fullmatch(r'/[\w-]+(?: [\w-]+){0,2}',cmd): raise ValueError('invalid command')
    return list_card('◜ справка',commands,page=page,size=4,formatter=lambda e:f'`{e[0]}` ・ {safe(e[1],160)}',empty='команд пока нет')


def records(category, entries, *, page=1, name_for, avatar_for):
    if category not in RECORD_CATEGORIES: raise ValueError('hidden category')
    batch,p,pages,total=page_of(entries,page,3)
    out=card('◜ зал славы',[],footer=f'{p}/{pages} ・ текущая эпоха статистики',page=p,pages=pages)
    out['records']=[]
    for rec in batch:
        title=safe(rec.title,120)
        if not rec.available:
            out['records'].append((f'**{title}**\nрекорд пока не установлен',None)); continue
        who=safe(name_for(rec) or 'Участник'); value=safe(rec.value,100); ctx=safe(rec.context,100)
        out['records'].append((f'**{title}**\n{who} ・ **{value}**'+(f'\n-# {ctx}' if ctx else ''),avatar_for(rec)))
    if not out['records']: out['blocks']=['рекордов пока нет']
    return out


def native(spec, *, rows=(), terminal=False, timeout=180):
    """CV2 only; supplied fresh rows preserve callbacks, access checks and custom IDs.
    The native thumbnail is RIGHT of text, no simulated left-aligned avatar grid.
    """
    import discord
    rows=tuple(rows)
    if terminal and rows: raise ValueError('terminal card cannot retain controls')
    if len(rows)>5: raise ValueError('too many action rows')
    for row in rows:
        if not isinstance(row,discord.ui.ActionRow): raise TypeError('expected ActionRow')
        _fresh(row)
    c=discord.ui.Container()
    def add(text,thumb=None):
        if not text.strip() or len(text)>2000: raise ValueError('invalid text block')
        t=discord.ui.TextDisplay(content=text)
        c.add_item(discord.ui.Section(t,accessory=discord.ui.Thumbnail(media=_asset(thumb))) if thumb else t)
    blocks=list(spec['blocks']); first=f"**{spec['title']}**"
    if blocks and spec.get('thumbnail'): first+='\n'+blocks.pop(0)
    add(first,spec.get('thumbnail'))
    for block in blocks:
        c.add_item(discord.ui.Separator());add(block)
    for block,thumb in spec.get('records',[]): add(block,thumb)
    if spec.get('footer'): add('-# '+spec['footer'])
    for row in rows: c.add_item(S.style_action_row(row))
    def count(item):
        return 1+sum(count(x) for x in getattr(item,'children',[]))+(count(item.accessory) if isinstance(item,discord.ui.Section) else 0)
    if count(c)>40: raise ValueError('component limit exceeded')
    v=discord.ui.LayoutView(timeout=timeout);v.add_item(c);return v


def weekly_ranking(metric, entries, *, page=1, reset_ts=None):
    """Entries already ordered by authoritative weekly service; values preformatted.
    No aggregation here, no wallet/REP balance substitution for earned REP.
    """
    titles={'rep':'репутация','voice':'голосовая активность','messages':'сообщения'}
    if metric not in titles: raise ValueError('unsupported weekly metric')
    batch,p,pages,total=page_of(entries,page,10)
    lines=[f'`{i:02d}.` {safe(e["name"])} — **{safe(e["display_value"])}**' for i,e in enumerate(batch,(p-1)*10+1)]
    footer=f'{p}/{pages}'
    if type(reset_ts) is int and reset_ts>0: footer+=f' ・ обновление <t:{reset_ts}:R>'
    return card('◜ '+titles[metric],['\n'.join(lines)] if lines else ['пока нет участников'],footer=footer,page=p,pages=pages)
