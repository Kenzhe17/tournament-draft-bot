"""Ephemeral gift selection and explicit confirmation; no auto-charge."""
import discord
from storage.shop_store import inventory_store, shop_store
from services.item_gifts import Confirmation, enabled, eligibility, transfer
from views.inventory2_view import guard, btn, safe
from utils.design.layouts import DesignView, edit_card

MESSAGES={
    'done':'Предмет передан. Монеты и REP не списаны.',
    'disabled':'Подарки временно недоступны.',
    'invalid':'Невозможно подтвердить участников или инвентарь.',
    'unavailable':'Этот предмет недоступен для передачи.',
    'not_owned':'Предмет больше не принадлежит вам.',
    'equipped':'Сначала снимите предмет.',
    'duplicate':'У получателя уже есть этот предмет. Ничего не изменено.',
    'unknown':'Результат записи не подтверждён. Проверьте инвентарь; не повторяйте операцию автоматически.',
}


def can_gift(gid,uid,item):
    return enabled() and eligibility(inventory_store.get_player_inventory(gid,uid),item)


async def back_view(gid,uid,back):
    from views.inventory2_view import build_collection_view
    return await build_collection_view(gid,uid,back[1],back[2])


async def show_gift(i,gid,uid,item_id,back):
    if not await guard(i,gid,uid): return
    item=shop_store.get_item(item_id)
    if not can_gift(gid,uid,item):
        return await i.response.send_message('Предмет недоступен для подарка.',ephemeral=True)
    view=DesignView(title='◜ подарок')
    view.text(f'Предмет : **{safe(item.name)}**\nВыберите участника сервера. Передача бесплатная.')
    select=discord.ui.UserSelect(placeholder='Получатель',min_values=1,max_values=1)
    choice=Confirmation()
    async def selected(j):
        if not await guard(j,gid,uid): return
        target=select.values[0]
        if target.id==uid or target.bot:
            return await j.response.send_message('Выберите другого участника, не бота.',ephemeral=True)
        if not choice.take():
            return await j.response.send_message('Выбор уже обработан.',ephemeral=True)
        await edit_card(j,confirm_view(gid,uid,item_id,target.id,target.display_name,back))
    select.callback=selected
    view.row(select)
    async def cancel(j):
        if choice.take(): await edit_card(j,await back_view(gid,uid,back))
    view.row(btn('Назад',gid,uid,cancel))
    await edit_card(i,view)


def confirm_view(gid,uid,item_id,target_id,target_name,back):
    item=shop_store.get_item(item_id)
    view=DesignView(title='◜ подтверждение подарка')
    view.text(f'Предмет : **{safe(item.name if item else item_id)}**\nПолучатель : **{safe(target_name)}** (`{target_id}`)\nСтоимость : 0 монет ・ 0 REP\nПосле передачи предмет исчезнет из вашей коллекции.')
    once=Confirmation()
    async def confirm(i):
        if not once.take(): return await i.response.send_message('Запрос уже обработан.',ephemeral=True)
        await i.response.defer()
        try:
            if i.guild is None or i.guild.id!=gid: raise ValueError('guild')
            member=await i.guild.fetch_member(target_id)
            if member.id!=target_id or member.bot or member.guild.id!=gid: raise ValueError('member')
            status=transfer(inventory_store,shop_store.get_item,gid,uid,target_id,item_id)
        except Exception:
            status='invalid'
        # Result is based on inventory commit, not an independent history write.
        result=DesignView(title='◜ подарок')
        result.text(MESSAGES[status])
        async def finish(j): await edit_card(j,await back_view(gid,uid,back))
        result.row(btn('В коллекцию',gid,uid,finish))
        await i.edit_original_response(view=result,allowed_mentions=discord.AllowedMentions.none())
    async def cancel(i):
        if once.take(): await edit_card(i,await back_view(gid,uid,back))
        else: await i.response.send_message('Запрос уже обработан.',ephemeral=True)
    view.row(btn('Подарить',gid,uid,confirm),btn('Отмена',gid,uid,cancel))
    return view
