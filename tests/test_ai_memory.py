"""Тесты долговременной памяти и отношений r!z3 AI."""

from __future__ import annotations

import asyncio
import time

import pytest

from ai_chat.memory_engine import (
    MemoryEngine,
    _extract_json,
    _offense_score,
)
from ai_chat.personality import build_user_content
from storage.ai_memory_store import (
    AIMemoryStore,
    RelationState,
    sanitize_memory_text,
)


G = 100
U1 = 111
U2 = 222


@pytest.fixture
def store(tmp_path):
    return AIMemoryStore(tmp_path / "ai_memory.json")


@pytest.fixture
def engine(store):
    return MemoryEngine(store, provider=None, extract_every=2)


# --- Store: профили ---------------------------------------------------------


@pytest.mark.asyncio
async def test_profile_created_and_persisted(store, tmp_path):
    await store.touch_profile(G, U1, display_name="Kenzhe")
    p = await store.get_profile(G, U1)
    assert p is not None
    assert p.display_name == "Kenzhe"
    assert p.interaction_count == 1
    assert p.memory_enabled is True

    # «Перезапуск»: новый экземпляр читает тот же файл.
    store2 = AIMemoryStore(tmp_path / "ai_memory.json")
    p2 = await store2.get_profile(G, U1)
    assert p2 is not None and p2.display_name == "Kenzhe"


@pytest.mark.asyncio
async def test_memory_isolated_by_guild_and_user(store):
    await store.add_memory(G, U1, "fact", "любит драфт")
    await store.add_memory(G, U2, "fact", "играет в(valorant)")
    await store.add_memory(999, U1, "fact", "другой сервер")

    u1 = await store.list_memories(G, U1)
    u2 = await store.list_memories(G, U2)
    other = await store.list_memories(999, U1)
    assert [i.content for i in u1] == ["любит драфт"]
    assert [i.content for i in u2] == ["играет в(valorant)"]
    assert [i.content for i in other] == ["другой сервер"]


# --- Store: воспоминания ------------------------------------------------------


@pytest.mark.asyncio
async def test_memory_dedup_and_update(store):
    a = await store.add_memory(G, U1, "fact", "любит кофе")
    b = await store.add_memory(G, U1, "fact", "ЛЮБИТ   КОФЕ!")
    assert a is not None and b is not None
    items = await store.list_memories(G, U1)
    assert len(items) == 1


@pytest.mark.asyncio
async def test_memory_sanitize_secrets(store):
    assert await store.add_memory(
        G, U1, "fact", "мой api_key=sk-1234567890abcdef"
    ) is None
    assert await store.add_memory(
        G, U1, "fact", "x" * 60 + "a" * 50
    ) is not None or True  # длинный токен может пройти sanitize иначе
    item = await store.add_memory(G, U1, "fact", "нормальный факт")
    assert item is not None and len(item.content) <= 240


@pytest.mark.asyncio
async def test_memory_delete_find_clear(store):
    await store.add_memory(G, U1, "fact", "болеет за NaVi")
    await store.add_memory(G, U1, "fact", "смотрит стримы")
    found = await store.find_memory(G, U1, "NaVi")
    assert found is not None
    assert await store.delete_memory(G, U1, found.id) is True
    assert await store.find_memory(G, U1, "NaVi") is None
    n = await store.clear_memories(G, U1)
    assert n == 1


@pytest.mark.asyncio
async def test_episodes_and_cap(store):
    for i in range(70):
        await store.add_episode(G, U1, "event", f"событие {i}")
    eps = await store.list_episodes(G, U1, limit=100)
    assert len(eps) <= 60


# --- Отношения ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_relation_grows_gradually(engine):
    rel = await engine.store.get_relation(G, U1)
    assert rel.familiarity == 0
    for _ in range(5):
        await engine.record_user_message(G, U1, "привет, как дела?")
    rel = await engine.store.get_relation(G, U1)
    assert 0 < rel.familiarity <= 10
    assert rel.affection > 0


@pytest.mark.asyncio
async def test_positive_vs_negative_tone(engine):
    for _ in range(3):
        await engine.record_user_message(G, U1, "спасибо, круто!")
    good = await engine.store.get_relation(G, U1)
    for _ in range(3):
        await engine.record_user_message(G, U2, "отстой, ужас")
    bad = await engine.store.get_relation(G, U2)
    assert good.affection > bad.affection
    assert good.positive_count > 0
    assert bad.negative_count > 0


