"""Bounded, read-only diagnostics. No credentials, IDs or exception text in output."""
from __future__ import annotations

import asyncio
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path

SERVICE = "bot_diagnostics"
STALE_SECONDS = 180


def finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def rss_bytes():
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def process_uptime_seconds():
    """Linux monotonic boot uptime minus process start ticks; no wall-clock skew."""
    try:
        stat = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()
        start_seconds = int(stat[19]) / os.sysconf("SC_CLK_TCK")
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        return round(max(0, uptime - start_seconds))
    except (OSError, ValueError, IndexError, ZeroDivisionError):
        return None


class ProcessSampler:
    def __init__(self, clock=time.monotonic, cpu_clock=time.process_time, rss=rss_bytes):
        self.clock, self.cpu_clock, self.rss = clock, cpu_clock, rss
        self.started = clock()
        self.previous = None

    def sample(self):
        now, cpu = self.clock(), self.cpu_clock()
        percent = None
        if self.previous is not None:
            old_now, old_cpu = self.previous
            if now - old_now >= 1:
                percent = round(max(0, cpu - old_cpu) / (now - old_now) * 100, 2)
                self.previous = (now, cpu)
        else:
            self.previous = (now, cpu)
        return {"rss_bytes": self.rss(), "cpu_percent_one_core": percent,
                "collector_uptime_seconds": round(max(0, now - self.started)),
                "process_uptime_seconds": process_uptime_seconds()}


sampler = ProcessSampler()


async def timed_probe(operation, *, timeout=2.0):
    start = time.monotonic()
    try:
        result = await asyncio.wait_for(operation(), timeout=timeout)
        if result is not True:
            return {"status": "unavailable", "latency_ms": None}
    except Exception:
        return {"status": "unavailable", "latency_ms": None}
    return {"status": "ok", "latency_ms": round((time.monotonic() - start)*1000, 1)}


async def postgres_probe():
    from storage.db import get_pool
    async def query():
        pool = await get_pool()
        async with pool.acquire() as conn:
            return await conn.fetchval("SELECT 1") == 1
    return await timed_probe(query)


async def redis_probe():
    from config import REDIS_URL
    if not REDIS_URL:
        return {"status": "not_configured", "latency_ms": None}
    from storage.redis_client import get_redis
    async def ping():
        client = await get_redis()
        return client is not None and bool(await client.ping())
    return await timed_probe(ping)


def gateway(bot):
    latency = finite_number(getattr(bot, "latency", None))
    ready = bool(bot.is_ready()) and not bot.is_closed()
    return {"status": "ok" if ready and latency is not None else "unavailable",
            "latency_ms": round(latency * 1000, 1) if ready and latency is not None else None}


async def collect_bot(bot):
    redis = await redis_probe()
    return {"process": sampler.sample(), "redis": redis, "gateway": gateway(bot)}


async def publish_bot(bot):
    from storage import admin_config_store as store
    payload = await collect_bot(bot)
    await asyncio.wait_for(store.report_service_status(SERVICE, extra=payload), timeout=3)


def age_seconds(last_seen, now):
    if not isinstance(last_seen, datetime):
        return None
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    age = (now - last_seen).total_seconds()
    return round(age, 1) if age >= -5 else None


def heartbeat(last_seen, now, threshold=STALE_SECONDS):
    age = age_seconds(last_seen, now)
    return {"status": "unknown" if age is None else "stale" if age > threshold else "fresh",
            "age_seconds": max(0, age) if age is not None else None}


def _clean_process(data):
    data = data if isinstance(data, dict) else {}
    return {key: finite_number(data.get(key)) for key in
            ("rss_bytes", "cpu_percent_one_core", "collector_uptime_seconds", "process_uptime_seconds")}


def _clean_probe(data):
    data = data if isinstance(data, dict) else {}
    status = data.get("status")
    if status not in ("ok", "unavailable", "not_configured"):
        status = "unknown"
    return {"status": status, "latency_ms": finite_number(data.get("latency_ms")) if status == "ok" else None}


def bot_metrics(row, now):
    hb = heartbeat(row.get("last_seen") if row else None, now)
    extra = row.get("extra") if row and hb["status"] == "fresh" else None
    extra = extra if isinstance(extra, dict) else {}
    return {"heartbeat": hb, "process": _clean_process(extra.get("process")),
            "redis": _clean_probe(extra.get("redis")), "gateway": _clean_probe(extra.get("gateway"))}


async def presence_heartbeat(now):
    """Only read the worker timestamp from the existing schema; no token/user data."""
    from storage.db import get_pool
    async def read():
        pool = await get_pool()
        async with pool.acquire() as conn:
            if not await conn.fetchval("SELECT to_regclass('presence.kv') IS NOT NULL"):
                return None
            return await conn.fetchval("SELECT updated_at FROM presence.kv WHERE key = $1", "worker_last_tick")
    try:
        seen = await asyncio.wait_for(read(), timeout=2)
    except Exception:
        seen = None
    return heartbeat(seen, now)


async def panel_report():
    from storage import admin_config_store as store
    now = datetime.now(timezone.utc)
    async def rows():
        try:
            return await asyncio.wait_for(store.list_service_status(), timeout=2)
        except Exception:
            return []
    pg, statuses, presence = await asyncio.gather(postgres_probe(), rows(), presence_heartbeat(now))
    by_name = {r["service"]: r for r in statuses}
    return {"observed_at": now.isoformat(), "panel": sampler.sample(), "postgres": pg,
            "bot": bot_metrics(by_name.get(SERVICE), now),
            "tasks": {name: heartbeat(by_name.get(name, {}).get("last_seen"), now)
                      for name in ("discord-bot", "bot_state")}, "presence": presence,
            "discord_rest": {"status": "unknown", "latency_ms": None}}
