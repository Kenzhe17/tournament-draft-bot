"""Unit-тесты AIProviderChain: failover, квоты, persistence."""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from ai_chat.chain import (
    AIProviderChain,
    ProviderSlot,
    _PROVIDER_SPECS,
    _slots_for_provider,
    build_provider_chain,
)
from ai_chat.config import AIChatConfig
from ai_chat.provider import (
    AIAuthError,
    AIProviderError,
    AIResponseError,
    AIUnavailableError,
    AIDailyLimitError,
    AIRateLimitError,
)
from ai_chat.quota_store import QuotaStore


class FakeSlotProvider:
    """Управляемый провайдер: список ответов/исключений."""

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[dict] = []
        self.last_usage = None
        self.closed = False

    async def generate(self, *, system: str, user: str, max_tokens: int) -> str:
        self.calls.append(
            {"system": system, "user": user, "max_tokens": max_tokens}
        )
        item = self.script.pop(0) if self.script else "ok"
        if isinstance(item, BaseException):
            raise item
        self.last_usage = {
            "prompt_tokens": 100,
            "completion_tokens": 20,
        }
        return item

    async def close(self) -> None:
        self.closed = True


def make_slot(
    name: str,
    model: str = "m",
    provider=None,
    *,
    group: str = "",
    rpd: int = 0,
) -> ProviderSlot:
    return ProviderSlot(
        key=f"{name}:{model}",
        provider=provider or FakeSlotProvider(["ok"]),
        name=name,
        model=model,
        group=group or f"{name}:{model}",
        daily_estimate=rpd,
    )


def make_chain(slots, store, *, limit: int = 0, now=None):
    clock = {"t": now if now is not None else 1000.0}
    chain = AIProviderChain(
        slots,
        store,
        global_daily_limit=limit,
        monotonic=lambda: clock["t"],
    )
    return chain, clock


def make_config(**overrides) -> AIChatConfig:
    values = {
        "enabled": True,
        "provider": "groq",
        "api_key": "test-key",
        "model": "test/model",
        "provider_chain": "",
        "global_daily_limit": 0,
        "quota_file": "",
    }
    values.update(overrides)
    return AIChatConfig(**values)


# 1. успешный ответ через первого провайдера -------------------------

