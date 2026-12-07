"""D6: opt-in presentation of authoritative ordered weekly snapshots. No IO."""
from dataclasses import dataclass
from utils.design.social_style import compact_view, no_mentions, PREVIOUS, NEXT

TITLES = {'rep':'репутация','voice':'голосовая активность','messages':'сообщения'}
PAGE_SIZE=10

@dataclass(frozen=True)
class Entry:
    user_id: int
    value: int

@dataclass(frozen=True)
class Snapshot:
    period: str
    rows: tuple[Entry,...] = ()
    available: bool = True
    reset_label: str = ''

@dataclass(frozen=True)
class Card:
    title: str
    body: str
    footer: str
    page: int
    pages: int
    previous: bool
    next: bool
    state: str


def format_value(metric, value):
    if metric not in TITLES or type(value) is not int or value < 0 or value > 2**53-1:
        raise ValueError('invalid metric/value')
    num=lambda n:f'{n:,}'.replace(',',' ')
    if metric=='rep': return f'{num(value)} REP'
    if metric=='messages': return num(value)
    h,m=divmod(value,60)
    return ' '.join(([f'{num(h)} ч'] if h else [])+([f'{m} мин'] if m or not h else []))


def render(metric, snapshot, page=0):
    if metric not in TITLES or not isinstance(snapshot,Snapshot): raise ValueError('invalid snapshot')
    for label in (snapshot.period,snapshot.reset_label):
        if not isinstance(label,str) or len(label)>160 or any(c in label for c in '\r\n<>@'):
            raise ValueError('invalid trusted label')
    if not snapshot.period.strip() or type(snapshot.available) is not bool or type(page) is not int:
        raise ValueError('invalid period/status/page')
    rows=snapshot.rows if snapshot.available else ()
    ids=set(); last=2**53-1
    for entry in rows:
        if not isinstance(entry,Entry) or type(entry.user_id) is not int or not 10**14<=entry.user_id<2**64 or entry.user_id in ids:
            raise ValueError('invalid or duplicate Discord id')
        format_value(metric,entry.value)
        if entry.value>last: raise ValueError('source must provide ordered rows')
        ids.add(entry.user_id);last=entry.value
    pages=max(1,(len(rows)+PAGE_SIZE-1)//PAGE_SIZE);page=max(0,min(page,pages-1))
    state='unavailable' if not snapshot.available else 'ready' if rows else 'empty'
    body = '\n'.join(f'{i+1}. <@{e.user_id}> ・ **{format_value(metric,e.value)}**' for i,e in enumerate(rows[page*PAGE_SIZE:(page+1)*PAGE_SIZE],page*PAGE_SIZE))
    if state=='empty': body='за эту неделю пока нет записей'
    if state=='unavailable': body='рейтинг временно недоступен'
    if snapshot.available and snapshot.reset_label: body=f'-# {snapshot.reset_label}\n\n{body}'
    return Card(TITLES[metric],body,f'{snapshot.period} ・ страница {page+1}/{pages}',page,pages,page>0,page+1<pages,state)


def native_view(metric,snapshot,page,*,row_factory,thumbnail=None):
    """Caller supplies fresh row with original authorized callbacks; no send/dispatch.
    Factory receives (card, labels); must honor disabled flags and stable binding.
    Caller must pass allowed_mentions=no_mentions() on each send/edit.
    """
    card=render(metric,snapshot,page)
    row=row_factory(card,(PREVIOUS,NEXT,'ⓘ'))
    return compact_view(card.title,card.body,footer=card.footer,thumbnail=thumbnail,rows=(row,),timeout=None)
