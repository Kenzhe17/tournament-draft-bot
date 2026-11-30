"""Presentation helpers для word_chain (изолированно от event_card_ui).

Возвращают plain-dict payload для будущей интеграции в карточку
события. Не содержат ответов/секретов и не зависят от Discord/PG.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from services.word_chain import WordChainState

TITLE = "Цепочка слов"
ACCENT = 0x58D68D


def _leaderboard_lines(state: WordChainState, limit: int = 3) -> list[str]:
    rows = state.leaderboard(limit=limit)
    if not rows:
        return ["Пока нет ходов"]
    return [
        f"{i}. <@{r['user_id']}> — {r['moves']}"
        for i, r in enumerate(rows, start=1)
    ]


def active_text(
    state: WordChainState,
    reward_label: str,
    deadline: float,
    *,
    slowmode_applied: bool = False,
    recent_limit: int = 5,
) -> dict[str, Any]:
    """Активная карточка: текущая буква, хвост цепочки, топ, дедлайн."""
    recent = state.moves[-recent_limit:]
    chain = " → ".join(
        [state.start_word] + [m.word for m in recent]
    ) if recent else state.start_word
    return {
        "title": f"🔗 {TITLE}",
        "accent": ACCENT,
        "status": "Игра идёт",
        "required_letter": (state.required_letter or "").upper(),
        "last_word": state.last_word,
        "chain": chain,
        "move_count": len(state.moves),
        "players": len(state.scores),
        "leaderboard": _leaderboard_lines(state),
        "dead_end": state.is_dead_end,
        "reward": reward_label,
        "deadline": f"<t:{int(deadline)}:R>",
        "meta": (
            "Пишите существительное в чат. Буква — последняя "
            "пригодная (ь/ъ/ы пропускаются, ё=е)."
            + (" Бот замедлен: 5 сек." if slowmode_applied else "")
        ),
    }


def final_text(
    state: WordChainState,
    outcome: Mapping[str, Any],
    *,
    reward_label: str = "",
    elapsed: float | None = None,
    ended_early: bool = False,
) -> dict[str, Any]:
    """Финальная карточка по compute_outcome(word_chain)."""
    winners = outcome.get("winners") or []
    winner_id = winners[0] if winners else None
    stats = outcome.get("stats") or {}
    top = stats.get("top_score", 0)
    if winner_id is None:
        return {
            "title": TITLE,
            "status": "Тупик" if ended_early else "Время вышло",
            "winner": None,
            "detail": outcome.get("detail") or "нет ходов",
            "chain": state.last_word,
            "accent": 0x747F8D,
        }
    return {
        "title": "🏆 Победитель найден",
        "game": TITLE,
        "status": "Тупик" if ended_early else "Время вышло",
        "winner": f"<@{int(winner_id)}>",
        "detail": f"рекорд: {top} ходов",
        "moves": stats.get("moves", len(state.moves)),
        "players": stats.get("players", len(state.scores)),
        "reward": reward_label,
        "elapsed": (
            f"{max(0.0, elapsed):.1f}".replace(".", ",") + " сек."
            if elapsed is not None else ""
        ),
        "accent": 0xF1C40F,
    }
