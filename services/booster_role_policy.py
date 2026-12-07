"""Pure authorization policy. Call inside the existing per-member lock.
No Discord mutations or cache fallback here. All arguments must originate from
fresh same-guild server data and owner-approved role configuration.
"""
BOOSTER_ROLE_ID = 1207709399016013887


def can_assign_booster_roles(*, member_role_ids, requested_role_ids, exclusive_role_ids, fresh_member, same_guild, bound_message, verified_config):
    if not all(x is True for x in (fresh_member,same_guild,bound_message,verified_config)):
        return False
    try:
        current, requested, exclusive = (tuple(x) for x in (member_role_ids, requested_role_ids, exclusive_role_ids))
        if any(type(x) is not int or x <= 0 for group in (current,requested,exclusive) for x in group):
            return False
        if not exclusive or BOOSTER_ROLE_ID in exclusive or BOOSTER_ROLE_ID not in current:
            return False
        return set(requested) <= set(exclusive) and len(requested)==len(set(requested))
    except (TypeError, ValueError):
        return False
