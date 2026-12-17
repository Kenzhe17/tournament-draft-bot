"""Authoritative UI binding registry. No JSON or cache authorization fallback.
Schema is installed explicitly before enabling consumers; no DDL on click.
"""
from __future__ import annotations
from dataclasses import dataclass
import re

DDL = '''CREATE TABLE IF NOT EXISTS ui_panel_bindings (
 guild_id BIGINT NOT NULL CHECK (guild_id > 0),
 slot TEXT NOT NULL CHECK (slot ~ '^[a-z][a-z0-9_.:-]{0,95}$'),
 channel_id BIGINT NOT NULL CHECK (channel_id > 0),
 message_id BIGINT NOT NULL CHECK (message_id > 0),
 generation BIGINT NOT NULL CHECK (generation > 0),
 active BOOLEAN NOT NULL DEFAULT TRUE,
 updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY (guild_id, slot)
);
CREATE UNIQUE INDEX IF NOT EXISTS ui_panel_bindings_active_message_idx
 ON ui_panel_bindings(guild_id, channel_id, message_id) WHERE active;'''

class BindingConflict(RuntimeError):
    pass

@dataclass(frozen=True)
class Binding:
    guild_id: int
    slot: str
    channel_id: int
    message_id: int
    generation: int
    active: bool

_COLUMNS = 'guild_id, slot, channel_id, message_id, generation, active'

def _id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError('invalid snowflake')
    return value

def _slot(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-z][a-z0-9_.:-]{0,95}', value):
        raise ValueError('invalid panel slot')
    return value

def _generation(value, *, zero=False):
    if type(value) is not int or not (0 if zero else 1) <= value < 2**63-1:
        raise ValueError('invalid generation')
    return value

async def _pool():
    from storage.db import get_pool
    return await get_pool()

def _binding(row):
    return Binding(**{k:row[k] for k in _COLUMNS.split(', ')}) if row is not None else None

async def install_schema():
    pool = await _pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(DDL)

async def get(guild_id: int, slot: str) -> Binding | None:
    _id(guild_id); _slot(slot)
    pool = await _pool()
    async with pool.acquire() as conn:
        return _binding(await conn.fetchrow(
            f'SELECT {_COLUMNS} FROM ui_panel_bindings WHERE guild_id=$1 AND slot=$2', guild_id, slot))

async def bind(guild_id: int, slot: str, channel_id: int, message_id: int, *, expected_generation: int) -> Binding:
    """CAS publish after verified Discord receipt; zero means never bound.
    A tombstone retains its generation and cannot be overwritten with zero.
    Rebinding even the same message advances generation deliberately.
    """
    _id(guild_id); _slot(slot); _id(channel_id); _id(message_id)
    _generation(expected_generation, zero=True)
    pool = await _pool()
    async with pool.acquire() as conn:
        if expected_generation == 0:
            row = await conn.fetchrow(f'''INSERT INTO ui_panel_bindings
                (guild_id, slot, channel_id, message_id, generation, active)
                VALUES ($1,$2,$3,$4,1,TRUE) ON CONFLICT (guild_id,slot) DO NOTHING
                RETURNING {_COLUMNS}''', guild_id, slot, channel_id, message_id)
        else:
            row = await conn.fetchrow(f'''UPDATE ui_panel_bindings SET channel_id=$3,
                message_id=$4, generation=generation+1, active=TRUE, updated_at=now()
                WHERE guild_id=$1 AND slot=$2 AND generation=$5 RETURNING {_COLUMNS}''',
                guild_id, slot, channel_id, message_id, expected_generation)
        if row is None:
            raise BindingConflict('stale binding generation')
        return _binding(row)

async def find_by_message(guild_id: int, channel_id: int,
                          message_id: int) -> Binding | None:
    """Активная привязка по точному сообщению (для persistent dispatch)."""
    _id(guild_id); _id(channel_id); _id(message_id)
    pool = await _pool()
    async with pool.acquire() as conn:
        return _binding(await conn.fetchrow(
            f'SELECT {_COLUMNS} FROM ui_panel_bindings'
            ' WHERE guild_id=$1 AND channel_id=$2 AND message_id=$3'
            ' AND active', guild_id, channel_id, message_id))


async def deactivate(guild_id: int, slot: str, *, expected_generation: int) -> Binding:
    _id(guild_id); _slot(slot); _generation(expected_generation)
    pool = await _pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(f'''UPDATE ui_panel_bindings SET active=FALSE,
            generation=generation+1, updated_at=now() WHERE guild_id=$1 AND slot=$2
            AND generation=$3 AND active RETURNING {_COLUMNS}''', guild_id, slot, expected_generation)
        if row is None:
            raise BindingConflict('stale or inactive binding')
        return _binding(row)
