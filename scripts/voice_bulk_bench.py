"""Benchmark: массовый мут/размут Voice Control — sequential vs parallel.

Симуляция (без реального Discord): latency Discord API и «PG-запросы»
через инструментированный FakeStore из tests/test_voice_control.py.
Замеряет: полное время, число PG-запросов, число Discord API-вызовов,
максимальную параллельность, поведение при HTTP 429.

Запуск: python scripts/voice_bulk_bench.py
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import discord

from services import voice_control as vc
from tests.test_voice_control import (
    ACTOR_ID,
    GUILD_ID,
    OWNER_ID,
    FakeModStore,
    FakeStore,
    MagicMockResponse,
    make_bot_member,
    make_channel,
    make_member,
)

API_LATENCY = 0.05          # сек — имитация Discord API
SIZES = [4, 8, 16, 32, 64, 100]


class CountingStore(FakeStore):
    """FakeStore с подсчётом асинхронных обращений (PG-запросов)."""

    def __init__(self):
        super().__init__()
        self.queries = 0
        for name in dir(FakeStore):
            if name.startswith("_"):
                continue
            fn = getattr(FakeStore, name, None)
            if fn is None or not asyncio.iscoroutinefunction(fn):
                continue

            async def wrapper(*a, _fn=fn, **k):
                self.queries += 1
                return await _fn(self, *a, **k)

            setattr(self, name, wrapper)


def make_env(n: int, *, api_latency: float = API_LATENCY,
             rate_limit_first: int = 0):
    """Guild + канал + actor + n участников. Возвращает
    (guild, channel, actor, targets, counters)."""
    store = CountingStore()
    mod = FakeModStore()
    vc.db = store
    vc.mod_db = mod
    import config
    config.VOICE_CONTROL_ENABLED = True
    g = NS(id=GUILD_ID, owner_id=OWNER_ID, channels=[], members={},
           _voice={}, default_role=NS(id=GUILD_ID, name="@everyone"))
    g.get_member = lambda uid: g.members.get(uid)
    g.get_channel = lambda cid: next(
        (c for c in g.channels if c.id == cid), None)
    g.get_role = lambda rid: NS(id=rid, name=f"role{rid}")

    async def fetch_member(uid):
        m = g.members.get(uid)
        if m is None:
            raise discord.NotFound(MagicMockResponse(), "nf")
        return m

    g.fetch_member = fetch_member
    g.me = make_bot_member(g)
    vc.set_bot(NS(get_guild=lambda gid: g if gid == GUILD_ID else None))

    ch = make_channel(10, g, "Bench")
    actor = make_member(ACTOR_ID, g, ch)
    targets = [make_member(1000 + i, g, ch) for i in range(n)]

    counters = {"api_calls": 0, "in_flight": 0, "max_parallel": 0,
                "rl_seen": 0}
    rl_budget = [rate_limit_first]

    for m in targets + [actor]:
        old_se = m.edit.side_effect

        async def se(_m=m, _old=old_se, **kw):
            counters["api_calls"] += 1
            counters["in_flight"] += 1
            counters["max_parallel"] = max(counters["max_parallel"],
                                           counters["in_flight"])
            try:
                if rl_budget[0] > 0:
                    rl_budget[0] -= 1
                    counters["rl_seen"] += 1
                    raise discord.RateLimited(0.01)
                await asyncio.sleep(api_latency)
                return await _old(**kw)
            finally:
                counters["in_flight"] -= 1

        m.edit.side_effect = se
    return g, ch, actor, targets, counters


async def sequential_mute(channel, actor, targets, conf, exceptions):
    """Эталон «старой» реализации: строго последовательный цикл."""
    done = skipped = errors = stale = 0
    for m in targets:
        async with vc._member_lock(channel.guild.id, m.id):
            if not vc._in_expected_channel(m, channel.id):
                stale += 1
                continue
            try:
                result = await vc._apply_restriction(
                    m, channel, "server_mute", vc.ORIGIN_BULK_MUTE,
                    actor=actor, exceptions=exceptions)
                if result.get("skipped"):
                    skipped += 1
                else:
                    done += 1
            except Exception:  # noqa: BLE001
                errors += 1
    return {"done": done, "skipped": skipped, "errors": errors,
            "stale": stale}


async def bench_mute(n: int, *, parallel: bool, api_latency: float,
                     rate_limit_first: int = 0):
    g, ch, actor, targets, counters = make_env(
        n, api_latency=api_latency, rate_limit_first=rate_limit_first)
    store = vc.db
    store.queries = 0
    counters.update(api_calls=0, in_flight=0, max_parallel=0,
                    rl_seen=0)
    t0 = time.perf_counter()
    if parallel:
        result = await vc.bulk_mute(ch, actor)
    else:
        conf = await vc.db.settings(g.id)
        exceptions = await vc.db.exceptions(g.id, ch.id)
        result = await sequential_mute(ch, actor, targets, conf,
                                       exceptions)
    dt = time.perf_counter() - t0
    return dt, store.queries, counters["api_calls"], \
        counters["max_parallel"], result


async def bench_unmute(n: int, *, parallel: bool, api_latency: float):
    g, ch, actor, targets, counters = make_env(n, api_latency=api_latency)
    store = vc.db
    # Подготовка: все замучены VC bulk-ограничениями (через БД напрямую,
    # чтобы не мерить подготовку).
    for m in targets:
        m.voice.mute = True
        await vc.db.add_restriction(
            g.id, ch.id, m.id, "server_mute", vc.ORIGIN_BULK_MUTE,
            created_by=actor.id, state="active",
            delivery_state="confirmed_applied")
    store.queries = 0
    counters.update(api_calls=0, in_flight=0, max_parallel=0,
                    rl_seen=0)
    t0 = time.perf_counter()
    if parallel:
        result = await vc.bulk_unmute(ch, actor)
    else:
        restrictions = await vc.db.restrictions(
            g.id, channel_id=ch.id, active_only=True)
        errs = 0
        for r in [r for r in restrictions if r["kind"] == "server_mute"]:
            async with vc._member_lock(g.id, r["user_id"]):
                try:
                    await vc._release_restriction(r, actor=actor)
                except Exception:  # noqa: BLE001
                    errs += 1
        result = {"done": n - errs, "errors": errs}
    dt = time.perf_counter() - t0
    return dt, store.queries, counters["api_calls"], \
        counters["max_parallel"], result


async def main() -> None:
    print(f"API latency: {API_LATENCY*1000:.0f} ms/member-call\n")
    print("=== bulk_mute ===")
    print(f"{'N':>4} | {'seq s':>7} | {'par s':>7} | speedup | "
          f"{'PG seq':>6} | {'PG par':>6} | {'API':>4} | {'maxPar':>6}")
    for n in SIZES:
        dt_s, q_s, _api_s, _mp_s, r_s = await bench_mute(
            n, parallel=False, api_latency=API_LATENCY)
        dt_p, q_p, api_p, mp_p, r_p = await bench_mute(
            n, parallel=True, api_latency=API_LATENCY)
        print(f"{n:>4} | {dt_s:>7.2f} | {dt_p:>7.2f} | "
              f"{dt_s/dt_p:>6.1f}x | {q_s:>6} | {q_p:>6} | "
              f"{api_p:>4} | {mp_p:>6}   "
              f"(done {r_s['done']}/{r_p['done']})")

    print("\n=== bulk_unmute ===")
    print(f"{'N':>4} | {'seq s':>7} | {'par s':>7} | speedup | "
          f"{'PG seq':>6} | {'PG par':>6} | {'API':>4} | {'maxPar':>6}")
    for n in SIZES:
        dt_s, q_s, _api_s, _mp_s, r_s = await bench_unmute(
            n, parallel=False, api_latency=API_LATENCY)
        dt_p, q_p, api_p, mp_p, r_p = await bench_unmute(
            n, parallel=True, api_latency=API_LATENCY)
        print(f"{n:>4} | {dt_s:>7.2f} | {dt_p:>7.2f} | "
              f"{dt_s/dt_p:>6.1f}x | {q_s:>6} | {q_p:>6} | "
              f"{api_p:>4} | {mp_p:>6}   "
              f"(done {r_s.get('done')}/{r_p.get('done')})")

    # 429: первые 10 API-вызовов получают RateLimited — retry_after
    # обрабатывается _api_call, операция завершается успешно.
    print("\n=== bulk_mute с HTTP 429 (первые 10 вызовов) ===")
    dt, _q, api, _mp, r = await bench_mute(32, parallel=True,
                                       api_latency=API_LATENCY,
                                       rate_limit_first=10)
    print(f"N=32 parallel: {dt:.2f}s, API calls={api} "
          f"(429 retries included), done={r['done']}, errors={r['errors']}")


if __name__ == "__main__":
    asyncio.run(main())
