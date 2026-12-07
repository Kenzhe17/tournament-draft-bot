"""Resource telemetry and preview cache ownership regression tests."""
from types import SimpleNamespace

from services import quiz_test_preview as preview
from utils import perf_metrics


def test_cgroup_v2_and_disk_stats(tmp_path):
    (tmp_path / "memory.current").write_text("800\n")
    (tmp_path / "memory.max").write_text("1000\n")
    (tmp_path / "memory.stat").write_text(
        "anon 100\nfile 600\ninactive_file 500\nkernel 100\n"
        "shmem 3\nunknown 123\n"
    )
    (tmp_path / "memory.events").write_text(
        "oom 2\noom_kill 1\nhigh 3\nmax 4\n"
    )
    result = perf_metrics._container_stats(tmp_path, tmp_path)
    assert result["cgroup_memory_bytes"] == 800
    assert result["cgroup_memory_limit_bytes"] == 1000
    assert result["cgroup_memory_anon_bytes"] == 100
    assert result["cgroup_memory_file_bytes"] == 600
    assert result["cgroup_memory_inactive_file_bytes"] == 500
    assert result["cgroup_events_oom_kill"] == 1
    assert "cgroup_memory_unknown_bytes" not in result
    assert result["data_total_bytes"] > 0
    assert result["data_free_bytes"] <= result["data_total_bytes"]


def test_missing_unlimited_and_malformed_cgroup(tmp_path):
    (tmp_path / "memory.current").write_text("not-a-number")
    (tmp_path / "memory.max").write_text("max")
    result = perf_metrics._container_stats(tmp_path, tmp_path / "missing")
    assert result == {}
    assert perf_metrics._resource_levels(result) == {}


def test_resource_thresholds():
    mib = 1024**2
    classify = perf_metrics._resource_levels
    assert classify({
        "cgroup_memory_bytes": 800, "cgroup_memory_limit_bytes": 1000,
        "data_free_bytes": 80 * mib, "data_total_bytes": 500 * mib,
    }) == {"memory": "warning", "disk": "ok"}
    assert classify({
        "cgroup_memory_bytes": 900, "cgroup_memory_limit_bytes": 1000,
        "data_free_bytes": 79 * mib, "data_total_bytes": 500 * mib,
    }) == {"memory": "critical", "disk": "critical"}
    assert classify({
        "data_free_bytes": 100 * mib, "data_total_bytes": 1000 * mib,
    }) == {"disk": "critical"}
    assert classify({
        "data_free_bytes": 140 * mib, "data_total_bytes": 1000 * mib,
    }) == {"disk": "warning"}


def test_existing_sweep_releases_expired_pool_without_closing_active_preview(
    monkeypatch,
):
    now = 1000.0
    pool = object()
    old = now - preview._POOL_CACHE_TTL_S
    active = SimpleNamespace(created_at=now - 1, pool=pool)
    expired = SimpleNamespace(created_at=now - preview.EPHEMERAL_TTL_S - 1)
    cog = SimpleNamespace(_quiztest_sessions={1: active, 2: expired})
    cache = {
        (1,): (old, object(), object(), pool),
        (2,): (now - 1, object(), object(), object()),
    }
    monkeypatch.setattr(preview, "_POOL_CACHE", cache)
    monkeypatch.setattr(preview.time, "monotonic", lambda: now)
    assert preview.sweep_expired_sessions(cog) == 1
    assert set(cache) == {(2,)}
    assert cog._quiztest_sessions == {1: active}
    assert active.pool is pool
    assert preview.sweep_expired_sessions(cog) == 0
