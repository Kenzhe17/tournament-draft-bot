"""Unit-тесты AI Chat: активность, rate limit, очистка ответа."""

from __future__ import annotations

import pytest

import discord

import ai_chat.handler as handler_mod
from ai_chat.config import AIChatConfig
from ai_chat.handler import AIChatHandler
from ai_chat.personality import (
    SYSTEM_PROMPT,
    build_user_content,
    clean_response,
    detect_language,
)
from ai_chat.provider import (
    AIUnavailableError,
    AIRateLimitError,
    OpenAICompatibleProvider,
    get_provider,
)
from ai_chat.rate_limiter import AcquireStatus, AIRateLimiter


class FakeUser:
    def __init__(self, user_id: int, *, bot: bool = False):
        self.id = user_id
        self.bot = bot
        self.mention = f"<@{user_id}>"


class FakeAuthor(FakeUser):
    pass


class FakeMember(FakeUser):
    pass


class FakeGuild:
    def __init__(self, guild_id: int = 1, members=None):
        self.id = guild_id
        self.members = members or []


class FakeChannel:
    async def fetch_message(self, message_id: int):
        raise RuntimeError("message cache miss")


class FakeReference:
    def __init__(self, *, resolved=None, message_id: int = 99):
        self.message_id = message_id
        self.channel_id = 10
        self.resolved = resolved
        self.cached_message = None


class FakeMessage:
    def __init__(
        self,
        *,
        content: str,
        author: FakeAuthor,
        guild: FakeGuild | None = FakeGuild(),
        mentions=None,
        reference=None,
        message_type=discord.MessageType.default,
    ):
        self.content = content
        self.author = author
        self.guild = guild
        self.mentions = mentions or []
        self.reference = reference
        self.type = message_type
        self.webhook_id = None
        self.channel = FakeChannel()
        self.replies: list[dict] = []

    async def reply(self, content, *, mention_author=False, allowed_mentions=None):
        self.replies.append(
            {
                "content": content,
                "mention_author": mention_author,
                "allowed_mentions": allowed_mentions,
            }
        )
        return self


class FakeAIMessage:
    def __init__(self, message_id: int, bot_user: FakeUser, content: str):
        self.id = message_id
        self.author = bot_user
        self.content = content


class FakeProvider:
    def __init__(self, response: str = "Ок"):
        self.response = response
        self.calls: list[dict] = []

    async def generate(self, *, system: str, user: str, max_tokens: int) -> str:
        self.calls.append(
            {"system": system, "user": user, "max_tokens": max_tokens}
        )
        return self.response

    async def close(self) -> None:
        return None


class FailingProvider:
    def __init__(self, exc: Exception):
        self.exc = exc
        self.calls = 0

    async def generate(self, *, system: str, user: str, max_tokens: int) -> str:
        self.calls += 1
        raise self.exc

    async def close(self) -> None:
        return None


def make_config(**overrides) -> AIChatConfig:
    values = {
        "enabled": True,
        "provider": "groq",
        "api_key": "test-key",
        "model": "test/model",
        "max_response_chars": 300,
        "max_request_chars": 1000,
        "user_cooldown": 0.0,
        "server_cooldown": 0.0,
        "max_concurrent": 2,
        "timeout": 1.0,
        "max_completion_tokens": 128,
        "daily_limit": 0,
        "duplicate_window": 0.0,
        "temperature": 0.9,
        "error_replies": True,
    }
    values.update(overrides)
    return AIChatConfig(**values)


def make_handler(provider=None, config=None):
    bot_user = FakeUser(123, bot=True)
    bot = type("FakeBot", (), {"user": bot_user})()
    provider = provider or FakeProvider()
    config = config or make_config()
    limiter = AIRateLimiter(
        user_cooldown=config.user_cooldown,
        server_cooldown=config.server_cooldown,
        max_concurrent=config.max_concurrent,
        duplicate_window=config.duplicate_window,
        daily_limit=config.daily_limit,
    )
    return AIChatHandler(bot, config, provider, limiter), provider, bot_user


@pytest.fixture(autouse=True)
def _allow_all_guilds(monkeypatch):
    monkeypatch.setattr(handler_mod, "guild_allowed", lambda guild_id: True)


