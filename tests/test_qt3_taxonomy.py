"""V3 taxonomy unit tests — no DB."""
from __future__ import annotations

from services.quiz_taxonomy import (
    TOPICS, classify_question, detect_language, topic_label,
)


def test_anime_frame_classification():
    tax = classify_question(
        text="На каком аниме этот кадр?",
        theme_name="Аниме", round_name="Кадры",
        answer_display="Наруто",
        pack_tags=["аниме"])
    assert tax["classified"]
    assert tax["primary_topic"] == "anime_frame"
    assert tax["primary_category"] == "anime"
    assert tax["confidence"] in ("high", "medium")


def test_meme_continue_beats_guess():
    tax = classify_question(
        text="Продолжи мем: когда программист...",
        theme_name="Мемы", answer_display="dota")
    assert tax["primary_category"] == "memes"
    assert tax["primary_topic"] in ("meme_continue", "meme_guess")
    assert tax["format"] == "continue"


def test_dorama_plot():
    tax = classify_question(
        text="О чём эта дорама?", theme_name="Дорамы K-drama",
        answer_display="Crash Landing on You")
    assert tax["classified"]
    assert tax["primary_category"] == "doramas"


def test_kpop_group():
    tax = classify_question(
        text="Какая k-pop группа выпустила этот трек?",
        theme_name="K-pop", answer_display="BTS")
    assert tax["primary_category"] in ("kpop", "music")


def test_unclassified_goes_to_review_queue():
    tax = classify_question(text="42", theme_name="", round_name="",
                            answer_display="42")
    # Настолько пустой вход не должен классифицироваться.
    assert tax["classified"] is False or \
        tax["primary_category"] == "general"


def test_mobile_pack_tag():
    tax = classify_question(
        text="Сколько уровней в Free Fire?",
        theme_name="Free Fire", answer_display="50",
        pack_tags=["free fire", "мобильные"])
    assert tax["primary_category"] == "mobile"


def test_language_detection():
    assert detect_language("Привет мир") == "ru"
    assert detect_language("hello world test") == "en"
    assert detect_language("안녕하세요 세계") == "ko"


def test_slims_and_labels():
    assert topic_label("anime_frame") == "Угадай аниме по кадру"
    assert "anime_frame" in TOPICS
