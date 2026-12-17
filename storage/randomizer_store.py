"""Randomizer — самостоятельная утилита распределения участников.

Не создаёт турнирную запись, не пишет в историю турниров,
не использует REP/экономику. Состояние — JSON в DATA_DIR.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any

logger = logging.getLogger(__name__)


class RandomizerStore:
    def __init__(self) -> None:
        self._lock = None  # lazy asyncio.Lock
        self._cache: dict[str, dict[str, Any]] = {}
        self._loaded = False

    def _path(self) -> str:
        from config import DATA_DIR
        return os.path.join(DATA_DIR, "randomizers.json")

    def _ensure_lock(self):
        import asyncio
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            with open(self._path(), encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._cache = {k: v for k, v in data.items()
                               if isinstance(v, dict)}
        except FileNotFoundError:
            pass
        except Exception:
            logger.exception("randomizer store load failed")

    def _save(self) -> None:
        path = self._path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._cache, f, ensure_ascii=False)
        os.replace(tmp, path)

    async def create(self, *, guild_id: int, channel_id: int,
                     organizer_id: int, name: str, teams: int,
                     players: int) -> dict[str, Any]:
        async with self._ensure_lock():
            self._load()
            rid = uuid.uuid4().hex[:12]
            state = {
                "id": rid,
                "guild_id": guild_id,
                "channel_id": channel_id,
                "organizer_id": organizer_id,
                "name": name,
                "teams": teams,
                "players": players,
                "capacity": teams * players,
                "participants": [],
                "closed": False,
                "finished": False,
                "teams_result": None,
                "message_id": 0,
                "created_at": int(time.time()),
            }
            self._cache[rid] = state
            self._save()
            return dict(state)

    async def get(self, rid: str) -> dict[str, Any] | None:
        async with self._ensure_lock():
            self._load()
            st = self._cache.get(rid)
            return dict(st) if st else None

    async def update(self, rid: str, **fields) -> dict[str, Any] | None:
        async with self._ensure_lock():
            self._load()
            st = self._cache.get(rid)
            if st is None:
                return None
            st.update(fields)
            self._save()
            return dict(st)

    async def join(self, rid: str, user_id: int) -> tuple[bool, str]:
        """(ok, reason). Атомарно: лимит и дубликаты под локом."""
        async with self._ensure_lock():
            self._load()
            st = self._cache.get(rid)
            if st is None:
                return False, "not_found"
            if st.get("finished"):
                return False, "finished"
            if st.get("closed"):
                return False, "closed"
            parts = st.setdefault("participants", [])
            if user_id in parts:
                return False, "duplicate"
            if len(parts) >= int(st.get("capacity") or 0):
                # Автозакрытие при достижении нужного количества.
                st["closed"] = True
                self._save()
                return False, "full_closed"
            parts.append(user_id)
            self._save()
            return True, "joined"

    async def leave(self, rid: str, user_id: int) -> tuple[bool, str]:
        """(ok, reason). Участник может выйти только пока регистрация
        открыта; чужого участника удалить нельзя — удаляется только
        сам вызвавший."""
        async with self._ensure_lock():
            self._load()
            st = self._cache.get(rid)
            if st is None:
                return False, "not_found"
            if st.get("finished"):
                return False, "finished"
            if st.get("closed"):
                return False, "closed"
            parts = st.get("participants") or []
            if user_id not in parts:
                return False, "not_participant"
            parts.remove(user_id)
            st["participants"] = parts
            self._save()
            return True, "left"

    async def finish(self, rid: str, *,
                     teams_result: list | None = None,
                     winner_team: int | None = None) -> dict[str, Any] | None:
        """Атомарно завершить randomizer. None — уже завершён
        (повторное подтверждение не перезаписывает распределение)."""
        async with self._ensure_lock():
            self._load()
            st = self._cache.get(rid)
            if st is None or st.get("finished"):
                return None
            st["finished"] = True
            if teams_result is not None:
                st["teams_result"] = teams_result
            if winner_team is not None:
                st["winner_team"] = winner_team
            self._save()
            return dict(st)

    async def set_winner(self, rid: str, team_index: int) -> dict[str, Any] | None:
        """Назначить команду-победителя завершённого randomizer."""
        async with self._ensure_lock():
            self._load()
            st = self._cache.get(rid)
            if st is None or not st.get("finished"):
                return None
            teams = st.get("teams_result") or []
            if not (0 <= team_index < len(teams)):
                return None
            st["winner_team"] = team_index
            self._save()
            return dict(st)

    async def list_open(self) -> list[dict[str, Any]]:
        async with self._ensure_lock():
            self._load()
            return [dict(v) for v in self._cache.values()
                    if not v.get("finished")]


randomizer_store = RandomizerStore()
