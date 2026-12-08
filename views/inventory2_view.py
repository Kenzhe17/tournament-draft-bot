"""Personal CV2 collection, archive and history; existing equip handlers retained."""
from __future__ import annotations
import discord
from storage.shop_store import inventory_store, shop_store
from storage.shop_ops_store import shop_ops_store
from services.personal_inventory import collect, page_of, is_retired
from services.personal_shop_history import read_history, time_label, shop_amount, money
from utils.design import colors
from utils.design.layouts import DesignView, edit_card

PAGE_SIZE=10
LABELS={'all':'Все','icon':'Значки','tag':'Теги','color':'Цвета','role':'Роли','service':'Услуги','archive':'Архив'}
STATUS={'done':'Завершено','refunded':'Возврат','failed':'Не выполнено','reserved':'Ожидает','charged':'Списано, обработка','unknown':'Требует проверки'}
KINDS={'purchase':'Покупка','case':'Кейс','sell':'Продажа','gift':'Подарок','pet':'Питомец','egg':'Яйцо','wardrobe':'Гардероб'}
OPS={'shop_refund':'Возврат магазина','case_reward':'Награда кейса','shop_charge':'Оплата магазина','mint':'Начисление','grant':'Награда','burn':'Списание','fee':'Комиссия','decay':'Уменьшение','transfer':'Перевод','deposit':'Вклад','withdraw':'Снятие','wager':'Ставка','payout':'Выплата','refund':'Возврат','adjust':'Корректировка','reset':'Сброс'}


def safe(s,n=80):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(str(s).split())[:n]))


def entries(gid,uid):
    return collect(inventory_store.get_player_inventory(gid,uid),shop_store.get_item)


async def guard(i,gid,uid):
    if i.guild_id==gid and i.user.id==uid: return True
    await i.response.send_message('Эта карточка принадлежит другому участнику.',ephemeral=True)
    return False


def btn(label, gid,uid, callback):
    b=discord.ui.Button(label=label,style=discord.ButtonStyle.secondary)
    async def cb(i):
        if await guard(i,gid,uid): await callback(i)
    b.callback=cb
    return b


async def build_inventory_view(guild_id:int,user_id:int)->DesignView:
    gid,uid=guild_id,user_id
    owned=entries(gid,uid)
    live=[e for e in owned if not e.archived]
    equipped=[e for e in live if e.equipped]
    view=DesignView(title='◜ инвентарь',accent=colors.CASE)
    view.text(f'Предметов : **{len(owned)}** ・ Экипировано : **{len(equipped)}**\nАрхив : **{len(owned)-len(live)}**')
    view.sep()
    view.text('**◜ экипировано**\n'+('\n'.join(f'{LABELS.get(e.kind,e.kind)} ・ {safe(e.name)}' for e in equipped[:15]) or 'Ничего не экипировано')+ (f'\nИ ещё {len(equipped)-15}' if len(equipped)>15 else ''))
    async def collection(i): await edit_card(i,await build_collection_view(gid,uid))
    async def archive(i): await edit_card(i,await build_collection_view(gid,uid,'archive'))
    async def favorites(i):
        from views.shop2_view import build_favorites_view
        await edit_card(i,await build_favorites_view(gid,uid))
    async def shop(i):
        from views.shop2_view import build_main_view
        await edit_card(i,await build_main_view(gid,uid))
    async def history(i): await show_history(i,gid,uid,back='inventory')
    view.row(btn('Коллекция',gid,uid,collection),btn('Архив',gid,uid,archive),btn('Избранное',gid,uid,favorites))
    view.row(btn('В магазин',gid,uid,shop),btn('История',gid,uid,history))
    return view


