"""Scoped, bounded personal history. No financial writes or schema changes."""
import asyncio
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

LIMIT=200
SHOP_SQL='''SELECT o.op_id, o.kind, o.item_id, o.status, o.price, o.created_at,
    l.amount AS charged,
    CASE WHEN jsonb_typeof(l.metadata->'rep_amount')='number'
         THEN l.metadata->>'rep_amount' ELSE NULL END AS charged_rep
FROM shop_operations o LEFT JOIN economy_ledger l
  ON l.operation_id='shopcharge:' || o.op_id AND l.guild_id=o.guild_id
 AND l.user_id=o.user_id AND l.account='wallet' AND l.currency='coins'
 AND l.op_type='adjust' AND l.source='shop_purchase_ops_store.charge'
 AND l.entity_id=o.op_id AND l.amount=-o.price AND o.price>=0
WHERE o.guild_id=$1 AND o.user_id=$2
ORDER BY o.created_at DESC,o.op_id DESC LIMIT $3'''
LEDGER_SQL='''SELECT entry_id, created_at, account, amount, balance_after,
 CASE WHEN op_type='grant' AND source='user_balance_store.add_balance_once'
           AND (entity_id ~ '^shopref:[0-9a-f]{20}$' OR entity_id ~ '^shoprefp:[0-9a-f]{20}:(10|[1-9])$') THEN 'shop_refund'
      WHEN op_type='grant' AND source='user_balance_store.add_balance_once'
           AND entity_id ~ '^caseop:[0-9a-f]{20}(:fb|:dup)?$' THEN 'case_reward'
      WHEN op_type='adjust' AND source='shop_purchase_ops_store.charge' THEN 'shop_charge'
      ELSE op_type END AS op_type
FROM economy_ledger WHERE guild_id=$1 AND user_id=$2 AND currency='coins'
 AND account IN ('wallet','bank') AND op_type<>'opening'
ORDER BY created_at DESC,entry_id DESC LIMIT $3'''

async def read_history(gid, uid, mode, *, pool_factory=None):
    if type(gid) is not int or type(uid) is not int or min(gid,uid)<=0:
        raise ValueError('invalid personal scope')
    if mode not in ('shop','ledger'): raise ValueError('invalid history mode')
    if pool_factory is None:
        from storage.db import get_pool as pool_factory
    async def query():
        pool=await pool_factory()
        async with pool.acquire() as conn:
            return [dict(r) for r in await conn.fetch(SHOP_SQL if mode=='shop' else LEDGER_SQL,gid,uid,LIMIT+1)]
    try:
        rows=await asyncio.wait_for(query(),timeout=5)
        return {'available':True,'rows':rows[:LIMIT],'truncated':len(rows)>LIMIT}
    except Exception:
        return {'available':False,'rows':[],'truncated':False}


def time_label(value):
    try:
        if isinstance(value,(float,int)): value=datetime.fromtimestamp(value,timezone.utc)
        if not isinstance(value,datetime): return '—'
        if value.tzinfo is None: value=value.replace(tzinfo=timezone.utc)
        return value.astimezone(ZoneInfo('Asia/Almaty')).strftime('%d.%m.%Y %H:%M')
    except (ValueError,OverflowError,OSError): return '—'


def money(n): return f'{n:,}'.replace(',',' ')


def shop_amount(row):
    value=row.get('charged')
    if type(value) is not int or value>0: return 'Списание не подтверждено'
    rep=row.get('charged_rep')
    rep_text=f' ・ {rep} REP' if isinstance(rep,str) and rep.isascii() and rep.isdigit() and len(rep)<=10 else ' ・ REP : нет данных'
    return f'Списано : {money(-value)} монет'+rep_text
