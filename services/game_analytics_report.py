"""Read-only game cash flows and conservative verified settlement-cohort RTP.

Called inside existing Economy Center repeatable-read snapshot. No game writes.
"""
from datetime import timedelta

SOURCES = {
    'blackjack_store.debit': 'blackjack',
    'blackjack_store.credit': 'blackjack',
    'services.game_sessions': 'minigame_sessions',
    'services.game_sessions.settle': 'minigame_sessions',
    'services.game_sessions.bet': 'minigame_sessions',
    'services.economy_bridge.escrow': 'arcade',
    'services.economy_bridge.settle': 'arcade',
    'services.economy_bridge.refund': 'arcade',
    'services.economy_bridge.claim_pending': 'arcade',
    'storage.bet_store.settle': 'tournament_betting',
}

CASH_SQL = '''
SELECT source, op_type,
       COALESCE(SUM(amount) FILTER (WHERE amount>0),0) AS credits,
       COALESCE(-SUM(amount) FILTER (WHERE amount<0),0) AS debits,
       COUNT(*) AS entries
FROM economy_ledger
WHERE guild_id=$1 AND created_at >= $2 AND created_at < $3
  AND ($4::bigint IS NULL OR entry_id>$4)
  AND NOT (guild_id=ANY($5::bigint[])) AND currency='coins'
  AND account='wallet' AND op_type IN ('wager','payout','refund')
GROUP BY source, op_type
'''

# Exact operation IDs are globally unique. All joins additionally check guild/user,
# currency, type and source. A missing positive payout is NOT treated as zero
# unless the terminal record confirms zero. No inference from nominal winnings.
MINI_SQL = '''
WITH cohort AS (
 SELECT s.game_id, (GREATEST(s.player1_bet,0)::bigint + GREATEST(COALESCE(s.player2_bet,0),0)::bigint) AS stake, s.settled_amount AS paid,
        (s.player2_id IS NULL AND s.payout_processed IS TRUE
         AND s.committed_at IS NOT NULL AND s.debit_op_id = 'mgdebit:'||s.session_id
         AND s.settle_op_id = 'mgsettle:'||s.session_id
         AND s.ended_reason IS NOT NULL
         AND s.ended_reason NOT LIKE '%refund%'
         AND s.ended_reason NOT LIKE '%cancel%'
         AND w.amount = -s.player1_bet AND w.entity_id=s.session_id
         AND w.guild_id=s.guild_id AND w.user_id=s.player1_id AND w.account='wallet' AND w.currency='coins'
         AND w.source='services.game_sessions' AND w.op_type='wager'
         AND w.entry_id>$4
         AND ((s.settled_amount=0 AND p.entry_id IS NULL AND s.winner_id IS NULL)
              OR (s.settled_amount>0 AND s.winner_id=s.player1_id
                  AND p.amount=s.settled_amount AND p.op_type='payout'
                  AND p.guild_id=s.guild_id AND p.user_id=s.player1_id AND p.account='wallet' AND p.currency='coins'
                  AND p.source='services.game_sessions' AND p.entity_id=s.settle_op_id
                  AND p.entry_id>$4))) AS verified,
        ((p.op_type='refund' AND p.guild_id=s.guild_id AND p.user_id=s.player1_id
          AND p.account='wallet' AND p.currency='coins' AND p.source='services.game_sessions') OR s.ended_reason LIKE '%refund%'
           OR s.ended_reason LIKE '%cancel%') AS refunded
 FROM minigame_sessions s
 LEFT JOIN economy_ledger w ON w.operation_id=s.debit_op_id
 LEFT JOIN economy_ledger p ON p.operation_id=s.settle_op_id
 WHERE s.guild_id=$1 AND NOT (s.guild_id=ANY($5::bigint[]))
   AND s.status='completed' AND s.completed_at >= ($2::timestamptz AT TIME ZONE 'UTC')
   AND s.completed_at < ($3::timestamptz AT TIME ZONE 'UTC')
)
SELECT game_id, COUNT(*) AS terminal,
 COUNT(*) FILTER (WHERE stake>0 AND refunded IS TRUE) AS refunded,
 COUNT(*) FILTER (WHERE stake>0 AND refunded IS NOT TRUE) AS paid_candidates,
 COUNT(*) FILTER (WHERE stake>0 AND refunded IS NOT TRUE AND verified IS TRUE) AS verified,
 COALESCE(SUM(stake) FILTER (WHERE stake>0 AND refunded IS NOT TRUE AND verified IS TRUE),0) AS stakes,
 COALESCE(SUM(paid) FILTER (WHERE stake>0 AND refunded IS NOT TRUE AND verified IS TRUE),0) AS payouts
FROM cohort GROUP BY game_id ORDER BY game_id
'''
BJ_SQL = '''
WITH cohort AS (
 SELECT b.stake, b.status, l.amount AS paid,
        (b.status='settled' AND l.amount>=0
         AND w.amount=-b.stake AND w.op_type='wager'
         AND w.guild_id=b.guild_id AND w.user_id=b.user_id AND w.account='wallet' AND w.currency='coins'
         AND w.source='blackjack_store.debit' AND w.entity_id=b.round_id
         AND w.entry_id>$4
         AND ((l.amount=0 AND p.entry_id IS NULL)
             OR (l.amount>0 AND p.amount=l.amount AND p.op_type='payout'
               AND p.guild_id=b.guild_id AND p.user_id=b.user_id AND p.account='wallet' AND p.currency='coins'
               AND p.source='blackjack_store.credit'
               AND p.entity_id='bj:'||b.round_id||':payout' AND p.entry_id>$4))) AS verified
 FROM blackjack_rounds b
 LEFT JOIN blackjack_ledger l ON l.round_id=b.round_id AND l.op='payout'
 LEFT JOIN economy_ledger w ON w.operation_id='bj:'||b.round_id||':stake'
 LEFT JOIN economy_ledger p ON p.operation_id='bj:'||b.round_id||':payout:credit'
 WHERE b.guild_id=$1 AND NOT (b.guild_id=ANY($5::bigint[]))
   AND b.status IN ('settled','refunded') AND b.settled_at >= $2 AND b.settled_at < $3
)
SELECT 'blackjack' AS game_id, COUNT(*) AS terminal,
 COUNT(*) FILTER (WHERE stake>0 AND status='refunded') AS refunded,
 COUNT(*) FILTER (WHERE stake>0 AND status='settled') AS paid_candidates,
 COUNT(*) FILTER (WHERE stake>0 AND verified IS TRUE) AS verified,
 COALESCE(SUM(stake) FILTER (WHERE stake>0 AND verified IS TRUE),0) AS stakes,
 COALESCE(SUM(paid) FILTER (WHERE stake>0 AND verified IS TRUE),0) AS payouts
FROM cohort HAVING COUNT(*)>0
'''


