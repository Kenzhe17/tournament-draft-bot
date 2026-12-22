"""Тесты инициативного общения r!z3 AI."""

from __future__ import annotations

import asyncio
import random
import time

import pytest

from ai_chat.memory_engine import MemoryEngine
from ai_chat.proactive import ProactiveEngine
from storage.ai_memory_store import AIMemoryStore

G = 100
U1 = 111
U2 = 222
CH = 555


class FakeChannel:
    def __init__(self, channel_id=CH, guild_id=G):
        self.id = channel_id
        self.guild = FakeGuild(guild_id) if guild_id else None
        self.sent = []

    async def send(self, content, *, allowed_mentions=None):
        self.sent.append(
            {"content": content, "allowed_mentions": allowed_mentions}
        )
        return type("Msg", (), {"id": 9000 + len(self.sent)})()


class FakeBot:
    def __init__(self, guilds, channels):
        self.guilds = guilds
        self._channels = channels

    def get_channel(self, cid):
        return self._channels.get(cid)

    async def fetch_channel(self, cid):
        return self._channels.get(cid)


class FakeGuild:
    def __init__(self, gid):
        self.id = gid


class FakeProvider:
    def __init__(self, response="Привет! Как дела?"):
        self.response = response
        self.calls = []

    async def generate(self, *, system, user, max_tokens):
        self.calls.append({"system": system, "user": user})
        return self.response


@pytest.fixture
def store(tmp_path):
    return AIMemoryStore(tmp_path / "ai_memory.json")


@pytest.fixture
def env(store):
    memory = MemoryEngine(store, provider=None)
    channel = FakeChannel()
    bot = FakeBot([FakeGuild(G)], {CH: channel})
    provider = FakeProvider()
    proactive = ProactiveEngine(
        store, memory, provider, bot,
        enabled=True, chance=1.0, active_threshold=30,
        quiet_start=0, quiet_end=0, rng=__import__("random").Random(1),
    )
    return proactive, memory, provider, bot, channel, store


async def _make_close_friend(store, uid=U1, msgs=15, channel=CH):
    for _ in range(msgs):
        await store.touch_profile(G, uid, display_name="u")
    rel = await store.get_relation(G, uid)
    rel.familiarity = 20
    rel.affection = 0.6
    rel.trust = 0.5
    await store.save_relation(rel)
    await store.touch_outreach_channel(G, uid, channel)


# --- Отправка -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_outreach_to_close_friend(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    assert await proactive.tick() is True
    assert len(channel.sent) == 1
    assert f"<@{U1}>" in channel.sent[0]["content"]
    outreach = await store.get_outreach(G, U1)
    assert outreach["attempts"] == 1
    assert outreach["pending_msg_id"] > 0


