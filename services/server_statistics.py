"""Read-only, guild-scoped server statistics. No personal data in output."""
from __future__ import annotations
import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Almaty')
LIVE_KEYS = ('members_total', 'human_members', 'bot_members', 'boosters',
             'boost_count', 'voice_connected', 'voice_occupied_channels')


def count(v):
    return v if type(v) is int and v >= 0 else None


def live_snapshot(guild, *, ready, voice_intent):
    out = dict.fromkeys(LIVE_KEYS)
    if not ready or getattr(guild, 'unavailable', False):
        return out
    total = count(getattr(guild, 'member_count', None))
    out['members_total'] = total
    out['boost_count'] = count(getattr(guild, 'premium_subscription_count', None))
    members = getattr(guild, 'members', None)
    if (getattr(guild, 'chunked', False) and members is not None
            and total is not None and len(members) == total):
        bots = sum(bool(m.bot) for m in members)
        out.update(bot_members=bots, human_members=total-bots,
                   boosters=sum(m.premium_since is not None for m in members))
    if voice_intent:
        channels = list(guild.voice_channels) + list(guild.stage_channels)
        ids = set()
        occupied = 0
        for channel in channels:
            users = set(channel.voice_states)
            ids.update(users)
            occupied += bool(users)
        out.update(voice_connected=len(ids), voice_occupied_channels=occupied)
    return out


def snapshot_fields(row, gid, now):
    blank = dict.fromkeys(LIVE_KEYS + ('classic_active', 'br_active'))
    if not row:
        return {'status':'unknown', 'observed_at':None, 'values':blank}
    ts = row.get('last_seen')
    if not isinstance(ts, datetime) or ts.tzinfo is None:
        return {'status':'unknown', 'observed_at':None, 'values':blank}
    age = (now-ts).total_seconds()
    if age < -5 or age > 180:
        return {'status':'stale' if age > 180 else 'unknown', 'observed_at':ts.isoformat(), 'values':blank}
    extra = row.get('extra')
    extra = extra if isinstance(extra,dict) else {}
    guilds = extra.get('guilds')
    guild = guilds.get(str(gid)) if isinstance(guilds,dict) else None
    data = guild.get('server_statistics') if isinstance(guild,dict) else None
    if not isinstance(data,dict):
        return {'status':'unknown', 'observed_at':ts.isoformat(), 'values':blank}
    return {'status':'fresh', 'observed_at':ts.isoformat(),
            'values':{k:count(data.get(k)) for k in blank}}


def tournament_count(tournaments, gid, *, terminal):
    return sum(t.guild_id == gid and not t.is_test
               and getattr(t.phase, 'value', t.phase) not in terminal
               for t in tournaments)


def date_window(now):
    # Seven complete local calendar days, excludes current partial day.
    end = now.astimezone(TZ).date()
    start = end-timedelta(days=7)
    from datetime import time
    return start, end, datetime.combine(start,time.min,TZ), datetime.combine(end,time.min,TZ)


QUERIES = {
    'players': 'SELECT COUNT(*) FROM player_stats WHERE guild_id=$1',
    'teams': 'SELECT COUNT(*) FROM teams WHERE guild_id=$1',
    'team_members': 'SELECT COUNT(DISTINCT member_id) FROM teams CROSS JOIN LATERAL unnest(members) AS m(member_id) WHERE guild_id=$1',
    'rep_holders': 'SELECT COUNT(*) FROM player_stats WHERE guild_id=$1 AND reputation>0',
}
# Те же источники, что у рейтинговых карточек D8: сообщения —
# panel_message_daily, голос — banner_voice_daily. Отсутствие
# таблицы (старая БД) → None («нет данных»), не ноль.
WINDOW_QUERIES = {
    'messages_7d': 'SELECT COALESCE(SUM(count),0)::bigint FROM panel_message_daily WHERE guild_id=$1 AND day>=$2 AND day<$3',
    'voice_seconds_7d': 'SELECT COALESCE(SUM(seconds),0)::bigint FROM banner_voice_daily WHERE guild_id=$1 AND day>=$2 AND day<$3',
}
REP_SQL = '''SELECT (created_at AT TIME ZONE 'Asia/Almaty')::date AS day,
    SUM(amount) FILTER (WHERE amount > 0) AS earned
    FROM reputation_transactions WHERE guild_id=$1
    AND created_at >= $2 AND created_at < $3 GROUP BY 1 ORDER BY 1'''


async def _query(pool, sql, args, *, rows=False):
    async def run():
        async with pool.acquire() as conn:
            return await (conn.fetch(sql,*args) if rows else conn.fetchval(sql,*args))
    try:
        return await asyncio.wait_for(run(), timeout=2.0)
    except Exception:
        return None


def rep_series(rows,start,end):
    if rows is None:
        return None
    days = {start+timedelta(days=i):0 for i in range((end-start).days)}
    for row in rows:
        day = row['day']
        value = row['earned']
        if day not in days or (value is not None and count(value) is None):
            return None
        days[day] = value or 0
    return [{'day':d.isoformat(),'earned':v} for d,v in days.items()]


async def report(gid, *, now=None):
    if type(gid) is not int or gid <= 0:
        raise ValueError('guild required')
    now = now or datetime.now(timezone.utc)
    start,end,lo,hi = date_window(now)
    db = dict.fromkeys(QUERIES)
    window = {}
    rep = None
    snapshot = None
    try:
        from storage.db import get_pool
        pool = await asyncio.wait_for(get_pool(),timeout=2.0)
        # Fixed queries, one at a time; no unbounded fanout.
        for key,sql in QUERIES.items():
            db[key] = count(await _query(pool,sql,(gid,)))
        for key,sql in WINDOW_QUERIES.items():
            window[key] = count(await _query(pool,sql,(gid,start,end)))
        rep = rep_series(await _query(pool,REP_SQL,(gid,lo,hi),rows=True),start,end)
        rows = await _query(pool,"SELECT last_seen, extra FROM admin_service_status WHERE service='bot_state'",(),rows=True)
        if rows:
            snapshot = dict(rows[0])
            if isinstance(snapshot.get('extra'),str):
                import json
                snapshot['extra'] = json.loads(snapshot['extra'])
    except Exception:
        pass
    return {'guild_id':str(gid),'observed_at':now.isoformat(),
            'live':snapshot_fields(snapshot,gid,now),'database':db,
            'rep_daily':rep,'rep_window':{'from':start.isoformat(),'until_exclusive':end.isoformat(),'timezone':'Asia/Almaty'},
            'messages_7d':window.get('messages_7d'),'voice_seconds_7d':window.get('voice_seconds_7d'),'member_history':None}
