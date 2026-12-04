"""SERVICE_ROLE=combined — single-container supervisor.

Runs the Discord bot and the Control Center panel as INDEPENDENT
child processes inside the existing `core` Railway service:

    bot:    python bot.py
    panel:  uvicorn control_center.main:app --host 0.0.0.0 --port <P>

Guarantees:
- exactly one bot instance and one panel instance (single supervisor);
- independent supervision: a panel crash/restart never touches the
  bot and vice versa — Discord sees at most one gateway connection;
- bounded exponential restart backoff per child (1s -> 60s cap),
  reset after the child stays up for STABLE_SECONDS;
- SIGTERM/SIGINT forwarded to both children with a grace period,
  then SIGKILL — Railway rolling deploys shut down cleanly;
- panel is skipped entirely when required CONTROL_CENTER_* config is
  missing (bot startup is never blocked by panel configuration);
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


def _panel_port() -> int:
    for var in ("CONTROL_CENTER_PORT", "PORT"):
        raw = os.getenv(var, "")
        if raw.isdigit():
            return int(raw)
    return 8080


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


def _stop(proc: subprocess.Popen | None, name: str) -> None:
    if proc is None or proc.poll() is not None:
        return
    log.info("stopping %s (pid=%s)", name, proc.pid)
    try:
        proc.terminate()
        proc.wait(timeout=GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        log.warning("%s did not exit in %ss — SIGKILL", name,
                    GRACE_SECONDS)
        proc.kill()
        proc.wait(timeout=10)


def _default_specs() -> list[tuple[str, list[str], int]]:
    """(name, cmd, pg_pool_max) for each supervised child."""
    bot_pool = int(os.getenv("COMBINED_PG_POOL_MAX_BOT", "7"))
    panel_pool = int(os.getenv("COMBINED_PG_POOL_MAX_PANEL", "3"))
    specs = [("bot", [sys.executable, "bot.py"], bot_pool)]
    missing = _panel_config_missing()
    if missing:
        log.warning(
            "panel DISABLED — missing config: %s "
            "(bot continues without Control Center)",
            ", ".join(missing))
    else:
        specs.append((
            "panel",
            [sys.executable, "-m", "uvicorn",
             "control_center.main:app",
             "--host", "0.0.0.0", "--port", str(_panel_port())],
            panel_pool))
    return specs


def main(specs: list[tuple[str, list[str], int]] | None = None,
         duration: float | None = None) -> int:
    if specs is None:
        specs = _default_specs()
    children: dict[str, dict] = {}

    def _register(name: str, cmd: list[str], pool_max: int) -> None:
        proc = _spawn(name, cmd, pool_max)
        threading.Thread(target=_pump, args=(proc, name),
                         daemon=True).start()
        children[name] = {
            "proc": proc, "cmd": cmd, "pool_max": pool_max,
            "failures": 0, "started_at": time.monotonic(),
            "dead": False, "next_start": 0.0,
        }

    for name, cmd, pool_max in specs:
        _register(name, cmd, pool_max)

    shutting_down = threading.Event()

    def _on_signal(signum, _frame):
        log.warning("received signal %s — shutting down children",
                    signum)
        shutting_down.set()

    try:
        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)
    except ValueError:
        # Not the main thread (tests) — shutdown via duration only.
        pass

    deadline = (time.monotonic() + duration
                if duration is not None else None)

    log.info("combined supervisor up: children=%s panel_port=%s",
             [n for n, _, _ in specs], _panel_port())

    try:
        while not shutting_down.is_set() and (
                deadline is None or time.monotonic() < deadline):
            now = time.monotonic()
            for name, st in list(children.items()):
                proc = st["proc"]
                if proc.poll() is not None:
                    if not st["dead"]:
                        # First observation of the exit — count it once.
                        uptime = now - st["started_at"]
                        if uptime >= STABLE_SECONDS:
                            st["failures"] = 0
                        st["failures"] += 1
                        delay = min(MAX_BACKOFF,
                                    2 ** min(st["failures"], 6))
                        st["next_start"] = now + delay
                        st["dead"] = True
                        log.error(
                            "%s exited rc=%s after %.0fs "
                            "(failure #%s) — restart in %.0fs",
                            name, proc.returncode, uptime,
                            st["failures"], delay)
                        if name == "panel" and _panel_config_missing():
                            # Env is static, but never respawn a
                            # permanently degraded panel.
                            log.warning("panel config missing — "
                                        "not restarting panel")
                            children.pop(name)
                            continue
                    elif now >= st["next_start"]:
                        new = _spawn(name, st["cmd"], st["pool_max"])
                        threading.Thread(
                            target=_pump, args=(new, name),
                            daemon=True).start()
                        st["proc"] = new
                        st["started_at"] = now
                        st["dead"] = False
                        log.info("%s restarted (pid=%s)",
                                 name, new.pid)
            time.sleep(0.5)
    finally:
        for name, st in children.items():
            _stop(st["proc"], name)
    log.info("supervisor exit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
