"""Долговременная память r!z3 AI: профили, воспоминания, эпизоды, отношения.

Два бэкенда с единым async API:

- PostgreSQL (ai_mem_* таблицы) — когда доступен DATABASE_URL.
  Схема создаётся идемпотентным install_schema() (миграции через
  CREATE TABLE IF NOT EXISTS / CREATE INDEX IF NOT EXISTS).
- JSON-файл ``data/ai_memory.json`` (DATA_DIR — Railway volume) —
  fallback для локальной разработки и тестов. Атомарная запись
  через storage.json_atomic, предыдущая версия в .bak.

Все ключи — (guild_id, user_id): память строго изолирована по
серверу и участнику.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import DATA_DIR
from storage.json_atomic import atomic_write_json, load_json_file, rotate_backup

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 1
_MAX_ITEMS_PER_USER = 120
_MAX_EPISODES_PER_USER = 60

DDL = """
CREATE TABLE IF NOT EXISTS ai_mem_users (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    preferred_name TEXT NOT NULL DEFAULT '',
    profile JSONB NOT NULL DEFAULT '{}'::jsonb,
    memory_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    interaction_count INTEGER NOT NULL DEFAULT 0,
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS ai_mem_items (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'auto',
    importance SMALLINT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    active BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE INDEX IF NOT EXISTS idx_ai_mem_items_user
    ON ai_mem_items (guild_id, user_id) WHERE active;
CREATE TABLE IF NOT EXISTS ai_mem_episodes (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    event_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    participants BIGINT[] NOT NULL DEFAULT '{}',
    significance SMALLINT NOT NULL DEFAULT 1,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ai_mem_episodes_user
    ON ai_mem_episodes (guild_id, user_id, occurred_at DESC);
CREATE TABLE IF NOT EXISTS ai_mem_outreach (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    last_channel_id BIGINT,
    last_attempt_ts DOUBLE PRECISION,
    attempts INTEGER NOT NULL DEFAULT 0,
    ignored INTEGER NOT NULL DEFAULT 0,
    pending_msg_id BIGINT,
    pending_since DOUBLE PRECISION,
    last_user_ts DOUBLE PRECISION,
    do_not_contact BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS ai_mem_outreach_global (
    guild_id BIGINT PRIMARY KEY,
    last_sent_ts DOUBLE PRECISION NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ai_mem_relations (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    familiarity REAL NOT NULL DEFAULT 0,
    affection REAL NOT NULL DEFAULT 0,
    trust REAL NOT NULL DEFAULT 0,
    offense_level SMALLINT NOT NULL DEFAULT 0,
    offense_reason TEXT NOT NULL DEFAULT '',
    offense_since TIMESTAMPTZ,
    apologies INTEGER NOT NULL DEFAULT 0,
    reconciliations INTEGER NOT NULL DEFAULT 0,
    positive_count INTEGER NOT NULL DEFAULT 0,
    negative_count INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, user_id)
);
"""

_SECRET_RE = re.compile(
    r"(?i)(api[_-]?key|token|password|passwd|secret|парол\w*|токен|"
    r"credit\s*card|cvv|cvc)\s*[:=]\s*\S+"
)
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_\-]{48,}\b")
_MENTION_RE = re.compile(r"<[@#][!&]?\d+>")


def sanitize_memory_text(text: str, *, max_chars: int = 240) -> str:
    """Очистить извлечённое воспоминание от секретов и упоминаний.

    Возвращает "" если текст нельзя безопасно хранить.
    """
    cleaned = unicodedata.normalize("NFKC", text or "")
    cleaned = _MENTION_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return ""
    if _SECRET_RE.search(cleaned) or _LONG_TOKEN_RE.search(cleaned):
        return ""
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def normalize_for_dedup(text: str) -> str:
    """Нормализация для сравнения дубликатов воспоминаний."""
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"[^\w\s]", "", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class UserProfile:
    guild_id: int
    user_id: int
    display_name: str = ""
    preferred_name: str = ""
    profile: dict[str, Any] = field(default_factory=dict)
    memory_enabled: bool = True
    interaction_count: int = 0
    first_seen: float = 0.0
    last_seen: float = 0.0


@dataclass
class MemoryItem:
    id: int | str
    guild_id: int
    user_id: int
    kind: str
    content: str
    source: str = "auto"
    importance: int = 1
    created_at: float = 0.0
    updated_at: float = 0.0
    active: bool = True


@dataclass
class Episode:
    id: int | str
    guild_id: int
    user_id: int
    event_type: str
    summary: str
    participants: list[int] = field(default_factory=list)
    significance: int = 1
    occurred_at: float = 0.0


@dataclass
class RelationState:
    guild_id: int
    user_id: int
    familiarity: float = 0.0
    affection: float = 0.0
    trust: float = 0.0
    offense_level: int = 0
    offense_reason: str = ""
    offense_since: float = 0.0
    apologies: int = 0
    reconciliations: int = 0
    positive_count: int = 0
    negative_count: int = 0
    updated_at: float = 0.0


def _now() -> float:
    return time.time()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _parse_ts(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(
                value.replace("Z", "+00:00")
            ).timestamp()
        except ValueError:
            return 0.0
    return 0.0


class AIMemoryStore:
    """Хранилище памяти. По умолчанию JSON; enable_db() переключает на PG."""

    def __init__(self, path: str | os.PathLike | None = None) -> None:
        override = os.getenv("AI_MEMORY_FILE", "").strip()
        if path:
            self.path = Path(path)
        elif override:
            self.path = Path(override)
        else:
            self.path = Path(DATA_DIR) / "ai_memory.json"
        self._use_db = False
        self._lock = asyncio.Lock()
        self._data: dict[str, Any] = {
            "version": _SCHEMA_VERSION,
            "users": {},
            "items": {},
            "episodes": {},
            "relations": {},
            "outreach": {},
            "outreach_global": {},
            "next_item_id": 1,
            "next_episode_id": 1,
        }
        self._load_json()

    # ------------------------------------------------------------------
    # Backend selection / schema
    # ------------------------------------------------------------------

    async def init(self) -> str:
        """Выбрать бэкенд. Возвращает 'pg' или 'json'."""
        try:
            from config import DATABASE_URL
            if not DATABASE_URL:
                return "json"
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                await conn.execute(DDL)
            self._use_db = True
            logger.info("AI memory store: PostgreSQL backend")
            return "pg"
        except Exception as exc:
            logger.warning(
                "AI memory store: PG unavailable (%s) — JSON fallback",
                exc,
            )
            self._use_db = False
            return "json"

    # ------------------------------------------------------------------
    # JSON backend internals
    # ------------------------------------------------------------------

    @staticmethod
    def _ukey(guild_id: int, user_id: int) -> str:
        return f"{guild_id}:{user_id}"

    def _load_json(self) -> None:
        data = load_json_file(self.path)
        if not isinstance(data, dict):
            return
        if data.get("version") != _SCHEMA_VERSION:
            logger.warning(
                "AI memory file version %r != %s — starting empty",
                data.get("version"), _SCHEMA_VERSION,
            )
            return
        for key in ("users", "items", "episodes", "relations",
                    "outreach", "outreach_global"):
            if isinstance(data.get(key), dict):
                self._data[key] = data[key]
        self._data["next_item_id"] = int(data.get("next_item_id", 1))
        self._data["next_episode_id"] = int(data.get("next_episode_id", 1))

    def _persist_json(self) -> None:
        try:
            rotate_backup(self.path)
            atomic_write_json(self.path, self._data)
        except OSError as exc:
            logger.error("AI memory store write failed: %s", exc)

    # ------------------------------------------------------------------
    # User profiles
    # ------------------------------------------------------------------

    async def get_profile(
        self, guild_id: int, user_id: int
    ) -> UserProfile | None:
        if self._use_db:
            return await self._pg_get_profile(guild_id, user_id)
        return self._json_get_profile(guild_id, user_id)

    async def touch_profile(
        self,
        guild_id: int,
        user_id: int,
        *,
        display_name: str = "",
        count_interaction: bool = True,
    ) -> UserProfile:
        """Upsert профиля: фиксирует знакомство и активность."""
        if self._use_db:
            return await self._pg_touch_profile(
                guild_id, user_id, display_name, count_interaction
            )
        async with self._lock:
            key = self._ukey(guild_id, user_id)
            now = _now()
            raw = self._data["users"].get(key)
            if raw is None:
                raw = {
                    "guild_id": guild_id,
                    "user_id": user_id,
                    "display_name": "",
                    "preferred_name": "",
                    "profile": {},
                    "memory_enabled": True,
                    "interaction_count": 0,
                    "first_seen": now,
                    "last_seen": now,
                }
                self._data["users"][key] = raw
            if display_name:
                raw["display_name"] = display_name[:64]
            if count_interaction:
                raw["interaction_count"] = int(raw.get("interaction_count", 0)) + 1
            raw["last_seen"] = now
            profile = self._profile_from_dict(raw)
            self._persist_json()
            return profile

    async def set_preferred_name(
        self, guild_id: int, user_id: int, name: str
    ) -> None:
        name = (name or "").strip()[:48]
        if self._use_db:
            await self._pg_exec(
                """
                INSERT INTO ai_mem_users
                    (guild_id, user_id, preferred_name)
                VALUES ($1, $2, $3)
                ON CONFLICT (guild_id, user_id)
                DO UPDATE SET preferred_name = $3
                """,
                guild_id, user_id, name,
            )
            return
        async with self._lock:
            key = self._ukey(guild_id, user_id)
            raw = self._data["users"].setdefault(key, self._new_user_raw(
                guild_id, user_id))
            raw["preferred_name"] = name
            self._persist_json()

    async def set_memory_enabled(
        self, guild_id: int, user_id: int, enabled: bool
    ) -> None:
        if self._use_db:
            await self._pg_exec(
                """
                INSERT INTO ai_mem_users
                    (guild_id, user_id, memory_enabled)
                VALUES ($1, $2, $3)
                ON CONFLICT (guild_id, user_id)
                DO UPDATE SET memory_enabled = $3
                """,
                guild_id, user_id, bool(enabled),
            )
            return
        async with self._lock:
            key = self._ukey(guild_id, user_id)
            raw = self._data["users"].setdefault(key, self._new_user_raw(
                guild_id, user_id))
            raw["memory_enabled"] = bool(enabled)
            self._persist_json()

    async def merge_profile(
        self, guild_id: int, user_id: int, patch: dict[str, Any]
    ) -> None:
        """Слить факты в profile-профиль пользователя (facts dict)."""
        clean = {
            str(k)[:64]: sanitize_memory_text(str(v), max_chars=160)
            for k, v in (patch or {}).items()
        }
        clean = {k: v for k, v in clean.items() if v}
        if not clean:
            return
        if self._use_db:
            await self._pg_exec(
                """
                INSERT INTO ai_mem_users (guild_id, user_id, profile)
                VALUES ($1, $2, $3::jsonb)
                ON CONFLICT (guild_id, user_id)
                DO UPDATE SET profile = ai_mem_users.profile || $3::jsonb
                """,
                guild_id, user_id, json.dumps(clean, ensure_ascii=False),
            )
            return
        async with self._lock:
            key = self._ukey(guild_id, user_id)
            raw = self._data["users"].setdefault(key, self._new_user_raw(
                guild_id, user_id))
            profile = raw.setdefault("profile", {})
            profile.update(clean)
            self._persist_json()

    # ------------------------------------------------------------------
    # Memory items
    # ------------------------------------------------------------------

    async def add_memory(
        self,
        guild_id: int,
        user_id: int,
        kind: str,
        content: str,
        *,
        source: str = "auto",
        importance: int = 1,
    ) -> MemoryItem | None:
        """Добавить воспоминание. None — дубликат/небезопасный текст."""
        content = sanitize_memory_text(content)
        if not content:
            return None
        norm = normalize_for_dedup(content)
        if self._use_db:
            return await self._pg_add_memory(
                guild_id, user_id, kind, content, source, importance, norm
            )
        async with self._lock:
            for raw in self._iter_items(guild_id, user_id):
                if (
                    raw.get("active", True)
                    and normalize_for_dedup(raw.get("content", "")) == norm
                ):
                    raw["importance"] = max(
                        int(raw.get("importance", 1)), min(3, importance)
                    )
                    raw["updated_at"] = _now()
                    item = self._item_from_dict(raw)
                    self._persist_json()
                    return item
            item_id = int(self._data["next_item_id"])
            self._data["next_item_id"] = item_id + 1
            now = _now()
            raw = {
                "id": item_id,
                "guild_id": guild_id,
                "user_id": user_id,
                "kind": kind[:32],
                "content": content,
                "source": source[:32],
                "importance": max(1, min(3, int(importance))),
                "created_at": now,
                "updated_at": now,
                "active": True,
            }
            self._data["items"][str(item_id)] = raw
            self._enforce_item_cap_json(guild_id, user_id)
            self._persist_json()
            return MemoryItem(**{k: raw[k] for k in (
                "id", "guild_id", "user_id", "kind", "content",
                "source", "importance", "created_at", "updated_at",
                "active")})

    async def list_memories(
        self, guild_id: int, user_id: int, *, limit: int = 50
    ) -> list[MemoryItem]:
        if self._use_db:
            return await self._pg_list_memories(guild_id, user_id, limit)
        async with self._lock:
            items = [
                self._item_from_dict(raw)
                for raw in self._iter_items(guild_id, user_id)
                if raw.get("active", True)
            ]
        items.sort(key=lambda i: (i.importance, i.updated_at), reverse=True)
        return items[:limit]

    async def find_memory(
        self, guild_id: int, user_id: int, query: str
    ) -> MemoryItem | None:
        """Лучшее совпадение воспоминания по подстроке/токенам."""
        q = normalize_for_dedup(query)
        if not q:
            return None
        qtokens = set(q.split())
        best: MemoryItem | None = None
        best_score = 0.0
        for item in await self.list_memories(guild_id, user_id, limit=200):
            norm = normalize_for_dedup(item.content)
            if not norm:
                continue
            if q in norm or norm in q:
                score = 1.0
            else:
                tokens = set(norm.split())
                score = len(qtokens & tokens) / max(1, len(qtokens))
            if score > best_score:
                best_score, best = score, item
        return best if best_score >= 0.5 else None

    async def delete_memory(
        self, guild_id: int, user_id: int, memory_id: int | str
    ) -> bool:
        if self._use_db:
            status = await self._pg_exec(
                "UPDATE ai_mem_items SET active = FALSE "
                "WHERE id = $1 AND guild_id = $2 AND user_id = $3",
                int(memory_id), guild_id, user_id,
            )
            return status == "UPDATE 1"
        async with self._lock:
            raw = self._data["items"].get(str(memory_id))
            if (
                raw is None
                or raw.get("guild_id") != guild_id
                or raw.get("user_id") != user_id
            ):
                return False
            raw["active"] = False
            self._persist_json()
            return True

    async def clear_memories(self, guild_id: int, user_id: int) -> int:
        """Деактивировать все воспоминания пользователя. Возвращает N."""
        if self._use_db:
            status = await self._pg_exec(
                "UPDATE ai_mem_items SET active = FALSE "
                "WHERE guild_id = $1 AND user_id = $2 AND active",
                guild_id, user_id,
            )
            try:
                return int(status.split()[-1])
            except (ValueError, IndexError):
                return 0
        async with self._lock:
            count = 0
            for raw in self._iter_items(guild_id, user_id):
                if raw.get("active", True):
                    raw["active"] = False
                    count += 1
            self._persist_json()
            return count

    # ------------------------------------------------------------------
    # Episodes
    # ------------------------------------------------------------------

    async def add_episode(
        self,
        guild_id: int,
        user_id: int,
        event_type: str,
        summary: str,
        *,
        participants: list[int] | None = None,
        significance: int = 1,
    ) -> Episode | None:
        summary = sanitize_memory_text(summary, max_chars=300)
        if not summary:
            return None
        if self._use_db:
            return await self._pg_add_episode(
                guild_id, user_id, event_type, summary,
                participants or [], significance,
            )
        async with self._lock:
            ep_id = int(self._data["next_episode_id"])
            self._data["next_episode_id"] = ep_id + 1
            raw = {
                "id": ep_id,
                "guild_id": guild_id,
                "user_id": user_id,
                "event_type": event_type[:48],
                "summary": summary,
                "participants": [int(p) for p in (participants or [])],
                "significance": max(1, min(3, int(significance))),
                "occurred_at": _now(),
            }
            self._data["episodes"][str(ep_id)] = raw
            self._enforce_episode_cap_json(guild_id, user_id)
            self._persist_json()
            return Episode(**raw)

    async def list_episodes(
        self, guild_id: int, user_id: int, *, limit: int = 20
    ) -> list[Episode]:
        if self._use_db:
            return await self._pg_list_episodes(guild_id, user_id, limit)
        async with self._lock:
            eps = [
                Episode(
                    id=int(raw["id"]),
                    guild_id=int(raw["guild_id"]),
                    user_id=int(raw["user_id"]),
                    event_type=raw.get("event_type", ""),
                    summary=raw.get("summary", ""),
                    participants=[int(p) for p in raw.get("participants", [])],
                    significance=int(raw.get("significance", 1)),
                    occurred_at=float(raw.get("occurred_at", 0.0)),
                )
                for raw in self._data["episodes"].values()
                if raw.get("guild_id") == guild_id
                and raw.get("user_id") == user_id
            ]
        eps.sort(key=lambda e: (e.significance, e.occurred_at), reverse=True)
        return eps[:limit]

    # ------------------------------------------------------------------
    # Relations
    # ------------------------------------------------------------------

    async def get_relation(
        self, guild_id: int, user_id: int
    ) -> RelationState:
        if self._use_db:
            return await self._pg_get_relation(guild_id, user_id)
        async with self._lock:
            raw = self._data["relations"].get(self._ukey(guild_id, user_id))
            return self._relation_from_dict(guild_id, user_id, raw)

    async def save_relation(self, state: RelationState) -> None:
        if self._use_db:
            await self._pg_save_relation(state)
            return
        async with self._lock:
            self._data["relations"][self._ukey(
                state.guild_id, state.user_id)] = {
                "guild_id": state.guild_id,
                "user_id": state.user_id,
                "familiarity": state.familiarity,
                "affection": state.affection,
                "trust": state.trust,
                "offense_level": state.offense_level,
                "offense_reason": state.offense_reason[:200],
                "offense_since": state.offense_since,
                "apologies": state.apologies,
                "reconciliations": state.reconciliations,
                "positive_count": state.positive_count,
                "negative_count": state.negative_count,
                "updated_at": state.updated_at or _now(),
            }
            self._persist_json()

    async def top_relations(
        self, guild_id: int, *, min_familiarity: float = 10.0, limit: int = 5
    ) -> list[RelationState]:
        """Самые близкие отношения сервера (для «любимчиков»)."""
        if self._use_db:
            return await self._pg_top_relations(
                guild_id, min_familiarity, limit)
        async with self._lock:
            states = [
                self._relation_from_dict(
                    int(raw.get("guild_id", 0)),
                    int(raw.get("user_id", 0)), raw)
                for raw in self._data["relations"].values()
                if raw.get("guild_id") == guild_id
            ]
        states = [s for s in states if s.familiarity >= min_familiarity]
        states.sort(
            key=lambda s: (s.affection, s.trust, s.familiarity),
            reverse=True,
        )
        return states[:limit]

    async def clear_all_user_data(
        self, guild_id: int, user_id: int
    ) -> dict[str, int]:
        """Полная очистка памяти участника (GDPR-style)."""
        counts = {"items": 0, "episodes": 0}
        counts["items"] = await self.clear_memories(guild_id, user_id)
        if self._use_db:
            status = await self._pg_exec(
                "DELETE FROM ai_mem_episodes WHERE guild_id = $1 "
                "AND user_id = $2",
                guild_id, user_id,
            )
            try:
                counts["episodes"] = int(status.split()[-1])
            except (ValueError, IndexError):
                counts["episodes"] = 0
            await self._pg_exec(
                "DELETE FROM ai_mem_relations WHERE guild_id = $1 "
                "AND user_id = $2",
                guild_id, user_id,
            )
            await self._pg_exec(
                "DELETE FROM ai_mem_users WHERE guild_id = $1 "
                "AND user_id = $2",
                guild_id, user_id,
            )
            await self._pg_exec(
                "DELETE FROM ai_mem_outreach WHERE guild_id = $1 "
                "AND user_id = $2",
                guild_id, user_id,
            )
            return counts
        async with self._lock:
            key = self._ukey(guild_id, user_id)
            self._data["users"].pop(key, None)
            self._data["relations"].pop(key, None)
            self._data["outreach"].pop(key, None)
            for coll in ("items", "episodes"):
                for k, raw in list(self._data[coll].items()):
                    if (
                        raw.get("guild_id") == guild_id
                        and raw.get("user_id") == user_id
                    ):
                        if coll == "items":
                            raw["active"] = False
                        else:
                            del self._data[coll][k]
            self._persist_json()
        return counts

    # ------------------------------------------------------------------
    # Outreach (инициативные обращения)
    # ------------------------------------------------------------------

    @staticmethod
    def _empty_outreach(guild_id: int, user_id: int) -> dict[str, Any]:
        return {
            "guild_id": guild_id,
            "user_id": user_id,
            "last_channel_id": 0,
            "last_attempt_ts": 0.0,
            "attempts": 0,
            "ignored": 0,
            "pending_msg_id": 0,
            "pending_since": 0.0,
            "last_user_ts": 0.0,
            "do_not_contact": False,
            "updated_at": 0.0,
        }

    async def get_outreach(
        self, guild_id: int, user_id: int
    ) -> dict[str, Any]:
        if self._use_db:
            row = await self._pg_fetchrow(
                "SELECT * FROM ai_mem_outreach WHERE guild_id=$1 "
                "AND user_id=$2",
                guild_id, user_id,
            )
            if row is None:
                return self._empty_outreach(guild_id, user_id)
            return {
                "guild_id": guild_id,
                "user_id": user_id,
                "last_channel_id": int(row["last_channel_id"] or 0),
                "last_attempt_ts": float(row["last_attempt_ts"] or 0),
                "attempts": int(row["attempts"] or 0),
                "ignored": int(row["ignored"] or 0),
                "pending_msg_id": int(row["pending_msg_id"] or 0),
                "pending_since": float(row["pending_since"] or 0),
                "last_user_ts": float(row["last_user_ts"] or 0),
                "do_not_contact": bool(row["do_not_contact"]),
                "updated_at": _parse_ts(row["updated_at"]),
            }
        async with self._lock:
            raw = self._data["outreach"].get(self._ukey(guild_id, user_id))
            if raw is None:
                return self._empty_outreach(guild_id, user_id)
            return dict(raw)

    async def touch_outreach_channel(
        self, guild_id: int, user_id: int, channel_id: int
    ) -> None:
        """Запомнить канал последнего взаимодействия с ИИ."""
        if not channel_id:
            return
        if self._use_db:
            await self._pg_exec(
                """
                INSERT INTO ai_mem_outreach
                    (guild_id, user_id, last_channel_id, updated_at)
                VALUES ($1,$2,$3,now())
                ON CONFLICT (guild_id, user_id) DO UPDATE SET
                    last_channel_id=$3, updated_at=now()
                """,
                guild_id, user_id, int(channel_id),
            )
            return
        async with self._lock:
            key = self._ukey(guild_id, user_id)
            raw = self._data["outreach"].setdefault(
                key, self._empty_outreach(guild_id, user_id))
            raw["last_channel_id"] = int(channel_id)
            raw["updated_at"] = _now()
            self._persist_json()

    async def record_outreach_attempt(
        self,
        guild_id: int,
        user_id: int,
        *,
        channel_id: int,
        message_id: int,
    ) -> None:
        """Зафиксировать отправку инициативного сообщения."""
        now = _now()
        if self._use_db:
            await self._pg_exec(
                """
                INSERT INTO ai_mem_outreach
                    (guild_id, user_id, last_channel_id, last_attempt_ts,
                     attempts, pending_msg_id, pending_since, updated_at)
                VALUES ($1,$2,$3,$4,1,$5,$4,now())
                ON CONFLICT (guild_id, user_id) DO UPDATE SET
                    last_channel_id=$3, last_attempt_ts=$4,
                    attempts=ai_mem_outreach.attempts+1,
                    pending_msg_id=$5, pending_since=$4, updated_at=now()
                """,
                guild_id, user_id, int(channel_id), now, int(message_id),
            )
            return
        async with self._lock:
            key = self._ukey(guild_id, user_id)
            raw = self._data["outreach"].setdefault(
                key, self._empty_outreach(guild_id, user_id))
            raw["last_channel_id"] = int(channel_id)
            raw["last_attempt_ts"] = now
            raw["attempts"] = int(raw.get("attempts", 0)) + 1
            raw["pending_msg_id"] = int(message_id)
            raw["pending_since"] = now
            raw["updated_at"] = now
            self._persist_json()

    async def note_user_activity(
        self, guild_id: int, user_id: int
    ) -> None:
        """Пользователь написал боту: ответ на outreach или просто активность.

        Если висит pending-обращение — считаем его отвеченным
        (ignored сбрасывается). Если pending истёк — ignored+1.
        """
        if self._use_db:
            row = await self._pg_fetchrow(
                "SELECT pending_msg_id, pending_since, ignored "
                "FROM ai_mem_outreach WHERE guild_id=$1 AND user_id=$2",
                guild_id, user_id,
            )
            if row is None:
                return
            pending_since = float(row["pending_since"] or 0)
            ignored = int(row["ignored"] or 0)
            now = _now()
            if pending_since > 0:
                ignored = 0 if now - pending_since <= 172800.0 else ignored + 1
            now = _now()
            await self._pg_exec(
                "UPDATE ai_mem_outreach SET ignored=$3, "
                "pending_msg_id=NULL, pending_since=NULL, "
                "last_user_ts=$4, updated_at=now() "
                "WHERE guild_id=$1 AND user_id=$2",
                guild_id, user_id, ignored, now,
            )
            # Если записи ещё нет — создаём с last_user_ts.
            await self._pg_exec(
                "INSERT INTO ai_mem_outreach "
                "(guild_id, user_id, last_user_ts, updated_at) "
                "VALUES ($1,$2,$3,now()) "
                "ON CONFLICT (guild_id, user_id) DO UPDATE SET "
                "last_user_ts=$3, updated_at=now()",
                guild_id, user_id, now,
            )
            return
        async with self._lock:
            key = self._ukey(guild_id, user_id)
            raw = self._data["outreach"].setdefault(
                key, self._empty_outreach(guild_id, user_id))
            now = _now()
            pending_since = float(raw.get("pending_since") or 0)
            if pending_since > 0:
                if now - pending_since <= 172800.0:
                    raw["ignored"] = 0
                else:
                    raw["ignored"] = int(raw.get("ignored", 0)) + 1
                raw["pending_msg_id"] = 0
                raw["pending_since"] = 0.0
            raw["last_user_ts"] = now
            raw["updated_at"] = now
            self._persist_json()

    async def set_do_not_contact(
        self, guild_id: int, user_id: int, value: bool
    ) -> None:
        if self._use_db:
            await self._pg_exec(
                """
                INSERT INTO ai_mem_outreach
                    (guild_id, user_id, do_not_contact, updated_at)
                VALUES ($1,$2,$3,now())
                ON CONFLICT (guild_id, user_id) DO UPDATE SET
                    do_not_contact=$3, updated_at=now()
                """,
                guild_id, user_id, bool(value),
            )
            return
        async with self._lock:
            key = self._ukey(guild_id, user_id)
            raw = self._data["outreach"].setdefault(
                key, self._empty_outreach(guild_id, user_id))
            raw["do_not_contact"] = bool(value)
            raw["updated_at"] = _now()
            self._persist_json()

    # ------------------------------------------------------------------
    # Global proactive slot (1 сообщение / 24ч на guild, атомарно)
    # ------------------------------------------------------------------

    async def claim_proactive_slot(
        self, guild_id: int, *, min_interval: float = 86400.0
    ) -> bool:
        """Атомарно занять слот инициативного сообщения.

        True — слот наш (можно отправлять); False — за последние
        min_interval секунд уже была отправка (в т.ч. другим
        процессом/репликой). Устойчиво к рестарту и конкурентным
        вызовам: PG — один атомарный UPSERT; JSON — под asyncio.Lock
        (single-process; для multi-process нужен PG).
        """
        now = _now()
        cutoff = now - min_interval
        if self._use_db:
            row = await self._pg_fetchrow(
                """
                INSERT INTO ai_mem_outreach_global
                    (guild_id, last_sent_ts, updated_at)
                VALUES ($1, $2, now())
                ON CONFLICT (guild_id) DO UPDATE SET
                    last_sent_ts = $2, updated_at = now()
                WHERE ai_mem_outreach_global.last_sent_ts < $3
                RETURNING guild_id
                """,
                guild_id, now, cutoff,
            )
            return row is not None
        async with self._lock:
            last = float(
                self._data["outreach_global"].get(str(guild_id), 0.0)
            )
            if last >= cutoff and last > 0:
                return False
            self._data["outreach_global"][str(guild_id)] = now
            self._persist_json()
            return True

    async def release_proactive_slot(self, guild_id: int) -> None:
        """Освободить слот после неудачной отправки."""
        if self._use_db:
            await self._pg_exec(
                "UPDATE ai_mem_outreach_global SET last_sent_ts = 0, "
                "updated_at = now() WHERE guild_id = $1",
                guild_id,
            )
            return
        async with self._lock:
            self._data["outreach_global"][str(guild_id)] = 0.0
            self._persist_json()

    # ------------------------------------------------------------------
    # JSON helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _new_user_raw(guild_id: int, user_id: int) -> dict[str, Any]:
        now = _now()
        return {
            "guild_id": guild_id,
            "user_id": user_id,
            "display_name": "",
            "preferred_name": "",
            "profile": {},
            "memory_enabled": True,
            "interaction_count": 0,
            "first_seen": now,
            "last_seen": now,
        }

    @staticmethod
    def _profile_from_dict(raw: dict[str, Any] | None) -> UserProfile:
        raw = raw or {}
        return UserProfile(
            guild_id=int(raw.get("guild_id", 0)),
            user_id=int(raw.get("user_id", 0)),
            display_name=str(raw.get("display_name", "") or ""),
            preferred_name=str(raw.get("preferred_name", "") or ""),
            profile=dict(raw.get("profile") or {}),
            memory_enabled=bool(raw.get("memory_enabled", True)),
            interaction_count=int(raw.get("interaction_count", 0)),
            first_seen=_parse_ts(raw.get("first_seen")),
            last_seen=_parse_ts(raw.get("last_seen")),
        )

    @staticmethod
    def _item_from_dict(raw: dict[str, Any]) -> MemoryItem:
        return MemoryItem(
            id=raw.get("id", 0),
            guild_id=int(raw.get("guild_id", 0)),
            user_id=int(raw.get("user_id", 0)),
            kind=str(raw.get("kind", "")),
            content=str(raw.get("content", "")),
            source=str(raw.get("source", "auto")),
            importance=int(raw.get("importance", 1)),
            created_at=_parse_ts(raw.get("created_at")),
            updated_at=_parse_ts(raw.get("updated_at")),
            active=bool(raw.get("active", True)),
        )

    @staticmethod
    def _relation_from_dict(
        guild_id: int, user_id: int, raw: dict[str, Any] | None
    ) -> RelationState:
        raw = raw or {}
        return RelationState(
            guild_id=guild_id,
            user_id=user_id,
            familiarity=float(raw.get("familiarity", 0.0)),
            affection=float(raw.get("affection", 0.0)),
            trust=float(raw.get("trust", 0.0)),
            offense_level=int(raw.get("offense_level", 0)),
            offense_reason=str(raw.get("offense_reason", "") or ""),
            offense_since=_parse_ts(raw.get("offense_since")),
            apologies=int(raw.get("apologies", 0)),
            reconciliations=int(raw.get("reconciliations", 0)),
            positive_count=int(raw.get("positive_count", 0)),
            negative_count=int(raw.get("negative_count", 0)),
            updated_at=_parse_ts(raw.get("updated_at")),
        )

    def _iter_items(self, guild_id: int, user_id: int):
        for raw in self._data["items"].values():
            if (
                raw.get("guild_id") == guild_id
                and raw.get("user_id") == user_id
            ):
                yield raw

    def _enforce_item_cap_json(self, guild_id: int, user_id: int) -> None:
        items = [
            raw for raw in self._iter_items(guild_id, user_id)
            if raw.get("active", True)
        ]
        if len(items) <= _MAX_ITEMS_PER_USER:
            return
        items.sort(key=lambda r: (r.get("importance", 1),
                                  r.get("updated_at", 0)))
        for raw in items[: len(items) - _MAX_ITEMS_PER_USER]:
            raw["active"] = False

    def _enforce_episode_cap_json(self, guild_id: int, user_id: int) -> None:
        eps = [
            raw for raw in self._data["episodes"].values()
            if raw.get("guild_id") == guild_id
            and raw.get("user_id") == user_id
        ]
        if len(eps) <= _MAX_EPISODES_PER_USER:
            return
        eps.sort(key=lambda r: (r.get("significance", 1),
                                r.get("occurred_at", 0)))
        for raw in eps[: len(eps) - _MAX_EPISODES_PER_USER]:
            del self._data["episodes"][str(raw["id"])]

    def _json_get_profile(
        self, guild_id: int, user_id: int
    ) -> UserProfile | None:
        raw = self._data["users"].get(self._ukey(guild_id, user_id))
        if raw is None:
            return None
        return self._profile_from_dict(raw)

    # ------------------------------------------------------------------
    # PostgreSQL backend
    # ------------------------------------------------------------------

    async def _pg_exec(self, query: str, *args: Any) -> str:
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as conn:
            return await conn.execute(query, *args)

    async def _pg_fetchrow(self, query: str, *args: Any):
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as conn:
            return await conn.fetchrow(query, *args)

    async def _pg_fetch(self, query: str, *args: Any):
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as conn:
            return await conn.fetch(query, *args)

    async def _pg_get_profile(
        self, guild_id: int, user_id: int
    ) -> UserProfile | None:
        row = await self._pg_fetchrow(
            "SELECT * FROM ai_mem_users WHERE guild_id=$1 AND user_id=$2",
            guild_id, user_id,
        )
        if row is None:
            return None
        return UserProfile(
            guild_id=int(row["guild_id"]),
            user_id=int(row["user_id"]),
            display_name=row["display_name"] or "",
            preferred_name=row["preferred_name"] or "",
            profile=json.loads(row["profile"] or "{}")
            if isinstance(row["profile"], str) else dict(row["profile"]),
            memory_enabled=bool(row["memory_enabled"]),
            interaction_count=int(row["interaction_count"]),
            first_seen=_parse_ts(row["first_seen"]),
            last_seen=_parse_ts(row["last_seen"]),
        )

    async def _pg_touch_profile(
        self,
        guild_id: int,
        user_id: int,
        display_name: str,
        count_interaction: bool,
    ) -> UserProfile:
        await self._pg_exec(
            """
            INSERT INTO ai_mem_users
                (guild_id, user_id, display_name, interaction_count,
                 first_seen, last_seen)
            VALUES ($1, $2, $3, $4, now(), now())
            ON CONFLICT (guild_id, user_id) DO UPDATE SET
                display_name = CASE WHEN $3 <> ''
                    THEN $3 ELSE ai_mem_users.display_name END,
                interaction_count = ai_mem_users.interaction_count
                    + CASE WHEN $4 THEN 1 ELSE 0 END,
                last_seen = now()
            """,
            guild_id, user_id, display_name[:64], count_interaction,
        )
        profile = await self._pg_get_profile(guild_id, user_id)
        if profile is None:
            profile = UserProfile(guild_id=guild_id, user_id=user_id)
        return profile

    async def _pg_add_memory(
        self,
        guild_id: int,
        user_id: int,
        kind: str,
        content: str,
        source: str,
        importance: int,
        norm: str,
    ) -> MemoryItem | None:
        pool = await self._get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    SELECT id, importance FROM ai_mem_items
                    WHERE guild_id=$1 AND user_id=$2 AND active
                      AND lower(regexp_replace(content, '[^\\w\\s]', '', 'g'))
                          = $3
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    guild_id, user_id, norm,
                )
                if row is not None:
                    await conn.execute(
                        "UPDATE ai_mem_items SET importance = GREATEST("
                        "importance, $2), updated_at = now() WHERE id=$1",
                        row["id"], min(3, importance),
                    )
                    return await self._pg_get_item(conn, row["id"])
                new = await conn.fetchrow(
                    """
                    INSERT INTO ai_mem_items
                        (guild_id, user_id, kind, content, source,
                         importance)
                    VALUES ($1,$2,$3,$4,$5,$6)
                    RETURNING id
                    """,
                    guild_id, user_id, kind[:32], content,
                    source[:32], max(1, min(3, importance)),
                )
                item_id = new["id"]
                await self._pg_enforce_item_cap(conn, guild_id, user_id)
                return await self._pg_get_item(conn, item_id)

    async def _pg_get_item(self, conn, item_id: int) -> MemoryItem:
        row = await conn.fetchrow(
            "SELECT * FROM ai_mem_items WHERE id=$1", item_id
        )
        return MemoryItem(
            id=int(row["id"]),
            guild_id=int(row["guild_id"]),
            user_id=int(row["user_id"]),
            kind=row["kind"],
            content=row["content"],
            source=row["source"],
            importance=int(row["importance"]),
            created_at=_parse_ts(row["created_at"]),
            updated_at=_parse_ts(row["updated_at"]),
            active=bool(row["active"]),
        )

    async def _pg_enforce_item_cap(
        self, conn, guild_id: int, user_id: int
    ) -> None:
        await conn.execute(
            """
            UPDATE ai_mem_items SET active = FALSE
            WHERE id IN (
                SELECT id FROM ai_mem_items
                WHERE guild_id=$1 AND user_id=$2 AND active
                ORDER BY importance ASC, updated_at ASC
                OFFSET $3
            )
            """,
            guild_id, user_id, _MAX_ITEMS_PER_USER,
        )

    async def _pg_list_memories(
        self, guild_id: int, user_id: int, limit: int
    ) -> list[MemoryItem]:
        rows = await self._pg_fetch(
            """
            SELECT * FROM ai_mem_items
            WHERE guild_id=$1 AND user_id=$2 AND active
            ORDER BY importance DESC, updated_at DESC
            LIMIT $3
            """,
            guild_id, user_id, limit,
        )
        return [MemoryItem(
            id=int(r["id"]), guild_id=int(r["guild_id"]),
            user_id=int(r["user_id"]), kind=r["kind"],
            content=r["content"], source=r["source"],
            importance=int(r["importance"]),
            created_at=_parse_ts(r["created_at"]),
            updated_at=_parse_ts(r["updated_at"]),
            active=bool(r["active"]),
        ) for r in rows]

    async def _pg_add_episode(
        self,
        guild_id: int,
        user_id: int,
        event_type: str,
        summary: str,
        participants: list[int],
        significance: int,
    ) -> Episode:
        row = await self._pg_fetchrow(
            """
            INSERT INTO ai_mem_episodes
                (guild_id, user_id, event_type, summary, participants,
                 significance)
            VALUES ($1,$2,$3,$4,$5,$6)
            RETURNING id, occurred_at
            """,
            guild_id, user_id, event_type[:48], summary,
            [int(p) for p in participants],
            max(1, min(3, significance)),
        )
        await self._pg_exec(
            """
            DELETE FROM ai_mem_episodes WHERE id IN (
                SELECT id FROM ai_mem_episodes
                WHERE guild_id=$1 AND user_id=$2
                ORDER BY significance ASC, occurred_at ASC
                OFFSET $3
            )
            """,
            guild_id, user_id, _MAX_EPISODES_PER_USER,
        )
        return Episode(
            id=int(row["id"]), guild_id=guild_id, user_id=user_id,
            event_type=event_type[:48], summary=summary,
            participants=[int(p) for p in participants],
            significance=max(1, min(3, significance)),
            occurred_at=_parse_ts(row["occurred_at"]),
        )

    async def _pg_list_episodes(
        self, guild_id: int, user_id: int, limit: int
    ) -> list[Episode]:
        rows = await self._pg_fetch(
            """
            SELECT * FROM ai_mem_episodes
            WHERE guild_id=$1 AND user_id=$2
            ORDER BY significance DESC, occurred_at DESC
            LIMIT $3
            """,
            guild_id, user_id, limit,
        )
        return [Episode(
            id=int(r["id"]), guild_id=int(r["guild_id"]),
            user_id=int(r["user_id"]), event_type=r["event_type"],
            summary=r["summary"],
            participants=[int(p) for p in (r["participants"] or [])],
            significance=int(r["significance"]),
            occurred_at=_parse_ts(r["occurred_at"]),
        ) for r in rows]

    async def _pg_get_relation(
        self, guild_id: int, user_id: int
    ) -> RelationState:
        row = await self._pg_fetchrow(
            "SELECT * FROM ai_mem_relations WHERE guild_id=$1 "
            "AND user_id=$2",
            guild_id, user_id,
        )
        return self._relation_from_dict(
            guild_id, user_id, dict(row) if row else None)

    async def _pg_save_relation(self, state: RelationState) -> None:
        await self._pg_exec(
            """
            INSERT INTO ai_mem_relations
                (guild_id, user_id, familiarity, affection, trust,
                 offense_level, offense_reason, offense_since,
                 apologies, reconciliations, positive_count,
                 negative_count, updated_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,now())
            ON CONFLICT (guild_id, user_id) DO UPDATE SET
                familiarity=$3, affection=$4, trust=$5,
                offense_level=$6, offense_reason=$7, offense_since=$8,
                apologies=$9, reconciliations=$10, positive_count=$11,
                negative_count=$12, updated_at=now()
            """,
            state.guild_id, state.user_id, state.familiarity,
            state.affection, state.trust, state.offense_level,
            state.offense_reason[:200],
            state.offense_since or None, state.apologies,
            state.reconciliations, state.positive_count,
            state.negative_count,
        )

    async def _pg_top_relations(
        self,
        guild_id: int,
        min_familiarity: float,
        limit: int,
    ) -> list[RelationState]:
        rows = await self._pg_fetch(
            """
            SELECT * FROM ai_mem_relations
            WHERE guild_id=$1 AND familiarity >= $2
            ORDER BY affection DESC, trust DESC, familiarity DESC
            LIMIT $3
            """,
            guild_id, min_familiarity, limit,
        )
        return [self._relation_from_dict(
            int(r["guild_id"]), int(r["user_id"]), dict(r))
            for r in rows]

    async def _get_pool(self):
        from storage.db import get_pool
        return await get_pool()


# Глобальный экземпляр (как у других сторов)
ai_memory_store = AIMemoryStore()
