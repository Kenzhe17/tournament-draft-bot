"""Read-only cohort report. Never infer actual charges from catalogue prices.

The cohort is operations created in [since, until), observed at snapshot time;
refunds and rewards are linked to these operations, not a cash-flow time series.
"""
from datetime import timedelta

SQL = '''
WITH cohort AS (
 SELECT o.*, (c.entry_id IS NOT NULL AND c.amount=-o.price AND o.price>=0
   AND c.guild_id=o.guild_id AND c.user_id=o.user_id AND c.currency='coins'
   AND c.account='wallet' AND c.source='shop_purchase_ops_store.charge'
   AND c.op_type='adjust' AND c.entity_id=o.op_id
   AND ($4::bigint IS NULL OR c.entry_id>$4)) AS verified,
   CASE WHEN jsonb_typeof(c.metadata->'rep_amount')='number'
     AND c.metadata->>'rep_amount' ~ '^[0-9]{1,10}$'
     THEN (c.metadata->>'rep_amount')::bigint END AS rep_charged,
   CASE WHEN o.payload->'case_reward'->>'kind' IN ('coins','item','nothing')
     THEN o.payload->'case_reward'->>'kind' ELSE 'unknown' END AS reward_kind
 FROM shop_operations o
 LEFT JOIN economy_ledger c ON c.operation_id='shopcharge:'||o.op_id
 WHERE o.guild_id=$1 AND o.created_at >= $2 AND o.created_at < $3
   AND NOT (o.guild_id=ANY($5::bigint[])) AND o.kind IN ('purchase','case')
), linked AS (
 SELECT o.*, COALESCE(r.coins,0) AS refunded_coins,
   COALESCE(rr.amount,0) AS refunded_rep,
   COALESCE(g.coins,0) AS case_coins, COALESCE(g.n,0) AS reward_grants
 FROM cohort o
 LEFT JOIN LATERAL (
   SELECT SUM(m.amount) AS coins FROM match_coin_grants m
   WHERE m.guild_id=o.guild_id AND m.user_id=o.user_id AND m.amount>=0
   AND m.match_id IN (
     SELECT 'shopref:'||o.op_id UNION ALL
     SELECT 'shoprefp:'||o.op_id||':'||n::text FROM generate_series(1,10) n)
 ) r ON true
 LEFT JOIN rep_balance_grants rr ON rr.grant_key='shoprefrep:'||o.op_id
   AND rr.guild_id=o.guild_id AND rr.user_id=o.user_id AND rr.amount>=0
 LEFT JOIN LATERAL (
   SELECT SUM(m.amount) AS coins, COUNT(*) AS n FROM match_coin_grants m
   WHERE m.guild_id=o.guild_id AND m.user_id=o.user_id AND m.amount>=0
   AND m.match_id=ANY(ARRAY['caseop:'||o.op_id,'caseop:'||o.op_id||':fb','caseop:'||o.op_id||':dup'])
 ) g ON o.kind='case'
)
SELECT kind,item_id,COUNT(*) AS attempts,
 COUNT(*) FILTER (WHERE status='done') AS completed,
 COUNT(DISTINCT user_id) FILTER (WHERE status='done') AS buyers,
 COUNT(*) FILTER (WHERE status IN ('reserved','charged','unknown')) AS pending,
 COUNT(*) FILTER (WHERE status='refunded') AS refunded,
 COUNT(*) FILTER (WHERE status='failed') AS failed,
 COUNT(*) FILTER (WHERE verified IS TRUE) AS verified_charges,
 COUNT(*) FILTER (WHERE status='done' AND verified IS NOT TRUE) AS unverified_completed,
 COUNT(*) FILTER (WHERE verified IS TRUE AND rep_charged IS NULL) AS missing_rep,
 COALESCE(SUM(price) FILTER (WHERE verified IS TRUE),0) AS charged_coins,
 COALESCE(SUM(price) FILTER (WHERE verified IS TRUE AND status='done'),0) AS completed_coins,
 COALESCE(SUM(rep_charged) FILTER (WHERE verified IS TRUE),0) AS charged_rep,
 COALESCE(SUM(refunded_coins),0) AS linked_refund_coins,
 COALESCE(SUM(refunded_rep),0) AS linked_refund_rep,
 COALESCE(SUM(refunded_coins) FILTER (WHERE verified IS TRUE),0) AS verified_refund_coins,
 COUNT(*) FILTER (WHERE verified IS NOT TRUE AND (refunded_coins>0 OR refunded_rep>0)) AS unmatched_refunds,
 COUNT(*) FILTER (WHERE verified IS TRUE AND refunded_coins>price) AS excess_refunds,
 COUNT(*) FILTER (WHERE kind='case' AND status='done' AND reward_kind='coins') AS coin_outcomes,
 COUNT(*) FILTER (WHERE kind='case' AND status='done' AND reward_kind='item') AS item_outcomes,
 COUNT(*) FILTER (WHERE kind='case' AND status='done' AND reward_kind='nothing') AS nothing_outcomes,
 COUNT(*) FILTER (WHERE kind='case' AND status='done' AND reward_kind='unknown') AS unknown_outcomes,
 COUNT(*) FILTER (WHERE kind='case' AND status='done' AND reward_kind='coins' AND reward_grants=0) AS missing_reward_grants,
 COALESCE(SUM(case_coins) FILTER (WHERE kind='case' AND status='done'),0) AS linked_case_coins
FROM linked GROUP BY kind,item_id ORDER BY kind,item_id
'''
FIELDS = ('attempts','completed','pending','refunded','failed','verified_charges',
 'unverified_completed','missing_rep','charged_coins','completed_coins','charged_rep',
 'linked_refund_coins','linked_refund_rep','verified_refund_coins','unmatched_refunds',
 'excess_refunds','coin_outcomes','item_outcomes','nothing_outcomes','unknown_outcomes',
 'missing_reward_grants','linked_case_coins')