def cash_totals(rows):
    groups = {}
    for row in rows:
        group = SOURCES.get(row['source'], 'unclassified')
        g = groups.setdefault(group, dict(group=group, stakes=0, payouts=0,
            refunds=0, other_net=0, entries=0))
        credit, debit = int(row['credits']), int(row['debits'])
        op = row['op_type']
        if op == 'wager':
            g['stakes'] += debit; g['other_net'] += credit
        elif op == 'payout':
            g['payouts'] += credit; g['other_net'] -= debit
        elif op == 'refund':
            g['refunds'] += credit; g['other_net'] -= debit
        else:
            g['other_net'] += credit-debit
        g['entries'] += int(row['entries'])
    for g in groups.values():
        g['wallet_net'] = g['payouts']+g['refunds']-g['stakes']+g['other_net']
    return sorted(groups.values(), key=lambda g: g['group'])


def cohort_row(row, *, coverage):
    out = {k: int(row[k]) for k in ('terminal','refunded','paid_candidates','verified','stakes','payouts')}
    out['game_id'] = str(row['game_id'])
    out['rtp_percent'] = None
    out['verified_net_to_players'] = out['payouts']-out['stakes']
    if not coverage:
        out['rtp_reason'] = 'incomplete_ledger_window'
    elif not out['paid_candidates']:
        out['rtp_reason'] = 'no_verified_paid_stakes'
    elif out['verified'] != out['paid_candidates'] or not out['stakes']:
        out['rtp_reason'] = 'unverified_rounds'
    else:
        out['rtp_percent'] = round(100*out['payouts']/out['stakes'], 4)
        out['rtp_reason'] = None
    return out


async def game_report(conn, *, guild_id, since, days, baseline, integrity_counts, excluded):
    from datetime import datetime
    until = since + timedelta(days=days)
    cutoff = baseline['cutoff_entry_id'] if baseline else None
    coverage = bool(baseline and datetime.fromisoformat(baseline['epoch_created_at']) <= since
                    and integrity_counts and not any(any(v.values()) for v in integrity_counts.values()))
    try:
        async with conn.transaction():
            rows = await conn.fetch(CASH_SQL, guild_id, since, until, cutoff, list(excluded), timeout=10)
        cash_status = 'available'
    except Exception:
        rows = []
        cash_status = 'unavailable'
    # Distinguish absent tables/columns from empty results. No schema writes.
    sources = []
    cohorts = []
    for name, sql, required in (
        ('minigames', MINI_SQL, ['debit_op_id','settle_op_id','settled_amount','committed_at','ended_reason']),
        ('blackjack', BJ_SQL, []),
    ):
        try:
            async with conn.transaction():
                if name == 'minigames':
                    ok = await conn.fetchval("""SELECT COUNT(*)=$1 FROM information_schema.columns
                         WHERE table_schema=current_schema() AND table_name='minigame_sessions'
                           AND column_name=ANY($2::text[])""", len(required), required, timeout=5)
                else:
                    ok = await conn.fetchval("SELECT to_regclass('blackjack_rounds') IS NOT NULL AND to_regclass('blackjack_ledger') IS NOT NULL", timeout=5)
                if not ok:
                    sources.append({'source': name, 'status': 'unavailable'}); continue
                result = await conn.fetch(sql, guild_id, since, until, cutoff if cutoff is not None else -1, list(excluded), timeout=10)
        except Exception:
            sources.append({'source': name, 'status': 'unavailable'}); continue
        sources.append({'source': name, 'status': 'available'})
        cohorts.extend({'source': name, **cohort_row(r, coverage=coverage)} for r in result)
    return {'from': since.isoformat(), 'to': until.isoformat(),
            'coverage': 'post_cutover_consistent' if coverage else 'partial_or_unverified',
            'cash_status': cash_status, 'cash_flows': cash_totals(rows),
            'cohorts': sorted(cohorts, key=lambda r: (-r['terminal'], r['source'], r['game_id'])),
            'sources': sources,
            'rtp_definition': 'actual gross payout / actual debit, verified completed paid cohort only'}
