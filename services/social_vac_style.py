"""VAC-only rendering layer. No tournament or betting changes."""
from services.social_member_style import card, safe, integer, native

def _spec(title, blocks, *, actions=(), footer=None, avatar=None):
    s=card('◜ '+title, blocks, thumbnail=avatar, footer=footer)
    s['actions']=tuple(actions)
    return s

def _name(name): return safe(name,100)

def _timestamp(ts):
    return f'<t:{ts}:R>' if type(ts) is int and ts>0 else '—'

def vac(*, state, player=None, reason=None, expires_ts=None, level=None, actor=None, avatar=None):
    labels={'issued':'VAC выдан','revoked':'VAC снят','blocked':'участие ограничено','active':'VAC уже активен','empty':'активных VAC нет','unavailable':'проверка VAC недоступна','invalid':'неверная длительность','denied':'доступ ограничен'}
    if state not in labels: raise ValueError('unknown VAC state')
    blocks=[]
    if state=='unavailable': blocks=['не удалось проверить блокировки. попробуй позже.']
    elif state=='invalid': blocks=['формат срока ・ 30m, 2h, 1d, 7d, 1d12h']
    elif state=='denied': blocks=['недостаточно прав']
    else:
        if player: blocks.append('участник ・ '+_name(player))
        if state in ('issued','blocked','active'):
            if reason: blocks.append('причина ・ '+safe(reason,200))
            if type(level) is int and level>0: blocks.append(f'уровень ・ {level}')
            if type(expires_ts) is int and expires_ts>0: blocks.append(f'до <t:{expires_ts}:f> ・ <t:{expires_ts}:R>')
        if state=='revoked': blocks.append('ограничение снято')
        if actor and state in ('issued','revoked'): blocks.append('администратор ・ '+_name(actor))
    return _spec(labels[state],blocks or ['—'],avatar=avatar)

def vac_list(*, rows, page, pages, total, available=True, actions=()):
    if available is not True: return vac(state='unavailable')
    blocks=[]
    for row in rows:
        lines=[_name(row['player'])+' ・ '+_timestamp(row.get('expires_ts'))]
        if row.get('reason'): lines.append('-# '+safe(row['reason'],200))
        if type(row.get('level')) is int and row['level']>0: lines.append('-# уровень '+str(row['level']))
        blocks.append('\n'.join(lines))
    return _spec('активные VAC',blocks or ['активных VAC нет' if total==0 else 'нет записей на этой странице'],actions=actions,footer=f'{integer(page)}/{integer(pages)} ・ всего {integer(total)}')

