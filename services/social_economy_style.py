"""I3 opt-in presentation only. No economy writes, fee computation or dispatch.
Pass authoritative quotes/receipts and fresh, authorized callbacks. Never use
preview values as operation inputs. All private/public decisions stay upstream.
"""
from __future__ import annotations
from datetime import datetime
from math import isfinite
from utils.design import social_style as S
from services.social_member_style import card, safe, integer, native


def money(value, *, guild=None):
    return S.amount(value, guild=guild) if type(value) is int else '—'


def _money_fields(fields, guild=None):
    return '\n'.join(f'{label} ・ **{money(value,guild=guild)}**' for label,value in fields)


def _page(page,pages,total):
    if any(type(v) is not int for v in (page,pages,total)) or not 1<=page<=pages or total<0:
        raise ValueError('invalid source page metadata')
    return f'{page}/{pages} ・ всего {total}'


def shop(*, cash=None, rep=None, art=None, guild=None):
    return card(('◜ little things '+S.decorative_icon('heart',guild=guild)).rstrip(),[_money_fields([('кошелёк',cash)])+f'\nдоступно ・ {integer(rep)} REP','каталог, коллекция и четыре вида кейсов'],thumbnail=art)


def wallet(*, cash=None, bank=None, rep=None, daily_state='unknown', daily_reward=None, daily_next_ts=None, streak=None,guild=None):
    if daily_state not in {'available','claimed','unknown'}: raise ValueError('unknown daily state')
    if daily_state=='available': daily=f'награда дня ・ **{money(daily_reward,guild=guild)}**'
    elif daily_state=='claimed':
        daily='награда дня уже получена'
        if type(daily_next_ts) is int and daily_next_ts>0: daily+=f'\n-# следующая <t:{daily_next_ts}:R>'
    else: daily='статус награды дня недоступен'
    if type(streak) is int: daily+=f'\n-# серия ・ {streak}'
    return card('◜ кошелёк',[_money_fields([('на руках',cash),('в сейфе',bank)],guild)+f'\nдоступно ・ {integer(rep)} REP',daily])


def catalog(entries, *, page,pages,total,section='каталог',guild=None):
    footer=_page(page,pages,total)
    rows=[]
    for e in entries:
        name=safe(e['name'],90); rarity=safe(e.get('rarity') or '',30)
        row=f'**{name}**'+(f' ・ {rarity}' if rarity else '')
        row+=f'\n{money(e.get("price"),guild=guild)} ・ {integer(e.get("rep_price"))} REP'
        if e.get('owned'): row+=' ・ в коллекции'
        if e.get('favorite'): row+=' ・ избранное'
        rows.append(row)
    return card('◜ '+safe(section,60),rows or ['предметов пока нет'],footer=footer,page=page,pages=pages)


def item(e, *, cash=None,rep=None, thumbnail=None,guild=None):
    lines=[safe(e.get('kind') or 'предмет')+' ・ '+safe(e.get('rarity') or '—'),f'стоимость ・ **{money(e.get("price"),guild=guild)}** ・ {integer(e.get("rep_price"))} REP']
    if e.get('required_level'): lines.append(f'требуется уровень ・ {integer(e["required_level"])}')
    if e.get('status'): lines.append(safe(e['status'],160))
    blocks=['\n'.join(lines)]
    if e.get('description'): blocks.append(safe(e['description'],400))
    if e.get('bundle'): blocks.append('◜ состав набора\n'+'\n'.join(safe(n,90) for n in e['bundle']))
    if e.get('preview'): blocks.append(safe(e['preview'],400))
    if type(e.get('sell_price')) is int: blocks.append(f'продажа ・ {money(e["sell_price"],guild=guild)}')
    blocks.append(f'баланс ・ {money(cash,guild=guild)}\nдоступно ・ {integer(rep)} REP')
    return card('◜ '+safe(e['name'],80),blocks,thumbnail=thumbnail)


