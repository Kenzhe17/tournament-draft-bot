"""Process-local cache primitives; no persistence or Discord mutations."""
from __future__ import annotations

import asyncio
import hashlib
import json
import weakref
from collections import OrderedDict


class LiveLocks:
    """Strong references are held by callers/waiters, never evict a live lock.

    Only use on the bot's event loop (same contract as asyncio.Lock).
    """
    def __init__(self):
        self._locks = weakref.WeakValueDictionary()

    def get(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def __len__(self):
        return len(self._locks)

    def clear(self):
        self._locks.clear()


class LRU(OrderedDict):
    def __init__(self, maxsize: int):
        if maxsize <= 0:
            raise ValueError('maxsize must be positive')
        super().__init__()
        self.maxsize = maxsize

    def get(self, key, default=None):
        if key not in self:
            return default
        self.move_to_end(key)
        return super().__getitem__(key)

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.move_to_end(key)
        while len(self) > self.maxsize:
            self.popitem(last=False)


def message_signature(embed, view) -> str:
    """Hash actual serialized components, including select options/media.

    Unsupported serializer -> no dedup, never suppress a necessary edit.
    """
    try:
        payload = [
            embed.to_dict(),
            getattr(embed, "_top_media", None),
            view.to_components() if view is not None else None,
        ]
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False)
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()
    except Exception:
        return ''


def fingerprint_hit(cache, key, fp, now, ttl) -> bool:
    if not fp:
        return False
    row = cache.get(key)
    if row is None or row.get('fp') != fp:
        return False
    age = now - row.get('ts', 0.0)
    return 0 <= age < ttl


def betting_close_key(guild_id, tournament):
    # Also distinguish new rounds of the same phase.
    return (guild_id, str(tournament.id), tournament.betting_phase,
            tournament.betting_phase_start_time, tournament.message_id)
