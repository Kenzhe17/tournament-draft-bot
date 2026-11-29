"""Персистентные обязательства по карточкам комнат BR.

Отдельный JSON-store: обязательства переживают удаление/архивацию
записи турнира (purge) и рестарт бота.

Два вида обязательств:
- по message_id (ключ "<mid>") — удалить конкретное сообщение;
- по publication_id (ключ "pub:<pub>") — найти карточку по
  точной идентичности компонента br2:id и удалить; нужен, когда
  message_id неизвестен (cleanup/purge до фиксации send).

Не содержит секретов (ID/пароль комнат).
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from config import DATA_DIR
from storage.json_atomic import atomic_write_json

logger = logging.getLogger(__name__)

BR_ROOM_PENDING_FILE = DATA_DIR / "br_room_pending.json"


class BRRoomPendingStore:
    """message_id|pub:{publication_id} -> обязательство."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or BR_ROOM_PENDING_FILE
        self._items: dict[str, dict[str, Any]] = {}
        self._load()

    # ---------- internal ----------

    def _load(self) -> None:
        try:
            if not self._path.exists():
                return
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._items = {
                    str(k): v for k, v in raw.items()
                    if isinstance(v, dict)
                }
        except Exception as exc:  # noqa: BLE001
            logger.error("BR room pending load failed: %s", exc)
            self._items = {}

    def _save(self) -> None:
        """Записать на диск. Ошибка НЕ подавляется: вызывающий код
        обязан считать обязательство несохранённым и сохранить
        дублирующее состояние (pending_publication и т.п.)."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._path, self._items)

    @staticmethod
    def _key(message_id: int = 0, publication_id: str = "") -> str:
        if message_id:
            return str(int(message_id))
        return f"pub:{publication_id}"

    # ---------- api ----------

    def add(self, guild_id: int, channel_id: int, tournament_id: str,
            message_id: int = 0, reason: str = "room_card",
            publication_id: str = "", created_at: float = 0.0) -> None:
        key = self._key(message_id, publication_id)
        if key == "pub:":
            return
        item = {
            "guild_id": int(guild_id),
            "channel_id": int(channel_id),
            "tournament_id": str(tournament_id),
            "reason": reason,
            "created_at": float(created_at or time.time()),
            "attempts": 0,
        }
        if message_id:
            item["message_id"] = int(message_id)
        if publication_id:
            item["publication_id"] = str(publication_id)
        self._items[key] = item
        self._save()

    def add_message(self, guild_id: int, channel_id: int,
                    tournament_id: str, message_id: int,
                    reason: str = "room_card") -> None:
        self.add(guild_id, channel_id, tournament_id,
                 message_id=message_id, reason=reason)

    def add_publication(self, guild_id: int, channel_id: int,
                        tournament_id: str, publication_id: str,
                        created_at: float = 0.0) -> None:
        self.add(guild_id, channel_id, tournament_id,
                 publication_id=publication_id,
                 created_at=created_at, reason="room_pub_orphan")

    def remove(self, message_id: int = 0,
               publication_id: str = "") -> None:
        key = self._key(message_id, publication_id)
        item = self._items.pop(key, None)
        if item is None:
            return
        try:
            self._save()
        except Exception:
            # запись на диске сохранила обязательство — возвращаем
            # в память, чтобы не потерять его до рестарта
            self._items[key] = item
            raise

    def touch_attempt(self, key: str) -> None:
        item = self._items.get(str(key))
        if item is None:
            return
        old = int(item.get("attempts") or 0)
        item["attempts"] = old + 1
        try:
            self._save()
        except Exception:
            item["attempts"] = old
            raise

    def all(self) -> list[dict[str, Any]]:
        out = []
        for k, v in self._items.items():
            item = dict(v)
            item["_key"] = k
            if "message_id" not in item and k.startswith("pub:"):
                item["publication_id"] = k[4:]
            out.append(item)
        return out

    def __len__(self) -> int:
        return len(self._items)


br_room_pending = BRRoomPendingStore()
