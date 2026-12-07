"""Review-only immutable rules for newly admitted sessions; no database writes."""
from dataclasses import dataclass
from types import MappingProxyType
RULES_VERSION = 'g3.0'
MIN_BET = 100
MAX_NET_PROFIT = 10_000
INVITE_REP = 3
HIGH_LOW_PROGRESS = (100, 130, 170, 220, 290, 380)
@dataclass(frozen=True)
class Rules:
    max_bet: int
    gross_percent: int
RULES = MappingProxyType({'coin_flip': Rules(15000,160), 'guess_number': Rules(6000,258), 'high_low': Rules(3500,380), 'blackjack': Rules(12000,183)})

def validate_new_bet(game: str, bet: int) -> None:
    if game not in RULES or type(bet) is not int or not MIN_BET <= bet <= RULES[game].max_bet:
        raise ValueError('invalid game or stake')

def settlement(game: str, bet: int, outcome: str) -> int:
    """Only G3 new paid sessions, with an authoritative terminal outcome. Never use for legacy recovery."""
    validate_new_bet(game, bet)
    if outcome == 'loss': return 0
    if outcome == 'push' and game == 'blackjack': return bet # existing both-natural only
    if outcome != 'win': raise ValueError('unsupported outcome')
    amount = bet * RULES[game].gross_percent // 100
    if amount - bet > MAX_NET_PROFIT: raise ValueError('invalid rules')
    return amount