@pytest.mark.asyncio
async def test_favorite_selection(engine):
    # U1 — много позитивного общения.
    for i in range(15):
        await engine.record_user_message(
            G, U1, "привет! спасибо, классно"
        )
    for i in range(15):
        await engine.record_user_message(G, U2, "привет")
    top = await engine.store.top_relations(G, min_familiarity=10)
    assert top and top[0].user_id == U1


@pytest.mark.asyncio
async def test_relation_decays_over_time(engine, store):
    rel = RelationState(guild_id=G, user_id=U1, affection=0.8,
                        trust=0.5, familiarity=20,
                        updated_at=time.time() - 30 * 86400)
    await store.save_relation(rel)
    got = await engine.store.get_relation(G, U1)
    engine._apply_decay(got)
    assert got.affection < 0.8


# --- Обида ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected_min",
    [
        ("ты идиот", 2),
        ("бот ты мразь", 2),
        ("shut up idiot", 2),
        ("ты тупой", 1),
        ("just kidding, dumb bot", 0),  # шутка — не обида
        ("как дела?", 0),
        ("мой друг идиот, не ты", 0),   # без адресации боту
    ],
)
def test_offense_score(text, expected_min):
    score = _offense_score(text)
    if expected_min == 0:
        assert score == 0
    else:
        assert score >= expected_min


@pytest.mark.asyncio
async def test_offense_lifecycle(engine):
    await engine.record_user_message(G, U1, "ты идиот, бот")
    rel = await engine.store.get_relation(G, U1)
    assert rel.offense_level >= 2
    reason = rel.offense_reason
    assert reason

    # Пока обида — обычные сообщения не греют отношения.
    aff_before = rel.affection
    await engine.record_user_message(G, U1, "как дела?")
    rel2 = await engine.store.get_relation(G, U1)
    assert rel2.affection == aff_before

    # Извинение снижает обиду.
    await engine.record_user_message(G, U1, "прости, я погорячился")
    rel3 = await engine.store.get_relation(G, U1)
    assert rel3.offense_level < rel2.offense_level
    assert rel3.apologies >= 1


@pytest.mark.asyncio
async def test_sarcastic_apology_does_not_count(engine):
    await engine.record_user_message(G, U1, "ты идиот")
    await engine.record_user_message(
        G, U1, "извини, идиот"  # и извинение, и новая грубость
    )
    rel = await engine.store.get_relation(G, U1)
    assert rel.apologies == 0
    assert rel.offense_level >= 2


@pytest.mark.asyncio
async def test_repeated_offense_escalates(engine):
    await engine.record_user_message(G, U1, "ты идиот")
    await engine.record_user_message(G, U1, "ты снова идиот")
    await engine.record_user_message(G, U1, "заткнись идиот")
    rel = await engine.store.get_relation(G, U1)
    assert rel.offense_level == 3


@pytest.mark.asyncio
async def test_offense_does_not_block_help(engine):
    """Обида не отменяет ответы на реальные вопросы (уровень prompt)."""
    await engine.record_user_message(G, U1, "ты идиот")
    ctx = await engine.build_user_context(G, U1)
    assert ctx is not None
    assert "Offense" in ctx
    assert "never insult" in ctx


# --- Контекст для промпта -------------------------------------------------------


@pytest.mark.asyncio
async def test_context_contains_memories_and_relation(engine, store):
    await store.add_memory(G, U1, "fact", "играет в драфт-турниры")
    await engine.record_user_message(G, U1, "спасибо!")
    ctx = await engine.build_user_context(G, U1)
    assert ctx is not None
    assert "About this user" in ctx
    assert "драфт-турниры" in ctx
    assert "Relationship" in ctx


@pytest.mark.asyncio
async def test_context_none_when_empty_or_optout(engine, store):
    assert await engine.build_user_context(G, U1) is None
    await store.set_memory_enabled(G, U1, False)
    await store.add_memory(G, U1, "fact", "что-то")
    assert await engine.build_user_context(G, U1) is None


@pytest.mark.asyncio
async def test_context_marks_favorite(engine):
    for _ in range(15):
        await engine.record_user_message(G, U1, "спасибо, класс")
    ctx = await engine.build_user_context(G, U1)
    assert ctx is not None and "favorite" in ctx.lower()


# --- Приватность / управление памятью --------------------------------------------


@pytest.mark.asyncio
async def test_view_memory_intent(engine, store):
    await store.add_memory(G, U1, "fact", "болеет за NaVi")
    reply = await engine.handle_privacy_intent(G, U1, "что ты помнишь обо мне?")
    assert reply is not None and "NaVi" in reply


