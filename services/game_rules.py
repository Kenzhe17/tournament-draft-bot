"""G3.0 — утверждённые правила и коэффициенты платных мини-игр (I8.7).

Единый источник истины для admission/settlement четырёх игр:
Blackjack, coin_flip, high_low, guess_number.

- Версия правил и коэффициенты фиксируются в состоянии сессии при
  создании (``state["rules_version"] == RULES_VERSION``). Сессии без
  метки версии завершаются по историческим условиям — этот модуль
  для них НЕ применяется.
- MIN_BET / MAX_NET_PROFIT — общие условия G3.
- Выплата — целое число монет, округление вниз (floor-деление).
- Коэффициенты и лимиты read-only: здесь нет runtime-мутаций.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Optional

RULES_VERSION = "g3.0"
MIN_BET = 100
MAX_NET_PROFIT = 10_000
INVITE_REP = 3

# High-Low: доля gross-выплаты в % по числу выигранных раундов
# (index = wins, 0..5). Выплата только после 5 успешных раундов,
# досрочного cashout нет; равное число — правильный ответ.
HIGH_LOW_PROGRESS = (100, 130, 170, 220, 290, 380)

# Окончательный состав платных мини-игр I8.7.
ACTIVE_GAMES = ("blackjack", "coin_flip", "guess_number", "high_low")
# Выведенные из эксплуатации игры: команды/меню/replay закрыты,
# исторические данные и активные сессии сохраняются.
RETIRED_GAMES = ("dice_roll", "roulette", "math_quiz")


@dataclass(frozen=True)
class GameRule:
    max_bet: int
    gross_percent: int  # gross-выплата в % от ставки за выигрыш
    rtp: str            # целевой RTP для отображения (read-only)


RULES: MappingProxyType = MappingProxyType({
    "blackjack":     GameRule(12_000, 183, "~80%"),
    "coin_flip":     GameRule(15_000, 160, "80%"),
    "guess_number":  GameRule( 6_000, 258, "79.98%"),
    "high_low":      GameRule( 3_500, 380, "79.96%"),
})


def is_g3_version(rules_version: object) -> bool:
    """True только для сессий, созданных по правилам G3."""
    return rules_version == RULES_VERSION


def session_is_g3(state: Optional[dict]) -> bool:
    """G3-сессия: в persisted state зафиксирована версия правил."""
    return isinstance(state, dict) and is_g3_version(state.get("rules_version"))


def validate_new_bet(game: str, bet: object) -> None:
    """Admission-валидация новой платной сессии. ValueError при отказе."""
    rule = RULES.get(game)
    if rule is None:
        raise ValueError("unsupported game")
    if type(bet) is not int or isinstance(bet, bool) \
            or not MIN_BET <= bet <= rule.max_bet:
        raise ValueError("invalid stake")


def is_valid_bet(game: str, bet: object) -> bool:
    try:
        validate_new_bet(game, bet)
        return True
    except ValueError:
        return False


def bet_bounds(game: str) -> tuple[int, int]:
    """(min, max) для UI/сообщений; неизвестная игра → (0, 0)."""
    rule = RULES.get(game)
    return (MIN_BET, rule.max_bet) if rule else (0, 0)


def settlement(game: str, bet: int, outcome: str) -> int:
    """Gross-выплата по G3 для терминального исхода сессии.

    Только для сессий с rules_version == RULES_VERSION. Никогда не
    применять к legacy/recovery-расчётам — у них свои замороженные
    условия. 'push' существует только у blackjack (оба natural →
    возврат ставки).
    """
    validate_new_bet(game, bet)
    if outcome == "loss":
        return 0
    if outcome == "push" and game == "blackjack":
        return bet
    if outcome != "win":
        raise ValueError("unsupported outcome")
    amount = bet * RULES[game].gross_percent // 100
    if amount - bet > MAX_NET_PROFIT:
        raise ValueError("invalid rules")
    return amount


def win_gross(game: str, bet: int, rules_version: object) -> int:
    """Gross-выплата за выигрыш с учётом замороженной версии правил.

    G3 → settlement(); прочие версии → None (вызывающий код обязан
    использовать свой исторический расчёт).
    """
    if not is_g3_version(rules_version):
        return None  # type: ignore[return-value]
    return settlement(game, bet, "win")
