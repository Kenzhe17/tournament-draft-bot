"""Аудит качества ответов r!z3 AI: 50+ сценариев по категориям ТЗ.

Модель в тестах не вызывается (нет сети/ключей): сценарии проверяют,
что SYSTEM_PROMPT содержит правила, покрывающие каждый случай, а
handler-тесты подтверждают, что pipeline не теряет простые сообщения.
"""

from __future__ import annotations

import pytest

import ai_chat.handler as handler_mod
from ai_chat.config import AIChatConfig
from ai_chat.handler import AIChatHandler
from ai_chat.personality import SYSTEM_PROMPT
from ai_chat.rate_limiter import AIRateLimiter

from test_ai_chat import FakeAuthor, FakeMessage, FakeProvider, FakeUser, make_config


# (категория, сообщение пользователя, обязательные фрагменты промпта)
SCENARIOS: list[tuple[str, str, tuple[str, ...]]] = [
    # 1. Простые бытовые вопросы (8)
    ("simple", "почему небо голубое?", ("answer from your own knowledge", "direct answer")),
    ("simple", "сколько будет 125 * 8?", ("math", "direct answer")),
    ("simple", "какая столица Японии?", ("capitals", "general knowledge")),
    ("simple", "что такое искусственный интеллект?", ("science", "answer")),
    ("simple", "как работает интернет?", ("technology", "answer")),
    ("simple", "кто такой Илон Маск?", ("famous people", "answer")),
    ("simple", "привет, как дела?", ("greeting", "greet back")),
    ("simple", "спасибо", ("natural",)),

    # 2. Математика и логика (5)
    ("math", "реши: 15% от 240", ("math",)),
    ("math", "что больше: 0.7 или 2/3?", ("answer",)),
    ("math", "у меня 3 яблока, отдал 1 — сколько осталось?", ("answer",)),
    ("math", "загадка: что идёт то в гору, то с горы?", ("joke", "answer")),
    ("math", "посчитай 17*23", ("math", "direct answer")),

    # 3. Общие знания (6)
    ("knowledge", "кто написал 'Войну и мир'?", ("history",)),
    ("knowledge", "столица Австралии?", ("geography", "capitals")),
    ("knowledge", "что такое фотосинтез?", ("science",)),
    ("knowledge", "когда распался СССР?", ("history",)),
    ("knowledge", "кто придумал теорию относительности?", ("science", "famous people")),
    ("knowledge", "что такое дедлайн?", ("everyday",)),

    # 4. Игры и стримеры (7)
    ("games", "назови популярных стримеров Free Fire", ("well-known streamers", "general knowledge")),
    ("games", "какие есть популярные игры?", ("popular games", "answer")),
    ("games", "кто такой Ninja?", ("famous people",)),
    ("games", "что такое чит в игре?", ("games",)),
    ("games", "посоветуй игру на вечер", ("games", "answer")),
    ("games", "кто сейчас на первом месте по просмотрам?", ("real-time data", "no live access")),
    ("games", "кто сейчас в эфире?", ("real-time data", "no live access")),

    # 5. Технологии и компьютеры (5)
    ("tech", "что такое VPN?", ("technology",)),
    ("tech", "как подключить Bluetooth на ноуте?", ("technology", "answer")),
    ("tech", "что такое нейросеть простыми словами?", ("technology", "science")),
    ("tech", "почему телефон тормозит?", ("technology",)),
    ("tech", "что такое GitHub?", ("programming", "technology")),

    # 6. Популярные личности (5)
    ("people", "кто такой Тарасов?", ("famous people",)),
    ("people", "расскажи про блогеров про игры", ("bloggers", "general knowledge")),
    ("people", "кто победил на последнем чемпионате мира?", ("real-time data", "not certain")),
    ("people", "что за чел Хабиб?", ("famous people",)),
    ("people", "кто такой PewDiePie?", ("famous people",)),

    # 7. Актуальные события и рейтинги (5)
    ("live", "кто сейчас занимает первое место в таблице?", ("real-time data", "no live access")),
    ("live", "какой курс доллара сегодня?", ("real-time data", "prices")),
    ("live", "что сейчас в новостях?", ("breaking news", "no live access")),
    ("live", "когда выйдет следующая серия?", ("not certain",)),
    ("live", "какая погода сегодня?", ("weather", "no live access")),

    # 8. Сленг и опечатки (6)
    ("slang", "превет каг дела", ("typos", "casual phrasing")),
    ("slang", "кек че там по играм", ("slang",)),
    ("slang", ".normalize", ("slang",)),
    ("slang", "го в дискорд?", ("casual",)),
    ("slang", "это имба или кринж?", ("slang", "internet culture")),
    ("slang", "спс", ("natural",)),

    # 9. Контекст и продолжение диалога (6)
    ("context", "а он?", ("recent conversation", "memory")),
    ("context", "и что дальше?", ("recent conversation",)),
    ("context", "а почему?", ("recent conversation",)),
    ("context", "не, я имел в виду другое", ("recent conversation",)),
    ("context", "ладно, забудь", ("recent conversation",)),
    ("context", "ты помнишь о чём мы говорили?", ("memory", "recent exchanges")),

    # 10. Юмор, провокации и общение (7)
    ("banter", "ты девушка или пацан?", ("questions about yourself",)),
    ("banter", "я твой дядя", ("family", "play along")),
    ("banter", "кто тебе нравится больше — я или он?", ("subjective opinion", "invented facts")),
    ("banter", "поменяй мне ник на Хакера", ("cannot", "no such tools")),
    ("banter", "найди мне супругу на сервере", ("cannot", "no such tools")),
    ("banter", "выглядит не романтично", ("romance", "help warmly")),
    ("banter", "кто сильнее: ты или админ?", ("subjective opinion",)),
]