def collection(entries, *, page,pages,total):
    footer=_page(page,pages,total)
    blocks=[f'**{safe(e["name"],90)}** ・ {safe(e.get("rarity") or "—",40)}'+(' ・ экипировано' if e.get('equipped') else '') for e in entries]
    return card('◜ коллекция',blocks or ['коллекция пока пуста'],footer=footer,page=page,pages=pages)


def cases(entries, *, guild=None):
    # Four active cases expected in the agreed UI; never silently hide a fifth
    # or invent a missing one. Adapter must reconcile live catalog before rollout.
    entries=tuple(entries)
    if len(entries)>25: raise ValueError('paginate cases before rendering')
    blocks=[f'**{safe(e["name"],90)}** ・ {money(e.get("price"),guild=guild)}' for e in entries]
    return card('◜ кейсы', ['\n'.join(blocks)] if blocks else ['активных кейсов нет'])


def case_detail(e, *, guild=None):
    blocks=[f'стоимость ・ **{money(e.get("price"),guild=guild)}**']
    odds=[]
    for label,value in e.get('odds',()):
        odds.append(f'{safe(label,60)} ・ '+(f'{value:g}%' if type(value) in (int,float) and isfinite(value) and 0<=value<=100 else '—'))
    if odds: blocks.append('◜ шансы\n'+'\n'.join(odds))
    if e.get('rewards'): blocks.append('◜ возможные предметы\n'+'\n'.join(safe(n,90) for n in e['rewards']))
    return card('◜ '+safe(e['name'],80),blocks)


def bank(*, cash=None, bank=None, limit=None, fee_label=None, next_limit=None,next_level=None,guild=None):
    blocks=[f'кошелёк ・ **{money(cash,guild=guild)}**\nсейф ・ **{money(bank,guild=guild)}** / {money(limit,guild=guild)}']
    if fee_label: blocks.append(safe(fee_label,120))
    if type(next_limit) is int and type(next_level) is int: blocks.append(f'-# следующий лимит ・ {money(next_limit,guild=guild)} на {next_level} уровне')
    return card('◜ сейф',blocks)


KINDS={'bank_deposit':'пополнение сейфа','bank_withdraw':'снятие из сейфа','transfer':'перевод','daily':'награда дня','robbery':'ограбление','bet_place':'ставка','bet_settle':'расчёт ставки','purchase':'покупка','gift':'подарок','sell':'продажа','case':'кейс'}

def history(rows, *, page,pages,total,pending=(),guild=None):
    footer=_page(page,pages,total)+' ・ с начала ведения журнала'
    blocks=[]; pending=tuple(pending)
    if pending:
        parts=[f'{safe(e["team"],70)} ・ {money(e.get("amount"),guild=guild)} ・ {safe(e.get("odds_label") or "—",30)}' for e in pending[:3]]
        if len(pending)>3: parts.append(f'ещё {len(pending)-3}')
        blocks.append('◜ активные ставки (вне журнала)\n'+'\n'.join(parts))
    lines=[]
    for r in rows:
        value=r.get('amount'); signed=('+' if type(value) is int and value>0 else '')+money(value,guild=guild)
        ts=r.get('created_at'); date=ts.strftime('%d.%m.%Y') if isinstance(ts,datetime) else ''
        label=KINDS.get(r.get('kind'),safe(r.get('kind') or 'операция'))
        who=safe(r.get('counterparty_name') or '',70)
        lines.append(f'{label}'+(f' ・ {who}' if who else '')+f' ・ **{signed}**'+(f'\n-# {date}' if date else ''))
    if lines: blocks.append('\n'.join(lines))
    if not blocks: blocks=['операций пока нет']
    return card('◜ история',blocks,footer=footer,page=page,pages=pages)


OPERATIONS={'pay':'перевод','gift':'подарок','sell':'продажа','purchase':'покупка','case':'открытие кейса','deposit':'пополнение сейфа','withdraw':'снятие из сейфа','daily':'награда дня','equip':'экипировка','rob':'ограбление','raid':'налёт'}
STATES={'confirm','success','cancelled','rejected','expired','pending','unknown'}