async def build_collection_view(guild_id:int,user_id:int,type_filter:str='all',page:int=0)->DesignView:
    gid,uid=guild_id,user_id
    if type_filter not in LABELS: type_filter='all'
    chunk,page,pages,total=page_of(entries(gid,uid),type_filter,page,PAGE_SIZE)
    view=DesignView(title='◜ коллекция',accent=colors.CASE)
    view.text(f'{LABELS[type_filter]} ・ Предметов : {total} ・ Страница : {page+1}/{pages}')
    if chunk:
        view.text('\n'.join(f'**{safe(e.name,60)}** ・ '+('Архив' if e.archived else 'Экипирован' if e.equipped else 'В коллекции') for e in chunk))
        # Use local indexes, not potentially overlong or stale item IDs in Select values.
        options=[discord.SelectOption(label=e.name[:100] or 'Предмет',value=str(j)) for j,e in enumerate(chunk)]
        sel=discord.ui.Select(placeholder='Выберите предмет',options=options)
        async def selected(i):
            if not await guard(i,gid,uid): return
            try:
                index=int(sel.values[0])
                if not 0<=index<len(chunk): raise IndexError
                key=chunk[index].item_id
            except (ValueError,IndexError): return await i.response.send_message('Выбор устарел.',ephemeral=True)
            current=next((e for e in entries(gid,uid) if e.item_id==key),None)
            if current is None: return await i.response.send_message('Предмет больше не в коллекции.',ephemeral=True)
            item=shop_store.get_item(key)
            if current.archived or current.kind=='service' or is_retired(item):
                card=DesignView(title='◜ предмет',accent=colors.CASE)
                card.text(f'**{safe(current.name)}**\nID : {safe(key)}\n'+('Архив ・ только просмотр' if current.archived else 'Услуга ・ история владения'))
                async def back(j): await edit_card(j,await build_collection_view(gid,uid,type_filter,page))
                card.row(btn('Назад',gid,uid,back))
                await edit_card(i,card)
            else:
                from views.shop2_view import build_item_card_view
                await edit_card(i,await build_item_card_view(gid,uid,item,back=('invcol',type_filter,page),avatar_url=None))
        sel.callback=selected
        view.row(sel)
    else: view.text('Предметов нет.')
    filt=discord.ui.Select(placeholder='Категория',options=[discord.SelectOption(label=v,value=k,default=k==type_filter) for k,v in LABELS.items()])
    async def filtered(i):
        if await guard(i,gid,uid): await edit_card(i,await build_collection_view(gid,uid,filt.values[0],0))
    filt.callback=filtered; view.row(filt)
    async def prev(i): await edit_card(i,await build_collection_view(gid,uid,type_filter,page-1))
    async def nxt(i): await edit_card(i,await build_collection_view(gid,uid,type_filter,page+1))
    async def back(i): await edit_card(i,await build_inventory_view(gid,uid))
    view.row(*([btn('‹',gid,uid,prev)] if page>0 else []),*([btn('›',gid,uid,nxt)] if page+1<pages else []),btn('Назад',gid,uid,back))
    return view


async def build_history_view(gid,uid,page=0,mode='shop',back='shop',snapshot=None):
    if snapshot is None:
        if mode=='legacy':
            rows=shop_ops_store.get_for_user(gid,uid,limit=201)
            snapshot={'available':True,'rows':rows[:200],'truncated':len(rows)>200}
        else: snapshot=await read_history(gid,uid,mode)
    rows=snapshot['rows']; pages=max(1,(len(rows)+7)//8); page=max(0,min(page,pages-1))
    view=DesignView(title='◜ история операций',accent=colors.CASE)
    view.text({'shop':'Покупки ・ PostgreSQL','ledger':'Движение монет ・ журнал','legacy':'Старый локальный журнал ・ может пересекаться с PostgreSQL'}[mode]+f'\nСтраница : {page+1}/{pages} ・ время Алматы')
    if not snapshot['available']: view.text('Источник недоступен. Это не означает отсутствие операций.')
    elif not rows: view.text('В этом источнике записей нет.')
    for r in rows[page*8:page*8+8]:
        if mode=='ledger':
            amount=r['amount']; text=f"{OPS.get(r['op_type'],'Операция')} ・ {'+' if amount>0 else ''}{money(amount)} монет\n{'Банк' if r['account']=='bank' else 'Кошелёк'} ・ После : {money(r['balance_after'])}"
        else:
            key=r.get('item_id','—'); item=shop_store.get_item(key)
            text=f"{KINDS.get(r.get('kind'),'Операция')} ・ **{safe(item.name if item else key)}**\n{STATUS.get(r.get('status'),'Неизвестный статус')} ・ "+(shop_amount(r) if mode=='shop' else f"Записанная цена : {money(r.get('price',0))}")
        view.text(f"`{time_label(r.get('created_at'))}`\n{text}")
    if snapshot['truncated']: view.text('Показаны последние 200 записей источника.')
    if mode=='shop': view.text('Списание показано до возвратов; движение монет — отдельный раздел.')
    async def change(i,m): await show_history(i,gid,uid,mode=m,back=back)
    async def prev(i): await edit_card(i,await build_history_view(gid,uid,page-1,mode,back,snapshot))
    async def nxt(i): await edit_card(i,await build_history_view(gid,uid,page+1,mode,back,snapshot))
    async def refresh(i): await show_history(i,gid,uid,mode=mode,back=back)
    async def go_back(i):
        if back=='inventory': await edit_card(i,await build_inventory_view(gid,uid))
        elif back=='wallet':
            from views.bank_wallet_view import navigate
            await navigate(i,gid,uid)
        else:
            from views.shop2_view import build_main_view
            await edit_card(i,await build_main_view(gid,uid))
    view.row(*(btn(label,gid,uid,lambda i,m=m:change(i,m)) for m,label in [('shop','Покупки'),('ledger','Монеты'),('legacy','Старые записи')]))
    view.row(*([btn('‹',gid,uid,prev)] if page>0 else []),*([btn('›',gid,uid,nxt)] if page+1<pages else []),btn('Обновить',gid,uid,refresh),btn('Назад',gid,uid,go_back))
    return view


async def show_history(i,gid,uid,mode='shop',back='shop'):
    # Deferred component update avoids 3-second interaction timeout during query.
    if not i.response.is_done(): await i.response.defer()
    await i.edit_original_response(view=await build_history_view(gid,uid,mode=mode,back=back),allowed_mentions=discord.AllowedMentions.none())
