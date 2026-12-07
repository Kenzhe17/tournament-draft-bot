"""Control Center write policy; does not change runtime values or defaults."""
VERIFIED = frozenset({'feature.welcome_enabled', 'feature.coin_drop_enabled'})
RETIRED = frozenset({'feature.matchmaking_enabled', 'feature.ocr_enabled', 'feature.pet_enabled'})
PROTECTED_EVENTS = frozenset({'events.reward_weights', 'events.type_weights', 'events.item_exclude_categories', 'events.item_dup_compensation_coins', 'events.growing_burn_min_seconds', 'events.growing_burn_max_seconds'})


def state(d):
    key = d.key
    if key in RETIRED or d.module == 'matchmaking':
        return 'retired'
    if (d.module in {'elo', 'rating', 'economy', 'reputation'} or key == 'feature.betting_odds_enabled'
            or key in PROTECTED_EVENTS or key.startswith(('events.coins_', 'events.xp_', 'events.rep_'))
            or key.endswith('_weights')):
        return 'protected'
    if d.module == 'feature' and key not in VERIFIED:
        return 'pending'
    if d.consumers_pending:
        return 'pending'
    if not d.runtime_editable:
        return 'code_managed'
    return 'connected' if key in VERIFIED else 'existing'


def editable(d):
    return state(d) in {'connected', 'existing'}


def normalize_version(version):
    # API uses 0 for missing rows; store CAS uses -1.
    return -1 if version == 0 else version
