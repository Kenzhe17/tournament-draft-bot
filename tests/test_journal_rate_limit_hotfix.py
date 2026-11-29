"""Regression-тесты hotfix: journal rate-limit (Retry-After).

Покрытие production-инцидента после PR #62:
- Discord Retry-After до ~300с обязан соблюдаться полностью
  (был потолок _BG_MAX_PAUSE=60с → журнал долбил API каждые
  60с и сжигал retry-попытки: 58 переходов в retry_wait,
  attempt до 7 у 9 турниров).
- discord.RateLimited (rate limiter discord.py — НЕ
  HTTPException, без .status/.response) должен:
  * учитываться _note_rate_limit → глобальная пауза;
  * переносить retry_after в _RetryableJournalError →
    _schedule_retry/_retry_delay ждут реальную задержку;
  * классифицироваться как временная ошибка в send/thread/
    history путях.
- _bg_permit удерживает семафор НА ВРЕМЯ Discord-вызова —
  фоновый журнал не может превысить лимит конкурентных
  запросов и не конкурирует с игровыми interactions.
- Очередь retry_wait персистентна: set_retry пишет
  next_attempt_at ≥ retry_after — после рестарта
  list_deferred_retries подхватывает запись.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import discord

from services import tournament_journal as jn
import test_tournament_journal as tj


@pytest.fixture(autouse=True)
def _reset_bg_state(monkeypatch):
    """Изоляция глобального rate-limit состояния между тестами."""
    monkeypatch.setattr(jn, "_BG_PAUSE_UNTIL", 0.0)
    monkeypatch.setattr(jn, "_BG_NEXT_AT", 0.0)
    monkeypatch.setattr(jn, "_BG_SEM", asyncio.Semaphore(2))
    yield


def _http_429(retry_after: float) -> discord.HTTPException:
    resp = NS(status=429, reason="Too Many Requests",
              headers={"Retry-After": str(retry_after)})
    return discord.HTTPException(resp, "rate limited")


# ---------------------------------------------------------------------------
# 1. Полный Retry-After (300с) — без потолка 60с
# ---------------------------------------------------------------------------


def test_note_rate_limit_honors_retry_after_300():
    """HTTP 429 с Retry-After: 300 → пауза ~300с, НЕ 60с."""
    jn._note_rate_limit(_http_429(300.0))
    pause = jn._BG_PAUSE_UNTIL - time.monotonic()
    assert pause > 290.0, f"pause={pause} — занижен потолком?"
    assert pause <= 301.0


def test_note_rate_limit_rate_limited_class():
    """discord.RateLimited(298) — учитывается как 429."""
    jn._note_rate_limit(discord.RateLimited(298.0))
    pause = jn._BG_PAUSE_UNTIL - time.monotonic()
    assert pause > 290.0


def test_note_rate_limit_still_ignores_non_429():
    jn._note_rate_limit(_http_429.__wrapped__ if False else
                        tj._FakeHTTPExc("err", status=500))
    assert jn._BG_PAUSE_UNTIL == 0.0


@pytest.mark.asyncio
async def test_bg_permit_waits_for_pause():
    jn._note_rate_limit(_http_429(0.3))
    t0 = time.monotonic()
    async with jn._bg_permit():
        pass
    assert time.monotonic() - t0 >= 0.25


# ---------------------------------------------------------------------------
# 2. RateLimited → retryable с retry_after
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_or_edit_rate_limited_carries_retry_after(
        monkeypatch):
    """channel.send → discord.RateLimited(300): ошибка временная,
    retry_after сохранён для _schedule_retry."""
    js = tj._FakeJournalStore()
    ch = tj._FakeChannel(555)

    async def _boom(*a, **kw):
        raise discord.RateLimited(300.0)
    ch.send = _boom

    monkeypatch.setattr(jn, "journal_store", js)
    monkeypatch.setattr(jn, "_EDIT_TS", {})
    monkeypatch.setattr(jn, "_SIG_CACHE", {})
    monkeypatch.setattr(jn, "_VERIFY_TS", {})

    with pytest.raises(jn._RetryableJournalError) as ei:
        await jn._send_or_edit(
            ch, message_id=0,
            view=jn.build_main_card(
                None, {"tournament_id": "1_1", "journal_no": 1}),
            sig_key=1, entry_id=None, component=None)
    assert getattr(ei.value, "retry_after", None) == 300.0


@pytest.mark.asyncio
async def test_ensure_thread_rate_limited_carries_retry_after():
    class _Msg(tj._FakeMessageWithThread):
        async def create_thread(self, name=None, **kw):
            raise discord.RateLimited(297.0)

    msg = _Msg(1, guild=tj._FakeGuild(), channel=tj._FakeParentChannel())
    with pytest.raises(jn._RetryableJournalError) as ei:
        await jn._ensure_thread(None, msg, "Журнал x")
    assert getattr(ei.value, "retry_after", None) == 297.0


@pytest.mark.asyncio
async def test_find_card_message_rate_limited_retryable():
    """RateLimited во время history-скана → retryable с retry_after,
    новый send запрещён (неизвестное состояние ≠ «карточки нет»)."""

    class _Ch:
        id = 42

        def history(self, limit=100):
            async def _gen():
                raise discord.RateLimited(250.0)
                yield  # pragma: no cover
            return _gen()

    with pytest.raises(jn._RetryableJournalError) as ei:
        await jn._find_card_message(_Ch(), None, ["marker"])
    assert getattr(ei.value, "retry_after", None) == 250.0


# ---------------------------------------------------------------------------
# 3. Семафор удерживается на время Discord-вызова
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bg_permit_bounds_concurrency():
    """Не более 2 фоновых Discord-операций одновременно —
    семафор НЕ освобождается до конца вызова."""
    in_flight = 0
    max_in_flight = 0

    async def _op():
        nonlocal in_flight, max_in_flight
        async with jn._bg_permit():
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.05)
            in_flight -= 1

    await asyncio.gather(*(_op() for _ in range(6)))
    assert max_in_flight <= 2


@pytest.mark.asyncio
async def test_bg_permit_spacing_between_calls():
    """Между начавшимися вызовами выдерживается _BG_MIN_INTERVAL."""
    starts = []

    async def _op():
        async with jn._bg_permit():
            starts.append(time.monotonic())

    await asyncio.gather(*(_op() for _ in range(3)))
    starts.sort()
    for a, b in zip(starts, starts[1:]):
        assert b - a >= jn._BG_MIN_INTERVAL - 0.05


# ---------------------------------------------------------------------------
# 4. Персистентность retry-очереди (restart survival)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_schedule_retry_persists_full_retry_after(monkeypatch):
    """_schedule_retry с retry_after=300 → set_retry получает
    delay ≥ 300 и next_attempt_at в PG — после рестарта
    list_deferred_retries подхватит запись."""
    js = tj._FakeJournalStore()
    monkeypatch.setattr(jn, "journal_store", js)
    monkeypatch.setattr(jn, "_RECOVERY_HEAP", [])
    monkeypatch.setattr(jn, "_RECOVERY_QUEUED", set())
    monkeypatch.setattr(jn, "_RETRY_ATTEMPTS", {})
    monkeypatch.setattr(jn, "_RECOVERY_STATS", {})
    monkeypatch.setattr(jn, "_PENDING_LAST_SCHEDULE", {})

    tid = "1_1000"
    js.mains[tid] = {
        "id": 1, "guild_id": 1, "channel_id": 2,
        "tournament_id": tid, "journal_no": 1,
        "sync_status": "processing", "retry_count": 0,
        "next_attempt_at": None, "pending_components": "",
    }

    err = jn._RetryableJournalError("Discord 429")
    err.retry_after = 300.0
    result = await jn._schedule_retry(tid, err)
    assert result == "retry_wait"

    main = js.mains[tid]
    assert main["sync_status"] == "retry_wait"
    delay = main["next_attempt_at"] - time.time()
    assert delay >= 295.0, f"persisted delay={delay}"

    # «Рестарт»: то же хранилище, новый опрос deferred retries.
    deferred = await js.list_deferred_retries()
    assert any(r["tournament_id"] == tid for r in deferred)


@pytest.mark.asyncio
async def test_retry_delay_300_not_capped_by_backoff():
    """retry_after=300 имеет приоритет над exp-backoff."""
    d = jn._retry_delay(1, retry_after=300.0)
    assert d >= 301.0
    # Без retry_after backoff скромнее.
    d2 = jn._retry_delay(1)
    assert d2 < 300.0


@pytest.mark.asyncio
async def test_find_card_message_uses_scan_limit():
    """scan_limit пробрасывается в channel.history — глубокий
    поиск внутри ветки достаёт карточки старше 100 сообщений."""
    seen = {}

    class _Ch:
        id = 42

        def history(self, limit=100):
            seen["limit"] = limit

            async def _gen():
                return
                yield  # pragma: no cover
            return _gen()

    await jn._find_card_message(_Ch(), None, ["x"],
                                scan_limit=jn._HISTORY_SCAN_DEEP)
    assert seen["limit"] == jn._HISTORY_SCAN_DEEP == 500


# ---------------------------------------------------------------------------
# 5. Интеграционная регрессия: конкурентные recovery tasks + mock clock
# ---------------------------------------------------------------------------


class _MockClock:
    """Mock monotonic + instant asyncio.sleep.

    Патчим time.monotonic (jn.time — тот же модуль) и
    asyncio.sleep: ожидание «проходит» мгновенно, но часы
    идут вперёд на запрошенную величину — реальные 300–900с
    не ждём. loop.time()discord.py использует time.monotonic,
    поэтому scheduling остаётся согласованным.
    """

    def __init__(self, monkeypatch, start: float = 1000.0):
        self.now = start
        self._real_sleep = asyncio.sleep
        monkeypatch.setattr(time, "monotonic", lambda: self.now)

        async def _fake_sleep(delay, *a, **kw):
            self.now += max(0.0, float(delay))
            await self._real_sleep(0)
        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)


async def _concurrent_permits(clock: _MockClock, discord_call,
                              n: int = 3):
    """n «recovery tasks»: async with _bg_permit → discord_call.

    discord_call(i) записывает (i, clock.now) и для i==0
    бросает RateLimited/HTTPException — остальные НЕ должны
    обратиться к Discord до окончания cooldown.
    """
    calls: list[tuple[int, float]] = []

    async def _op(i: int):
        async with jn._bg_permit():
            calls.append((i, clock.now))
            return await discord_call(i)

    results = await asyncio.gather(
        *(_op(i) for i in range(n)), return_exceptions=True)
    return calls, results


@pytest.mark.asyncio
async def test_concurrent_tasks_wait_full_cooldown_ratelimited(
        monkeypatch):
    """3 задачи одновременно; первая → RateLimited(300):
    задачи, ещё не отправившие запрос, молчат до cooldown."""
    clock = _MockClock(monkeypatch)
    jn._note_rate_limit  # noqa: B018 — fixture уже сбросил state

    async def _discord(i: int):
        if i == 0:
            raise discord.RateLimited(300.0)
        return "ok"

    calls, results = await _concurrent_permits(clock, _discord)

    assert len(calls) == 3
    first_t = calls[0][1]
    # Остальные обращения — только после ~300с cooldown.
    for _, t in calls[1:]:
        assert t - first_t >= 299.0, \
            f"call at +{t - first_t:.1f}s — до окончания cooldown!"
    # Первая задача получила RateLimited → retryable-ошибка
    # или проброс наружу (gather зафиксировал).
    assert any(isinstance(r, discord.RateLimited) for r in results)


@pytest.mark.asyncio
async def test_concurrent_tasks_wait_full_cooldown_http429(
        monkeypatch):
    """То же через HTTPException 429 + Retry-After header = 900."""
    clock = _MockClock(monkeypatch)

    async def _discord(i: int):
        if i == 0:
            raise _http_429(900.0)
        return "ok"

    calls, results = await _concurrent_permits(clock, _discord)

    assert len(calls) == 3
    first_t = calls[0][1]
    for _, t in calls[1:]:
        assert t - first_t >= 899.0, \
            f"call at +{t - first_t:.1f}s — cooldown 900 не соблюдён!"
    assert any(isinstance(r, discord.HTTPException) for r in results)


@pytest.mark.asyncio
async def test_full_path_send_or_edit_to_schedule_retry(
        monkeypatch):
    """Полный путь: Discord-вызов → permit ловит RateLimited →
    _note_rate_limit → _RetryableJournalError.retry_after →
    _schedule_retry → set_retry delay ≥ retry_after."""
    clock = _MockClock(monkeypatch)
    js = tj._FakeJournalStore()
    ch = tj._FakeChannel(555)

    async def _boom(*a, **kw):
        raise discord.RateLimited(900.0)
    ch.send = _boom

    monkeypatch.setattr(jn, "journal_store", js)
    monkeypatch.setattr(jn, "_EDIT_TS", {})
    monkeypatch.setattr(jn, "_SIG_CACHE", {})
    monkeypatch.setattr(jn, "_VERIFY_TS", {})
    monkeypatch.setattr(jn, "_RECOVERY_HEAP", [])
    monkeypatch.setattr(jn, "_RECOVERY_QUEUED", set())
    monkeypatch.setattr(jn, "_RETRY_ATTEMPTS", {})
    monkeypatch.setattr(jn, "_RECOVERY_STATS", {})
    monkeypatch.setattr(jn, "_PENDING_LAST_SCHEDULE", {})

    tid = "1_1000"
    js.mains[tid] = {
        "id": 1, "guild_id": 1, "channel_id": 2,
        "tournament_id": tid, "journal_no": 1,
        "sync_status": "processing", "retry_count": 0,
        "next_attempt_at": None, "pending_components": "",
    }

    # 1) Discord-вызов внутри permit → RateLimited
    with pytest.raises(jn._RetryableJournalError) as ei:
        await jn._send_or_edit(
            ch, message_id=0,
            view=jn.build_main_card(
                None, {"tournament_id": tid, "journal_no": 1}),
            sig_key=1)
    assert getattr(ei.value, "retry_after", None) == 900.0

    # 2) Общий cooldown активирован permit'ом (централизованно)
    assert jn._BG_PAUSE_UNTIL > clock.now + 890.0

    # 3) Планирование повтора — полная задержка Discord
    result = await jn._schedule_retry(tid, ei.value)
    assert result == "retry_wait"
    main = js.mains[tid]
    delay = main["next_attempt_at"] - time.time()
    assert delay >= 890.0, f"persisted delay={delay}"


@pytest.mark.asyncio
async def test_permit_releases_semaphore_on_error(monkeypatch):
    """После исключения внутри permit семафор освобождён —
    следующие вызовы не блокируются навсегда."""
    clock = _MockClock(monkeypatch)
    calls = []

    async def _discord(i):
        calls.append(i)
        if i == 0:
            raise discord.RateLimited(0.2)
        return "ok"

    calls_list, results = await _concurrent_permits(
        clock, _discord, n=2)
    # 0.2с cooldown — обе задачи в итоге выполнились.
    assert len(calls_list) == 2
    assert sum(1 for r in results if isinstance(r, str)) == 1


# ---------------------------------------------------------------------------
# 6. Retry-After: невалидные значения → безопасный fallback, ошибка не
#    маскируется
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [None, "", "abc", "nan", "inf",
                                 "-inf", "-5", "0", "  "])
def test_note_rate_limit_invalid_retry_after_fallback(monkeypatch, bad):
    """Любой некорректный Retry-After → fallback 5с паузы;
    _note_rate_limit никогда не бросает и не маскирует
    исходное исключение Discord."""
    clock = _MockClock(monkeypatch)
    headers = {}
    if bad is not None:
        headers["Retry-After"] = bad
    resp = NS(status=429, reason="Too Many Requests",
              headers=headers)
    exc = discord.HTTPException(resp, "rate limited")

    jn._note_rate_limit(exc)  # не должен бросить

    # fallback = 5с + 0.25 буфер
    assert 5.0 < jn._BG_PAUSE_UNTIL - clock.now <= 5.3


def test_note_rate_limit_valid_retry_after(monkeypatch):
    """Корректный Retry-After соблюдается полностью."""
    clock = _MockClock(monkeypatch)
    resp = NS(status=429, reason="Too Many Requests",
              headers={"Retry-After": "300"})
    jn._note_rate_limit(discord.HTTPException(resp, "rl"))
    assert jn._BG_PAUSE_UNTIL - clock.now >= 300.0


@pytest.mark.asyncio
async def test_permit_reraises_original_exception(monkeypatch):
    """Исключение внутри _bg_permit пробрасывается как есть:
    тип и объект сохраняются, cooldown при этом выставлен."""
    clock = _MockClock(monkeypatch)
    resp = NS(status=429, reason="Too Many Requests",
              headers={"Retry-After": "not-a-number"})
    orig = discord.HTTPException(resp, "masked?")

    async def _discord(i):
        raise orig

    calls, results = await _concurrent_permits(clock, _discord, n=1)
    assert len(results) == 1
    assert results[0] is orig  # исходная ошибка не замаскирована
    assert jn._BG_PAUSE_UNTIL > clock.now  # cooldown всё же встал
