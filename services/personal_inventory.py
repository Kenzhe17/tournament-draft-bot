"""Read-only collection model. Hiding a live product is not retirement."""
from dataclasses import dataclass

RETIRED_CATEGORIES = frozenset({'frames','bundles','pets','wardrobe','eggs'})
RETIRED_TYPES = frozenset({'pet','egg','wardrobe','pet_safe','bundle'})
FILTERS = ('all','icon','tag','color','role','service','archive')

@dataclass(frozen=True)
class Entry:
    item_id: str
    name: str
    kind: str
    equipped: bool
    archived: bool
    hidden: bool


def is_retired(item):
    return (item is None or item.category in RETIRED_CATEGORIES
            or item.item_type in RETIRED_TYPES or bool(item.bundle)
            or getattr(item.cosmetic_type,'value',item.cosmetic_type)=='frame')


def collect(owned, lookup):
    entries = {}
    for cos in owned:
        key = str(cos.item_id)
        item = lookup(key)
        archived = is_retired(item)
        kind = ('archive' if archived else 'service' if item.item_type=='service'
                else ('color' if item.category=='color_roles' else 'role')
                if item.item_type=='role' else getattr(item.cosmetic_type,'value',item.cosmetic_type))
        entries[key] = Entry(key, str(item.name if item else key), kind,
                             bool(cos.equipped), archived, bool(item and not item.is_active))
    return sorted(entries.values(), key=lambda e:(e.archived, not e.equipped,e.name.casefold(),e.item_id))


def page_of(entries, kind='all', page=0, size=10):
    if kind not in FILTERS: kind='all'
    if not 1<=size<=25: raise ValueError('page size')
    rows=[e for e in entries if kind=='all' or e.kind==kind]
    pages=max(1,(len(rows)+size-1)//size)
    page=max(0,min(page,pages-1))
    return rows[page*size:(page+1)*size], page,pages,len(rows)
