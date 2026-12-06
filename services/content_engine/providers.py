"""Content providers for Auto Content Engine.

Production adapters are intentionally explicit: bundled facts are used
only as verified source material; external media/LLM providers require
keys and are reported as unavailable without them.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
from typing import Any, Mapping

from services import event_content, event_media

_BAD_RIGHTS = ("fixture", "placeholder", "not the actual", "project-original")
_EMOJI_PALETTE = (
    "🎬", "🍿", "⚽", "🏀", "🏆", "🚀", "🌌", "🛸", "🐉", "🗡️",
    "🏰", "🍩", "🍰", "☕", "🐼", "🥋", "🏮", "🧙", "🔮", "📜",
    "🚗", "💨", "🛣️", "🐱", "🐶", "🐰", "🌸", "🌷", "🌻", "🎮",
    "🕹️", "👾", "📚", "✏️", "🎓",
)


def _norm(text: Any) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKC", str(text or "")).casefold()
    s = s.replace("ё", "е")
    return " ".join("".join(c if c.isalnum() else " " for c in s).split())


def _sha(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _facts(game: str) -> list[dict[str, Any]]:
    try:
        from services import event_types
        event_types.discover()
        entries = event_content.bundled_entries(game)
    except Exception:
        return []
    return [dict(e) for e in entries if isinstance(e, dict) and e.get("enabled", True)]


def _media_assets(game: str) -> dict[str, dict[str, Any]]:
    try:
        from services.event_types import registry
        registry.discover()
        spec = registry.get_spec(game)
        if spec is None or spec.media is None or not spec.media.manifest:
            return {}
        return dict(event_media.manifest_assets(
            event_media.bundled_manifest(game)) or {})
    except Exception:
        return {}


def _fact_asset_id(fact: Mapping[str, Any]) -> str | None:
    media = fact.get("media")
    if isinstance(media, dict):
        for v in media.values():
            if v:
                return str(v)
    if isinstance(media, str) and media:
        return media
    asset = fact.get("asset")
    if isinstance(asset, dict) and asset.get("asset_id"):
        return str(asset["asset_id"])
    assets = fact.get("assets")
    if isinstance(assets, list) and assets:
        return str(assets[0])
    return None


def _rights_bad(meta: Mapping[str, Any]) -> bool:
    rights = meta.get("rights") if isinstance(meta.get("rights"), dict) else {}
    text = " ".join(str(v) for v in rights.values()).lower()
    text += " " + " ".join(str(meta.get(k) or "") for k in
                          ("license", "source", "rights")).lower()
    return any(b in text for b in _BAD_RIGHTS)


def _work_key(fact: Mapping[str, Any]) -> str:
    for k in ("canonical_work_id", "work_id", "film_key",
              "character_key"):
        v = fact.get(k)
        if v:
            return str(v)
    franchise = str(fact.get("franchise") or fact.get("original_title")
                    or fact.get("answer") or "")
    answer = str(fact.get("answer") or "")
    return _norm(f"{answer}|{franchise}") or _norm(fact.get("id"))


def _public_text(fact: Mapping[str, Any]) -> str:
    for k in ("prompt", "question", "scene", "puzzle", "text", "riddle"):
        v = fact.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _variant_public(game: str, fact: Mapping[str, Any], run_key: str) -> str:
    label = run_key.rsplit(":", 1)[-1] if ":" in run_key else run_key
    label = label.replace("_", " ")
    suffix = f" · {label}"
    if game == "emoji_quiz":
        return _emoji_puzzle(str(fact.get("answer") or ""),
                             str(fact.get("category") or ""), run_key)
    key = "prompt" if game == "movie_frame" else (
        "question" if game == "character_guess" else "scene")
    text = str(fact.get(key) or _public_text(fact) or "").strip()
    limit = 290 if game == "movie_frame" else (
        580 if game == "character_guess" else 190)
    if len(text) + len(suffix) <= limit:
        text += suffix
    return text


def _emoji_puzzle(answer: str, category: str, salt: str) -> str:
    seed = int(_sha(answer, category, salt)[:8], 16)
    rng = random.Random(seed)
    n = 3 + seed % 3
    units: list[str] = []
    for _ in range(n):
        units.append(_EMOJI_PALETTE[rng.randrange(len(_EMOJI_PALETTE))])
    return "".join(units)


def _entry_id(game: str, run_key: str, seq: int,
              entry: Mapping[str, Any]) -> str:
    if game == "character_guess":
        try:
            from services.event_types import _character_guess_core as cg
            return cg.stable_id(
                str(entry.get("question") or ""),
                str(entry.get("answer") or ""),
                str(entry.get("franchise") or ""))
        except Exception:
            pass
    if game == "emoji_quiz":
        try:
            from services.event_types import emoji_quiz as eq
            return eq.stable_id(str(entry.get("puzzle") or ""))
        except Exception:
            pass
    day = re.sub(r"[^0-9]", "", run_key)[:8] or "00000000"
    batch = re.sub(r"[^a-z0-9]", "", run_key.lower())[-8:] or "batch"
    return f"ace_{game}_{day}_{batch}_{seq:03d}"[:80]


def _difficulty_plan(count: int, weights: Mapping[str, int]) -> list[str]:
    total = sum(max(0, int(weights.get(d, 0))) for d in
                ("easy", "medium", "hard")) or 100
    quotas = {
        "easy": round(count * max(0, int(weights.get("easy", 0))) / total),
        "medium": round(count * max(0, int(weights.get("medium", 0))) / total),
    }
    quotas["hard"] = max(0, count - quotas["easy"] - quotas["medium"])
    out: list[str] = []
    for d in ("easy", "medium", "hard"):
        out.extend([d] * quotas[d])
    while len(out) < count:
        out.append("medium")
    return out[:count]


class BundledFactsProvider:
    """Deterministic MVP provider: verified bundled facts + manifest media.

    It does not call external APIs. External adapters must implement the
    same ``generate`` contract and report provider/cost honestly.
    """

    name = "bundled_facts"
    cost_per_task_usd = 0.0

    def available(self, game: str) -> tuple[bool, str]:
        if game == "plot_guess":
            return False, "plot_guess has no contract GameSpec/catalog"
        if not _facts(game):
            return False, "no bundled catalog facts"
        return True, "ok"

    def generate(self, game: str, count: int, run_key: str,
                 ctx: Mapping[str, Any], *,
                 allow_fixture_media: bool = False
                 ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        ok, why = self.available(game)
        if not ok:
            return [], {"blocked": why}
        facts = _facts(game)
        assets = _media_assets(game)
        rng = random.Random(_sha(game, run_key, "bundled")[:16])
        rng.shuffle(facts)
        seen_fp = set(ctx.get("seen_fps") or ())
        seen_works = set(ctx.get("seen_works") or ())
        used_works = set(ctx.get("used_works") or ())
        used_media = set(ctx.get("used_media") or ())
        quotas = _difficulty_plan(count, ctx.get("difficulty_weights") or {})
        out: list[dict[str, Any]] = []
        blocked_media = 0
        for i, fact in enumerate(facts):
            if len(out) >= count:
                break
            work = _work_key(fact)
            if work in seen_works or work in used_works:
                continue
            aid = _fact_asset_id(fact)
            media_sha = ""
            media_fp = ""
            if aid:
                meta = assets.get(aid) or {}
                media_sha = str(meta.get("sha256") or "")
                if not allow_fixture_media and _rights_bad(meta):
                    blocked_media += 1
                    continue
                media_fp = _sha(game, "media", media_sha or aid)
                if media_fp in seen_fp or media_fp in used_media:
                    continue
            entry = dict(fact)
            public = _variant_public(game, fact, run_key)
            if game == "emoji_quiz":
                entry["puzzle"] = public
            elif game == "character_guess":
                entry["question"] = public
            elif game == "movie_frame":
                entry["prompt"] = public
            else:
                entry["scene"] = public
            entry["difficulty"] = quotas[len(out)] if len(out) < len(quotas) else "medium"
            entry["enabled"] = True
            answer_norm = _norm(entry.get("answer"))
            semantic = _norm(public + "|" + str(entry.get("answer") or ""))
            entry["semantic_key"] = _sha(game, "semantic", semantic)[:24]
            entry["canonical_work_id"] = work
            entry["provider"] = self.name
            entry["run_key"] = run_key
            if media_sha:
                entry["media_sha256"] = media_sha
                entry["engine_fingerprint"] = media_fp
            else:
                entry["engine_fingerprint"] = _sha(
                    game, "text", semantic, answer_norm)[:24]
            entry["id"] = _entry_id(game, run_key, len(out) + 1, entry)
            out.append(entry)
            used_works.add(work)
            if media_fp:
                used_media.add(media_fp)
        return out, {
            "provider": self.name,
            "cost_usd": round(len(out) * self.cost_per_task_usd, 6),
            "facts_seen": len(facts),
            "blocked_media_rights": blocked_media,
        }


class LLMProvider:
    """Switchable LLM adapter. Requires explicit env configuration."""

    name = "openai_compatible"

    def __init__(self, *, base_url: str | None = None,
                 api_key: str | None = None, model: str | None = None,
                 max_cost_usd: float = 5.0):
        import os
        self.base_url = base_url or os.getenv("CONTENT_ENGINE_LLM_BASE_URL")
        self.api_key = api_key or os.getenv("CONTENT_ENGINE_LLM_API_KEY")
        self.model = model or os.getenv("CONTENT_ENGINE_LLM_MODEL", "gpt-4o-mini")
        self.max_cost_usd = max_cost_usd

    def available(self, game: str) -> tuple[bool, str]:
        if not self.base_url or not self.api_key:
            return False, "LLM_API_KEY/base_url not configured"
        return True, "configured"

    def generate(self, *args, **kwargs):  # pragma: no cover - network
        raise RuntimeError("LLMProvider.generate is not implemented offline")


class WikimediaMediaProvider:
    """Legal media adapter stub for Wikimedia Commons frames.

    Real implementation must query Commons API, verify license/attribution,
    download bytes into the bundled media store and write manifest rights.
    """
    name = "wikimedia_commons"

    def available(self, game: str) -> tuple[bool, str]:
        return False, "external fetch/delicense pipeline not enabled"

    def generate(self, *args, **kwargs):
        raise RuntimeError("WikimediaMediaProvider.generate not implemented")
