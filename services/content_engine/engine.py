"""Daily auto content rotation engine."""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime
from typing import Any, Mapping

from .config import DEFAULT_CONFIG, EngineConfig, SCHEDULE_TZ
from .providers import BundledFactsProvider

logger = logging.getLogger(__name__)

AGE_DENY_RES = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"(?<![а-яёa-z])секс[а-яё]*",
    r"(?<![а-яёa-z])порн[а-яё]*",
    r"(?<![а-яёa-z])наркот[а-яё]*",
    r"(?<![а-яёa-z])убийств[а-яё]*",
    r"(?<![а-яёa-z])насили[а-яё]*",
    r"(?<![а-яёa-z])кровопролит[а-яё]*",
    r"(?<![a-z])sex(?:ual)?\b",
    r"(?<![a-z])porn(?:ography)?\b",
    r"(?<![a-z])drugs?\b",
    r"(?<![a-z])kill(?:s|ed|ing)?\b",
    r"(?<![a-z])blood\b",
))


class ContentEngine:
    def __init__(self, store=None, *, config: EngineConfig | None = None,
                 provider=None):
        self.config = config or DEFAULT_CONFIG
        if store is None:
            from storage.event_content_store import event_content_store
            store = event_content_store
        self.store = store
        self.provider = provider or BundledFactsProvider()

    # ---------------------------------------------------------- runs

    async def _begin_run(self, game: str, run_key: str,
                         run_date: date) -> tuple[bool, int | None]:
        async with await self.store._acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO content_engine_runs
                    (game, run_key, run_date, status, provider,
                     started_at)
                VALUES ($1,$2,$3,'running',$4,now())
                ON CONFLICT (game, run_key) DO NOTHING
                RETURNING id
                """, game, run_key, run_date,
                self.provider.name)
            if row:
                return True, int(row["id"])
            old = await conn.fetchrow(
                "SELECT id, status FROM content_engine_runs "
                "WHERE game=$1 AND run_key=$2", game, run_key)
            if not old:
                return False, None
            if old["status"] == "finished":
                return False, int(old["id"])
            await conn.execute(
                "UPDATE content_engine_runs SET status='running', "
                "error=NULL, finished_at=NULL, started_at=now() "
                "WHERE id=$1", old["id"])
            return True, int(old["id"])

    async def _finish_run(self, run_id: int | None, status: str,
                          stats: Mapping[str, Any],
                          error: str | None = None) -> None:
        if run_id is None:
            return
        async with await self.store._acquire() as conn:
            await conn.execute(
                """
                UPDATE content_engine_runs
                SET status=$2, stats=$3::jsonb, error=$4,
                    finished_at=now()
                WHERE id=$1
                """, run_id, status,
                json.dumps(dict(stats), ensure_ascii=False), error)

    # ------------------------------------------------------- quality

    def quality_gate(self, game: str, entries: list[dict[str, Any]]
                     ) -> tuple[list[dict[str, Any]], list[str], dict]:
        from services import event_content
        errors: list[str] = []
        accepted: list[dict[str, Any]] = []
        seen_fp: set[str] = set()
        seen_work: set[str] = set()
        for e in entries:
            fp = str(e.get("engine_fingerprint") or "")
            work = str(e.get("canonical_work_id") or e.get("work_id")
                       or e.get("film_key") or e.get("character_key")
                       or e.get("answer") or "")
            if fp and fp in seen_fp:
                errors.append(f"duplicate fingerprint {fp}")
                continue
            if work and work in seen_work:
                errors.append(f"work repeated in run {work}")
                continue
            blob = " ".join(str(e.get(k) or "") for k in (
                "prompt", "question", "scene", "puzzle", "answer",
                "accepted", "explanation")).lower()
            if any(rx.search(blob) for rx in AGE_DENY_RES):
                errors.append(f"age-unsafe content {e.get('id')}")
                continue
            if fp:
                seen_fp.add(fp)
            if work:
                seen_work.add(work)
            accepted.append(e)
        from .providers import _difficulty_plan
        plan = _difficulty_plan(len(accepted),
                                self.config.difficulty_weights)
        for e, d in zip(accepted, plan):
            e["difficulty"] = d
        pseudo = {"schema_version": 1,
                  "content_version": "engine-draft",
                  "locale": event_content.catalog_locale(game),
                  "game": game, "entries": accepted}
        verrs = event_content.validate_catalog(pseudo, game)
        if verrs:
            errors.extend(verrs[:30])
            return [], errors, {"accepted": 0, "rejected": len(entries)}
        counts = {"easy": 0, "medium": 0, "hard": 0}
        for e in accepted:
            d = str(e.get("difficulty") or "")
            if d in counts:
                counts[d] += 1
        stats = {"accepted": len(accepted), "rejected": len(entries) - len(accepted),
                 "by_difficulty": counts, "errors": errors[:20]}
        return accepted, errors, stats

    # ------------------------------------------------------------ run

    async def run_game(self, game: str, run_date: date,
                       *, dry_run: bool = False) -> dict[str, Any]:
        cfg = self.config
        run_key = f"daily-{run_date.isoformat()}"
        version = f"ace-{run_date.isoformat()}-{game}"
        started, run_id = await self._begin_run(game, run_key, run_date)
        if not started:
            return {"game": game, "status": "skipped", "reason": "run finished"}
        try:
            seen = await self.store.seen_entries(
                game, days=cfg.no_repeat_days)
            seen_works = await self.store.seen_work_ids(
                game, days=cfg.no_repeat_days)
            ctx = {
                "seen_fps": set(seen.keys()),
                "seen_works": seen_works,
                "used_works": set(),
                "used_media": set(),
                "difficulty_weights": cfg.difficulty_weights,
            }
            entries: list[dict[str, Any]] = []
            cost = 0.0
            provider_stats: list[dict[str, Any]] = []
            for b in range(cfg.runs_per_day):
                batch_key = f"{run_key}:b{b}"
                got, st = self.provider.generate(
                    game, cfg.batch_per_run, batch_key, ctx,
                    allow_fixture_media=cfg.allow_fixture_media)
                entries.extend(got)
                cost += float(st.get("cost_usd") or 0)
                provider_stats.append(st)
                for e in got:
                    ctx["used_works"].add(str(
                        e.get("canonical_work_id") or e.get("work_id")
                        or e.get("film_key") or e.get("character_key")
                        or e.get("answer") or ""))
                    fp = str(e.get("engine_fingerprint") or "")
                    if e.get("media_sha256") or e.get("media"):
                        ctx["used_media"].add(fp)
            accepted, errors, qstats = self.quality_gate(game, entries)
            result = {
                "game": game,
                "version": version,
                "generated": len(entries),
                "accepted": len(accepted),
                "cost_usd": round(cost, 6),
                "provider": provider_stats,
                "quality": qstats,
                "dry_run": dry_run,
            }
            if len(accepted) < cfg.min_publish_per_game:
                result["status"] = "shortfall"
                result["error"] = "quality/anti-repeat shortfall"
                await self._finish_run(run_id, "failed", result,
                                       result["error"])
                return result
            if dry_run:
                result["status"] = "dry_run"
                await self._finish_run(run_id, "finished", result)
                return result
            publish_entries = list(accepted)
            active_fn = getattr(self.store, "active_entries", None)
            if active_fn is not None:
                try:
                    prev = await active_fn(game)
                except Exception:
                    prev = []
                new_ids = {str(e.get("id")) for e in accepted}
                reserve: list[dict[str, Any]] = []
                for e in prev:
                    if str(e.get("provider")) != self.provider.name:
                        continue
                    rk = str(e.get("run_key") or "")
                    if not rk.startswith("daily-"):
                        continue
                    try:
                        d = date.fromisoformat(
                            rk.split(":", 1)[0][len("daily-"):])
                    except Exception:
                        continue
                    age = (run_date - d).days
                    if 0 < age <= cfg.reserve_days and \
                            str(e.get("id")) not in new_ids:
                        reserve.append(e)
                publish_entries = reserve + accepted
            pub = await self.store.publish_version(
                game, version, publish_entries,
                source="content_engine", actor="auto_content_engine")
            marked = await self.store.record_published(game, accepted)
            result.update({"status": "published", "publish": pub,
                           "reserve_entries": len(publish_entries)
                           - len(accepted),
                           "seen_marked": marked})
            await self._finish_run(run_id, "finished", result)
            return result
        except Exception as exc:
            logger.exception("content engine run failed game=%s", game)
            await self._finish_run(run_id, "failed",
                                   {"game": game}, str(exc))
            return {"game": game, "status": "failed", "error": str(exc)}

    async def run_daily(self, run_date: date | None = None,
                        *, dry_run: bool = False) -> dict[str, Any]:
        run_date = run_date or datetime.now(SCHEDULE_TZ).date()
        ensure = getattr(self.store, "ensure_schema", None)
        if ensure is not None:
            await ensure()
        out: dict[str, Any] = {"date": run_date.isoformat(),
                               "games": {}, "total_accepted": 0,
                               "total_cost_usd": 0.0}
        for game in self.config.games:
            res = await self.run_game(game, run_date, dry_run=dry_run)
            out["games"][game] = res
            out["total_accepted"] += int(res.get("accepted") or 0)
            out["total_cost_usd"] = round(
                out["total_cost_usd"] + float(res.get("cost_usd") or 0), 6)
        return out


async def run_daily(run_date: date | None = None, *,
                    dry_run: bool = False,
                    store=None, config: EngineConfig | None = None,
                    provider=None) -> dict[str, Any]:
    return await ContentEngine(
        store=store, config=config, provider=provider
    ).run_daily(run_date, dry_run=dry_run)