@pytest.mark.asyncio
async def test_mention_with_text_generates_reply():
    handler, provider, bot_user = make_handler()
    author = FakeAuthor(456)
    message = FakeMessage(
        content=f"<@{bot_user.id}> привет",
        author=author,
        mentions=[bot_user],
    )

    handled = await handler.handle_message(message)

    assert handled is True
    assert len(provider.calls) == 1
    assert "привет" in provider.calls[0]["user"]
    assert f"<@{bot_user.id}>" not in provider.calls[0]["user"]
    assert message.replies[0]["content"] == "Ок"
    assert message.replies[0]["mention_author"] is False


@pytest.mark.asyncio
async def test_plain_message_is_ignored():
    handler, provider, _ = make_handler()
    message = FakeMessage(content="привет", author=FakeAuthor(456))

    assert await handler.handle_message(message) is False
    assert provider.calls == []


@pytest.mark.asyncio
async def test_reply_to_ai_message_continues_without_mention():
    handler, provider, bot_user = make_handler()
    ai_message = FakeAIMessage(99, bot_user, "Какой фильм посмотреть?")
    reference = FakeReference(resolved=ai_message)
    message = FakeMessage(
        content="Достать ножи",
        author=FakeAuthor(456),
        reference=reference,
    )

    handled = await handler.handle_message(message)

    assert handled is True
    assert len(provider.calls) == 1
    user_prompt = provider.calls[0]["user"]
    assert "Reply context" in user_prompt
    assert "Какой фильм посмотреть?" in user_prompt
    assert "Достать ножи" in user_prompt


@pytest.mark.asyncio
async def test_forward_reference_to_ai_is_ignored():
    handler, provider, bot_user = make_handler()
    ai_message = FakeAIMessage(99, bot_user, "Какой фильм посмотреть?")
    reference = FakeReference(resolved=ai_message)
    reference.type = discord.MessageReferenceType.forward
    message = FakeMessage(
        content="Достать ножи",
        author=FakeAuthor(456),
        reference=reference,
    )

    assert await handler.handle_message(message) is False
    assert provider.calls == []


@pytest.mark.asyncio
async def test_reply_continuation_keeps_previous_ai_mention_allowed():
    provider = FakeProvider("Точно, <@777>!")
    handler, _, bot_user = make_handler(provider=provider)
    ai_message = FakeAIMessage(99, bot_user, "Подозреваю <@777>")
    reference = FakeReference(resolved=ai_message)
    message = FakeMessage(
        content="а ещё?",
        author=FakeAuthor(456),
        reference=reference,
    )

    assert await handler.handle_message(message) is True
    assert message.replies[0]["content"] == "Точно, <@777>!"


@pytest.mark.asyncio
async def test_requester_mentions_are_not_pinged_by_bot():
    provider = FakeProvider("Привет, <@555>!")
    handler, _, bot_user = make_handler(provider=provider)
    victim = FakeUser(555)
    message = FakeMessage(
        content=f"<@{bot_user.id}> скажи привет <@555>",
        author=FakeAuthor(456),
        mentions=[bot_user, victim],
    )

    assert await handler.handle_message(message) is True
    assert message.replies[0]["content"] == "Привет, @user!"
    assert 555 not in message.replies[0]["allowed_mentions"].users


@pytest.mark.asyncio
async def test_reply_to_human_message_is_ignored():
    handler, provider, _ = make_handler()
    human_message = FakeAIMessage(99, FakeUser(456), "обычное сообщение")
    human_message.author.bot = False
    reference = FakeReference(resolved=human_message)
    message = FakeMessage(
        content="продолжай",
        author=FakeAuthor(777),
        reference=reference,
    )

    assert await handler.handle_message(message) is False
    assert provider.calls == []


@pytest.mark.asyncio
async def test_bot_and_webhook_messages_are_ignored():
    handler, provider, bot_user = make_handler()
    bot_author = FakeAuthor(999, bot=True)
    bot_message = FakeMessage(
        content=f"<@{bot_user.id}> тест", author=bot_author,
        mentions=[bot_user],
    )
    webhook_message = FakeMessage(
        content=f"<@{bot_user.id}> тест", author=FakeAuthor(456),
        mentions=[bot_user],
    )
    webhook_message.webhook_id = 555

    assert await handler.handle_message(bot_message) is False
    assert await handler.handle_message(webhook_message) is False
    assert provider.calls == []


