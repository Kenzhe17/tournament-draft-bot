"""Pure quotes and receipt validation for the existing bank store. No new rates."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Balances:
    wallet: int
    bank: int
    limit: int | None
    level: int | None = None
    next_limit: int | None = None
    next_level: int | None = None


@dataclass(frozen=True)
class Quote:
    kind: str
    amount: int
    fee: int
    net: int
    limit: int | None
    requested: str


class Rejected(ValueError):
    pass


class Once:
    def __init__(self):
        self.used = False

    def take(self):
        if self.used:
            return False
        self.used = True
        return True


def quote(kind: str, requested: str, balances: Balances) -> Quote:
    if kind not in ('deposit', 'withdraw'):
        raise Rejected('Неизвестная операция.')
    if not isinstance(requested, str) or len(requested) > 24:
        raise Rejected('Укажите целую сумму или all.')
    requested = requested.strip().lower()
    available = balances.wallet if kind == 'deposit' else balances.bank
    if requested == 'all':
        amount = available
    else:
        try:
            amount = int(requested)
        except ValueError as exc:
            raise Rejected('Укажите целую сумму или all.') from exc
    if amount <= 0:
        raise Rejected('Сумма должна быть положительной.')
    if amount > available:
        raise Rejected('Недостаточно средств.')
    if kind == 'withdraw':
        # Wallet cap and actual credited amount belong to the existing store.
        return Quote(kind, amount, 0, amount, None, requested)
    if balances.limit is None:
        raise Rejected('Профиль не найден.')
    free = balances.limit - balances.bank
    if free <= 0:
        raise Rejected('Свободного места в сейфе нет.')
    # Preserve the existing /economy bank deposit pre-clamp (gross, not net).
    amount = min(amount, free)
    fee = (amount * 5 + 99) // 100
    net = amount - fee
    if net <= 0:
        raise Rejected('После комиссии сумма пополнения должна быть положительной.')
    return Quote(kind, amount, fee, net, balances.limit, requested)


async def apply(store, *, gid, uid, expected: Quote, balances: Balances, op_id: str):
    # Only the new card path requires PG. Legacy commands are unchanged.
    if not getattr(store, '_db_mode', False):
        raise Rejected('Банковские операции в карточке требуют PostgreSQL.')
    if type(gid) is not int or type(uid) is not int or min(gid, uid) <= 0:
        raise Rejected('Неверный контекст операции.')
    if not isinstance(op_id, str) or not op_id or len(op_id) > 100:
        raise Rejected('Неверный идентификатор операции.')
    fresh = quote(expected.kind, expected.requested, balances)
    if fresh != expected:
        raise Rejected('Условия изменились. Создайте новый запрос и проверьте сумму.')
    if expected.kind == 'deposit':
        result = await store.deposit_to_bank(gid, uid, expected.amount,
            bank_limit=expected.limit, op_id=op_id)
    else:
        result = await store.withdraw_from_bank(gid, uid, expected.amount, op_id=op_id)
    return receipt(expected, result)


def receipt(expected: Quote, result: dict) -> dict:
    """Only report actual committed store values; never substitute requested values."""
    if not isinstance(result, dict) or result.get('status') not in ('applied', 'duplicate'):
        raise RuntimeError('unconfirmed bank result')
    def number(k):
        v = result.get(k)
        if type(v) is not int or v < 0:
            raise RuntimeError('invalid bank receipt')
        return v
    out = {'kind': expected.kind, 'wallet': number('wallet_after'),
           'bank': number('bank_after'), 'duplicate': result['status']=='duplicate'}
    if expected.kind == 'deposit':
        amount, fee, net = number('amount'), number('fee'), number('net')
        if (amount, fee, net) != (expected.amount, expected.fee, expected.net):
            raise RuntimeError('bank receipt does not match request')
        out.update(amount=amount, fee=fee, credited=net, remaining=0)
    else:
        requested, credited = number('requested'), number('credited')
        if requested != expected.amount or not 0 < credited <= requested:
            raise RuntimeError('bank receipt does not match request')
        out.update(amount=requested, fee=0, credited=credited, remaining=requested-credited)
    return out