@pytest.mark.asyncio
async def test_no_repeat_without_reply(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    await proactive.tick()
    assert await proactive.tick() is False
    assert len(channel.sent) == 1


@pytest.mark.asyncio
async def test_reply_resets_pending(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    await proactive.tick()
    await proactive.note_exchange(G, U1, CH)
    outreach = await store.get_outreach(G, U1)
    assert outreach["pending_msg_id"] == 0
    assert outreach["ignored"] == 0


@pytest.mark.asyncio
async def test_ignored_increases_backoff(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    await proactive.tick()
    # pending «протух» (>48ч) — эмулируем старым pending_since
    async with store._lock:
        raw = store._data["outreach"][f"{G}:{U1}"]
        raw["pending_since"] = time.time() - 200000
        raw["pending_msg_id"] = 1
        store._persist_json()
    await store.note_user_activity(G, U1)
    outreach = await store.get_outreach(G, U1)
    assert outreach["ignored"] == 1
    # Backoff: 2 дня * 2^1 — свежая попытка не пройдёт.
    assert ProactiveEngine._backoff_ok(outreach) is False


@pytest.mark.asyncio
async def test_do_not_contact_blocks(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    await store.set_do_not_contact(G, U1, True)
    assert await proactive.tick() is False
    assert channel.sent == []


@pytest.mark.asyncio
async def test_offense_blocks_outreach(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    rel = await store.get_relation(G, U1)
    rel.offense_level = 2
    await store.save_relation(rel)
    assert await proactive.tick() is False


@pytest.mark.asyncio
async def test_low_familiarity_not_eligible(env):
    proactive, memory, provider, bot, channel, store = env
    await store.touch_outreach_channel(G, U1, CH)
    rel = await store.get_relation(G, U1)
    rel.familiarity = 3  # ниже порога
    await store.save_relation(rel)
    assert await proactive.tick() is False


@pytest.mark.asyncio
async def test_active_bot_suppresses_outreach(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    proactive._ai_activity.extend([time.time()] * 40)
    assert await proactive.tick() is False
    assert channel.sent == []


def test_quiet_hours(env):
    proactive, *_ = env
    # quiet 0-0 → выключено; выставим «сейчас» в тихий час.
    proactive.quiet_start = 0
    proactive.quiet_end = 24
    assert proactive._in_quiet_hours() is True
    proactive.quiet_start = proactive.quiet_end = 0
    assert proactive._in_quiet_hours() is False


@pytest.mark.asyncio
async def test_max_one_per_tick(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store, U1)
    await _make_close_friend(store, U2)
    assert await proactive.tick() is True
    assert len(channel.sent) == 1  # только один адресат


@pytest.mark.asyncio
async def test_outreach_uses_memory_context(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    await store.add_memory(G, U1, "fact", "любит драфт")
    await proactive.tick()
    assert "драфт" in provider.calls[0]["user"]
    assert U1 == int(provider.calls[0]["user"].split("ID: ")[1].split("\n")[0])


@pytest.mark.asyncio
async def test_mass_mention_stripped(env):
    proactive, memory, provider, bot, channel, store = env
    provider.response = "@everyone привет"
    await _make_close_friend(store)
    await proactive.tick()
    assert "@everyone" not in channel.sent[0]["content"]


@pytest.mark.asyncio
async def test_no_channel_no_send(env):
    proactive, memory, provider, bot, channel, store = env
    # Канал не записан — кандидат не выбирается.
    rel = await store.get_relation(G, U1)
    rel.familiarity = 50
    rel.affection = 0.9
    await store.save_relation(rel)
    assert await proactive.tick() is False


# --- do-not-contact интенты ------------------------------------------------------


def test_contact_intent_regex():
    assert ProactiveEngine.wants_no_contact("не пиши мне первым")
    assert ProactiveEngine.wants_no_contact(
        "stop messaging me first please"
    )
    assert not ProactiveEngine.wants_no_contact("привет как дела")
    assert ProactiveEngine.resume_contact("пиши мне первым")
    assert ProactiveEngine.resume_contact("you can message me first")


@pytest.mark.asyncio
async def test_no_contact_reply_flow(env):
    proactive, *_rest = env
    store = proactive.store
    await proactive.set_do_not_contact(G, U1, True)
    outreach = await store.get_outreach(G, U1)
    assert outreach["do_not_contact"] is True
    await proactive.set_do_not_contact(G, U1, False)
    outreach = await store.get_outreach(G, U1)
    assert outreach["do_not_contact"] is False


# --- Интеграция handler ------------------------------------------------------------

import ai_chat.handler as handler_mod
from ai_chat.handler import AIChatHandler
from ai_chat.rate_limiter import AIRateLimiter
from tests.test_ai_chat import (
    FakeAuthor, FakeGuild, FakeMessage, FakeProvider, FakeUser,
    make_config,
)


@pytest.fixture(autouse=True)
def _allow_guilds(monkeypatch):
    monkeypatch.setattr(handler_mod, "guild_allowed", lambda g: True)


@pytest.mark.asyncio
async def test_handler_no_contact_intent(store):
    memory = MemoryEngine(store, provider=None)
    channel = FakeChannel()
    bot = FakeBot([FakeGuild(G)], {CH: channel})
    provider = FakeProvider()
    proactive = ProactiveEngine(
        store, memory, provider, bot, chance=0.0,
        quiet_start=0, quiet_end=0,
    )
    bot_user = FakeUser(123, bot=True)
    hbot = type("FakeBot2", (), {"user": bot_user})()
    handler = AIChatHandler(
        hbot, make_config(), FakeProvider("x"),
        AIRateLimiter(
            user_cooldown=0.0, server_cooldown=0.0, max_concurrent=2,
            duplicate_window=0.0, daily_limit=0,
        ),
        memory_engine=memory, proactive=proactive,
    )
    msg = FakeMessage(
        content=f"<@{bot_user.id}> не пиши мне первым",
        author=FakeAuthor(U1), guild=FakeGuild(G),
        mentions=[bot_user],
    )
    # message.channel нужен для note_exchange — FakeChannel без id
    msg.channel.id = CH
    assert await handler.handle_message(msg) is True
    outreach = await store.get_outreach(G, U1)
    assert outreach["do_not_contact"] is True
    assert msg.replies


# --- Дополнительные гейты (review round 2) ------------------------------------


@pytest.mark.asyncio
async def test_idle_gate_blocks_when_ai_active_recently(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    proactive._last_exchange = time.time()  # ИИ секунду назад отвечал
    assert await proactive.tick() is False
    assert channel.sent == []


@pytest.mark.asyncio
async def test_idle_gate_passes_after_quiet(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    proactive._last_exchange = time.time() - 8000  # > idle_min (7200)
    assert await proactive.tick() is True


@pytest.mark.asyncio
async def test_user_recent_activity_blocks_outreach(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    # Пользователь сам писал боту только что.
    await proactive.note_exchange(G, U1, CH)
    proactive._last_exchange = time.time() - 9000  # обходим idle-гейт
    assert await proactive.tick() is False


@pytest.mark.asyncio
async def test_user_idle_expires(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    await proactive.note_exchange(G, U1, CH)
    async with store._lock:
        raw = store._data["outreach"][f"{G}:{U1}"]
        raw["last_user_ts"] = time.time() - 90000  # > 24ч
        store._persist_json()
    proactive._last_exchange = time.time() - 9000
    assert await proactive.tick() is True


@pytest.mark.asyncio
async def test_dm_or_foreign_channel_rejected(env):
    proactive, memory, provider, bot, channel, store = env
    # Канал без guild (DM) — outreach не отправляется.
    dm = FakeChannel(CH, guild_id=None)
    proactive.bot._channels[CH] = dm
    await _make_close_friend(store)
    assert await proactive.tick() is False
    assert dm.sent == []
    # Чужой guild.
    foreign = FakeChannel(CH, guild_id=999)
    proactive.bot._channels[CH] = foreign
    await store.set_do_not_contact(G, U1, False)
    async with store._lock:
        store._data["outreach"][f"{G}:{U1}"]["last_attempt_ts"] = 0
        store._data["outreach"][f"{G}:{U1}"]["pending_since"] = 0
        store._data["outreach"][f"{G}:{U1}"]["pending_msg_id"] = 0
        store._persist_json()
    assert await proactive.tick() is False
    assert foreign.sent == []


@pytest.mark.asyncio
async def test_third_party_memory_rejected(store):
    engine = MemoryEngine(store, provider=None)
    provider = type("P", (), {
        "calls": [],
        "generate": lambda self, **kw: None,
    })()
    # Прямая проверка фильтра через _store_extraction.
    await engine._store_extraction(G, U1, {
        "facts": [
            "другой пользователь любит кофе",
            "other user is admin",
            "сам любит чай",
        ],
        "events": [{"type": "x", "summary": "other member said hi",
                    "significance": 1}],
    })
    items = await store.list_memories(G, U1)
    contents = [i.content for i in items]
    assert any("чай" in c for c in contents)
    assert all("кофе" not in c and "admin" not in c for c in contents)
    eps = await store.list_episodes(G, U1)
    assert all("other member" not in e.summary for e in eps)


@pytest.mark.asyncio
async def test_third_party_memory_rejected_kk(store):
    """Казахские факты о ДРУГИХ участниках не сохраняются."""
    engine = MemoryEngine(store, provider=None)
    await engine._store_extraction(G, U1, {
        "facts": [
            "басқа пайдаланушы кофе сүйеді",
            "өзге қатысушы админ",
            "басқа біреу келді",
            "мен шай сүйемін",
        ],
        "events": [{"type": "x",
                    "summary": "басқа қатысушы маған көмектесті",
                    "significance": 1}],
    })
    items = await store.list_memories(G, U1)
    contents = [i.content for i in items]
    # Ни один казахский third-party факт не должен сохраниться.
    assert not any(
        "басқа пайдаланушы" in c
        or "өзге қатысушы" in c
        or "басқа біреу" in c
        for c in contents
    )
    eps = await store.list_episodes(G, U1)
    assert all("басқа қатысушы" in e.summary is False for e in eps)
    # Собственные факты на KK при этом сохраняются.
    assert any("шай" in c for c in contents)


@pytest.mark.asyncio
async def test_min_cooldown_after_reply_blocks_next_outreach(env):
    """После ответа юзера — user_idle cooldown даже если backoff прошёл."""
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    await proactive.tick()          # отправили
    await proactive.note_exchange(G, U1, CH)  # юзер ответил
    outreach = await store.get_outreach(G, U1)
    assert outreach["pending_msg_id"] == 0
    # Backoff обнуляем, чтобы проверить именно user_idle.
    async with store._lock:
        raw = store._data["outreach"][f"{G}:{U1}"]
        raw["last_attempt_ts"] = 0
        raw["attempts"] = 0
        store._persist_json()
    proactive._last_exchange = time.time() - 9000
    assert await proactive.tick() is False  # last_user_ts свежий


# --- Глобальный лимит 1 сообщение / 24ч на сервер -----------------------------


@pytest.mark.asyncio
async def test_global_limit_one_per_24h(env):
    """Два подходящих получателя — за 24ч уходит максимум одно."""
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store, U1)
    await _make_close_friend(store, U2)
    assert await proactive.tick() is True
    assert len(channel.sent) == 1
    # Слот занят: второй получатель в то же окно не проходит,
    # даже если первый уже «отправлен» и pending висит.
    assert await proactive.tick() is False
    assert len(channel.sent) == 1


@pytest.mark.asyncio
async def test_global_limit_survives_restart(env, tmp_path):
    """Новый экземпляр store на том же файле видит занятый слот."""
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store, U1)
    await _make_close_friend(store, U2)
    assert await proactive.tick() is True
    store2 = AIMemoryStore(tmp_path / "ai_memory.json")
    proactive.store = store2
    assert await proactive.tick() is False
    assert len(channel.sent) == 1


@pytest.mark.asyncio
async def test_global_limit_expires_after_24h(env):
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store, U1)
    await _make_close_friend(store, U2)
    assert await proactive.tick() is True
    # Эмулируем прошедшие >24ч.
    async with store._lock:
        store._data["outreach_global"][str(G)] = time.time() - 90000
        store._persist_json()
    proactive._last_exchange = time.time() - 9000
    assert await proactive.tick() is True
    assert len(channel.sent) == 2


@pytest.mark.asyncio
async def test_concurrent_slot_claims_single_winner(store):
    """Параллельные claim — ровно один победитель."""
    results = await asyncio.gather(
        store.claim_proactive_slot(G),
        store.claim_proactive_slot(G),
        store.claim_proactive_slot(G),
    )
    assert sum(1 for r in results if r) == 1
    # После release слот снова доступен.
    await store.release_proactive_slot(G)
    assert await store.claim_proactive_slot(G) is True


@pytest.mark.asyncio
async def test_claim_blocked_within_window(store):
    assert await store.claim_proactive_slot(G) is True
    assert await store.claim_proactive_slot(G) is False
    # Другой guild — свой слот.
    assert await store.claim_proactive_slot(999) is True


# --- Случайность и получатель --------------------------------------------------


@pytest.mark.asyncio
async def test_chance_gate_skips_sometimes(env):
    """chance=0 — никогда; chance=1 — всегда (условия выполнены)."""
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    proactive._last_exchange = time.time() - 9000
    proactive.chance = 0.0
    assert await proactive.tick() is False
    assert channel.sent == []
    proactive.chance = 1.0
    # Слот не сгорел на неудачной chance-проверке? chance проверяется
    # ДО claim — слот свободен, отправка проходит.
    assert await proactive.tick() is True


@pytest.mark.asyncio
async def test_recipient_random_among_acquaintances(env):
    """Выбор случайный среди знакомых, не всегда «лучший»."""
    proactive, memory, provider, bot, channel, store = env
    # U1 — близкий, U2..U4 — знакомые с равными отношениями.
    await _make_close_friend(store, U1)
    for uid in (U2, 333, 444):
        rel = await store.get_relation(G, uid)
        rel.familiarity = 12
        rel.affection = 0.1
        rel.trust = 0.1
        await store.save_relation(rel)
        await store.touch_outreach_channel(G, uid, CH)
    chosen = set()
    for _ in range(40):
        picked = await proactive._pick_candidate()
        assert picked is not None
        chosen.add(picked[1])
    eligible = {U1, U2, 333, 444}
    assert chosen <= eligible
    assert len(chosen) > 1  # не детерминированный «лучший»


@pytest.mark.asyncio
async def test_failed_send_releases_slot(env):
    """Если отправка не удалась — 24ч-слот не сгорает."""
    proactive, memory, provider, bot, channel, store = env
    await _make_close_friend(store)
    # Ломаем канал: send бросает.
    async def _boom(content, *, allowed_mentions=None):
        raise RuntimeError("discord down")
    channel.send = _boom
    assert await proactive.tick() is False
    # Слот освобождён — claim снова доступен.
    assert await store.claim_proactive_slot(G) is True
