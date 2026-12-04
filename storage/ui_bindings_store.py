"""Message bindings store — реестр опубликованных UI-панелей (C-4).

Хранит связь (guild_id, kind, channel_id, message_id, version) для
новых панелей Experience 4.0 (tournament_hub, player_hub, info_panel…).

Бэкенд — ``bot_settings`` (guild_id, key='ui_bindings', value=JSONTEXT),
тот же прецедент, что у ``storage/info_store.py``: без новых таблиц,
без правок ``storage/db.py`` (additive, rollback-safe — старый код
просто не читает этот ключ). При отсутствии DATABASE_URL — in-memory
кэш + JSON-файл ``DATA_DIR/ui_bindings.json`` (atomic write) — только
для dev/тестов, не для production-конфигурации.

Гарантии (Phase B hardening):

- **Атомарность read-modify-write**: каждая мутация (upsert/remove)
  выполняется в ОДНОЙ PG-транзакции. Строка ``bot_settings``
  материализуется ``INSERT ... ON CONFLICT DO NOTHING`` и берётся
  ``FOR UPDATE`` — per-(guild_id,key) row lock сериализует писателей
  МЕЖДУ процессами, не только внутри asyncio.Lock. Два одновременных
  первых write не создают потерянных обновлений.
- **Monotonic version + CAS**: ``kind_versions[kind]`` только растёт.
  ``upsert(..., expected_version=N)`` — optimistic concurrency:
  если текущая версия kind'а != N, бросается
  ``BindingsConflictError`` и транзакция откатывается (stale writer
  rejected). ``remove`` поддерживает тот же CAS.
- **Состояния данных различимы**: absent (нет строки/пустое value)
  → пустой store; corrupt JSON → ``BindingsCorruptError`` (fail-closed,
  БЕЗ перезаписи — bindings не теряются); DB недоступна → исключение
  пробрасывается вызывающему (publish/repair fail-closed). File/memory
  fallback никогда не используется как источник authorization или
  подтверждение записи при настроенном DATABASE_URL.
- **Идемпотентность**: повторный upsert того же
  (kind, channel_id, message_id) не создаёт дублей — item key
  ``kind:channel:message`` детерминирован.
- **Ничего не удаляет автоматически**: ``remove`` только явный.

Ограничение: PG — авторитет для bindings; Discord delivery
(фактическая публикация сообщения) отдельно не транзакционна —
см. publish/repair протокол в docs/experience4/PHASE_B_HANDOFF.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

import storage.db as dbmod
from storage.db import get_pool


logger = logging.getLogger(__name__)

from config import DATA_DIR
from storage.json_atomic import atomic_write_text

SETTINGS_KEY = "ui_bindings"
FALLBACK_PATH = DATA_DIR / "ui_bindings.json"


# ---------------------------------------------------------------------------
# Ошибки — явные состояния вместо silent-empty
# ---------------------------------------------------------------------------


class BindingsStoreError(Exception):
    """Базовая ошибка bindings store."""


class BindingsCorruptError(BindingsStoreError):
    """JSON в bot_settings повреждён — fail-closed, данные не трогаем."""


class BindingsConflictError(BindingsStoreError):
    """CAS-конфликт: expected_version не совпал с текущей версией kind."""

    def __init__(self, kind: str, expected: int, actual: int) -> None:
        super().__init__(
            f"bindings CAS conflict kind={kind}: "
            f"expected version {expected}, actual {actual}"
        )
        self.kind = kind
        self.expected = expected
        self.actual = actual


class BindingsUnavailableError(BindingsStoreError):
    """Fallback-режим: файл состояния не удалось записать —
    durable-подтверждения нет."""


def _parse_bindings(raw: Any, guild_id: int) -> dict[str, Any]:
    """Разобрать value bot_settings.

    - ``None``/``''`` → absent → пустой store;
    - невалидный JSON/невалидная структура → ``BindingsCorruptError``.
    """
    if raw is None or raw == "":
        return {"items": {}, "kind_versions": {}}
    try:
        data = json.loads(raw)
    except Exception as exc:
        raise BindingsCorruptError(
            f"ui_bindings JSON corrupt for guild {guild_id}"
        ) from exc
    if not isinstance(data, dict):
        raise BindingsCorruptError(
            f"ui_bindings payload is not an object for guild {guild_id}"
        )
    items = data.get("items")
    versions = data.get("kind_versions")
    if items is not None and not isinstance(items, dict):
        raise BindingsCorruptError(
            f"ui_bindings items not a dict for guild {guild_id}"
        )
    if versions is not None and not isinstance(versions, dict):
        raise BindingsCorruptError(
            f"ui_bindings kind_versions not a dict for guild {guild_id}"
        )
    return {
        "items": dict(items or {}),
        "kind_versions": {
            str(k): int(v) for k, v in (versions or {}).items()
        },
    }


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
                try:
                    raw = json.loads(
                        FALLBACK_PATH.read_text(encoding="utf-8"))
                except Exception as exc:
                    raise BindingsCorruptError(
                        "ui_bindings fallback file is not valid JSON"
                    ) from exc
                if not isinstance(raw, dict):
                    raise BindingsCorruptError(
                        "ui_bindings fallback file is not an object"
                    )
                self._mem = {
                    int(g): _parse_bindings(
                        json.dumps(v), int(g)
                    )
                    for g, v in raw.items()
                }
        except BindingsCorruptError:
            raise
        except Exception:
            logger.warning(
                "ui_bindings fallback load failed", exc_info=True
            )

    def _save_fallback(self) -> None:
        """Атомарная запись fallback-файла; ошибка → raise, чтобы
        вызывающий не считал запись подтверждённой."""
        FALLBACK_PATH.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            FALLBACK_PATH, json.dumps(self._mem, ensure_ascii=False)
        )

    # ----- reads (PG: одна выборка; corrupt → raise) -----

    async def _read(self, guild_id: int) -> dict[str, Any]:
        if dbmod.DATABASE_URL:
            pool = await get_pool()
            async with pool.acquire() as conn:
                raw = await conn.fetchval(
                    "SELECT value FROM bot_settings "
                    "WHERE guild_id=$1 AND key=$2",
                    guild_id,
                    SETTINGS_KEY,
                )
            return _parse_bindings(raw, guild_id)
        self._load_fallback()
        return self._mem.get(guild_id) or self._empty()

    # ----- mutation core -----

    async def _mutate_pg(
        self, guild_id: int, mutate: Callable[[dict[str, Any]], Any]
    ) -> Any:
        """Read-modify-write в одной PG-транзакции под row-lock'ом
        (guild_id, SETTINGS_KEY). ``mutate`` получает parsed data и
        возвращает результат; исключение внутри → rollback."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                # Материализуем строку, чтобы FOR UPDATE реально
                # что-то заблокировал даже при первом write.
                await conn.execute(
                    """
                    INSERT INTO bot_settings (guild_id, key, value)
                    VALUES ($1,$2,'')
                    ON CONFLICT (guild_id, key) DO NOTHING
                    """,
                    guild_id,
                    SETTINGS_KEY,
                )
                raw = await conn.fetchval(
                    "SELECT value FROM bot_settings "
                    "WHERE guild_id=$1 AND key=$2 FOR UPDATE",
                    guild_id,
                    SETTINGS_KEY,
                )
                data = _parse_bindings(raw, guild_id)
                result = mutate(data)
                await conn.execute(
                    """
                    UPDATE bot_settings SET value=$3
                    WHERE guild_id=$1 AND key=$2
                    """,
                    guild_id,
                    SETTINGS_KEY,
                    json.dumps(data, ensure_ascii=False),
                )
                return result

    def _mutate_mem(
        self, guild_id: int, mutate: Callable[[dict[str, Any]], Any]
    ) -> Any:
        """Fallback-режим: та же логика над memory+file."""
        self._load_fallback()
        data = self._mem.get(guild_id) or self._empty()
        result = mutate(data)
        self._mem[guild_id] = data
        try:
            self._save_fallback()
        except Exception as exc:
            raise BindingsUnavailableError(
                f"ui_bindings fallback persist failed for guild "
                f"{guild_id}: {exc}"
            ) from exc
        return result

    async def _mutate(
        self,
        guild_id: int,
        mutate: Callable[[dict[str, Any]], Any],
    ) -> Any:
        if dbmod.DATABASE_URL:
            return await self._mutate_pg(guild_id, mutate)
        # В fallback-режиме per-process lock — единственная
        # сериализация (нет PG); задокументированное ограничение.
        async with self._lock_for(guild_id):
            return self._mutate_mem(guild_id, mutate)

    @staticmethod
    def _item_key(kind: str, channel_id: int, message_id: int) -> str:
        return f"{kind}:{channel_id}:{message_id}"

    @staticmethod
    def _check_expected(
        data: dict[str, Any], kind: str, expected_version: int | None
    ) -> None:
        if expected_version is None:
            return
        actual = int(data["kind_versions"].get(kind, 0))
        if actual != int(expected_version):
            raise BindingsConflictError(kind, int(expected_version), actual)

    # ---------------- public API ----------------

    async def upsert(
        self,
        guild_id: int,
        kind: str,
        channel_id: int,
        message_id: int,
        *,
        payload: dict[str, Any] | None = None,
        expected_version: int | None = None,
    ) -> int:
        """Зарегистрировать/обновить binding. Возвращает новую version.

        Идемпотентно: повторный upsert того же сообщения увеличивает
        version вида ``kind`` и обновляет запись, дублей не создаёт.
        ``payload`` — опциональные дополнительные поля записи
        (template_key, feature_key и т.п.). ``expected_version`` —
        CAS: при несовпадении с текущей версией kind'а бросается
        ``BindingsConflictError``, запись не меняется.
        """

        def _apply(data: dict[str, Any]) -> int:
            self._check_expected(data, kind, expected_version)
            versions = data["kind_versions"]
            version = int(versions.get(kind, 0)) + 1
            versions[kind] = version
            item: dict[str, Any] = {
                "kind": kind,
                "channel_id": int(channel_id),
                "message_id": int(message_id),
                "version": version,
                "updated_at": int(time.time()),
            }
            if payload:
                item["payload"] = dict(payload)
            data["items"][self._item_key(kind, channel_id, message_id)] = item
            return version

        return await self._mutate(guild_id, _apply)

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

    async def snapshot(
        self, guild_id: int, kind: str
    ) -> tuple[dict[str, Any] | None, int]:
        """(latest binding, kind_version) из ОДНОГО read.

        ``latest()`` + ``current_version()`` — два отдельных
        чтения: конкурентный upsert между ними даёт stale binding,
        спаренный с более новой версией — CAS на такой паре
        проходит, но baseline ложный (можно отредактировать чужое
        сообщение или создать дубль). Snapshot устраняет окно.
        """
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
        version = int(data["kind_versions"].get(kind, 0))
        return (items[0] if items else None), version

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
        self,
        guild_id: int,
        kind: str,
        channel_id: int,
        message_id: int,
        *,
        expected_version: int | None = None,
    ) -> bool:
        """Явное удаление binding (деинсталляция панели).

        Атомарно в той же PG-транзакции под row-lock'ом.
        ``expected_version`` — CAS по версии kind'а.
        Не вызывается rollback-путём автоматически — удаление записей
        только по явному решению владельца/админа.
        """

        def _apply(data: dict[str, Any]) -> bool:
            self._check_expected(data, kind, expected_version)
            key = self._item_key(kind, channel_id, message_id)
            if key not in data["items"]:
                return False
            del data["items"][key]
            return True

        return await self._mutate(guild_id, _apply)


ui_bindings_store = UiBindingsStore()
