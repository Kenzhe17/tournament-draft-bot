"""asyncpg repository; transitions + audit in one DB transaction."""
class TicketStore:
    def __init__(self, pool): self.pool = pool
    async def reserve(self, guild, owner, reason):
        async with self.pool.acquire() as c, c.transaction():
            row = await c.fetchrow("""INSERT INTO social_tickets(guild_id,owner_id,reason,state)
            VALUES($1,$2,$3,'creating') ON CONFLICT (guild_id,owner_id) WHERE state <> 'closed' DO NOTHING RETURNING *""",guild,owner,reason)
            if row: await self._audit(c,row['id'],owner,'reserve')
            return row
    async def by_channel(self, guild, channel):
        return await self.pool.fetchrow('SELECT * FROM social_tickets WHERE guild_id=$1 AND channel_id=$2',guild,channel)
    async def active(self, guild, owner):
        return await self.pool.fetchrow("SELECT * FROM social_tickets WHERE guild_id=$1 AND owner_id=$2 AND state <> 'closed'",guild,owner)
    async def _audit(self,c,id,actor,action):
        await c.execute('INSERT INTO social_ticket_events(ticket_id,actor_id,action) VALUES($1,$2,$3)',id,actor,action)
    async def transition(self, row, actor, old, new, **updates):
        # No arbitrary SQL identifiers from interaction inputs.
        allowed={'channel_id','control_message_id','claimed_by','close_reason','closed_by','transcript_message_id'}
        if set(updates)-allowed: raise ValueError('invalid update')
        transitions={('creating','open'),('creating','review'),('open','closing'),('closing','closed'),('closing','review'),('closed','reopening'),('reopening','open'),('reopening','review')}
        if (old,new) not in transitions: raise ValueError('invalid transition')
        vals=[row['id'],row['guild_id'],old,new]; cols=['state=$4','updated_at=now()']
        for k,v in updates.items():
            vals.append(v);cols.append(f'{k}=${len(vals)}')
        async with self.pool.acquire() as c,c.transaction():
            r=await c.fetchrow('UPDATE social_tickets SET '+','.join(cols)+' WHERE id=$1 AND guild_id=$2 AND state=$3 RETURNING *',*vals)
            if r: await self._audit(c,r['id'],actor,new)
            return r
    async def claim(self,row,actor,release=False):
        async with self.pool.acquire() as c,c.transaction():
            # Compare-and-set prevents two concurrent claims or stale unclaim.
            r=await c.fetchrow("UPDATE social_tickets SET claimed_by=$3,updated_at=now() WHERE id=$1 AND guild_id=$2 AND state='open' AND claimed_by IS NOT DISTINCT FROM $4::bigint RETURNING *",row['id'],row['guild_id'],None if release else actor,row['claimed_by'])
            if r: await self._audit(c,r['id'],actor,'unclaim' if release else 'claim')
            return r