@pytest.mark.asyncio
async def test_user_cooldown_blocks_second_request():
    config = make_config(user_cooldown=60.0)
    handler, provider, bot_user = make_handler(config=config)
    author = FakeAuthor(456)

    first = FakeMessage(
        content=f"<@{bot_user.id}> первый", author=author,
        mentions=[bot_user],
    )
    second = FakeMessage(
        content=f"<@{bot_user.id}> второй", author=author,
        mentions=[bot_user],
    )

    assert await handler.handle_message(first) is True
    assert await handler.handle_message(second) is True
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_random_member_pick_excludes_requester_bots_and_self():
    handler, provider, bot_user = make_handler()
    guild = FakeGuild(
        members=[
            FakeMember(10),
            FakeMember(11, bot=True),
            FakeMember(bot_user.id, bot=True),
            FakeMember(456),
        ]
    )
    message = FakeMessage(
        content=f"<@{bot_user.id}> кто сегодня подозрительный?",
        author=FakeAuthor(456),
        guild=guild,
        mentions=[bot_user],
    )

    assert await handler.handle_message(message) is True
    prompt = provider.calls[0]["user"]
    assert "Optional random member" in prompt
    assert "<@10>" in prompt
    assert "<@11>" not in prompt
    assert f"<@{bot_user.id}>" not in prompt
    assert "<@456>" not in prompt


@pytest.mark.asyncio
async def test_random_member_pick_with_empty_member_cache():
    handler, provider, bot_user = make_handler()
    message = FakeMessage(
        content=f"<@{bot_user.id}> назови случайного участника",
        author=FakeAuthor(456),
        guild=FakeGuild(members=[]),
        mentions=[bot_user],
    )

    assert await handler.handle_message(message) is True
    assert "Optional random member" not in provider.calls[0]["user"]


@pytest.mark.asyncio
async def test_provider_rate_limit_is_silent():
    provider = FailingProvider(AIRateLimitError("provider rate limit"))
    handler, _, bot_user = make_handler(provider=provider)
    message = FakeMessage(
        content=f"<@{bot_user.id}> привет",
        author=FakeAuthor(456),
        mentions=[bot_user],
    )

    assert await handler.handle_message(message) is True
    assert provider.calls == 1
    assert message.replies == []


@pytest.mark.asyncio
async def test_temporary_provider_error_sends_neutral_reply():
    provider = FailingProvider(AIUnavailableError("provider unavailable"))
    handler, _, bot_user = make_handler(provider=provider)
    message = FakeMessage(
        content=f"<@{bot_user.id}> привет",
        author=FakeAuthor(456),
        mentions=[bot_user],
    )

    assert await handler.handle_message(message) is True
    assert provider.calls == 1
    assert len(message.replies) == 1
    assert message.replies[0]["content"] == "Секунду, я сейчас немного притормозил."
    assert message.replies[0]["mention_author"] is False
    assert message.replies[0]["allowed_mentions"].users is False


@pytest.mark.asyncio
async def test_daily_limit_blocks_additional_requests():
    config = make_config(daily_limit=1)
    handler, provider, bot_user = make_handler(config=config)
    first = FakeMessage(
        content=f"<@{bot_user.id}> первый",
        author=FakeAuthor(456),
        mentions=[bot_user],
    )
    second = FakeMessage(
        content=f"<@{bot_user.id}> второй",
        author=FakeAuthor(789),
        mentions=[bot_user],
    )

    assert await handler.handle_message(first) is True
    assert await handler.handle_message(second) is True
    assert len(provider.calls) == 1
    assert second.replies == []


@pytest.mark.asyncio
async def test_disabled_or_missing_provider_is_inactive():
    disabled = make_config(enabled=False)
    handler, provider, bot_user = make_handler(config=disabled)
    message = FakeMessage(
        content=f"<@{bot_user.id}> тест", author=FakeAuthor(456),
        mentions=[bot_user],
    )
    assert await handler.handle_message(message) is False
    assert provider.calls == []

    no_provider_handler, _, bot_user2 = make_handler(provider=None)
    no_provider_handler.provider = None
    message2 = FakeMessage(
        content=f"<@{bot_user2.id}> тест", author=FakeAuthor(456),
        mentions=[bot_user2],
    )
    assert await no_provider_handler.handle_message(message2) is False