def summarize(rows):
    items=[]
    for row in rows:
        r={k:int(row[k] or 0) for k in FIELDS}
        r.update(kind=row['kind'],item_id=row['item_id'],buyers=int(row['buyers']))
        # Cohort residual, not profit: rewards, pending obligations and nonlinked flows differ.
        r['verified_charge_less_refunds']=r['charged_coins']-r['verified_refund_coins']
        r['rep_charge_complete']=r['missing_rep']==0 and r['unverified_completed']==0
        items.append(r)
    totals={k:sum(r[k] for r in items) for k in FIELDS}
    totals['verified_charge_less_refunds']=totals['charged_coins']-totals['verified_refund_coins']
    totals['rep_charge_complete']=totals['missing_rep']==0 and totals['unverified_completed']==0
    by_kind={kind:{k:sum(r[k] for r in items if r['kind']==kind) for k in FIELDS}
             for kind in ('purchase','case')}
    ranked={kind:sorted((r for r in items if r['kind']==kind),
                        key=lambda r:(-r['completed'],r['item_id']))[:30]
            for kind in by_kind}
    return {'totals':totals,'by_kind':by_kind,'items':ranked,
            'distinct_item_counts':{kind:sum(r['kind']==kind for r in items) for kind in by_kind}}


async def shop_report(conn, *, guild_id, since, days, baseline, excluded):
    until=since+timedelta(days=days)
    out={'window_start':since.isoformat(),'window_end':until.isoformat(),
         'basis':'operation_created_cohort','scope':'post_cutover_charges' if baseline else 'journaled_charges_no_baseline',
         'coverage_note':'Only linked PostgreSQL records; historical JSON and unlinked rewards excluded.'}
    if not guild_id or guild_id in excluded:
        return out|{'status':'unavailable','reason':'excluded_guild'}
    try:
        # Savepoint prevents a missing schema or timeout breaking the existing analytics report.
        async with conn.transaction():
            rows=await conn.fetch(SQL,guild_id,since,until,
                baseline['cutoff_entry_id'] if baseline else None,list(excluded),timeout=8)
    except Exception:
        return out|{'status':'unavailable','reason':'query_failed'}
    return out|{'status':'available'}|summarize(rows)
