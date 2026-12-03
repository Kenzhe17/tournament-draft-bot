"""Привязка Free Fire UID к Discord-пользователю (Profile Hub 4.0).

Изолированное JSON-хранилище: guild_id:user_id ->
{ff_uid, region, linked_at, info, stats, fetched_at}.

``info``/``stats`` — последние успешно полученные ответы API
(кэш для отображения в профиле); ``fetched_at`` — unix-время.
Хранение снапшотов позволяет показывать FF-блок без запроса к API
на каждый просмотр профиля; обновление — только по кнопке
(с действующими cooldown'ами /ff info|stats).

Никаких токенов/ключей здесь нет — только публичные данные API.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from config import DATA_DIR
from storage.json_atomic import atomic_write_json

logger = logging.getLogger(__name__)

LINKS_FILE = DATA_DIR / "ff_links.json"

# Снапшот старше этого возраста считается устаревшим для отображения
# «свежих» данных — карточка показывает его с пометкой.
SNAPSHOT_TTL_SECONDS = 6 * 3600


class FFLinksStore:
    """Привязки FF UID + кэш последних ответов API."""

    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._links: dict[str, dict[str, Any]] = self._load()

    @staticmethod
    def _key(guild_id: int, user_id: int) -> str:
        return f"{guild_id}:{user_id}"

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            if LINKS_FILE.exists():
                with open(LINKS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return {
                        str(k): v for k, v in data.items()
                        if isinstance(v, dict)
                    }
        except Exception:
            logger.exception("FFLinksStore: failed to load %s", LINKS_FILE)
        return {}

    def _save(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            atomic_write_json(LINKS_FILE, self._links, indent=None)
        except Exception:
            logger.exception("FFLinksStore: failed to save %s", LINKS_FILE)

    # ------------------------------------------------------------- API

    def get_link(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        """Привязка пользователя или None. Копия — мутации не пишутся."""
        link = self._links.get(self._key(guild_id, user_id))
        return dict(link) if link else None

    def set_link(
        self,
        guild_id: int,
        user_id: int,
        *,
        ff_uid: str,
        region: str,
        info: dict[str, Any] | None = None,
        stats: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Создать/обновить привязку. Возвращает сохранённую запись."""
        key = self._key(guild_id, user_id)
        existing = self._links.get(key) or {}
        now = time.time()
        link = {
            "ff_uid": str(ff_uid),
            "region": str(region or "ru").lower(),
            "linked_at": existing.get("linked_at") or now,
            "info": info if info is not None else existing.get("info"),
            "stats": stats if stats is not None else existing.get("stats"),
            "fetched_at": (
                now if (info is not None or stats is not None)
                else existing.get("fetched_at")
            ),
        }
        self._links[key] = link
        self._save()
        return dict(link)

    def update_snapshot(
        self,
        guild_id: int,
        user_id: int,
        *,
        info: dict[str, Any] | None = None,
        stats: dict[str, Any] | None = None,
    ) -> bool:
        """Обновить кэш API-данных привязки. False — привязки нет."""
        key = self._key(guild_id, user_id)
        link = self._links.get(key)
        if link is None:
            return False
        if info is not None:
            link["info"] = info
        if stats is not None:
            link["stats"] = stats
        link["fetched_at"] = time.time()
        self._save()
        return True

    def remove_link(self, guild_id: int, user_id: int) -> bool:
        """Удалить привязку. True — запись существовала."""
        key = self._key(guild_id, user_id)
        if key not in self._links:
            return False
        del self._links[key]
        self._save()
        return True

    @staticmethod
    def snapshot_age(link: dict[str, Any]) -> float | None:
        """Возраст кэша в секундах (None — снапшота не было)."""
        ts = link.get("fetched_at")
        try:
            ts = float(ts)
        except (TypeError, ValueError):
            return None
        return max(0.0, time.time() - ts)


ff_links_store = FFLinksStore()