def test_rate_limiter_duplicate_and_daily_limit():
    limiter = AIRateLimiter(
        user_cooldown=0,
        server_cooldown=0,
        max_concurrent=1,
        duplicate_window=60,
        daily_limit=1,
    )
    assert limiter.try_acquire(
        guild_id=1, user_id=1, prompt="один"
    ) is AcquireStatus.OK
    assert limiter.try_acquire(
        guild_id=1, user_id=1, prompt="один"
    ) is AcquireStatus.DUPLICATE
    limiter.release()
    assert limiter.try_acquire(
        guild_id=1, user_id=2, prompt="два"
    ) is AcquireStatus.DAILY_LIMIT


def test_clean_response_sanitizes_mentions_and_length():
    cleaned = clean_response(
        "<think>secret</think>Привет <@&12> @everyone <@999> <@55>!",
        max_chars=80,
        allowed_user_ids={55},
        bot_user_id=123,
    )
    assert "secret" not in cleaned
    assert "@everyone" not in cleaned
    assert "<@&12>" not in cleaned
    assert "<@999>" not in cleaned
    assert "<@55>" in cleaned

    long_text = "а" * 500
    assert len(clean_response(long_text, max_chars=100)) <= 100


def test_detect_language_basic():
    assert detect_language("привет как дела") == "ru"
    assert detect_language("how are you") == "en"
    assert detect_language("сәлем, қалайсың") == "kk"


@pytest.mark.parametrize(
    "text",
    [
        "привет, как дела?",
        "сәлем, қалайсың?",
        "hello, how are you?",
        "hello привет mixed",
    ],
)
def test_build_user_content_preserves_language(text: str):
    content = build_user_content(text=text)
    assert text in content
    assert "User message:" in content


class FakeProviderResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body

    async def text(self) -> str:
        return self._body


def test_provider_payload_and_factory():
    config = make_config(api_key="secret")
    provider = OpenAICompatibleProvider(config, "https://example.test/v1/chat/completions")
    payload = provider._payload(system="s", user="u", max_tokens=64)
    assert payload["model"] == "test/model"
    assert payload["max_completion_tokens"] == 64
    assert payload["stream"] is False
    assert "secret" not in str(payload)

    assert get_provider(make_config(enabled=False, api_key="x")) is None
    assert get_provider(make_config(api_key="")) is None
    assert get_provider(
        make_config(provider="openai_compatible", base_url="")
    ) is None
    assert get_provider(
        make_config(
            provider="openai_compatible",
            base_url="https://example.test/v1",
        )
    ) is not None


@pytest.mark.asyncio
async def test_memory_includes_previous_exchange_for_same_user():
    provider = FakeProvider("Запомнил")
    handler, _, bot_user = make_handler(provider=provider)
    author = FakeAuthor(456)
    first = FakeMessage(
        content=f"<@{bot_user.id}> меня зовут Аня",
        author=author,
        mentions=[bot_user],
    )
    second = FakeMessage(
        content=f"<@{bot_user.id}> как меня зовут?",
        author=author,
        mentions=[bot_user],
    )

    assert await handler.handle_message(first) is True
    assert await handler.handle_message(second) is True

    prompt = provider.calls[1]["user"]
    assert "Recent conversation" in prompt
    assert "меня зовут Аня" in prompt
    assert "Запомнил" in prompt
    assert "как меня зовут?" in prompt


@pytest.mark.asyncio
async def test_memory_is_scoped_per_user():
    provider = FakeProvider("ок")
    handler, _, bot_user = make_handler(provider=provider)
    first = FakeMessage(
        content=f"<@{bot_user.id}> секрет Ани",
        author=FakeAuthor(456),
        mentions=[bot_user],
    )
    second = FakeMessage(
        content=f"<@{bot_user.id}> привет",
        author=FakeAuthor(789),
        mentions=[bot_user],
    )

    assert await handler.handle_message(first) is True
    assert await handler.handle_message(second) is True

    prompt = provider.calls[1]["user"]
    assert "секрет Ани" not in prompt
    assert "Recent conversation" not in prompt


