"""Fail-closed validation of a public message binding, independent of RBAC.
A successful check is not a distributed lock: domain writes must retain CAS.
"""
from __future__ import annotations
import os
from storage import ui_bindings_store as store


def pilot_enabled():
    return os.getenv('R5_ACCESS_BINDING_GUARD', '').strip().lower() in {'1','true','yes','on'}

async def is_current(interaction, slot, *, generation=None):
    try:
        gid = interaction.guild_id
        cid = interaction.channel_id
        mid = interaction.message.id
        if interaction.guild.id != gid:
            return False
        if any(type(v) is not int or v <= 0 for v in (gid,cid,mid)):
            return False
        if generation is not None and (type(generation) is not int or generation <= 0):
            return False
        b = await store.get(gid, slot)
        return bool(b and b.active and b.guild_id == gid and b.slot == slot
                    and b.channel_id == cid and b.message_id == mid
                    and (generation is None or b.generation == generation))
    except Exception:
        return False
