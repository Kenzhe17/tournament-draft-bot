"""Auto Content Engine tests (offline, fake PG store)."""
from __future__ import annotations

from datetime import date

import pytest

from services.content_engine.config import EngineConfig
from services.content_engine.engine import ContentEngine
from services.content_engine.providers import BundledFactsProvider, _facts


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


class _Conn:
    def __init__(self, store):
        self.store = store

    async def fetchrow(self, sql, *args):
        if "INSERT INTO content_engine_runs" in sql:
            game, run_key = args[0], args[1]
            key = (game, run_key)
            if key in self.store.runs:
                return None
            rid = len(self.store.runs) + 1
            self.store.runs[key] = {
                "id": rid, "game": game, "run_key": run_key,
                "status": "running", "stats": {}, "error": None,
            }
            return {"id": rid}
        if "SELECT id, status FROM content_engine_runs" in sql:
            return self.store.runs.get((args[0], args[1]))
        return None

    async def execute(self, sql, *args):
        if "status='running'" in sql and "error=NULL" in sql:
            rid = args[0]
            for run in self.store.runs.values():
                if run["id"] == rid:
                    run["status"] = "running"
                    run["error"] = None
            return
        if "status=$2" in sql:
            rid, status, stats, error = args
            for run in self.store.runs.values():
                if run["id"] == rid:
                    run["status"] = status
                    run["stats"] = stats
                    run["error"] = error
            return


class FakeStore:
    def __init__(self):
        self.runs: dict[tuple[str, str], dict] = {}
        self.versions: dict[str, dict[str, list[dict]]] = {}
        self.seen: dict[str, dict[str, dict]] = {}
        self.works: dict[str, set[str]] = {}
        self.conn = _Conn(self)

    async def _acquire(self):
        return _Acquire(self.conn)

    async def seen_entries(self, game, *, days=30):
        return dict(self.seen.get(game, {}))

    async def seen_work_ids(self, game, *, days=30):
        return set(self.works.get(game, set()))

    async def publish_version(self, game, version, entries, *,
                              source=None, actor=None):
        self.versions.setdefault(game, {}).setdefault(
            version, []).extend(entries)
        return {"game": game, "version": version,
                "count": len(entries), "source": source,
                "actor": actor}

    async def record_published(self, game, entries):
        for e in entries:
            fp = str(e.get("engine_fingerprint") or "")
            if not fp:
                continue
            self.seen.setdefault(game, {})[fp] = e
            work = str(e.get("canonical_work_id") or e.get("work_id")
                       or e.get("film_key") or e.get("character_key")
                       or e.get("answer") or "")
            if work:
                self.works.setdefault(game, set()).add(work)
        return len(entries)


@pytest.fixture()
def engine():
    store = FakeStore()
    cfg = EngineConfig(allow_fixture_media=True)
    return ContentEngine(store=store, config=cfg,
                         provider=BundledFactsProvider()), store


def _published(store: FakeStore) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for game, versions in store.versions.items():
        for entries in versions.values():
            out.setdefault(game, []).extend(entries)
    return out


@pytest.mark.asyncio
async def test_two_daily_cycles_unique(engine):
    eng, store = engine
    day1 = await eng.run_daily(date(2026, 12, 1))
    day2 = await eng.run_daily(date(2026, 12, 2))

    pub1 = _published(store)
    # movie/cartoon/character/emoji reach 30/game/day; anime is limited
    # by unique works and plot_guess has no contract spec.
    assert set(pub1) == {"movie_frame", "cartoon_frame",
                         "character_guess", "emoji_quiz"}
    for game, entries in pub1.items():
        day1_entries = [e for e in entries
                        if str(e.get("run_key") or "").startswith(
                            "daily-2026-12-01")]
        day2_entries = [e for e in entries
                        if str(e.get("run_key") or "").startswith(
                            "daily-2026-12-02")]
        assert len(day1_entries) == 30, (game, len(day1_entries))
        assert len(day2_entries) == 30, (game, len(day2_entries))
        fp1 = {e["engine_fingerprint"] for e in day1_entries}
        fp2 = {e["engine_fingerprint"] for e in day2_entries}
        assert not (fp1 & fp2)
        w1 = {e.get("canonical_work_id") or e.get("answer")
              for e in day1_entries}
        w2 = {e.get("canonical_work_id") or e.get("answer")
              for e in day2_entries}
        assert not (w1 & w2)

    assert day1["games"]["plot_guess"]["status"] in {
        "failed", "shortfall"}
    assert day1["games"]["anime_frame"]["status"] == "shortfall"
    assert day1["total_accepted"] == 132
    assert day2["total_accepted"] == 132


@pytest.mark.asyncio
async def test_same_day_rerun_is_idempotent(engine):
    eng, store = engine
    first = await eng.run_daily(date(2026, 12, 3))
    before = {g: len(v) for g, v in _published(store).items()}
    second = await eng.run_daily(date(2026, 12, 3))
    after = {g: len(v) for g, v in _published(store).items()}
    assert before == after
    for game in ("movie_frame", "cartoon_frame",
                 "character_guess", "emoji_quiz"):
        assert second["games"][game]["status"] == "skipped"
    assert first["total_accepted"] >= 120


def test_provider_blockers_are_explicit():
    p = BundledFactsProvider()
    assert p.available("plot_guess")[0] is False
    # anime enabled catalog has fewer unique works than the 30/day target.
    assert len({_work_key(f) for f in _facts("anime_frame")}) < 30


def _work_key(fact):
    from services.content_engine.providers import _work_key as wk
    return wk(fact)