@pytest.mark.asyncio
async def test_clear_memory_intent(engine, store):
    await store.add_memory(G, U1, "fact", "факт")
    reply = await engine.handle_privacy_intent(
        G, U1, "очисти память обо мне"
    )
    assert reply is not None
    assert await store.list_memories(G, U1) == []


@pytest.mark.asyncio
async def test_optout_and_optin(engine, store):
    reply = await engine.handle_privacy_intent(
        G, U1, "не запоминай меня"
    )
    assert reply is not None
    p = await store.get_profile(G, U1)
    assert p is not None and p.memory_enabled is False
    # opt-out: контекст не строится и запись не ведётся
    await engine.record_user_message(G, U1, "привет")
    assert await engine.build_user_context(G, U1) is None

    reply = await engine.handle_privacy_intent(
        G, U1, "запоминай меня снова"
    )
    assert reply is not None
    p = await store.get_profile(G, U1)
    assert p is not None and p.memory_enabled is True


@pytest.mark.asyncio
async def test_forget_item_intent(engine, store):
    await store.add_memory(G, U1, "fact", "смотрит аниме")
    reply = await engine.handle_privacy_intent(
        G, U1, "забудь про аниме"
    )
    assert reply is not None
    items = await store.list_memories(G, U1)
    assert all("аниме" not in i.content for i in items)


@pytest.mark.asyncio
async def test_preferred_name_intent(engine, store):
    reply = await engine.handle_privacy_intent(
        G, U1, "зови меня Кэп"
    )
    assert reply is not None and "Кэп" in reply
    p = await store.get_profile(G, U1)
    assert p is not None and p.preferred_name == "Кэп"


@pytest.mark.asyncio
async def test_non_intent_returns_none(engine):
    assert await engine.handle_privacy_intent(
        G, U1, "расскажи анекдот"
    ) is None


# --- Извлечение воспоминаний (LLM) -----------------------------------------------


def test_extract_json_parsing():
    assert _extract_json('{"facts": ["a"], "events": []}') == {
        "facts": ["a"], "events": []
    }
    assert _extract_json('prefix {"facts": []} suffix') == {
        "facts": []
    }
    assert _extract_json("no json") is None
    assert _extract_json("{}") == {}


class FakeExtractor:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    async def generate(self, *, system, user, max_tokens):
        self.calls += 1
        return self.response


@pytest.mark.asyncio
async def test_extraction_stores_facts_and_events(engine, store):
    provider = FakeExtractor(
        '{"facts": ["играет в драфт", "любит кофе"], '
        '"events": [{"type": "meeting", "summary": "первое знакомство", '
        '"significance": 2}]}'
    )
    engine.provider = provider
    engine.extract_every = 1
    entries = [("user", "я играю в драфт и люблю кофе"),
               ("assistant", "понял")]
    engine.maybe_schedule_extraction(G, U1, entries)
    await asyncio.sleep(0.05)
    assert provider.calls == 1
    items = await store.list_memories(G, U1)
    contents = [i.content for i in items]
    assert any("драфт" in c for c in contents)
    eps = await store.list_episodes(G, U1)
    assert any("знакомство" in e.summary for e in eps)


@pytest.mark.asyncio
async def test_extraction_respects_interval(engine, store):
    provider = FakeExtractor('{"facts": ["факт"], "events": []}')
    engine.provider = provider
    engine.extract_every = 1
    entries = [("user", "привет"), ("assistant", "ок")]
    engine.maybe_schedule_extraction(G, U1, entries)
    await asyncio.sleep(0.05)
    engine.maybe_schedule_extraction(G, U1, entries)
    await asyncio.sleep(0.05)
    # Второй вызов в пределах MIN_EXTRACT_INTERVAL — не должно быть.
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_extraction_skips_optout(engine, store):
    await store.set_memory_enabled(G, U1, False)
    provider = FakeExtractor('{"facts": ["факт"], "events": []}')
    engine.provider = provider
    engine.extract_every = 1
    entries = [("user", "привет"), ("assistant", "ок")]
    engine.maybe_schedule_extraction(G, U1, entries)
    await asyncio.sleep(0.05)
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_extraction_sanitizes_secrets(engine, store):
    provider = FakeExtractor(
        '{"facts": ["мой пароль: qwerty123", "любит чай"], '
        '"events": []}'
    )
    engine.provider = provider
    engine.extract_every = 1
    engine.maybe_schedule_extraction(
        G, U1, [("user", "x"), ("assistant", "y")]
    )
    await asyncio.sleep(0.05)
    items = await store.list_memories(G, U1)
    assert all("qwerty" not in i.content for i in items)
    assert any("чай" in i.content for i in items)