@pytest.mark.asyncio
async def test_success_first_provider(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    p = FakeSlotProvider(["ответ"])
    chain, _ = make_chain([make_slot("gemini", provider=p)], store)

    assert await chain.generate(system="s", user="u", max_tokens=8) == "ответ"
    assert len(p.calls) == 1
    snap = store.snapshot()
    assert snap["successes"] == 1
    assert snap["stats"]["gemini:m"]["tokens_in"] == 100


# 2-3. failover gemini -> groq -> openrouter ---------------------------

@pytest.mark.asyncio
async def test_failover_gemini_to_groq(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    bad = FakeSlotProvider([AIUnavailableError("down")])
    good = FakeSlotProvider(["groq-ответ"])
    chain, _ = make_chain(
        [
            make_slot("gemini", "flash", provider=bad),
            make_slot("groq", "qwen", provider=good),
        ],
        store,
    )

    assert await chain.generate(system="s", user="u", max_tokens=8) == "groq-ответ"
    assert store.snapshot()["stats"]["_chain"]["switches"] == 1


@pytest.mark.asyncio
async def test_failover_two_hops(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    slots = [
        make_slot("gemini", "a", provider=FakeSlotProvider([AIUnavailableError("x")])),
        make_slot("groq", "b", provider=FakeSlotProvider([AIResponseError("y")])),
        make_slot("openrouter", "c:free", provider=FakeSlotProvider(["final"])),
    ]
    chain, _ = make_chain(slots, store)
    assert await chain.generate(system="s", user="u", max_tokens=8) == "final"
    assert store.snapshot()["stats"]["_chain"]["switches"] == 2


# 4. HTTP 429 -> cooldown ----------------------------------------------

@pytest.mark.asyncio
async def test_rate_limit_cooldown(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    limited = FakeSlotProvider(
        [AIRateLimitError("429", status=429, retry_after=30)]
    )
    good = FakeSlotProvider(["ok"])
    s1 = make_slot("gemini", provider=limited)
    s2 = make_slot("groq", provider=good)
    chain, clock = make_chain([s1, s2], store)

    assert await chain.generate(system="s", user="u", max_tokens=8) == "ok"
    assert s1.cooldown_until == clock["t"] + 30

    # Следующий запрос: ограниченный слот пропускается.
    limited.script = ["should-not-be-called"]
    assert await chain.generate(system="s", user="u", max_tokens=8) == "ok"
    assert len(limited.calls) == 1


@pytest.mark.asyncio
async def test_bad_request_cooldown_not_disable(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    bad = FakeSlotProvider(
        [AIProviderError("400 bad", status=400)]
    )
    good = FakeSlotProvider(["ok"])
    s1 = make_slot("gemini", provider=bad)
    chain, clock = make_chain([s1, make_slot("groq", provider=good)], store)

    assert await chain.generate(system="s", user="u", max_tokens=8) == "ok"
    # 400 — cooldown 300s, а не постоянное отключение
    assert not s1.disabled_reason
    assert s1.cooldown_until == clock["t"] + 300


@pytest.mark.asyncio
async def test_daily_429_cooldown_until_midnight(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    limited = FakeSlotProvider(
        [AIRateLimitError("429 day", status=429, daily=True)]
    )
    good = FakeSlotProvider(["ok"])
    s1 = make_slot("gemini", provider=limited)
    chain, clock = make_chain([s1, make_slot("groq", provider=good)], store)

    await chain.generate(system="s", user="u", max_tokens=8)
    # daily-429: cooldown до полуночи UTC — намного длиннее RPM-варианта
    assert s1.cooldown_until > clock["t"] + 60


# 5-6. 5xx и timeout -----------------------------------------------------

@pytest.mark.asyncio
async def test_server_error_failover(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    bad = FakeSlotProvider([AIUnavailableError("500", status=500)])
    good = FakeSlotProvider(["ok"])
    s1 = make_slot("gemini", provider=bad)
    chain, clock = make_chain([s1, make_slot("groq", provider=good)], store)

    assert await chain.generate(system="s", user="u", max_tokens=8) == "ok"
    assert s1.cooldown_until == clock["t"] + 60


@pytest.mark.asyncio
async def test_timeout_failover(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    bad = FakeSlotProvider([asyncio.TimeoutError()])
    good = FakeSlotProvider(["ok"])
    chain, _ = make_chain(
        [make_slot("gemini", provider=bad), make_slot("groq", provider=good)],
        store,
    )
    assert await chain.generate(system="s", user="u", max_tokens=8) == "ok"


# 7-8. неисправный ключ / отсутствие ключа ------------------------------

@pytest.mark.asyncio
async def test_auth_error_disables_slot(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    bad = FakeSlotProvider([AIAuthError("401", status=401)])
    good = FakeSlotProvider(["ok"])
    s1 = make_slot("gemini", provider=bad)
    chain, _ = make_chain([s1, make_slot("groq", provider=good)], store)

    assert await chain.generate(system="s", user="u", max_tokens=8) == "ok"
    assert s1.disabled_reason

    bad.script = ["must-not-run"]
    await chain.generate(system="s", user="u", max_tokens=8)
    assert len(bad.calls) == 1


def test_missing_key_disables_provider(tmp_path, monkeypatch):
    for env in ("AI_GEMINI_API_KEY", "AI_GEMINI_ENABLED"):
        monkeypatch.delenv(env, raising=False)
    config = make_config()
    slots = _slots_for_provider(
        "gemini", _PROVIDER_SPECS["gemini"], config
    )
    assert slots == []


def test_enabled_flag_disables_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_GEMINI_API_KEY", "k")
    monkeypatch.setenv("AI_GEMINI_ENABLED", "0")
    slots = _slots_for_provider(
        "gemini", _PROVIDER_SPECS["gemini"], make_config()
    )
    assert slots == []


# 9. исчерпание квоты отдельной модели ---------------------------------

@pytest.mark.asyncio
async def test_model_quota_exhaustion_fails_over(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    p1 = FakeSlotProvider(["a", "b"])
    p2 = FakeSlotProvider(["c"])
    s1 = make_slot("gemini", "m1", provider=p1, rpd=2)
    s2 = make_slot("gemini", "m2", provider=p2, rpd=2)
    chain, _ = make_chain([s1, s2], store)

    assert await chain.generate(system="s", user="u", max_tokens=8) == "a"
    assert await chain.generate(system="s", user="u", max_tokens=8) == "b"
    # m1 исчерпала оценку 2/день -> уходит на m2
    assert await chain.generate(system="s", user="u", max_tokens=8) == "c"
    assert len(p1.calls) == 2


@pytest.mark.asyncio
async def test_shared_group_quota(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    p1 = FakeSlotProvider(["a", "b"])
    p2 = FakeSlotProvider(["c"])
    s1 = make_slot("openrouter", "x:free", provider=p1, group="openrouter", rpd=2)
    s2 = make_slot("openrouter", "y:free", provider=p2, group="openrouter", rpd=2)
    chain, _ = make_chain([s1, s2], store)

    await chain.generate(system="s", user="u", max_tokens=8)
    await chain.generate(system="s", user="u", max_tokens=8)
    # общий счётчик openrouter = 2 -> обе модели закрыты
    with pytest.raises(AIUnavailableError):
        await chain.generate(system="s", user="u", max_tokens=8)


# 10. все провайдеры исчерпаны ------------------------------------------

@pytest.mark.asyncio
async def test_all_providers_down(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    slots = [
        make_slot("gemini", provider=FakeSlotProvider([AIUnavailableError("x")])),
        make_slot("groq", provider=FakeSlotProvider([AIUnavailableError("y")])),
    ]
    chain, _ = make_chain(slots, store)
    with pytest.raises(AIUnavailableError):
        await chain.generate(system="s", user="u", max_tokens=8)
    # резерв освобождён — следующий запрос не блокируется лимитом
    assert store.snapshot()["reserved"] == 0


# 11. счётчик переживает рестарт -----------------------------------------

@pytest.mark.asyncio
async def test_counter_survives_restart(tmp_path):
    path = tmp_path / "q.json"
    store1 = QuotaStore(path)
    chain1, _ = make_chain(
        [make_slot("gemini", provider=FakeSlotProvider(["ok"]))],
        store1, limit=5,
    )
    await chain1.generate(system="s", user="u", max_tokens=8)

    store2 = QuotaStore(path)
    assert store2.snapshot()["successes"] == 1
    chain2, _ = make_chain(
        [make_slot("gemini", provider=FakeSlotProvider(["ok2"]))],
        store2, limit=1,
    )
    # лимит 1 уже выбран прошлым "процессом"
    with pytest.raises(AIDailyLimitError):
        await chain2.generate(system="s", user="u", max_tokens=8)


# 12. атомарная запись при параллельных запросах -------------------------

@pytest.mark.asyncio
async def test_concurrent_stats_writes(tmp_path):
    path = tmp_path / "q.json"
    store = QuotaStore(path)

    def bump(i):
        store.record_attempt(f"p:m{i % 3}")
        store.record_error(f"p:m{i % 3}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(bump, range(30)))

    data = json.loads(path.read_text(encoding="utf-8"))
    total = sum(v["requests"] for v in data["stats"].values())
    assert total == 30


# 13. глобальный лимит при конкурентных запросах --------------------------

@pytest.mark.asyncio
async def test_global_limit_under_concurrency(tmp_path):
    store = QuotaStore(tmp_path / "q.json")

    class SlowProvider(FakeSlotProvider):
        async def generate(self, **kw):
            await asyncio.sleep(0.01)
            return await super().generate(**kw)

    slow = SlowProvider(["a", "b", "c"])
    chain, _ = make_chain(
        [make_slot("gemini", provider=slow)], store, limit=1
    )
    results = await asyncio.gather(
        chain.generate(system="s", user="u1", max_tokens=8),
        chain.generate(system="s", user="u2", max_tokens=8),
        return_exceptions=True,
    )
    ok = [r for r in results if isinstance(r, str)]
    limited = [r for r in results if isinstance(r, AIDailyLimitError)]
    assert len(ok) == 1
    assert len(limited) == 1


# 14. UTC-сброс ------------------------------------------------------------

@pytest.mark.asyncio
async def test_utc_day_rollover(tmp_path):
    path = tmp_path / "q.json"
    store = QuotaStore(path)
    store._day = "2000-01-01"
    store._successes = 999
    store._persist()

    store2 = QuotaStore(path)
    assert store2.snapshot()["successes"] == 0
    assert store2.snapshot()["day"] != "2000-01-01"


# 15. платные модели никогда не вызываются -------------------------------

@pytest.mark.asyncio
async def test_paid_models_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("AI_OPENROUTER_ENABLED", "1")
    monkeypatch.setenv(
        "AI_OPENROUTER_MODELS",
        "openai/gpt-4o,anthropic/claude-x,z-ai/glm-5.3:free",
    )
    slots = _slots_for_provider(
        "openrouter", _PROVIDER_SPECS["openrouter"], make_config()
    )
    assert [s.model for s in slots] == ["z-ai/glm-5.3:free"]


def test_gemini_default_models_and_per_model_rpd(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_GEMINI_API_KEY", "k")
    monkeypatch.setenv("AI_GEMINI_ENABLED", "1")
    monkeypatch.delenv("AI_GEMINI_MODELS", raising=False)
    monkeypatch.delenv("AI_GEMINI_RPD", raising=False)
    slots = _slots_for_provider(
        "gemini", _PROVIDER_SPECS["gemini"], make_config()
    )
    assert [s.model for s in slots] == [
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemma-4-31b-it",
    ]
    # per-model group: каждая модель имеет свой счётчик и кап
    assert len({s.group for s in slots}) == 3
    assert all(s.daily_estimate == 450 for s in slots)


@pytest.mark.asyncio
async def test_gemini_models_failover_independently(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    p1 = FakeSlotProvider([AIUnavailableError("down")])
    p2 = FakeSlotProvider(["3.1-flash-lite ok"])
    slots = [
        make_slot("gemini", "gemini-3.5-flash-lite", provider=p1),
        make_slot("gemini", "gemini-3.1-flash-lite", provider=p2),
    ]
    chain, _ = make_chain(slots, store)
    assert (
        await chain.generate(system="s", user="u", max_tokens=8)
        == "3.1-flash-lite ok"
    )


def test_unknown_provider_in_chain_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_PROVIDER_CHAIN", "groq,not-a-provider")
    monkeypatch.setenv("AI_API_KEY", "k")
    store = QuotaStore(tmp_path / "q.json")
    chain = build_provider_chain(make_config(), store=store)
    assert chain is not None
    assert {s.name for s in chain.slots} == {"groq"}


# 16. повреждённый файл -> degraded, лимит не обходится молча -------------

@pytest.mark.asyncio
async def test_corrupt_quota_file_degraded(tmp_path):
    path = tmp_path / "q.json"
    path.write_text("{broken", encoding="utf-8")
    store = QuotaStore(path)
    assert store.degraded is True

    chain, _ = make_chain(
        [make_slot("gemini", provider=FakeSlotProvider(["ok"]))],
        store, limit=1,
    )
    # degraded: счётчики в памяти, лимит всё ещё действует
    assert await chain.generate(system="s", user="u", max_tokens=8) == "ok"
    with pytest.raises(AIDailyLimitError):
        await chain.generate(system="s", user="u", max_tokens=8)
    # файл не перезаписан
    assert path.read_text(encoding="utf-8") == "{broken"


@pytest.mark.asyncio
async def test_close_closes_all_providers(tmp_path):
    store = QuotaStore(tmp_path / "q.json")
    p1, p2 = FakeSlotProvider([]), FakeSlotProvider([])
    chain, _ = make_chain(
        [make_slot("a", provider=p1), make_slot("b", provider=p2)], store
    )
    await chain.close()
    assert p1.closed and p2.closed
