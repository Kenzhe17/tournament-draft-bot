"""Combined-mode supervisor tests — no Discord, no DB required."""

import os
import subprocess
import sys
import time

import pytest

import combined


def _sleeper_code(marker: str) -> str:
    return (f"import time,pathlib;pathlib.Path({marker!r})"
            ".write_text(str(__import__('os').getpid()));"
            "time.sleep(60)")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.path.exists("/proc"):
        return os.path.exists(f"/proc/{pid}")
    # Windows: tasklist query
    out = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
        capture_output=True, text=True, check=False).stdout
    return str(pid) in out


def test_panel_port_priority(monkeypatch):
    monkeypatch.delenv("CONTROL_CENTER_PORT", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    assert combined._panel_port() == 8080
    monkeypatch.setenv("PORT", "9999")
    assert combined._panel_port() == 9999
    monkeypatch.setenv("CONTROL_CENTER_PORT", "8081")
    assert combined._panel_port() == 8081


def test_panel_port_invalid_raises(monkeypatch):
    monkeypatch.setenv("CONTROL_CENTER_PORT", "notaport")
    with pytest.raises(combined.ConfigError):
        combined._panel_port()
    monkeypatch.setenv("CONTROL_CENTER_PORT", "70000")
    with pytest.raises(combined.ConfigError):
        combined._panel_port()


def test_pool_bounds_validation(monkeypatch):
    monkeypatch.setenv("PG_POOL_MIN", "5")
    assert combined._pool_bounds(7) == (5, 7)
    with pytest.raises(combined.ConfigError):
        combined._pool_bounds(3)  # min 5 > max 3


def test_child_env_pool_cap(monkeypatch):
    monkeypatch.setenv("PG_POOL_MAX", "10")
    env = combined._child_env(3)
    assert env["PG_POOL_MAX"] == "3"  # per-child override wins
    assert env["PYTHONUNBUFFERED"] == "1"


def _no_panel_config(monkeypatch):
    for v in ("DATABASE_URL", "CONTROL_CENTER_DISCORD_CLIENT_ID",
              "CONTROL_CENTER_DISCORD_CLIENT_SECRET",
              "CONTROL_CENTER_SESSION_SECRET"):
        monkeypatch.delenv(v, raising=False)


def test_default_specs_panel_gating(monkeypatch):
    """Missing CONTROL_CENTER_* config -> bot-only specs."""
    _no_panel_config(monkeypatch)
    specs = combined._default_specs()
    names = [n for n, _, _ in specs]
    assert names == ["bot"]


def test_default_specs_invalid_panel_config_keeps_bot(monkeypatch):
    """Invalid PANEL-ONLY config (bad port / bad pool) must not
    block the bot spec."""
    # satisfy required vars so only the port is invalid
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("CONTROL_CENTER_DISCORD_CLIENT_ID", "1")
    monkeypatch.setenv("CONTROL_CENTER_DISCORD_CLIENT_SECRET", "s")
    monkeypatch.setenv("CONTROL_CENTER_SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("CONTROL_CENTER_PORT", "bogus")
    names = [n for n, _, _ in combined._default_specs()]
    assert names == ["bot"]
    # invalid panel pool bound -> panel dropped, bot stays
    monkeypatch.setenv("CONTROL_CENTER_PORT", "8080")
    monkeypatch.setenv("PG_POOL_MIN", "9")
    monkeypatch.setenv("COMBINED_PG_POOL_MAX_PANEL", "3")
    monkeypatch.setenv("COMBINED_PG_POOL_MAX_BOT", "10")
    names = [n for n, _, _ in combined._default_specs()]
    assert names == ["bot"]


def test_supervisor_restarts_dead_child(tmp_path):
    """A child that exits immediately is respawned with backoff —
    observable via an append-marker file."""
    marker = tmp_path / "runs.txt"
    code = (f"import pathlib;pathlib.Path({str(marker)!r})"
            ".open('a').write('x\\n')")
    specs = [("crashy", [sys.executable, "-c", code], 1)]
    combined.main(specs=specs, duration=5.0)
    runs = marker.read_text().count("x")
    # backoff 2+4+... -> at least 2 spawns inside 5s
    assert runs >= 2, f"expected restarts, got {runs}"


def test_panel_crash_bot_survives_same_pid(tmp_path, monkeypatch):
    """Two-child regression: panel exits repeatedly while the bot
    child stays alive with the SAME pid — no supervisor death, no
    bot restart."""
    import threading
    # Simulate a fully-configured panel so the degraded-panel guard
    # does not retire the child after its first crash.
    monkeypatch.setattr(combined, "_panel_config_missing",
                        list)
    bot_pid_file = tmp_path / "bot.pid"
    panel_marker = tmp_path / "panel_runs.txt"
    bot_code = _sleeper_code(str(bot_pid_file))
    panel_code = (f"import pathlib;pathlib.Path({str(panel_marker)!r})"
                  ".open('a').write('x\\n')")
    specs = [
        ("bot", [sys.executable, "-c", bot_code], 1),
        ("panel", [sys.executable, "-c", panel_code], 1),
    ]
    t = threading.Thread(
        target=combined.main,
        kwargs={"specs": specs, "duration": 7.0}, daemon=True)
    t.start()
    # mid-run: panel has crash-restarted at least once by now
    time.sleep(3.0)
    pid_early = int(bot_pid_file.read_text().strip())
    assert _pid_alive(pid_early)
    time.sleep(2.5)  # another panel crash cycle (backoff 2+4)
    pid_late = int(bot_pid_file.read_text().strip())
    t.join(timeout=15)
    assert pid_early == pid_late  # bot NEVER restarted
    assert panel_marker.read_text().count("x") >= 2


def test_panel_spawn_failure_bot_survives(tmp_path):
    """A child whose Popen itself fails must not kill the supervisor
    or the sibling — supervisor exits 0, bot ran to completion of
    the window."""
    import threading
    bot_pid_file = tmp_path / "bot.pid"
    specs = [
        ("bot", [sys.executable, "-c",
                 _sleeper_code(str(bot_pid_file))], 1),
        ("panel", ["definitely-not-a-real-binary-xyz"], 1),
    ]
    rc: list[int] = []
    t = threading.Thread(
        target=lambda: rc.append(
            combined.main(specs=specs, duration=4.0)), daemon=True)
    t.start()
    time.sleep(1.5)
    assert bot_pid_file.exists()  # bot spawned despite panel failure
    pid = int(bot_pid_file.read_text().strip())
    assert _pid_alive(pid)
    t.join(timeout=15)
    assert rc == [0]


def test_no_orphaned_children_after_exit(tmp_path):
    """After the supervision window the supervisor SIGTERMs every
    child under one deadline — no orphans remain."""
    pid_file = tmp_path / "child.pid"
    specs = [("stable", [sys.executable, "-c",
                         _sleeper_code(str(pid_file))], 1)]
    combined.main(specs=specs, duration=2.0)
    pid = int(pid_file.read_text().strip())
    # give the OS a moment to reap, then verify gone
    for _ in range(20):
        if not _pid_alive(pid):
            break
        time.sleep(0.25)
    assert not _pid_alive(pid), f"orphaned child pid={pid}"


def test_supervisor_stable_child_survives(tmp_path):
    """A healthy long-running child is NOT restarted during the
    supervision window."""
    marker = tmp_path / "runs.txt"
    code = (f"import pathlib,time;pathlib.Path({str(marker)!r})"
            ".write_text('x');time.sleep(30)")
    specs = [("stable", [sys.executable, "-c", code], 1)]
    combined.main(specs=specs, duration=3.0)
    assert marker.read_text() == "x"


def test_main_returns_zero_on_duration():
    specs = [("noop", [sys.executable, "-c", "pass"], 1)]
    # exits instantly -> restart loop; duration bounds the run
    assert combined.main(specs=specs, duration=1.5) == 0
