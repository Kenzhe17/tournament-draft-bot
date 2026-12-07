"""R2 read-only navigation model. No tournament or economic mutations."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

LABELS = {
    'classic': 'Classic 4×4', 'br': 'Battle Royale',
    'ult_solo': 'Ультиматум ・ соло', 'ult_duo': 'Ультиматум ・ дуо',
}
PHASES = {
    'setup': 'подготовка', 'open': 'регистрация открыта',
    'closed': 'регистрация закрыта', 'isolated': 'регистрация ограничена',
    'registration': 'регистрация', 'rules_voting': 'голосование',
    'draft': 'драфт', 'teams': 'составы', 'qualifiers': 'отбор',
    'semifinals': 'полуфинал', 'final': 'финал', 'playing': 'матчи',
    'collect': 'сбор результатов', 'results': 'результаты',
    'in_progress': 'матчи', 'complete': 'завершён', 'completed': 'завершён',
    'cancelled': 'отменён', 'bermuda': 'матчи', 'purgatory': 'матчи',
    'kalahari': 'матчи',
}
FINISHED = frozenset({'complete','completed','cancelled'})
PAGE_SIZE = 5


def value(v):
    return str(getattr(v, 'value', v)).lower() if v is not None else ''


def snowflake(v):
    return v if type(v) is int and 0 < v < 2**64 else None


@dataclass(frozen=True)
class Entry:
    kind: str
    guild_id: int
    channel_id: int
    message_id: int
    phase: str
    is_history: bool
    created_at: str = ''
    @property
    def title(self):
        return LABELS[self.kind]
    @property
    def status(self):
        return PHASES[self.phase]
    @property
    def url(self):
        return f'https://discord.com/channels/{self.guild_id}/{self.channel_id}/{self.message_id}'


def normalize(obj, kind, guild_id, *, archive=False):
    """Only public card identifiers, no roster, room secrets or raw user names."""
    if kind not in LABELS or not snowflake(guild_id):
        return None
    if getattr(obj,'guild_id',None) != guild_id or getattr(obj,'is_test',None) is not False:
        return None
    channel_id = snowflake(getattr(obj,'channel_id',None))
    msg_id = snowflake(getattr(obj,'message_id',None))
    if channel_id is None or msg_id is None:
        return None
    if kind.startswith('ult_'):
        expected = kind.removeprefix('ult_')
        if value(getattr(obj,'format',None)) != expected:
            return None
        phase = value(getattr(obj,'status',None))
        if phase not in ('registration','in_progress','completed','cancelled'):
            return None
    else:
        phase = value(getattr(obj,'phase',None))
        if kind == 'classic' and getattr(obj,'mm_search_channel_id',0):
            return None  # retired Ranked MM, never list as Classic
        if kind == 'classic' and phase == 'setup':
            reg = value(getattr(obj,'registration',None))
            phase = reg if reg in ('open','closed','isolated') else 'setup'
    if phase not in PHASES:
        return None
    finished = phase in FINISHED
    if bool(archive) != finished or phase == 'cancelled':
        return None
    date = getattr(obj,'created_at','')
    if isinstance(date,datetime): date = date.isoformat()
    return Entry(kind,guild_id,channel_id,msg_id,phase,finished,date if isinstance(date,str) else '')


def visible_entries(entries: Iterable[Entry], allowed_channels: set[int], guild_id: int, *, history=False):
    """Caller must establish fresh guild membership and read permissions."""
    unique={}
    for e in entries:
        if e.guild_id != guild_id or e.channel_id not in allowed_channels or e.is_history != history:
            continue
        key=(e.guild_id,e.channel_id,e.message_id)
        if key not in unique:
            unique[key]=e
    return tuple(sorted(unique.values(),key=lambda e:(e.created_at,e.message_id),reverse=True))


def paginate(entries, page=0):
    pages=max(1,(len(entries)+PAGE_SIZE-1)//PAGE_SIZE)
    page=max(0,min(page,pages-1))
    return entries[page*PAGE_SIZE:(page+1)*PAGE_SIZE],page,pages
