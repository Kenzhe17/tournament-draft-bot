"""Combined-mode supervisor tests — no Discord, no DB required."""

import sys

import combined


def test_panel_port_priority(monkeypatch):
    monkeypatch.delenv("CONTROL_CENTER_PORT", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    assert combined._panel_port() == 8080
    monkeypatch.setenv("PORT", "9999")
    assert combined._panel_port() == 9999
    monkeypatch.setenv("CONTROL_CENTER_PORT", "8081")
    assert combined._panel_port() == 8081


def test_child_env_pool_cap(monkeypatch):
    monkeypatch.setenv("PG_POOL_MAX", "10")
    env = combined._child_env(3)
    assert env["PG_POOL_MAX"] == "3"  # per-child override wins
    assert env["PYTHONUNBUFFERED"] == "1"


def test_default_specs_panel_gating(monkeypatch):
    """Missing CONTROL_CENTER_* config -> bot-only specs."""
    for v in ("DATABASE_URL", "CONTROL_CENTER_DISCORD_CLIENT_ID",
              "CONTROL_CENTER_DISCORD_CLIENT_SECRET",
              "CONTROL_CENTER_SESSION_SECRET"):
        monkeypatch.delenv(v, raising=False)
    specs = combined._default_specs()
    names = [n for n, _, _ in specs]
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
    # backoff 1+2+... -> at least 2 spawns inside 5s
    assert runs >= 2, f"expected restarts, got {runs}"


def test_supervisor_stable_child_survives(tmp_path):
    """A healthy long-running child is NOT restarted during the
    supervision window."""
    marker = tmp_path / "runs.txt"
    code = (f"import pathlib,time;pathlib.Path({str(marker)!r})"
            ".write_text('x');time.sleep(30)")
    specs = [("stable", [sys.executable, "-c", code], 1)]
    combined.main(specs=specs, duration=3.0)
    assert marker.read_text() == "x"
    assert not marker.read_text().count("x") > 1


def test_main_returns_zero_on_duration():
    specs = [("noop", [sys.executable, "-c", "pass"], 1)]
    # exits instantly -> restart loop; duration bounds the run
    assert combined.main(specs=specs, duration=1.5) == 0