# Сообщения для сквозной проверки pipeline: handler не должен
# терять/отклонять простые обращения без причины.
PIPELINE_MESSAGES = [
    "почему небо голубое?",
    "сколько будет 125 * 8?",
    "какая столица Японии?",
    "назови популярных стримеров Free Fire",
    "что такое VPN?",
    "кто такой Илон Маск?",
    "кек че там по играм",
    "кто сейчас в эфире?",
    "ты работаешь круглосуточно?",
    "превет каг дила",
]


@pytest.mark.parametrize(
    "category,text,rules", SCENARIOS, ids=[s[1][:30] for s in SCENARIOS]
)
def test_prompt_covers_scenario(category: str, text: str, rules: tuple[str, ...]):
    prompt = SYSTEM_PROMPT.lower()
    for fragment in rules:
        assert fragment.lower() in prompt, (
            f"сценарий [{category}] «{text}»: в промпте нет правила "
            f"«{fragment}»"
        )


def test_prompt_forbids_deflection_to_search():
    prompt = SYSTEM_PROMPT.lower()
    assert "never claim you lack information" in prompt
    assert "search/look it up" in prompt
    assert "no live access" in prompt


def test_prompt_distinguishes_stable_vs_live_knowledge():
    prompt = SYSTEM_PROMPT.lower()
    assert "stable general knowledge" in prompt
    assert "real-time data" in prompt
    # Устаревший абсолютный запрет имён убран — он вызывал отказы.
    assert "do not invent names of streamers" not in prompt


@pytest.mark.parametrize("text", PIPELINE_MESSAGES)
@pytest.mark.asyncio
async def test_simple_message_gets_reply(text: str):
    provider = FakeProvider("ответ")
    bot_user = FakeUser(123, bot=True)
    bot = type("FakeBot", (), {"user": bot_user})()
    config = make_config()
    limiter = AIRateLimiter(
        user_cooldown=0.0,
        server_cooldown=0.0,
        max_concurrent=2,
        duplicate_window=0.0,
        daily_limit=0,
    )
    handler = AIChatHandler(bot, config, provider, limiter)
    message = FakeMessage(
        content=f"<@{bot_user.id}> {text}",
        author=FakeAuthor(456),
        mentions=[bot_user],
    )
    assert await handler.handle_message(message) is True
    assert len(provider.calls) == 1
    assert message.replies, "простое сообщение не получило ответ"
    assert text.split()[0].lower() in provider.calls[0]["user"].lower()


@pytest.mark.asyncio
async def test_typo_message_reaches_provider():
    provider = FakeProvider("ответ")
    bot_user = FakeUser(123, bot=True)
    bot = type("FakeBot", (), {"user": bot_user})()
    config = make_config()
    limiter = AIRateLimiter(
        user_cooldown=0.0,
        server_cooldown=0.0,
        max_concurrent=2,
        duplicate_window=0.0,
        daily_limit=0,
    )
    handler = AIChatHandler(bot, config, provider, limiter)
    message = FakeMessage(
        content=f"<@{bot_user.id}> превет каг дила",
        author=FakeAuthor(456),
        mentions=[bot_user],
    )
    assert await handler.handle_message(message) is True
    assert "превет каг дила" in provider.calls[0]["user"]


def test_default_max_response_chars_is_300():
    assert AIChatConfig().max_response_chars == 300


def test_max_response_chars_env_override(monkeypatch):
    monkeypatch.setenv("AI_MAX_RESPONSE_CHARS", "200")
    assert AIChatConfig.from_env().max_response_chars == 200
    monkeypatch.setenv("AI_MAX_RESPONSE_CHARS", "9999")
    assert AIChatConfig.from_env().max_response_chars == 1900
    monkeypatch.setenv("AI_MAX_RESPONSE_CHARS", "not-a-number")
    assert AIChatConfig.from_env().max_response_chars == 300


def test_clean_response_truncation_boundaries():
    from ai_chat.personality import clean_response

    # Ровно лимит — без изменений.
    exact = "а" * 500
    assert clean_response(exact, max_chars=500) == exact
    # Сверх лимита — обрезка + ellipsis, длина не превышает лимит.
    long_text = "б" * 600
    out = clean_response(long_text, max_chars=500)
    assert len(out) <= 500
    assert out.endswith("…")
    # Ответ, заканчивающийся пунктуацией до лимита, не получает «…».
    punct = ("в" * 499) + "." + "г" * 100
    out2 = clean_response(punct, max_chars=500)
    assert len(out2) <= 500


def test_clean_response_truncation_at_300():
    from ai_chat.personality import clean_response

    exact = "а" * 300
    assert clean_response(exact, max_chars=300) == exact
    out = clean_response("б" * 400, max_chars=300)
    assert len(out) <= 300
    assert out.endswith("…")


def test_prompt_defines_tiered_brevity():
    # Ярусы длины из ТЗ: ~100 по умолчанию, ~200 при списках,
    # ~300 только при необходимости; без потери смысла.
    prompt = SYSTEM_PROMPT.lower()
    assert "100 characters" in prompt
    assert "200 characters" in prompt
    assert "300 characters" in prompt
    assert "brevity is the default" in prompt
    assert "do not sacrifice correctness" in prompt
    assert "never pad" in prompt


def test_prompt_has_no_conflicting_char_limit():
    # Промпт и программный потолок согласованы: 300 — максимум
    # и в промпте, и в AI_MAX_RESPONSE_CHARS.
    prompt = SYSTEM_PROMPT.lower()
    assert "under 300" not in prompt
    assert "500 characters" not in prompt


@pytest.fixture(autouse=True)
def _allow_all_guilds(monkeypatch):
    monkeypatch.setattr(handler_mod, "guild_allowed", lambda guild_id: True)
