"""SERVICE_ROLE=combined — single-container supervisor.

Runs the Discord bot and the Control Center panel as INDEPENDENT
child processes inside the existing `core` Railway service:

    bot:    python bot.py
    panel:  uvicorn control_center.main:app --host 0.0.0.0 --port <P>

Guarantees:
- exactly one bot instance and one panel instance (single supervisor);
- independent supervision: a panel crash/restart — including a spawn
  failure — never terminates the supervisor or the Discord bot;
- bounded exponential restart backoff per child (2s -> 60s cap),
  reset after the child stays up for STABLE_SECONDS;
- SIGTERM/SIGINT: handlers installed BEFORE any child is spawned;
  on shutdown ALL children get SIGTERM simultaneously under one
  shared deadline, survivors are SIGKILLed — no orphans;
- panel-only misconfiguration (missing CONTROL_CENTER_* vars,
  invalid port, invalid pool bounds) disables ONLY the panel —
  bot startup is never blocked;
- PG_POOL_MIN <= PG_POOL_MAX validated per child;
- per-child PostgreSQL pool caps so combined usage stays bounded.

Panel listens on CONTROL_CENTER_PORT (fallback PORT, default 8080).
The Railway public domain must target ONLY that port; the economy
bridge (ECONOMY_BRIDGE_PORT, default 8765) stays private.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [supervisor] %(levelname)s %(message)s",
)
log = logging.getLogger("combined")

GRACE_SECONDS = 20
STABLE_SECONDS = 60
MAX_BACKOFF = 60.0


class ConfigError(ValueError):
    """Panel-only configuration problem — disables the panel child,
    never the supervisor or the bot."""


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name}={raw!r} is not an integer")


def _panel_port() -> int:
    """Explicit port or None when unset; raises ConfigError on an
    invalid EXPLICIT value (panel-only failure)."""
    for var in ("CONTROL_CENTER_PORT", "PORT"):
        raw = os.getenv(var, "")
        if not raw:
            continue
        if not raw.isdigit() or not (1 <= int(raw) <= 65535):
            raise ConfigError(f"{var}={raw!r} is not a valid port")
        return int(raw)
    return 8080


def _pool_bounds(pool_max: int) -> tuple[int, int]:
    """Effective (min, max) for a child; validates MIN <= MAX."""
    pool_min = _env_int("PG_POOL_MIN", 2)
    if pool_min > pool_max:
        raise ConfigError(
            f"PG_POOL_MIN={pool_min} > child PG_POOL_MAX={pool_max}")
    return pool_min, pool_max


def _panel_config_missing() -> list[str]:
    """Required CONTROL_CENTER_* vars; empty list = panel can run."""
    try:
        from control_center import config as cc_config
        return cc_config.missing_required()
    except Exception as exc:  # noqa: BLE001
        return [f"config import failed: {exc}"]


def _child_env(pool_max: int) -> dict[str, str]:
    env = dict(os.environ)
    env["PG_POOL_MAX"] = str(pool_max)
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _spawn(name: str, cmd: list[str], pool_max: int) -> subprocess.Popen:
    env = _child_env(pool_max)
    log.info("starting %s: %s", name, " ".join(cmd))
    return subprocess.Popen(
        cmd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1)


def _pump(proc: subprocess.Popen, name: str) -> None:
    """Prefix every child log line so bot/panel stay separable."""
    stream = proc.stdout
    if stream is None:
        return
    for line in stream:
        sys.stdout.write(f"[{name}] {line}")
        sys.stdout.flush()


def _shutdown_all(children: dict[str, dict]) -> None:
    """SIGTERM every live child SIMULTANEOUSLY under one shared
    deadline, then SIGKILL survivors — no sequential grace periods,
    no orphans."""
    live = []
    for name, st in children.items():
        proc = st.get("proc")
        if proc is not None and proc.poll() is None:
            log.info("stopping %s (pid=%s)", name, proc.pid)
            try:
                proc.terminate()
            except OSError:
                pass
            live.append((name, proc))
    deadline = time.monotonic() + GRACE_SECONDS
    for name, proc in live:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            pass
    for name, proc in live:
        if proc.poll() is None:
            log.warning("%s did not exit in %ss — SIGKILL",
                        name, GRACE_SECONDS)
            try:
                proc.kill()
            except OSError:
                pass
    for _name, proc in live:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


def _default_specs() -> list[tuple[str, list[str], int]]:
    """(name, cmd, pg_pool_max) for each supervised child.

    Panel-only problems (missing config, bad port, bad pool bounds)
    drop ONLY the panel spec — the bot spec is always returned.
    """
    specs = []
    bot_pool = _env_int("COMBINED_PG_POOL_MAX_BOT", 7)
    try:
        _pool_bounds(bot_pool)
    except ConfigError as exc:
        # Bot config is NOT panel-only: never drop the Discord bot
        # over it — spawn anyway; the bot enforces its own pool
        # settings exactly as in standalone mode.
        log.error("bot pool config suspect: %s — spawning anyway",
                  exc)
    specs.append(("bot", [sys.executable, "bot.py"], bot_pool))

    try:
        missing = _panel_config_missing()
        if missing:
            raise ConfigError(
                "missing: " + ", ".join(missing))
        port = _panel_port()
        panel_pool = _env_int("COMBINED_PG_POOL_MAX_PANEL", 3)
        _pool_bounds(panel_pool)
    except ConfigError as exc:
        log.warning("panel DISABLED — %s "
                    "(bot continues without Control Center)", exc)
    else:
        specs.append((
            "panel",
            [sys.executable, "-m", "uvicorn",
             "control_center.main:app",
             "--host", "0.0.0.0", "--port", str(port)],
            panel_pool))
    return specs


def _try_spawn(st: dict) -> bool:
    """Attempt one spawn; on failure mark the child dead-with-backoff
    instead of raising — one child's spawn error must never take down
    the supervisor or its siblings."""
    try:
        proc = _spawn(st["name"], st["cmd"], st["pool_max"])
    except Exception as exc:  # noqa: BLE001
        st["failures"] += 1
        delay = min(MAX_BACKOFF, 2 ** min(st["failures"], 6))
        st["next_start"] = time.monotonic() + delay
        st["dead"] = True
        log.error("%s spawn failed: %s — retry in %.0fs",
                  st["name"], exc, delay)
        return False
    threading.Thread(target=_pump, args=(proc, st["name"]),
                     daemon=True).start()
    st["proc"] = proc
    st["started_at"] = time.monotonic()
    st["dead"] = False
    log.info("%s started (pid=%s)", st["name"], proc.pid)
    return True


def main(specs: list[tuple[str, list[str], int]] | None = None,
         duration: float | None = None) -> int:
    if specs is None:
        specs = _default_specs()
    children: dict[str, dict] = {}
    for name, cmd, pool_max in specs:
        children[name] = {
            "name": name, "cmd": cmd, "pool_max": pool_max,
            "proc": None, "failures": 0,
            "started_at": time.monotonic(),
            "dead": False, "next_start": 0.0,
        }

    shutting_down = threading.Event()

    def _on_signal(signum, _frame):
        log.warning("received signal %s — shutting down children",
                    signum)
        shutting_down.set()

    # Handlers BEFORE any child exists: a SIGTERM during startup must
    # still trigger the shared-deadline shutdown path.
    try:
        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)
    except ValueError:
        # Not the main thread (tests) — shutdown via duration only.
        pass

    for st in children.values():
        _try_spawn(st)

    deadline = (time.monotonic() + duration
                if duration is not None else None)
    log.info("combined supervisor up: children=%s",
             list(children))

    try:
        while not shutting_down.is_set() and (
                deadline is None or time.monotonic() < deadline):
            now = time.monotonic()
            for name, st in list(children.items()):
                proc = st["proc"]
                exited = proc is not None and proc.poll() is not None
                if proc is not None and not exited:
                    continue
                if not st["dead"]:
                    # First observation of the exit (or initial
                    # spawn failure already marked dead) — count once.
                    uptime = now - st["started_at"]
                    if uptime >= STABLE_SECONDS:
                        st["failures"] = 0
                    st["failures"] += 1
                    delay = min(MAX_BACKOFF,
                                2 ** min(st["failures"], 6))
                    st["next_start"] = now + delay
                    st["dead"] = True
                    log.error(
                        "%s %s after %.0fs (failure #%s) — "
                        "restart in %.0fs",
                        name,
                        f"exited rc={proc.returncode}"
                        if proc is not None else "never spawned",
                        uptime, st["failures"], delay)
                    if name == "panel" and _panel_config_missing():
                        # Env is static, but never respawn a
                        # permanently degraded panel.
                        log.warning("panel config missing — "
                                    "not restarting panel")
                        children.pop(name)
                        continue
                elif now >= st["next_start"]:
                    _try_spawn(st)
            time.sleep(0.5)
    finally:
        _shutdown_all(children)
    log.info("supervisor exit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
