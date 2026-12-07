"""I6: opt-in, pure voice and service card presentation.
No permissions, Discord dispatch, mutation, undo, timers or callbacks here.
Authoritative state and fresh, already authorized action rows belong to callers.
"""
from services.social_member_style import card, safe, integer, native

PAGES = ('public','main','members','member','move_member','speakers','move','extras','protect','history','overview','confirm')

def _spec(title, blocks, *, actions=(), avatar=None, footer=None):
    s=card('◜ '+title, blocks or ['—'], thumbnail=avatar, footer=footer)
    s['actions']=tuple(actions) # preview metadata, not authorization or routing
    return s

def _count(v): return integer(v)
def _name(v): return safe(v,100)
def _channel(c):
    return f"**{_name(c['name'])}** ・ {_count(c.get('count'))} уч. ・ {_count(c.get('muted'))} в муте" + ('\n-# '+safe(c['mode'],120) if c.get('mode') else '')

def overview(*, channels, total_channels, total_members, total_muted, speaker_modes=None, public=False, actions=(), footer=None):
    blocks=[f"каналы ・ **{_count(total_channels)}**\nучастники ・ **{_count(total_members)}** ・ в муте {_count(total_muted)}"]
    if speaker_modes is not None: blocks[0]+=f'\nрежимы ведущего ・ {_count(speaker_modes)}'
    blocks.extend(_channel(c) for c in channels)
    if not channels: blocks.append('нет доступных голосовых каналов')
    return _spec('голосовые' if public else 'обзор голосовых',blocks,actions=actions,footer=footer)

def main(*, channel, duration=None, actions=()):
    if channel is None: return _spec('управление голосовыми',['выбери голосовой канал'],actions=actions)
    blocks=[_channel(channel), 'автомут ・ '+('вкл.' if channel.get('auto_mute') is True else 'выкл.' if channel.get('auto_mute') is False else '—')]
    if duration is not None: blocks[1]+='\nдлительность мута ・ '+safe(duration)
    return _spec('управление голосовыми',blocks,actions=actions)

def members(*, channel, entries, page=None, pages=None, actions=()):
    blocks=['канал ・ '+_name(channel)]
    lines=[_name(e['name'])+' ・ '+(', '.join(safe(x) for x in e.get('flags',())) or 'без ограничений') for e in entries]
    blocks.append('\n'.join(lines) or 'в канале нет участников')
    return _spec('участники',blocks,actions=actions,footer=f'{page}/{pages}' if type(page) is int and type(pages) is int else None)

def member(*, name, channel, flags=(), protected=False, avatar=None, actions=()):
    return _spec('участник',[f'**{_name(name)}**\nканал ・ {_name(channel)}',' ・ '.join(safe(f) for f in flags) or 'без ограничений']+(['в исключениях'] if protected is True else []),avatar=avatar,actions=actions)

def move(*, source, target=None, selected_count=None, member_name=None, actions=()):
    blocks=['из ・ '+_name(source),'куда ・ '+(_name(target) if target else 'не выбрано')]
    if member_name is not None: blocks.append('участник ・ '+_name(member_name))
    if selected_count is not None: blocks.append('выбрано ・ '+_count(selected_count))
    return _spec('перемещение',blocks,actions=actions)

def speakers(*, active, names=(), listeners=None, actions=()):
    if active is True:
        blocks=['режим ・ активен','ведущие ・ '+(' ・ '.join(_name(n) for n in names) or '—'),'слушатели ・ '+_count(listeners)]
    elif active is False: blocks=['режим ・ выключен','говорят только ведущие и выбранные участники; остальные получают серверный мут при включении режима']
    else: return service('unavailable')
    return _spec('режим ведущего',blocks,actions=actions)

def extras(*, channel, duration, closed=None, speaker=None, actions=()):
    def status(v): return 'вкл.' if v is True else 'выкл.' if v is False else '—'
    return _spec('дополнительно',['канал ・ '+_name(channel),f'закрыт ・ {status(closed)}\nрежим ведущего ・ {status(speaker)}\nмут ・ {safe(duration)}'],actions=actions)

def protect(*, users, roles, actions=()):
    return _spec('исключения',['участники\n'+('\n'.join(_name(n) for n in users) or '—'),'роли\n'+('\n'.join(_name(n) for n in roles) or '—')],actions=actions)

def history(*, entries, available=True, actions=()):
    if available is not True: return service('unavailable')
    # Keep supplied order and result counts; no filtering, synthetic entries or truncation.
    lines=[f"{safe(e.get('time'))} ・ {safe(e['action'])}\n-# {safe(e.get('actor'))}"+(' ・ '+safe(e['detail'],250) if e.get('detail') else '') for e in entries]
    return _spec('история действий',lines or ['записей нет'],actions=actions)

def confirm(*, kind, channel=None, summary=None, actions=()):
    texts={'close':'закрыть голосовой канал? новые участники без доступа не смогут войти.', 'speaker_stop':'завершить режим ведущего? ограничения режима будут сняты.', 'move':'переместить выбранных участников?', 'disconnect_all':'отключить всех участников? действие необратимо.'}
    if kind not in texts: raise ValueError('unknown confirmation')
    return _spec('подтверждение',[texts[kind]]+(['канал ・ '+_name(channel)] if channel else [])+([safe(summary,400)] if summary else []),actions=actions)

def service(state, *, detail=None, actions=()):
    # No success inference from a click, timeout, missing data or error.
    states={'success':('готово','действие выполнено'), 'cancelled':('отменено','действие отменено'), 'denied':('доступ ограничен','недостаточно прав'), 'unavailable':('временно недоступно','не удалось получить данные. попробуй позже.'), 'pending':('проверяем действие','результат ещё не подтверждён'), 'expired':('время истекло','открой актуальную панель'), 'error':('не удалось выполнить','попробуй позже'), 'stale':('панель устарела','открой актуальную панель'), 'cooldown':('подожди','действие пока недоступно'), 'partial':('выполнено частично','проверь результаты')}
    if state not in states: raise ValueError('unknown service state')
    title,body=states[state]
    return _spec(title,[body]+([safe(detail,400)] if detail else []),actions=actions)