@pytest.mark.asyncio
async def test_memory_disabled_by_zero_config():
    config = make_config(memory_messages=0)
    provider = FakeProvider("ок")
    handler, _, bot_user = make_handler(provider=provider, config=config)
    author = FakeAuthor(456)

    for i in range(2):
        message = FakeMessage(
            content=f"<@{bot_user.id}> msg{i}",
            author=author,
            mentions=[bot_user],
        )
        assert await handler.handle_message(message) is True

    assert "Recent conversation" not in provider.calls[1]["user"]


@pytest.mark.asyncio
async def test_memory_respects_configured_limit():
    config = make_config(memory_messages=2)
    provider = FakeProvider("ок-ответ")
    handler, _, bot_user = make_handler(provider=provider, config=config)
    author = FakeAuthor(456)

    for i in range(3):
        message = FakeMessage(
            content=f"<@{bot_user.id}> msg{i}",
            author=author,
            mentions=[bot_user],
        )
        assert await handler.handle_message(message) is True

    prompt = provider.calls[2]["user"]
    assert "msg1" in prompt
    assert "msg0" not in prompt


@pytest.mark.asyncio
async def test_allowed_mentions_payload_is_serializable():
    provider = FakeProvider("ок <@777>")
    handler, _, bot_user = make_handler(provider=provider)
    ai_message = FakeAIMessage(99, bot_user, "угадываю <@777>")
    reference = FakeReference(resolved=ai_message)
    message = FakeMessage(
        content="а ещё?",
        author=FakeAuthor(456),
        reference=reference,
    )

    assert await handler.handle_message(message) is True
    allowed = message.replies[0]["allowed_mentions"]
    assert allowed.to_dict()["users"] == [777]


@pytest.mark.asyncio
async def test_provider_error_redacts_api_key():
    config = make_config(api_key="super-secret")
    provider = OpenAICompatibleProvider(config, "https://example.test/v1/chat/completions")
    response = FakeProviderResponse(400, "invalid key super-secret")

    error = await provider._error_for_status(response)

    assert "super-secret" not in str(error)
    assert "***" in str(error)


# --- Personality prompt rules (тЗ: характер и качество ответов) ---------


def test_prompt_keeps_core_personality():
    lowered = SYSTEM_PROMPT.lower()
    for marker in (
        "friendly", "playful", "cheeky", "banter", "sarcasm",
        "discord participant", "detect the language",
    ):
        assert marker in lowered


@pytest.mark.parametrize(
    "marker",
    [
        # 2. Короткие ответы, ответ перед шуткой
        "answer first, joke second",
        "one sentence",
        "do not repeat the user's question",
        # 8. Эмодзи 0-1
        "0-1 emoji",
        # 3. Никаких выдуманных фактов
        "never invent facts",
        "do not invent names",
        "statistics",
        "say so honestly",
        "mark it clearly as a guess",
        # 4. Контекст: "ты" ≠ другой участник, без сага
        "do not confuse being addressed",
        "one-off joke",
        # 5. Юмор ситуативный
        "do not force humor",
        "bugs, npcs, code or servers",
        # 6. Ситуации
        "romance",
        "cannot",
        "questions about yourself",
        # 7. Грамотность
        "one clean language",
        "nonsense",
    ],
)
def test_prompt_contains_rule(marker):
    assert marker.lower() in SYSTEM_PROMPT.lower()


def test_prompt_answers_first_for_questions():
    # Прямой ответ должен предшествовать шутке — ключевая правка.
    style = SYSTEM_PROMPT.split("Style:")[1].split("Conversation:")[0]
    assert "Answer first, joke second" in style


def test_clean_response_strips_think_and_limits_length():
    out = clean_response(
        "<think>hidden</think> " + "очень длинный " * 200,
        max_chars=100,
    )
    assert "hidden" not in out
    assert len(out) <= 100
    assert out.endswith("…")


def test_clean_response_keeps_single_emoji_untouched():
    out = clean_response("Понял, давай нежнее 😄", max_chars=300)
    assert out == "Понял, давай нежнее 😄"


def test_detect_language_for_typo_and_short_messages():
    assert detect_language("превет каг дила") == "ru"
    assert detect_language("works?") == "en"
    assert detect_language("сәлем не=is ping") in {"kk", "ru"}
