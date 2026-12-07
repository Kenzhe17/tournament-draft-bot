"""Read-only monetary flow report, called within existing analytics snapshot."""
from datetime import datetime, timedelta

FLOW_TYPES = {
    'emission': ('mint', 'grant'),
    'destruction': ('burn', 'decay', 'fee'),
    'games': ('wager', 'payout', 'refund'),
    'transfers': ('transfer',),
    'bank_movements': ('deposit', 'withdraw'),
    'adjustments': ('adjust', 'reset'),
}


def summarize(rows):
    totals = {k: {'credits': 0, 'debits': 0, 'entries': 0, 'net': 0} for k in (*FLOW_TYPES, 'other')}
    lookup = {op: group for group, ops in FLOW_TYPES.items() for op in ops}
    for row in rows:
        if row['op_type'] == 'opening':
            continue
        t = totals[lookup.get(row['op_type'], 'other')]
        for k in ('credits', 'debits', 'entries'):
            t[k] += int(row[k] or 0)
        t['net'] = t['credits'] - t['debits']
    return totals


def growth(*, baseline, since, pre_net, totals, circulating, integrity_counts):
    """Report supply growth only when baseline predates whole window and reconciles."""
    if baseline is None:
        return {'percent': None, 'reason': 'no_baseline'}
    if datetime.fromisoformat(baseline['epoch_created_at']) > since:
        return {'percent': None, 'reason': 'partial_window'}
    if not integrity_counts or any(any(v.values()) for v in integrity_counts.values()):
        return {'percent': None, 'reason': 'integrity_gaps'}
    opening = int(baseline['supply']) + int(pre_net)
    change = sum(t['net'] for t in totals.values())
    if opening + change != circulating:
        return {'percent': None, 'reason': 'supply_mismatch'}
    if opening <= 0:
        return {'percent': None, 'reason': 'nonpositive_opening'}
    return {'percent': round(change / opening * 100, 4), 'reason': None,
            'opening': opening, 'closing': circulating, 'change': change}


async def flow_report(conn, *, guild_id, since, days, baseline, circulating, integrity_counts, excluded):
    until = since + timedelta(days=days)
    cutoff = baseline['cutoff_entry_id'] if baseline else None
    # Only actual signed changes to recorded coin accounts. No opening snapshots.
    rows = await conn.fetch('''
        SELECT op_type, COALESCE(SUM(amount) FILTER (WHERE amount>0),0) AS credits,
               COALESCE(-SUM(amount) FILTER (WHERE amount<0),0) AS debits,
               COUNT(*) AS entries
        FROM economy_ledger
        WHERE guild_id=$1 AND created_at >= $2 AND created_at < $3
          AND ($4::bigint IS NULL OR entry_id>$4)
          AND NOT (guild_id=ANY($5::bigint[])) AND currency='coins'
          AND account IN ('wallet','bank') AND op_type<>'opening'
        GROUP BY op_type ORDER BY op_type
    ''', guild_id, since, until, cutoff, list(excluded))
    totals = summarize(rows)
    pre_net = 0
    if baseline is not None and datetime.fromisoformat(baseline['epoch_created_at']) <= since:
        pre_net = await conn.fetchval('''
            SELECT COALESCE(SUM(amount),0) FROM economy_ledger
            WHERE guild_id=$1 AND entry_id>$2 AND created_at<$3
              AND NOT (guild_id=ANY($4::bigint[])) AND currency='coins'
              AND account IN ('wallet','bank') AND op_type<>'opening'
        ''', guild_id, cutoff, since, list(excluded))
    distribution = await conn.fetch('''
        WITH accounts AS (
            SELECT user_id, balance::bigint AS amount FROM user_balance WHERE guild_id=$1
            UNION ALL
            SELECT user_id, bank_balance::bigint AS amount FROM user_bank WHERE guild_id=$1
        ), players AS (SELECT user_id, SUM(amount) AS total FROM accounts GROUP BY user_id),
        bands AS (SELECT CASE WHEN total<0 THEN 0 WHEN total=0 THEN 1
            WHEN total<1000 THEN 2 WHEN total<10000 THEN 3
            WHEN total<100000 THEN 4 ELSE 5 END AS band, total FROM players)
        SELECT band, COUNT(*) AS players, SUM(total) AS coins FROM bands
        WHERE NOT ($1=ANY($2::bigint[])) GROUP BY band ORDER BY band
    ''', guild_id, list(excluded))
    bands = [{'band': k, 'players': 0, 'coins': 0} for k in range(6)]
    for row in distribution:
        bands[int(row['band'])] = {k: int(row[k]) for k in ('band','players','coins')}
    partial = baseline is None or datetime.fromisoformat(baseline['epoch_created_at']) > since
    return {'from': since.isoformat(), 'to': until.isoformat(),
            'coverage': 'journal_only' if baseline is None else ('partial_window' if partial else 'post_cutover'),
            'baseline_at': baseline['epoch_created_at'] if baseline else None,
            'flows': totals, 'distribution': bands,
            'outgoing_transfers': totals['transfers']['debits'],
            'net_account_change': sum(t['net'] for t in totals.values()),
            'supply_growth': growth(baseline=baseline, since=since, pre_net=pre_net,
                                   totals=totals, circulating=circulating, integrity_counts=integrity_counts),
            'price_inflation': None}
