"""I7 read-only command migration planning; no registration, sync or dispatch.
Names supplied by a fresh scope-specific command snapshot, not by guesses.
"""
from dataclasses import dataclass
import re

@dataclass(frozen=True)
class Route:
    old: str
    new: str
    category: str
    description: str

ROUTES = (
    Route('/player profile','/profile','profile','профиль участника'),
    Route('/player history','/history','profile','история матчей'),
    Route('/player set bio','/bio','profile','изменить описание'),
    Route('/player set birthday','/birthday','social','указать день рождения'),
    Route('/браки','/marriages','social','список пар'),
    Route('/booyah','/records','profile','зал славы'),
    Route('/economy balance','/balance','economy','кошелёк'),
    Route('/economy pay','/pay','economy','перевести средства'),
    Route('/economy gift','/gift','shop','подарить предмет'),
    Route('/economy sell','/sell','shop','продать предмет'),
    Route('/crime rob','/rob','economy','ограбление'),
    Route('/crime robgroup','/raid','economy','групповой налёт'),
    Route('/games blackjack','/blackjack','games','Blackjack'),
    Route('/games coin_flip','/coinflip','games','орёл или решка'),
    Route('/games high_low','/highlow','games','больше или меньше'),
    Route('/games guess_number','/guess','games','угадай число'),
    Route('/help','/help','profile','справка'),
    Route('/top','/top','profile','рейтинги'),
    Route('/shop','/shop','shop','магазин'),
    Route('/inventory','/inventory','shop','коллекция'),
    Route('/daily','/daily','economy','награда дня'),
    Route('/economy bank','/economy bank','economy','сейф'),
    Route('/status','/status','social','оформление активности'),
    Route('/rep','/rep','social','репутация'),
    Route('/marry','/marry','social','предложить отношения'),
    Route('/birthdays','/birthdays','social','дни рождения'),
    Route('/whoami','/whoami','games','коллекция Whoami'),
)
# Explicit no-change scope; nothing here becomes publicly advertised by default.
PROTECTED_ROOTS = frozenset({'tournament','vac','unvac','vacs','voice','voice_emergency','quiz','admin','info','server','br','mm','ultimatum','team','cashcup','mod','moderation','limit','replace','delete_player','start_real'})
PATH = re.compile(r'/[\w-]{1,32}(?: [\w-]{1,32}){0,2}\Z')

def _paths(values):
    out=set(values)
    if any(not isinstance(x,str) or not PATH.fullmatch(x) for x in out):
        raise ValueError('invalid slash path')
    return out

def _overlaps(a,b):
    return a==b or a.startswith(b+' ') or b.startswith(a+' ')

def plan(registered, *, group_roots=()):
    """One snapshot per global/guild scope; include all registered leaf paths,
    plus empty group roots. Occupied destinations never auto-replaced.
    Candidate means eligible for review, not authorized to register.
    """
    live=_paths(registered); groups=_paths(group_roots)
    result=[]; seen=set()
    for r in ROUTES:
        if r.new in seen or r.new[1:].split()[0] in PROTECTED_ROOTS:
            raise ValueError('unsafe migration registry')
        seen.add(r.new)
        if r.old not in live: state='source_missing'
        elif r.old==r.new: state='keep'
        elif any(_overlaps(r.new,p) for p in live|groups): state='collision'
        else: state='candidate'
        result.append((r,state))
    return tuple(result)

def help_routes(registered, permitted, *, verified_aliases=()):
    """Only registered, explicitly authorized user routes. Prefer a new alias
    only if caller verified that it points to the original handler AND policy.
    Never infer authorization from registration or from a matching name.
    """
    live=_paths(registered); allowed=_paths(permitted); verified=_paths(verified_aliases)
    result={}
    for r in ROUTES:
        name=r.new if r.new!=r.old and r.new in verified and r.new in live and r.new in allowed else r.old
        if name in live and name in allowed:
            result.setdefault(r.category,[]).append((name,r.description))
    return result
