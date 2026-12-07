"""Free cosmetic gifting, single writer JSON only. No balance mutations.

The current InventoryStore writes a whole JSON document synchronously.
Do not enable this feature with concurrent external inventory writers.
"""
from dataclasses import replace
import logging
import os
from services.personal_inventory import is_retired

log = logging.getLogger(__name__)


def enabled():
    return os.getenv('RIZ3_ITEM_GIFTS_SINGLE_WRITER') == '1'


def giftable(item):
    return bool(item is not None and not is_retired(item)
                and item.is_active and item.is_sellable
                and item.item_type == 'cosmetic'
                and item.category in ('icons', 'tags')
                and getattr(item.cosmetic_type, 'value', item.cosmetic_type)
                == {'icons':'icon', 'tags':'tag'}[item.category]
                and not item.role_id)


def eligibility(owned, item):
    return giftable(item) and sum(c.item_id == item.id for c in owned) == 1 and any(
        c.item_id == item.id and not c.equipped for c in owned)


def transfer(store, lookup, gid, sender, receiver, item_id):
    """One save; no awaits between revalidation and commit. Never use legacy transfer.

    Call only after validating Discord membership. Return outcome, never retry
    automatically on an ambiguous I/O error. Existing file format unchanged.
    """
    if not enabled(): return 'disabled'
    if any(type(v) is not int or v <= 0 for v in (gid,sender,receiver)) or sender==receiver:
        return 'invalid'
    store._refresh_if_changed()
    item=lookup(item_id)
    if not giftable(item): return 'unavailable'
    a,b=store._get_key(gid,sender),store._get_key(gid,receiver)
    old=store._inventory
    left,right=old.get(a,[]),old.get(b,[])
    found=[c for c in left if c.item_id==item_id]
    if len(found)!=1: return 'not_owned'
    c=found[0]
    if c.equipped: return 'equipped'
    if any(x.guild_id!=gid or x.user_id!=sender for x in left) or any(x.guild_id!=gid or x.user_id!=receiver for x in right):
        return 'invalid'
    if any(x.item_id==item_id for x in right): return 'duplicate'
    new=dict(old)
    new[a]=[x for x in left if x.item_id!=item_id]
    new[b]=[*right,replace(c,user_id=receiver,equipped=False)]
    store._inventory=new
    try:
        store.save()
    except Exception:
        store._inventory=old
        # Force a reread on next operation, including after an uncertain commit.
        store._mtime=object()
        log.exception('Gift snapshot write failed; outcome requires verification')
        return 'unknown'
    return 'done'


class Confirmation:
    """Consume once before the first await; process-local, view-bound."""
    def __init__(self): self.used=False
    def take(self):
        if self.used: return False
        self.used=True
        return True


def service_supported(item):
    return bool(item and item.is_active and item.id=='nickname_change'
                and item.category=='services' and item.item_type=='service')


def service_price_matches(item, price):
    return service_supported(item) and type(price) is int and price==item.price and price>=0
