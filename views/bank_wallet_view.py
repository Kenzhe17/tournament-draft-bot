"""Private wallet/bank navigation using the existing bank transaction methods."""
import logging
import discord
from services.bank_card import Balances, Rejected, Once, quote, apply
from storage.user_balance_store import user_balance_store
from storage.user_bank_store import user_bank_store
from storage.player_stats_store import player_stats_store
from services.personal_shop_history import money
from views.inventory2_view import btn, guard, safe, show_history
from utils.design.layouts import DesignView
from config import get_emoji

log = logging.getLogger(__name__)


def pg_ready():
    return bool(getattr(user_bank_store, '_db_mode', False) and
                getattr(user_balance_store, '_use_db', False))


async def read_balances(gid, uid, *, profile=False):
    # Existing wallet read retains its normal initialization/decay semantics.
    cash = await user_balance_store.get_balance(gid, uid)
    bank = await user_bank_store.get_bank_balance(gid, uid)
    if not profile:
        return Balances(cash, bank, None)
    from cogs.bank import get_bank_limit, get_next_bank_limit
    stats = await player_stats_store.get(gid, uid)
    if not stats:
        return Balances(cash, bank, None)
    level = stats.level
    return Balances(cash, bank, get_bank_limit(level), level,
                    get_next_bank_limit(level), ((level-1)//10+1)*10+1)


def display_money(n):
    return f'{money(n)} {get_emoji("money") or "монет"}'


def section(view, user, body):
    avatar = getattr(getattr(user, 'display_avatar', None), 'url', None)
    if avatar:
        view.section_text(body, thumbnail=str(avatar))
    else:
        view.text(body)


async def edit(i, view):
    await i.edit_original_response(view=view, allowed_mentions=discord.AllowedMentions.none())


async def navigate(i, gid, uid, *, bank=False):
    if not await guard(i, gid, uid):
        return
    if not i.response.is_done():
        await i.response.defer()
    try:
        view = await build_bank_view(gid, uid, i.user) if bank else await build_wallet_view(gid, uid, i.user)
    except Exception:
        log.warning('bank/wallet read unavailable')
        view = unavailable(gid, uid, bank)
    await edit(i, view)


def unavailable(gid, uid, bank):
    view = DesignView(title='◜ банк' if bank else '◜ кошелёк')
    view.text('Данные недоступны. Это не означает нулевой баланс.')
    view.row(btn('Обновить', gid, uid, lambda i: navigate(i, gid, uid, bank=bank)))
    return view


async def open_private(i, *, bank=False):
    if not i.guild_id:
        return await i.response.send_message('Доступно только на сервере.', ephemeral=True)
    await i.response.defer(ephemeral=True, thinking=True)
    await navigate(i, i.guild_id, i.user.id, bank=bank)


async def build_wallet_view(gid, uid, user):
    b = await read_balances(gid, uid)
    view = DesignView(title='◜ кошелёк')
    section(view, user, f'**{safe(user.display_name)}**\nКошелёк : **{display_money(b.wallet)}**\nСейф : **{display_money(b.bank)}**\nВсего : **{display_money(b.wallet+b.bank)}**')
    view.sep()
    async def gift(i):
        from views.inventory2_view import build_collection_view
        await i.response.defer()
        await edit(i, await build_collection_view(gid, uid))
    async def history(i):
        await show_history(i, gid, uid, mode='ledger', back='wallet')
    async def pay_info(i):
        await i.response.send_message('Для перевода монет используйте `/economy pay`. Действующие условия команды сохранены.', ephemeral=True)
    from services.item_gifts import enabled as gifts_enabled
    gift_button = btn('Подарить', gid, uid, gift)
    gift_button.disabled = not gifts_enabled()
    view.row(btn('Банк', gid, uid, lambda i: navigate(i, gid, uid, bank=True)),
             btn('Перевод', gid, uid, pay_info), gift_button)
    view.row(btn('Обновить', gid, uid, lambda i: navigate(i, gid, uid)), btn('История', gid, uid, history))
    if gift_button.disabled:
        view.text('-# Передача предметов временно отключена. Перевод монет доступен.')
    return view


async def build_bank_view(gid, uid, user):
    b = await read_balances(gid, uid, profile=True)
    view = DesignView(title='◜ банк')
    limit = 'нет данных' if b.limit is None else money(b.limit)
    section(view, user, f'**{safe(user.display_name)}**\nВ сейфе : **{display_money(b.bank)}** / {limit}\nВ кошельке : **{display_money(b.wallet)}**')
    if b.limit is not None and b.limit > 0:
        filled = min(10, max(0, b.bank*10//b.limit))
        view.text(f'`{"█"*filled}{"░"*(10-filled)}` ・ {b.bank/b.limit*100:.0f}%\nСвободно : {money(max(0,b.limit-b.bank))}\nУровень : {b.level} ・ Следующий лимит : {money(b.next_limit)} (ур. {b.next_level})')
    else:
        view.text('Профиль или лимит недоступен. Пополнение не предлагается.')
    view.sep()
    view.text('Комиссия пополнения : **5%** (вверх до целой монеты)\nКомиссия снятия : **0%**\nПри снятии зачисляется фактически допустимая сумма.')
    async def input_amount(i, kind):
        if not pg_ready():
            return await i.response.send_message('Банковские операции в карточке недоступны без PostgreSQL.', ephemeral=True)
        await i.response.send_modal(AmountModal(gid, uid, kind))
    dep = btn('Пополнить', gid, uid, lambda i: input_amount(i,'deposit'))
    dep.disabled = not pg_ready() or b.limit is None or b.bank>=b.limit or b.wallet<=0
    wd = btn('Снять', gid, uid, lambda i: input_amount(i,'withdraw'))
    wd.disabled = not pg_ready() or b.bank<=0
    view.row(dep, wd)
    view.row(btn('Кошелёк',gid,uid,lambda i: navigate(i,gid,uid)),btn('Обновить',gid,uid,lambda i: navigate(i,gid,uid,bank=True)))
    return view


class AmountModal(discord.ui.Modal):
    amount = discord.ui.TextInput(label='Сумма', placeholder='Например, 500 или all', max_length=24)
    def __init__(self,gid,uid,kind):
        super().__init__(title='Пополнение сейфа' if kind=='deposit' else 'Снятие из сейфа',timeout=120)
        self.gid,self.uid,self.kind=gid,uid,kind
        self.once=Once()

    async def on_submit(self,i):
        if not await guard(i,self.gid,self.uid): return
        if not self.once.take(): return await i.response.send_message('Запрос уже обработан.',ephemeral=True)
        await i.response.defer()
        try:
            if not pg_ready(): raise Rejected('Банковские операции в карточке недоступны.')
            b=await read_balances(self.gid,self.uid,profile=True)
            q=quote(self.kind,str(self.amount.value),b)
        except Rejected as exc:
            return await edit(i,result_view(self.gid,self.uid,str(exc)))
        except Exception:
            return await edit(i,unavailable(self.gid,self.uid,True))
        await edit(i,confirm_view(self.gid,self.uid,q,f'bankcard:{self.kind}:{i.id}'))


def result_view(gid,uid,message):
    view=DesignView(title='◜ банк');view.text(message)
    view.row(btn('В банк',gid,uid,lambda i: navigate(i,gid,uid,bank=True)),btn('Кошелёк',gid,uid,lambda i:navigate(i,gid,uid)))
    return view


def confirm_view(gid,uid,q,op_id):
    view=DesignView(title='◜ подтверждение')
    if q.kind=='deposit':
        view.text(f'Списание : **{display_money(q.amount)}**\nКомиссия : {display_money(q.fee)}\nВ сейф : **{display_money(q.net)}**')
    else:
        view.text(f'Запрошено : **{display_money(q.amount)}**\nКомиссия : 0\nФактическое зачисление может быть меньше. Остаток останется в сейфе.')
    once=Once()
    async def confirm(i):
        if not once.take(): return await i.response.send_message('Запрос уже обработан.',ephemeral=True)
        await i.response.defer()
        try:
            from cogs.bank import get_user_lock
            async with get_user_lock(uid):
                if not pg_ready(): raise Rejected('Банковские операции в карточке недоступны.')
                b=await read_balances(gid,uid,profile=True)
                r=await apply(user_bank_store,gid=gid,uid=uid,expected=q,balances=b,op_id=op_id)
            message=f'**Операция выполнена.**\nЗачислено : {display_money(r["credited"])}\nКомиссия : {display_money(r["fee"])}\nКошелёк : {display_money(r["wallet"])}\nСейф : {display_money(r["bank"])}'
            if r['remaining']: message+=f'\nНе снято : {display_money(r["remaining"])}'
            if r['duplicate']: message+='\nПовтор подтверждённого результата; нового списания нет.'
        except Rejected as exc:
            message=str(exc)
        except ValueError:
            message='Операция отклонена хранилищем. Обновите баланс и условия.'
        except Exception:
            log.warning('bank card outcome unknown: %s',op_id)
            message=f'Результат не подтверждён. Проверьте баланс и историю; не повторяйте запрос автоматически.\nID : `{op_id}`'
        await edit(i,result_view(gid,uid,message))
    async def cancel(i):
        if once.take(): await navigate(i,gid,uid,bank=True)
        else: await i.response.send_message('Запрос уже обработан.',ephemeral=True)
    view.row(btn('Подтвердить',gid,uid,confirm),btn('Отмена',gid,uid,cancel))
    return view
