"""R5.4: cheap validation; not a substitute for PostgreSQL transaction fencing."""
from dataclasses import dataclass
import json


def owns_card(interaction, guild_id, user_id):
    return (guild_id is not None and interaction.guild_id == guild_id
            and getattr(interaction.user, 'id', None) == user_id)


def purchase_quote(item, rep_price):
    if item is None:
        return None
    # Entire catalog record, not merely price: changed role/value/bundle
    # cannot be purchased using a prior confirmation.
    return json.dumps([item.to_dict(), int(rep_price)], sort_keys=True,
                      ensure_ascii=False, separators=(',', ':'))


def quote_matches(expected, item, rep_price):
    return expected is not None and expected == purchase_quote(item, rep_price)


@dataclass
class SingleUse:
    used: bool = False

    def claim(self):
        # No await between check and set; single event loop only.
        if self.used:
            return False
        self.used = True
        return True


def pay_key(interaction_id):
    if type(interaction_id) is not int or interaction_id <= 0:
        raise ValueError('invalid interaction id')
    return f'pay:{interaction_id}'
