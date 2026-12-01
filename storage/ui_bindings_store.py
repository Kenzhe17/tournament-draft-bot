"""Message bindings store — реестр опубликованных UI-панелей (C-4).

Хранит связь (guild_id, kind, channel_id, message_id, version) для
новых панелей Experience 4.0 (tournament_hub, player_hub, info_panel…).

Бэкенд — ``bot_settings`` (guild_id, key='ui_bindings', value=JSON),
тот же прецедент, что у ``storage/info_store.py``: без новых таблиц,
без правок ``storage/db.py`` (additive, rollback-safe — старый код
просто не читает этот ключ). При отсутствии DATABASE_URL — in-memory
кэш + JSON-файл ``DATA_DIR/ui_bindings.json`` (atomic write).

Гарантии:
- идемпотентный upsert: повторная запись того же
  (kind, channel_id, message_id) не создаёт дублей, а инкрементирует
  ``version`` вида ``kind`` (stale-edit защита: карточка с устаревшей
  версией не должна перезаписывать более свежую);
- восстановление после рестарта: записи персистентны, callback
  может найти binding по (channel_id, message_id);
- конкурентность: per-guild asyncio.Lock на read-modify-write;
- ничего не удаляет автоматически — ``remove`` только явный.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

from storage.db import get_pool, DATABASE_URL

logger = logging.getLogger(__name__)

from config import DATA_DIR
from storage.json_atomic import atomic_write_text

SETTINGS_KEY = "ui_bindings"
FALLBACK_PATH = DATA_DIR / "ui_bindings.json"


class UiBindingsStore:
    """Хранилище bindings: guild_id -> {"items": {...}, "kind_versions": {...}}."""

    def __init__(self) -> None:
        self._mem: dict[int, dict[str, Any]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._fallback_loaded = False

    # ---------------- internals ----------------

    def _lock_for(self, guild_id: int) -> asyncio.Lock:
        lock = self._locks.get(guild_id)
        if lock is None:
            lock = self._locks[guild_id] = asyncio.Lock()
        return lock

    def _empty(self) -> dict[str, Any]:
        return {"items": {}, "kind_versions": {}}

    def _load_fallback(self) -> None:
        if self._fallback_loaded:
            return
        self._fallback_loaded = True
        try:
            if FALLBACK_PATH.exists():
                raw = json.loads(FALLBACK_PATH.read_text(encoding="utf-8"))
                self._mem = {
                    int(g): {
                        "items": dict(v.get("items", {})),
                        "kind_versions": dict(v.get("kind_versions", {})),
                    }
                    for g, v in raw.items()
                }
        except Exception:
            logger.warning("ui_bindings fallback load failed", exc_info=True)

    def _save_fallback(self) -> None:
        try:
            FALLBACK_PATH.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                FALLBACK_PATH, json.dumps(self._mem, ensure_ascii=False)
            )
        except Exception:
            logger.warning("ui_bindings fallback save failed", exc_info=True)

    async def _read(self, guild_id: int) -> dict[str, Any]:
        if DATABASE_URL:
            pool = await get_pool()
            async with pool.acquire() as conn:
                raw = await conn.fetchval(
                    "SELECT value FROM bot_settings "
                    "WHERE guild_id=$1 AND key=$2",
                    guild_id,
                    SETTINGS_KEY,
                )
            if raw:
                try:
                    data = json.loads(raw)
                    return {
                        "items": dict(data.get("items", {})),
                        "kind_versions": dict(data.get("kind_versions", {})),
                    }
                except Exception:
                    logger.warning(
                        "ui_bindings JSON corrupt for guild %s", guild_id
                    )
            return self._empty()
        self._load_fallback()
        return self._mem.get(guild_id) or self._empty()

    async def _write(self, guild_id: int, data: dict[str, Any]) -> None:
        if DATABASE_URL:
            pool = await get_pool()
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO bot_settings (guild_id, key, value)
                    VALUES ($1,$2,$3)
                    ON CONFLICT (guild_id, key) DO UPDATE SET value=$3
                    """,
                    guild_id,
                    SETTINGS_KEY,
                    json.dumps(data, ensure_ascii=False),
                )
            return
        self._load_fallback()
        self._mem[guild_id] = data
        self._save_fallback()

    @staticmethod
    def _item_key(kind: str, channel_id: int, message_id: int) -> str:
        return f"{kind}:{channel_id}:{message_id}"

    # ---------------- public API ----------------

    async def upsert(
        self,
        guild_id: int,
        kind: str,
        channel_id: int,
        message_id: int,
    ) -> int:
        """Зарегистрировать/обновить binding. Возвращает новую version.

        Идемпотентно: повторный upsert того же сообщения увеличивает
        version вида ``kind`` и обновляет запись, дублей не создаёт.
        """
        async with self._lock_for(guild_id):
            data = await self._read(guild_id)
            versions = data["kind_versions"]
            version = int(versions.get(kind, 0)) + 1
            versions[kind] = version
            data["items"][self._item_key(kind, channel_id, message_id)] = {
                "kind": kind,
                "channel_id": int(channel_id),
                "message_id": int(message_id),
                "version": version,
                "updated_at": int(time.time()),
            }
            await self._write(guild_id, data)
            return version

    async def get(self, guild_id: int, kind: str) -> list[dict[str, Any]]:
        """Все bindings вида ``kind`` guild'а (новые первыми)."""
        data = await self._read(guild_id)
        items = [
            dict(v)
            for v in data["items"].values()
            if v.get("kind") == kind
        ]
        items.sort(
            key=lambda x: (x.get("updated_at", 0), x.get("version", 0)),
            reverse=True,
        )
        return items

    async def latest(self, guild_id: int, kind: str) -> dict[str, Any] | None:
        """Самый свежий binding вида ``kind`` или None."""
        items = await self.get(guild_id, kind)
        return items[0] if items else None

    async def get_by_message(
        self, guild_id: int, channel_id: int, message_id: int
    ) -> dict[str, Any] | None:
        """Найти binding по сообщению — для восстановления в callback
        после рестарта (custom_id → message → binding)."""
        data = await self._read(guild_id)
        for key, value in data["items"].items():
            if (
                int(value.get("channel_id", -1)) == int(channel_id)
                and int(value.get("message_id", -1)) == int(message_id)
            ):
                return dict(value)
        return None

    async def current_version(self, guild_id: int, kind: str) -> int:
        data = await self._read(guild_id)
        return int(data["kind_versions"].get(kind, 0))

    async def remove(
        self, guild_id: int, kind: str, channel_id: int, message_id: int
    ) -> bool:
        """Явное удаление binding (деинсталляция панели).

        Не вызывается rollback-путём автоматически — удаление записей
        только по явному решению владельца/админа.
        """
        async with self._lock_for(guild_id):
            data = await self._read(guild_id)
            key = self._item_key(kind, channel_id, message_id)
            if key not in data["items"]:
                return False
            del data["items"][key]
            await self._write(guild_id, data)
            return True


ui_bindings_store = UiBindingsStore()
