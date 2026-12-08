"""D5 opt-in owner-only presentation and validation; no storage writes.
Integration must use existing owner checks and an authoritative atomic revision
check/save. Never apply a proposal from a stale or unconfirmed snapshot.
"""
from dataclasses import dataclass, asdict, replace
from datetime import date
from hashlib import sha256
import json
import re
from math import isfinite


def field(label, value):
    # Construct label/value pairs, never rewrite URLs, timestamps or IDs.
    return f'{label} : {value}'


def clean(v, limit=100):
    s=' '.join(str(v or '').split())[:limit].replace('@','@\u200b').replace('<','‹').replace('>','›')
    return re.sub(r'([\\`*_~|\[\]#!])',r'\\\1',s)


def num(v):
    return f'{v:,}'.replace(',',' ') if type(v) is int else '—'


def owner_ok(*, actor, guild, owner, allowed_guild):
    return all(type(x) is int and x>0 for x in (actor,guild,owner,allowed_guild)) and actor==owner and guild==allowed_guild


def require_owner(**scope):
    if not owner_ok(**scope): raise PermissionError('Доступно только владельцу сервера.')


@dataclass(frozen=True)
class Item:
    id: str
    name: str
    category: str
    rarity: str
    price: int
    rep_price: int | None
    active: bool
    start: str | None=None
    end: str | None=None
    revision: str | None=None  # authoritative revision of complete record


def fingerprint(item):
    return sha256(json.dumps(asdict(item),sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def card(title, blocks, controls=(), footer=None):
    return dict(title='◜ '+title, blocks=list(blocks), controls=list(controls), footer=footer)


def catalog(items, *, page=1, **scope):
    require_owner(**scope)
    items=tuple(sorted(items,key=lambda x:x.id)); total=len(items); pages=max(1,(total+4)//5)
    page=max(1,min(page,pages)); chunk=items[(page-1)*5:page*5]
    return card('управление магазином', [field('товаров',total)+' ・ '+field('в продаже',sum(i.active is True for i in items)), '\n'.join(f'**{clean(i.name)}** ・ {num(i.price)}\n-# {"в продаже" if i.active else "скрыт"}' for i in chunk) or 'товаров пока нет'], ('Товар','◁','▷','Кейсы','Журнал'), f'{page}/{pages}')


def item_view(item, *, effective_rep=None, **scope):
    require_owner(**scope)
    rep=num(item.rep_price) if item.rep_price is not None else ('по тарифу'+(f' ({num(effective_rep)} REP)' if type(effective_rep) is int else ''))
    return card(clean(item.name),[field('категория',clean(item.category))+'\n'+field('редкость',clean(item.rarity)),field('цена',num(item.price))+'\n'+field('REP',rep)+'\n'+field('статус','в продаже' if item.active else 'скрыт')+'\n'+field('период',f'{clean(item.start) or "—"} — {clean(item.end) or "—"}')],('Цена','REP','Период','Скрыть' if item.active else 'Включить','К списку'))


def _price(v, maximum):
    if type(v) is not int or not 0<=v<=maximum: raise ValueError('Некорректная цена.')
    return v


def _date(v):
    if v is None: return None
    if not isinstance(v,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',v): raise ValueError('Формат YYYY-MM-DD.')
    return date.fromisoformat(v).isoformat()


def propose(item, changes, **scope):
    require_owner(**scope)
    if not changes or set(changes)-{'price','rep_price','active','start','end'}: raise ValueError('Недопустимое изменение.')
    new=replace(item,**changes)
    _price(new.price,999_999_999)
    if new.rep_price is not None:
        _price(new.rep_price,999)
        if new.price>0 and new.rep_price==0: raise ValueError('Двойная оплата обязательна.')
    if type(new.active) is not bool: raise ValueError('Неверный статус.')
    a,b=_date(new.start),_date(new.end)
    if a and b and a>b: raise ValueError('Начало позже окончания.')
    if new==item: raise ValueError('Нет изменений.')
    return new


LABELS={'price':'цена','rep_price':'REP','active':'статус','start':'начало','end':'окончание'}
def _display(k,v):
    if k=='active': return 'в продаже' if v else 'скрыт'
    if k=='rep_price' and v is None: return 'по тарифу'
    return num(v) if type(v) is int else clean(v) or '—'


def confirmation(item, changes, **scope):
    new=propose(item,changes,**scope)
    return card('подтверди изменение',[f'**{clean(item.name)}**','\n'.join(field(LABELS[k],f'{_display(k,getattr(item,k))} → **{_display(k,getattr(new,k))}**') for k in LABELS if getattr(item,k)!=getattr(new,k))],('Подтвердить','Отмена'))


def preflight(original, fresh, changes, **scope):
    """Read-only preflight; not a CAS. Must not be used as sole write fence."""
    require_owner(**scope)
    if not original.revision or not fresh.revision or fingerprint(original)!=fingerprint(fresh):
        raise ValueError('Товар изменился или версия недоступна. Открой заново.')
    return propose(fresh,changes,**scope)


def result(state, **scope):
    require_owner(**scope)
    labels={'confirmed':'изменение сохранено','rejected':'изменение отклонено','unknown':'статус сохранения уточняется','cancelled':'изменение отменено','stale':'товар изменился'}
    if state not in labels: raise ValueError('unknown receipt state')
    return card(labels[state], ['не повторяй изменение до проверки журнала' if state=='unknown' else 'открой актуальный каталог'],('К списку',))


def cases(entries, **scope):
    require_owner(**scope)
    entries=tuple(entries)
    return card('кейсы',[ '\n'.join(f'**{clean(e["name"])}** ・ {num(e.get("price"))}\n-# {"в продаже" if e.get("active") is True else "скрыт" if e.get("active") is False else "статус неизвестен"}' for e in entries) or 'кейсов нет','изменение цен и шансов пока недоступно'],('Кейс','К списку'))


def case_detail(e, **scope):
    require_owner(**scope)
    odds=[]
    for name,p in e.get('odds',()):
        odds.append(field(clean(name),f'{p:g}%' if type(p) in (int,float) and isfinite(p) and 0<=p<=100 else '—'))
    return card(clean(e['name']),[field('цена',num(e.get('price'))),'◜ шансы\n'+('\n'.join(odds) or 'данные недоступны')],('К кейсам',))


def journal(entries, *, page=1, **scope):
    require_owner(**scope)
    entries=tuple(entries); pages=max(1,(len(entries)+4)//5); page=max(1,min(page,pages))
    blocks=[]
    for e in entries[(page-1)*5:page*5]:
        blocks.append(f'**{clean(e.get("item"))}** ・ {clean(e.get("action"))}\n-# {clean(e.get("time"))} ・ {clean(e.get("status") or "неизвестно")}')
    return card('журнал операций',blocks or ['операций пока нет'],('◁','▷','К списку'),f'{page}/{pages}')