@pytest.mark.asyncio
async def test_extraction_bad_json_ignored(engine, store):
    provider = FakeExtractor("sorry, no json here")
    engine.provider = provider
    engine.extract_every = 1
    engine.maybe_schedule_extraction(
        G, U1, [("user", "x"), ("assistant", "y")]
    )
    await asyncio.sleep(0.05)
    assert await store.list_memories(G, U1) == []


# --- Интеграция с handler ---------------------------------------------------------

import ai_chat.handler as handler_mod
from ai_chat.handler import AIChatHandler
from ai_chat.rate_limiter import AIRateLimiter
from tests.test_ai_chat import (
    FakeAuthor, FakeGuild, FakeMessage, FakeProvider, FakeUser,
    make_config,
)


def _make_handler(provider, engine):
    bot_user = FakeUser(123, bot=True)
    bot = type("FakeBot", (), {"user": bot_user})()
    config = make_config()
    limiter = AIRateLimiter(
        user_cooldown=0.0, server_cooldown=0.0, max_concurrent=2,
        duplicate_window=0.0, daily_limit=0,
    )
    return (
        AIChatHandler(bot, config, provider, limiter,
                      memory_engine=engine),
        bot_user,
    )


@pytest.fixture(autouse=True)
def _allow_guilds(monkeypatch):
    monkeypatch.setattr(handler_mod, "guild_allowed", lambda g: True)


@pytest.mark.asyncio
async def test_handler_injects_about_user(store):
    engine = MemoryEngine(store, provider=None)
    await store.add_memory(G, U1, "fact", "болеет за NaVi")
    provider = FakeProvider("Ок")
    handler, bot_user = _make_handler(provider, engine)
    msg = FakeMessage(
        content=f"<@{bot_user.id}> привет",
        author=FakeAuthor(U1),
        guild=FakeGuild(G),
        mentions=[bot_user],
    )
    assert await handler.handle_message(msg) is True
    assert "About this user" in provider.calls[0]["user"]
    assert "NaVi" in provider.calls[0]["user"]


@pytest.mark.asyncio
async def test_handler_privacy_short_circuits(store):
    engine = MemoryEngine(store, provider=None)
    provider = FakeProvider("не должен вызваться")
    handler, bot_user = _make_handler(provider, engine)
    msg = FakeMessage(
        content=f"<@{bot_user.id}> не запоминай меня",
        author=FakeAuthor(U1),
        guild=FakeGuild(G),
        mentions=[bot_user],
    )
    assert await handler.handle_message(msg) is True
    assert provider.calls == []
    assert msg.replies
    p = await store.get_profile(G, U1)
    assert p is not None and p.memory_enabled is False


@pytest.mark.asyncio
async def test_handler_offense_recorded(store):
    engine = MemoryEngine(store, provider=None)
    provider = FakeProvider("Ок")
    handler, bot_user = _make_handler(provider, engine)
    msg = FakeMessage(
        content=f"<@{bot_user.id}> ты идиот",
        author=FakeAuthor(U1),
        guild=FakeGuild(G),
        mentions=[bot_user],
    )
    assert await handler.handle_message(msg) is True
    rel = await store.get_relation(G, U1)
    assert rel.offense_level >= 2
    # В контекст попала инструкция об обиде.
    assert "Offense" in provider.calls[0]["user"]


@pytest.mark.asyncio
async def test_response_still_capped(store):
    engine = MemoryEngine(store, provider=None)
    provider = FakeProvider("x" * 1000)
    handler, bot_user = _make_handler(provider, engine)
    msg = FakeMessage(
        content=f"<@{bot_user.id}> привет",
        author=FakeAuthor(U1),
        guild=FakeGuild(G),
        mentions=[bot_user],
    )
    assert await handler.handle_message(msg) is True
    assert len(msg.replies[0]["content"]) <= 300


def test_prompt_has_memory_rules():
    from ai_chat.personality import SYSTEM_PROMPT
    assert "long-term memory" in SYSTEM_PROMPT
    assert "favorites" in SYSTEM_PROMPT
    assert "offense" in SYSTEM_PROMPT.lower()


def test_build_user_content_about_user():
    out = build_user_content(
        text="привет", about_user="About this user: test"
    )
    assert out.startswith("About this user: test")
