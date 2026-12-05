"""Snapshot/регрессионные тесты компактного UI событий (V2).

Покрытие: все 12 активных карточек (тексты, кнопки, custom_id,
маркеры se2:{eid}, акцентные цвета), карточка победителя
(se2res:{eid}), финальные карточки win/no-winner, статусы
выплат (queued/comp/owned/failed) и сериализация LayoutView.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord
import pytest

from cogs import coin_drop
from services import event_card_ui, event_games


GAMES = list(event_games.GAME_DEFS)

# Акценты из ТЗ (decimal).
ACCENT = {
    "text": 0x5865F2, "drop": 0xEAB308, "raffle": 0x8B5CF6,
    "dice": 0x14B8A6, "grow": 0xF59E0B, "click": 0xF97316,
    "win": 0x23A559, "result": 0xF1C40F, "lose": 0x747F8D,
}

_EXPECTED_ACCENT = {
    "speed": ACCENT["drop"], "chests": ACCENT["drop"],
    "raffle": ACCENT["raffle"], "minority": ACCENT["raffle"],
    "dice": ACCENT["dice"], "growing": ACCENT["grow"],
    "last_click": ACCENT["click"],
    "quick_math": ACCENT["text"], "word": ACCENT["text"],
    "guess_number": ACCENT["text"], "krokodil": ACCENT["text"],
    "history_kz": 0x00AFCA,
}


def _session(game="speed", config=None, actions=None, prize=None,
             event_id="abcd1234", end_in=30.0, start_ago=0.0):
    now = time.time()
    cfg = {"started_ts": now - start_ago}
    if config:
        cfg.update(config)
    row = {
        "event_id": event_id, "guild_id": 1, "channel_id": 200,
        "game_type": game,
        "prize": prize or {"type": "coins", "amount": 350,
                           "item_id": None,
                           "label": "350 монет"},
        "config": cfg, "actions": actions or {},
        "state": "active",
        "deadline_at": datetime.fromtimestamp(now + end_in,
                                              timezone.utc),
        "close_at": None, "message_id": 999,
        "slowmode_original": None, "slowmode_applied": None,
        "result_message_id": None,
    }
    return coin_drop._EventSession.from_row(row)


def _text(view) -> str:
    return "\n".join(event_card_ui.iter_texts(view))


def _buttons(view):
    return list(event_card_ui.iter_buttons(view))


def _accent(view) -> int:
    for child in view.children:
        if isinstance(child, discord.ui.Container):
            return int(child.accent_color)
    raise AssertionError("no container")


def _game_config(game):
    """Минимальный валидный config для отображения загадки."""
    return {
        "quick_math": {"a": 24, "b": 7, "op": "×",
                       "answer": 168, "accepted": ["168"]},
        "word": {"word": "телефон", "scrambled": "Л Е Т Е Ф О Н",
                 "accepted": ["телефон"]},
        "guess_number": {"number": 7, "accepted": ["7"]},
        "krokodil": {"clue": "Прибор для наблюдения за "
                             "далёкими звёздами.",
                     "word": "телескоп",
                     "accepted": ["телескоп"]},
        "history_kz": {"question": "Абылай ханның хан сайланған жылы?",
                       "answer": "1771", "accepted": ["1771", "1771 жыл"],
                       "answer_mode": "chat"},
        "chests": {"win_chest": 2},
        "dice": {},
    }.get(game, {})


# ------------------------------------------------------- активные карточки

@pytest.mark.parametrize("game", GAMES)
def test_active_card_snapshot(game):
    """Все 11 игр: заголовок-иконка, маркер se2:{eid}, акцент,
    корректные кнопки/custom_id, без раскрытия секретов."""
    s = _session(game, config=dict(_game_config(game)))
    view = event_card_ui.active_view(s)
    text = _text(view)
    meta = event_games.GAME_DEFS[game]

    # Заголовок: «иконка Название»
    assert event_card_ui._title(game) in text
    # Recovery-маркер
    assert f"se2:{s.event_id}" in text
    # Акцентный цвет игры
    assert _accent(view) == _EXPECTED_ACCENT[game]
    # Приз и дедлайн (кроме скрытых)
    assert "монет" in text or "XP" in text or "REP" in text \
        or game == "growing"
    if game not in ("last_click", "growing"):
        assert "<t:" in text
    # Секреты не раскрыты
    cfg = s.config
    for secret in ("win_chest", "number", "word", "clue"):
        val = cfg.get(secret)
        if secret == "win_chest" and val is not None:
            assert f"**{int(val) + 1}**" not in text
    if game == "word":
        assert "телефон" not in text  # показан только scrambled
    # Кнопки: custom_id строго se2:{eid}:{action}
    for b in _buttons(view):
        assert b.custom_id.startswith(f"se2:{s.event_id}:")


@pytest.mark.parametrize("game", GAMES)
def test_active_card_buttons(game):
    s = _session(game, config=dict(_game_config(game)))
    ids = [b.custom_id for b in _buttons(event_card_ui.active_view(s))]
    rest = [i.split(":", 2)[2] for i in ids]
    if game == "speed":
        assert rest == ["claim"]
    elif game == "raffle":
        assert rest == ["join"]
    elif game == "chests":
        assert sorted(rest) == sorted(f"chest:{i}"
                                      for i in range(5))
    elif game == "minority":
        assert sorted(rest) == ["blue", "red"]
    elif game == "dice":
        assert rest == ["roll"]
    elif game == "growing":
        assert rest == ["claim"]
    elif game == "last_click":
        assert rest == ["click"]
    else:
        # чат-игры в chat-режиме — без кнопок; в модальном — answer
        pass


def test_chat_games_no_buttons_in_chat_mode():
    for game in ("quick_math", "word", "guess_number", "krokodil",
                 "history_kz"):
        s = _session(game, config={
            **_game_config(game), "answer_mode": "chat"})
        view = event_card_ui.active_view(s)
        assert not _buttons(view), game
        text = _text(view)
        if game == "history_kz":
            assert "Жауабыңды чатқа жаз!" in text
            assert "Жауап саны шектеусіз" in text
        else:
            assert "Без лимита попыток" in text
        assert "se2:" in text


def test_modal_games_keep_answer_button():
    for game in ("quick_math", "word", "guess_number", "krokodil"):
        s = _session(game, config=dict(_game_config(game)))
        ids = [b.custom_id
               for b in _buttons(event_card_ui.active_view(s))]
        assert any(i.endswith(":answer") for i in ids), game


def test_chat_card_hint_and_puzzle():
    s = _session("quick_math",
                 config={"a": 24, "b": 7, "op": "×",
                         "answer": 168, "answer_mode": "chat"})
    text = _text(event_card_ui.active_view(s))
    assert "24 × 7 = ?" in text
    puzzle = [t for t in event_card_ui.iter_texts(
        event_card_ui.active_view(s)) if t.startswith("##")]
    assert puzzle and "168" not in puzzle[0]  # ответ скрыт


def test_word_card_shows_scrambled_not_answer():
    s = _session("word",
                 config={"word": "телефон",
                         "scrambled": "Л Е Т Е Ф О Н",
                         "answer_mode": "chat"})
    text = _text(event_card_ui.active_view(s))
    assert "Л Е Т Е Ф О Н" in text
    assert "телефон" not in text


def test_growing_card_shows_growing_value():
    s = _session("growing", start_ago=10.0,
                 prize={"type": "coins", "amount": 500,
                        "item_id": None})
    text = _text(event_card_ui.active_view(s))
    assert "→" in text and "500" in text
    assert "<t:" not in text  # скрытый дедлайн


def test_last_click_hides_deadline():
    s = _session("last_click",
                 actions={"click:1": 1.0, "click:2": 2.0})
    text = _text(event_card_ui.active_view(s))
    assert "<t:" not in text
    assert "**2** участник" in text


# ------------------------------------------------------- финальные карточки

def test_final_card_win_compact():
    s = _session("word",
                 config={"word": "телефон", "scrambled": "x",
                         "accepted": ["телефон"]},
                 actions={"winner": 7, "winner_ts": time.time()})
    view = event_card_ui.final_view(
        s, {"winners": [7], "reason": "correct_answer",
            "payout": None, "detail": ""}, "credited")
    text = _text(view)
    assert "✓ Завершено" in text
    assert "<@7>" in text
    assert "телефон" in text  # ответ раскрыт
    assert _accent(view) == ACCENT["win"]
    assert not _buttons(view)
    assert f"se2:{s.event_id}" in text


def test_final_card_no_winner_reveals_answer():
    s = _session("guess_number", config={"number": 7},
                 actions={})
    view = event_card_ui.final_view(
        s, {"winners": [], "reason": "no_correct",
            "payout": None, "detail": ""}, "none")
    text = _text(view)
    assert "Время вышло" in text or "угадал" in text
    assert "**7**" in text
    assert _accent(view) == ACCENT["lose"]


def test_final_card_dice_shows_roll():
    s = _session("dice", actions={"roll:7": 88, "roll:9": 42})
    view = event_card_ui.final_view(
        s, {"winners": [7], "reason": "dice_max",
            "payout": None, "detail": ""}, "credited")
    text = _text(view)
    assert "88" in text


def test_final_card_chests_shows_win_chest():
    s = _session("chests", config={"win_chest": 2},
                 actions={"choice:1": 2, "choice:2": 0})
    view = event_card_ui.final_view(
        s, {"winners": [1], "reason": "chest_win",
            "payout": None, "detail": ""}, "credited")
    text = _text(view)
    assert "**3**" in text  # win_chest 2 → «Сундук 3»


def test_final_card_minority_shows_distribution():
    s = _session("minority",
                 actions={"choice:1": "red", "choice:2": "red",
                          "choice:3": "blue"})
    view = event_card_ui.final_view(
        s, {"winners": [3], "reason": "minority_win",
            "payout": None, "detail": ""}, "credited")
    text = _text(view)
    assert "🔴 **2**" in text and "🔵 **1**" in text


@pytest.mark.parametrize("status,rewards,expect", [
    ("queued", {"7": {"status": "queued", "mode": None}},
     "будут зафиксированы"),
    ("credited", {"7": {"status": "credited", "mode": "comp:100"}},
     "компенсация"),
    ("credited", {"7": {"status": "credited", "mode": "owned"}},
     "уже есть"),
    ("failed", None, "не зафиксирована"),
])
def test_final_card_reward_statuses(status, rewards, expect):
    s = _session("speed", prize={"type": "item", "amount": 0,
                                 "item_id": "sword",
                                 "item_name": "Меч",
                                 "label": "предмет"},
                 actions={"winner": 7})
    view = event_card_ui.final_view(
        s, {"winners": [7], "reason": "first_click",
            "payout": None, "detail": ""}, status, rewards)
    text = _text(view)
    assert expect in text
    if expect != "не зафиксирована":
        assert "добавлен" not in text or expect == "компенсация"


# ------------------------------------------------------- карточка результата

def test_result_view_chat_winner():
    s = _session("word",
                 config={"word": "телефон", "scrambled": "x",
                         "accepted": ["телефон"],
                         "answer_mode": "chat"},
                 actions={"winner": 7,
                          "winner_ts": time.time()})
    view = event_card_ui.result_view(
        s, {"winners": [7], "reason": "correct_answer",
            "payout": None, "detail": ""}, "credited")
    assert view is not None
    text = _text(view)
    assert "Победитель найден" in text
    assert "<@7>" in text
    assert "**телефон**" in text
    assert f"se2res:{s.event_id}" in text
    assert _accent(view) == ACCENT["result"]


def test_result_view_none_for_non_chat_and_no_winner():
    s = _session("speed", actions={"winner": 7})
    assert event_card_ui.result_view(
        s, {"winners": [7]}, "credited") is None
    s2 = _session("guess_number",
                  config={"number": 3, "answer_mode": "chat"})
    assert event_card_ui.result_view(
        s2, {"winners": []}, "none") is None


def test_result_view_queued_not_claimed():
    s = _session("quick_math",
                 config={"a": 1, "b": 1, "op": "+", "answer": 2,
                         "answer_mode": "chat"},
                 actions={"winner": 7})
    view = event_card_ui.result_view(
        s, {"winners": [7]}, "queued",
        {"7": {"status": "queued", "mode": None}})
    text = _text(view)
    assert "подтверждается" in text


# ------------------------------------------------------- сериализация

@pytest.mark.parametrize("game", GAMES)
def test_active_view_serializes(game):
    """to_components() не падает и содержит ActionRow/Button —
    Discord API примет payload."""
    s = _session(game, config=dict(_game_config(game)))
    view = event_card_ui.active_view(s)
    payload = view.to_components()
    assert payload


def test_final_view_no_action_rows():
    s = _session("speed", actions={"winner": 7})
    view = event_card_ui.final_view(
        s, {"winners": [7]}, "credited")
    payload = view.to_components()
    # ни одной кнопки (type=2) в финальной карточке
    def _walk(items):
        for it in items:
            if isinstance(it, dict):
                if it.get("type") == 2:
                    return True
                if _walk(it.get("components") or []):
                    return True
            else:
                if _walk(list(getattr(it, "children", []) or [])):
                    return True
        return False
    assert not _walk(payload)


def test_chat_hint_slowmode_only_when_applied():
    """«slowmode 5 сек» в карточке — только при фактическом
    применении slowmode; иначе инструкция честная."""
    s = _session("guess_number",
                 config={"number": 7, "answer_mode": "chat"})
    text = _text(event_card_ui.active_view(s))
    assert "Без лимита попыток" in text
    assert "slowmode" not in text
    s.slowmode_applied = 5
    text = _text(event_card_ui.active_view(s))
    assert "slowmode 5 сек" in text


def test_chat_card_rule_not_duplicated():
    """У чат-игр в chat-режиме общее rule дублирует
    инструкцию hint — показывается только hint; в
    модальном режиме rule остаётся."""
    s = _session("guess_number",
                 config={"number": 7, "answer_mode": "chat"})
    text = _text(event_card_ui.active_view(s))
    assert "Угадай число." not in text
    assert "Угадай число и напиши его в чат." in text
    s2 = _session("guess_number", config={"number": 7})
    text2 = _text(event_card_ui.active_view(s2))
    assert "Угадай число." in text2