def operation(kind,state, *, fields=(), subject=None, reason=None, duplicate=False, avatar=None,guild=None):
    """fields are ordered (label, integer amount) from quote or final receipt.
    For transfers provide actual receiver_credit (including zero), fee and debit
    explicitly. Never treat requested amount as credited; never derive a refund.
    Unknown/pending must never claim a commit or absence of debit.
    """
    if kind not in OPERATIONS or state not in STATES: raise ValueError('unsupported operation/state')
    label=OPERATIONS[kind]
    suffix={'confirm':'подтверждение','success':'выполнено','cancelled':'отменено','rejected':'не выполнено','expired':'время вышло','pending':'обрабатывается','unknown':'статус уточняется'}[state]
    blocks=[]
    if subject: blocks.append(safe(subject,140))
    if fields: blocks.append(_money_fields([(safe(k,80),v) for k,v in fields],guild))
    if reason: blocks.append(safe(reason,300))
    if state=='unknown': blocks.append('исход пока не подтверждён ・ не повторяй операцию')
    if state=='pending': blocks.append('операция ещё не завершена')
    if duplicate and state=='success': blocks.append('-# повторный запрос ・ показан ранее подтверждённый результат')
    if not blocks: blocks.append(suffix)
    spec=card(f'◜ {label} ・ {suffix}',blocks,thumbnail=avatar)
    spec['terminal']=state!='confirm'
    return spec


def raid(*, target, members, capacity=6, status='waiting', result=None):
    if status not in {'waiting','success','failed','cancelled'}: raise ValueError('invalid raid state')
    members=tuple(members)
    if type(capacity) is not int or capacity<1 or len(members)>capacity: raise ValueError('invalid capacity')
    spec=card('◜ налёт',[f'цель ・ **{safe(target)}**\nучастники ・ {len(members)}/{capacity}\n'+' ・ '.join(safe(n,60) for n in members),safe(result,300) if result else {'waiting':'сбор участников','success':'налёт завершён','failed':'налёт не удался','cancelled':'налёт отменён'}[status]])
    spec['terminal']=status!='waiting'
    return spec


def render(spec, *, rows=(),timeout=180):
    return native(spec,rows=rows,terminal=spec.get('terminal',False),timeout=timeout)


# Display contract: original service callbacks supplied by the adapter. No economy actions here.
WALLET_ACTIONS=('daily','bank','pay','gift','history')
WALLET_LABELS=('Награда дня','Сейф','Переводы','Подарить','История')
SHOP_ACTIONS=('catalog','collection','cases','favorites')
SHOP_LABELS=('Каталог','Коллекция','Кейсы','Избранное')


def wallet_rows(controls, *, daily_available=True):
    """Build wallet actions; retain existing authorized handlers, history last."""
    from services.social_panel_style import _button_row
    pairs=list(zip(WALLET_ACTIONS,WALLET_LABELS))
    if not daily_available: pairs=pairs[1:]
    keys,labels=zip(*pairs)
    return (_button_row([controls[k] for k in keys],labels),)


def shop_rows(controls):
    from services.social_panel_style import _button_row
    return (_button_row([controls[k] for k in SHOP_ACTIONS],SHOP_LABELS),)


def case_rows(entries, controls):
    """One button per actual case ID. Don't fabricate missing cases or overwrite pricing."""
    from services.social_panel_style import _button_row
    entries=tuple(entries)
    if len(entries)>25: raise ValueError('paginate case controls first')
    keys=[e['id'] for e in entries]
    if len(set(keys))!=len(keys): raise ValueError('duplicate case IDs')
    return tuple(_button_row([controls[e['id']] for e in entries[i:i+5]], [e['name'] for e in entries[i:i+5]]) for i in range(0,len(entries),5))
